import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from pve.tooling import ToolResult
from pve.project import init_project


def _inspected_project(tmp_path: Path, source_count: int = 1):
    sources = []
    for index in range(source_count):
        source = tmp_path / f"source-{index + 1}.mov"
        source.write_bytes(f"media-{index + 1}".encode())
        sources.append(source)
    project = tmp_path / "project"
    manifest = init_project(project, sources)
    media = {
        "schema_version": "1.0",
        "sources": [
            {
                "source_id": source.source_id,
                "source_path": source.path,
                "sha256": source.sha256,
                "probe": {"duration_seconds": 5.0},
                "proxy": {"required": False},
            }
            for source in manifest.sources
        ],
    }
    (project / "analysis" / "media.json").write_text(
        json.dumps(media), encoding="utf-8"
    )
    return project, manifest


def _analyze_module():
    try:
        import pve.analyze as analyze
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"analysis is not implemented: {exc}")
    return analyze


def test_analysis_log_parsers_return_seconds():
    analyze = _analyze_module()

    assert analyze.parse_silencedetect(
        "silence_start: 1.25\nsilence_end: 2.75 | silence_duration: 1.5"
    ) == [{"start": 1.25, "end": 2.75, "duration": 1.5}]
    assert analyze.parse_blackdetect(
        "black_start:3 black_end:4.2 black_duration:1.2"
    ) == [{"start": 3.0, "end": 4.2, "duration": 1.2}]


def test_analysis_log_parsers_ignore_unrelated_and_incomplete_markers():
    analyze = _analyze_module()

    assert analyze.parse_silencedetect(
        "ffmpeg version 8.1.2\n"
        "[silencedetect] silence_start: 5\n"
        "unrelated duration: 20\n"
        "[silencedetect] silence_end: 6.75 | silence_duration: 1.75\n"
        "[silencedetect] silence_start: 99"
    ) == [{"start": 5.0, "end": 6.75, "duration": 1.75}]
    assert analyze.parse_blackdetect(
        "other black_start: nope\n"
        "[blackdetect] black_start:7 black_end:8 black_duration:1\n"
        "black_start: 9 black_end: nope black_duration: 1"
    ) == [{"start": 7.0, "end": 8.0, "duration": 1.0}]


def test_ffmpeg_analysis_uses_exact_commands_and_normalizes_markers():
    analyze = _analyze_module()
    source = Path("绱犳潗 鐩綍") / "婧?鐗囨.mov"
    calls: list[list[str]] = []

    def runner(args):
        calls.append(args)
        if "silencedetect=noise=-35dB:d=0.45" in args:
            stderr = (
                "[silencedetect] silence_start: 1.25\n"
                "[silencedetect] silence_end: 2.75 | silence_duration: 1.5\n"
            )
        elif "blackdetect=d=0.10:pix_th=0.10,freezedetect=n=-50dB:d=1.0" in args:
            stderr = (
                "[blackdetect] black_start:3 black_end:4.2 black_duration:1.2\n"
                "[freezedetect] lavfi.freezedetect.freeze_start: 5\n"
                "[freezedetect] lavfi.freezedetect.freeze_duration: 1.5\n"
                "[freezedetect] lavfi.freezedetect.freeze_end: 6.5\n"
            )
        else:
            stderr = (
                "[Parsed_loudnorm_0] {\n"
                '  "input_i" : "-22.10",\n'
                '  "input_tp" : "-2.00",\n'
                '  "input_lra" : "6.20",\n'
                '  "input_thresh" : "-32.30",\n'
                '  "output_i" : "-16.00",\n'
                '  "output_tp" : "-1.50",\n'
                '  "output_lra" : "5.80",\n'
                '  "output_thresh" : "-26.20",\n'
                '  "normalization_type" : "dynamic",\n'
                '  "target_offset" : "0.00"\n'
                "}\n"
            )
        return ToolResult(tuple(args), 0, "", stderr)

    result = analyze.analyze_ffmpeg(source, runner=runner)

    assert calls == [
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(source),
            "-af", "silencedetect=noise=-35dB:d=0.45", "-f", "null", "-",
        ],
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(source),
            "-vf",
            "blackdetect=d=0.10:pix_th=0.10,freezedetect=n=-50dB:d=1.0",
            "-an", "-f", "null", "-",
        ],
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(source),
            "-af", "loudnorm=I=-16:LRA=11:TP=-1.5:print_format=json",
            "-f", "null", "-",
        ],
    ]
    assert result["silence"] == [{"start": 1.25, "end": 2.75, "duration": 1.5}]
    assert result["black_frames"] == [
        {"start": 3.0, "end": 4.2, "duration": 1.2}
    ]
    assert result["freezes"] == [{"start": 5.0, "end": 6.5, "duration": 1.5}]
    assert result["loudness"]["input_i"] == -22.1
    assert result["loudness"]["normalization_type"] == "dynamic"
    assert result["raw_logs"]["silence"].startswith("[silencedetect]")


def test_ffmpeg_analysis_preserves_all_raw_logs_on_process_failure():
    analyze = _analyze_module()
    calls = 0

    def runner(args):
        nonlocal calls
        calls += 1
        return ToolResult(tuple(args), 1 if calls == 2 else 0, "", f"log-{calls}")

    with pytest.raises(analyze.FFmpegAnalysisError, match="visual") as raised:
        analyze.analyze_ffmpeg(Path("broken.mov"), runner=runner)

    assert calls == 3
    assert raised.value.raw_logs == {
        "silence": "log-1",
        "visual": "log-2",
        "loudness": "log-3",
    }


def test_loudnorm_parser_normalizes_nonfinite_measurements_to_null():
    analyze = _analyze_module()
    log = json.dumps(
        {
            "input_i": "-inf",
            "input_tp": "-inf",
            "input_lra": "0.00",
            "input_thresh": "-70.00",
            "output_i": "-inf",
            "output_tp": "-inf",
            "output_lra": "0.00",
            "output_thresh": "-70.00",
            "normalization_type": "dynamic",
            "target_offset": "inf",
        }
    )

    result = analyze.parse_loudnorm(log)

    assert result["input_i"] is None
    assert result["target_offset"] is None
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_detect_scenes_uses_adaptive_detector_and_returns_seconds(monkeypatch):
    analyze = _analyze_module()
    video = object()
    detector = object()
    observed: dict[str, object] = {}

    class Timecode:
        def __init__(self, seconds):
            self.seconds = seconds

        def get_seconds(self):
            return self.seconds

    class FakeManager:
        def add_detector(self, value):
            observed["detector"] = value

        def detect_scenes(self, *, video):
            observed["video"] = video

        def get_scene_list(self):
            return [(Timecode(0), Timecode(2.5)), (Timecode(2.5), Timecode(7))]

    def fake_open_video(path):
        observed["path"] = path
        return video

    monkeypatch.setattr(analyze, "open_video", fake_open_video)
    monkeypatch.setattr(analyze, "SceneManager", FakeManager)
    monkeypatch.setattr(analyze, "AdaptiveDetector", lambda: detector)

    assert analyze.detect_scenes(Path("clip.mov")) == [
        {"start": 0.0, "end": 2.5, "duration": 2.5},
        {"start": 2.5, "end": 7.0, "duration": 4.5},
    ]
    assert observed == {"path": "clip.mov", "detector": detector, "video": video}


@pytest.mark.parametrize(
    ("requested", "nvidia_available", "expected"),
    [
        ("cpu", True, ("cpu", "int8")),
        ("auto", False, ("cpu", "int8")),
        ("cuda", False, ("cpu", "int8")),
        ("auto", True, ("cuda", "float16")),
        ("cuda", True, ("cuda", "float16")),
    ],
)
def test_choose_device_follows_local_nvidia_policy(requested, nvidia_available, expected):
    analyze = _analyze_module()

    assert analyze.choose_device(requested, nvidia_available) == expected


def test_windows_cuda_runtime_preloads_pip_installed_dlls(tmp_path, monkeypatch):
    analyze = _analyze_module()
    events: list[tuple[str, str]] = []
    modules = {}
    for package in ("cuda_runtime", "cublas", "cudnn"):
        package_dir = tmp_path / "nvidia" / package
        (package_dir / "bin").mkdir(parents=True)
        init = package_dir / "__init__.py"
        init.write_text("", encoding="utf-8")
        modules[f"nvidia.{package}"] = SimpleNamespace(__file__=str(init))

    monkeypatch.setattr(analyze.os, "name", "nt")
    monkeypatch.setattr(
        analyze,
        "importlib",
        SimpleNamespace(import_module=lambda name: modules[name]),
        raising=False,
    )
    monkeypatch.setattr(
        analyze.os,
        "add_dll_directory",
        lambda path: events.append(("directory", path)) or object(),
    )
    monkeypatch.setattr(
        analyze,
        "ctypes",
        SimpleNamespace(
            WinDLL=lambda name: events.append(("dll", name)) or object()
        ),
        raising=False,
    )
    monkeypatch.setattr(analyze, "_CUDA_DIRECTORY_HANDLES", [], raising=False)
    monkeypatch.setattr(analyze, "_CUDA_DLL_HANDLES", [], raising=False)

    prepare = getattr(analyze, "_prepare_windows_cuda_runtime", lambda: None)
    prepare()

    assert events == [
        ("directory", str(tmp_path / "nvidia" / "cuda_runtime" / "bin")),
        ("directory", str(tmp_path / "nvidia" / "cublas" / "bin")),
        ("directory", str(tmp_path / "nvidia" / "cudnn" / "bin")),
        ("dll", "cudart64_12.dll"),
        ("dll", "cublasLt64_12.dll"),
        ("dll", "cublas64_12.dll"),
        ("dll", "cudnn64_9.dll"),
    ]


def test_installed_cuda_transcription_preloads_runtime_before_model(monkeypatch):
    analyze = _analyze_module()
    events: list[str] = []
    info = SimpleNamespace(language="en", language_probability=1.0, duration=0.0)

    class InstalledModel:
        def __init__(self, _model_name, *, device, compute_type):
            events.append(f"model:{device}:{compute_type}")

        def transcribe(self, _path, **_kwargs):
            return iter(()), info

    monkeypatch.setattr(analyze, "WhisperModel", None)
    monkeypatch.setattr(analyze, "_nvidia_available", lambda: True)
    monkeypatch.setattr(
        analyze,
        "_prepare_windows_cuda_runtime",
        lambda: events.append("prepare"),
        raising=False,
    )
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=InstalledModel),
    )

    result = analyze.transcribe(Path("speech.mov"), "tiny", "cuda")

    assert events == ["prepare", "model:cuda:float16"]
    assert result["device"] == "cuda"


def test_transcribe_requests_word_timestamps_vad_and_normalizes_segments(monkeypatch):
    analyze = _analyze_module()
    observed: dict[str, object] = {}
    segments = [
        SimpleNamespace(
            id=3,
            start=1.0,
            end=2.5,
            text=" hello",
            words=[
                SimpleNamespace(start=1.0, end=1.5, word=" hello", probability=0.98)
            ],
        )
    ]
    info = SimpleNamespace(language="en", language_probability=0.91, duration=2.5)

    class FakeModel:
        def __init__(self, model_name, *, device, compute_type):
            observed["init"] = (model_name, device, compute_type)

        def transcribe(self, path, **kwargs):
            observed["transcribe"] = (path, kwargs)
            return iter(segments), info

    monkeypatch.setattr(analyze, "WhisperModel", FakeModel)
    monkeypatch.setattr(analyze, "_nvidia_available", lambda: False)

    result = analyze.transcribe(Path("speech.mov"), "large-v3", "auto")

    assert observed["init"] == ("large-v3", "cpu", "int8")
    assert observed["transcribe"] == (
        "speech.mov",
        {"word_timestamps": True, "vad_filter": True},
    )
    assert result["segments"] == [
        {
            "id": 3,
            "start": 1.0,
            "end": 2.5,
            "text": " hello",
            "words": [
                {"start": 1.0, "end": 1.5, "word": " hello", "probability": 0.98}
            ],
        }
    ]
    assert result["model"] == "large-v3"
    assert result["device"] == "cpu"
    assert result["device_errors"] == []


def test_transcribe_records_cuda_error_and_retries_once_with_medium_cpu(monkeypatch):
    analyze = _analyze_module()
    initializations: list[tuple[str, str, str]] = []
    info = SimpleNamespace(language="zh", language_probability=0.8, duration=0.0)

    class FakeModel:
        def __init__(self, model_name, *, device, compute_type):
            initializations.append((model_name, device, compute_type))
            if device == "cuda":
                raise RuntimeError("CUDA out of memory")

        def transcribe(self, _path, **_kwargs):
            return iter(()), info

    monkeypatch.setattr(analyze, "WhisperModel", FakeModel)
    monkeypatch.setattr(analyze, "_nvidia_available", lambda: True)

    result = analyze.transcribe(Path("speech.mov"), "large-v3", "cuda")

    assert initializations == [
        ("large-v3", "cuda", "float16"),
        ("medium", "cpu", "int8"),
    ]
    assert result["model"] == "medium"
    assert result["requested_model"] == "large-v3"
    assert result["device"] == "cpu"
    assert result["compute_type"] == "int8"
    assert result["device_errors"] == [
        {
            "device": "cuda",
            "error_type": "RuntimeError",
            "message": "CUDA out of memory",
        }
    ]


def test_transcribe_does_not_misclassify_unrelated_errors_as_gpu_failures(monkeypatch):
    analyze = _analyze_module()
    initializations: list[tuple[str, str, str]] = []

    class FakeModel:
        def __init__(self, model_name, *, device, compute_type):
            initializations.append((model_name, device, compute_type))
            raise RuntimeError("local model cache is corrupt")

    monkeypatch.setattr(analyze, "WhisperModel", FakeModel)
    monkeypatch.setattr(analyze, "_nvidia_available", lambda: True)

    with pytest.raises(RuntimeError, match="model cache is corrupt"):
        analyze.transcribe(Path("speech.mov"), "large-v3", "cuda")

    assert initializations == [("large-v3", "cuda", "float16")]


def test_analyze_project_writes_normalized_results_raw_logs_and_source_stage(
    tmp_path: Path, monkeypatch
):
    analyze = _analyze_module()
    project, manifest = _inspected_project(tmp_path)

    monkeypatch.setattr(
        analyze,
        "analyze_ffmpeg",
        lambda _path: {
            "silence": [{"start": 1.0, "end": 2.0, "duration": 1.0}],
            "black_frames": [],
            "freezes": [],
            "loudness": {"input_i": -20.0},
            "raw_logs": {
                "silence": "silence raw",
                "visual": "visual raw",
                "loudness": "loudness raw",
            },
        },
    )
    monkeypatch.setattr(
        analyze,
        "detect_scenes",
        lambda _path: [{"start": 0.0, "end": 5.0, "duration": 5.0}],
    )
    monkeypatch.setattr(
        analyze,
        "transcribe",
        lambda _path, model_name, device: {
            "requested_model": model_name,
            "model": model_name,
            "device": device,
            "compute_type": "int8",
            "device_errors": [],
            "segments": [],
        },
    )

    output_path = analyze.analyze_project(project, model_name="medium", device="cpu")

    aggregate = json.loads(output_path.read_text(encoding="utf-8"))
    source = aggregate["sources"][0]
    stage_path = project / "analysis" / "stages" / "source-001.json"
    stage = json.loads(stage_path.read_text(encoding="utf-8"))
    source_path = project / "analysis" / "sources" / "source-001.json"
    updated_manifest = json.loads((project / "manifest.json").read_text("utf-8"))
    assert output_path == (project / "analysis" / "analysis.json").resolve()
    assert aggregate["schema_version"] == "1.0"
    assert aggregate["summary"] == {
        "completed": ["source-001"],
        "reused": [],
        "failed": [],
    }
    assert source["source_sha256"] == manifest.sources[0].sha256
    assert source["config_sha256"] == aggregate["config_sha256"]
    assert source["status"] == "completed"
    assert source["analysis"]["scenes"][0]["end"] == 5.0
    assert source["analysis"]["ffmpeg"]["loudness"] == {"input_i": -20.0}
    assert source["analysis"]["transcript"]["model"] == "medium"
    assert source_path.exists()
    assert updated_manifest["artifacts"]["analysis"] == str(output_path)
    assert stage["inputs"] == {
        "source_sha256": manifest.sources[0].sha256,
        "config_sha256": aggregate["config_sha256"],
    }
    assert stage["outputs"]["analysis"] == str(source_path.resolve())
    assert (project / "logs" / "source-001-silence.log").read_text("utf-8") == (
        "silence raw"
    )
    assert (project / "logs" / "source-001-visual.log").read_text("utf-8") == (
        "visual raw"
    )
    assert (project / "logs" / "source-001-loudness.log").read_text("utf-8") == (
        "loudness raw"
    )


def test_analyze_project_reuses_only_matching_source_and_config_hashes(
    tmp_path: Path, monkeypatch
):
    analyze = _analyze_module()
    project, _manifest = _inspected_project(tmp_path)
    calls: list[str] = []

    def ffmpeg(_path):
        calls.append("ffmpeg")
        return {
            "silence": [],
            "black_frames": [],
            "freezes": [],
            "loudness": {},
            "raw_logs": {"silence": "s", "visual": "v", "loudness": "l"},
        }

    monkeypatch.setattr(analyze, "analyze_ffmpeg", ffmpeg)
    monkeypatch.setattr(analyze, "detect_scenes", lambda _path: calls.append("scene") or [])
    monkeypatch.setattr(
        analyze,
        "transcribe",
        lambda _path, _model, _device: calls.append("transcript")
        or {"segments": [], "device_errors": []},
    )

    first = json.loads(analyze.analyze_project(project).read_text("utf-8"))
    second = json.loads(analyze.analyze_project(project).read_text("utf-8"))
    third = json.loads(
        analyze.analyze_project(project, model_name="medium").read_text("utf-8")
    )
    fourth = json.loads(
        analyze.analyze_project(project, model_name="medium", force=True).read_text(
            "utf-8"
        )
    )

    assert first["summary"] == {
        "completed": ["source-001"],
        "reused": [],
        "failed": [],
    }
    assert second["summary"]["reused"] == ["source-001"]
    assert third["config"]["model"] == "medium"
    assert third["summary"]["completed"] == ["source-001"]
    assert fourth["summary"]["completed"] == ["source-001"]
    assert calls == [
        "ffmpeg", "scene", "transcript",
        "ffmpeg", "scene", "transcript",
        "ffmpeg", "scene", "transcript",
    ]


def test_analyze_project_preserves_failure_logs_and_resumes_other_sources(
    tmp_path: Path, monkeypatch
):
    analyze = _analyze_module()
    project, _manifest = _inspected_project(tmp_path, source_count=2)
    transcript_calls: list[str] = []

    monkeypatch.setattr(
        analyze,
        "analyze_ffmpeg",
        lambda path: {
            "silence": [],
            "black_frames": [],
            "freezes": [],
            "loudness": {},
            "raw_logs": {
                "silence": f"silence:{path.name}",
                "visual": f"visual:{path.name}",
                "loudness": f"loudness:{path.name}",
            },
        },
    )
    monkeypatch.setattr(analyze, "detect_scenes", lambda _path: [])

    def transcript(path, _model, _device):
        transcript_calls.append(path.name)
        if path.name == "source-2.mov" and transcript_calls.count(path.name) == 1:
            raise RuntimeError("local model failed")
        return {"segments": [], "device_errors": []}

    monkeypatch.setattr(analyze, "transcribe", transcript)

    first_path = analyze.analyze_project(project)
    first = json.loads(first_path.read_text("utf-8"))

    assert first["summary"] == {
        "completed": ["source-001"],
        "reused": [],
        "failed": ["source-002"],
    }
    failed = first["sources"][1]
    assert failed["errors"] == [
        {
            "analyzer": "transcript",
            "error_type": "RuntimeError",
            "message": "local model failed",
        }
    ]
    assert (project / "logs" / "source-002-visual.log").read_text("utf-8") == (
        "visual:source-2.mov"
    )
    assert not (project / "analysis" / "stages" / "source-002.json").exists()

    second_path = analyze.analyze_project(project)
    second = json.loads(second_path.read_text("utf-8"))
    assert second["summary"] == {
        "completed": ["source-002"],
        "reused": ["source-001"],
        "failed": [],
    }
    assert transcript_calls == ["source-1.mov", "source-2.mov", "source-2.mov"]


def test_analyze_cli_forwards_options_and_lists_each_source_status(
    tmp_path: Path, monkeypatch, capsys
):
    from pve import cli

    project = tmp_path / "project"
    output_path = project / "analysis" / "analysis.json"
    output_path.parent.mkdir(parents=True)
    output_path.write_text(
        json.dumps(
            {
                "summary": {
                    "completed": ["source-001"],
                    "reused": ["source-002"],
                    "failed": [],
                }
            }
        ),
        encoding="utf-8",
    )
    observed = []

    def fake_analyze(project_dir, model_name, device, *, force):
        observed.append((project_dir, model_name, device, force))
        return output_path

    monkeypatch.setattr(cli, "analyze_project", fake_analyze)

    assert cli.main(
        [
            "analyze",
            str(project),
            "--model",
            "medium",
            "--device",
            "cpu",
            "--force",
        ]
    ) == 0
    output = capsys.readouterr()
    assert observed == [(project, "medium", "cpu", True)]
    assert output.out.splitlines() == [
        "completed: source-001",
        "reused: source-002",
        "failed: none",
    ]
    assert output.err == ""


def test_analyze_cli_reports_failed_sources_and_fatal_errors(
    tmp_path: Path, monkeypatch, capsys
):
    from pve import cli

    project = tmp_path / "project"
    output_path = project / "analysis" / "analysis.json"
    output_path.parent.mkdir(parents=True)
    output_path.write_text(
        json.dumps(
            {
                "summary": {
                    "completed": [],
                    "reused": [],
                    "failed": ["source-001"],
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "analyze_project", lambda *_args, **_kwargs: output_path)

    assert cli.main(["analyze", str(project)]) == 2
    first = capsys.readouterr()
    assert first.out.splitlines() == [
        "completed: none",
        "reused: none",
        "failed: source-001",
    ]

    def fatal(*_args, **_kwargs):
        raise RuntimeError("media analysis does not exist")

    monkeypatch.setattr(cli, "analyze_project", fatal)
    assert cli.main(["analyze", str(project)]) == 2
    second = capsys.readouterr()
    assert second.out == ""
    assert "analyze failed: media analysis does not exist" in second.err


def test_force_failure_invalidates_old_stage_and_next_normal_run_retries(
    tmp_path: Path, monkeypatch
):
    analyze = _analyze_module()
    project, _manifest = _inspected_project(tmp_path)
    calls: list[str] = []
    scene_attempt = 0

    def ffmpeg(_path):
        calls.append("ffmpeg")
        return {
            "silence": [],
            "black_frames": [],
            "freezes": [],
            "loudness": {},
            "raw_logs": {"silence": "s", "visual": "v", "loudness": "l"},
        }

    def scenes(_path):
        nonlocal scene_attempt
        scene_attempt += 1
        calls.append("scenes")
        if scene_attempt == 2:
            raise RuntimeError("forced scene failure")
        return []

    def transcript(_path, _model, _device):
        calls.append("transcript")
        return {"segments": [], "device_errors": []}

    monkeypatch.setattr(analyze, "analyze_ffmpeg", ffmpeg)
    monkeypatch.setattr(analyze, "detect_scenes", scenes)
    monkeypatch.setattr(analyze, "transcribe", transcript)

    first = json.loads(analyze.analyze_project(project).read_text("utf-8"))
    stage_path = project / "analysis" / "stages" / "source-001.json"
    assert first["summary"]["completed"] == ["source-001"]
    assert stage_path.exists()

    forced = json.loads(
        analyze.analyze_project(project, force=True).read_text("utf-8")
    )
    assert forced["summary"]["failed"] == ["source-001"]
    assert not stage_path.exists()

    retried = json.loads(analyze.analyze_project(project).read_text("utf-8"))
    assert retried["summary"] == {
        "completed": ["source-001"],
        "reused": [],
        "failed": [],
    }
    assert calls == [
        "ffmpeg",
        "scenes",
        "transcript",
        "ffmpeg",
        "scenes",
        "ffmpeg",
        "scenes",
        "transcript",
    ]


def test_failed_cpu_fallback_persists_gpu_and_cpu_errors_without_stage(
    tmp_path: Path, monkeypatch
):
    analyze = _analyze_module()
    initializations: list[tuple[str, str, str]] = []

    class FakeModel:
        def __init__(self, model_name, *, device, compute_type):
            initializations.append((model_name, device, compute_type))
            if device == "cuda":
                raise RuntimeError("CUDA out of memory")
            raise RuntimeError("CPU fallback initialization failed")

    monkeypatch.setattr(analyze, "WhisperModel", FakeModel)
    monkeypatch.setattr(analyze, "_nvidia_available", lambda: True)

    with pytest.raises(analyze.TranscriptionFallbackError) as raised:
        analyze.transcribe(Path("speech.mov"), "large-v3", "cuda")

    assert initializations == [
        ("large-v3", "cuda", "float16"),
        ("medium", "cpu", "int8"),
    ]
    assert raised.value.attempt_errors == [
        {
            "device": "cuda",
            "error_type": "RuntimeError",
            "message": "CUDA out of memory",
        },
        {
            "device": "cpu",
            "error_type": "RuntimeError",
            "message": "CPU fallback initialization failed",
        },
    ]

    project, _manifest = _inspected_project(tmp_path)
    monkeypatch.setattr(
        analyze,
        "analyze_ffmpeg",
        lambda _path: {
            "silence": [],
            "black_frames": [],
            "freezes": [],
            "loudness": {},
            "raw_logs": {"silence": "s", "visual": "v", "loudness": "l"},
        },
    )
    monkeypatch.setattr(analyze, "detect_scenes", lambda _path: [])

    def fail_transcript(*_args):
        raise raised.value

    monkeypatch.setattr(analyze, "transcribe", fail_transcript)

    result = json.loads(analyze.analyze_project(project).read_text("utf-8"))

    assert result["sources"][0]["errors"] == [
        {
            "analyzer": "transcript",
            "device": "cuda",
            "error_type": "RuntimeError",
            "message": "CUDA out of memory",
        },
        {
            "analyzer": "transcript",
            "device": "cpu",
            "error_type": "RuntimeError",
            "message": "CPU fallback initialization failed",
        },
    ]
    assert not (project / "analysis" / "stages" / "source-001.json").exists()
