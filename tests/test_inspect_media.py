import json
import os
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import ValidationError, validate

from pve.project import init_project
from pve.tooling import ToolResult


def _inspect_module():
    try:
        import pve.inspect_media as inspect_media
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"media inspection is not implemented: {exc}")
    return inspect_media


def _payload(
    *,
    duration: str | None = "12.5",
    codec: str = "h264",
    width: int = 1920,
    height: int = 1080,
    real_rate: str = "30000/1001",
    average_rate: str = "30000/1001",
    audio: bool = True,
) -> dict[str, object]:
    streams: list[dict[str, object]] = [
        {
            "index": 0,
            "codec_type": "video",
            "codec_name": codec,
            "width": width,
            "height": height,
            "r_frame_rate": real_rate,
            "avg_frame_rate": average_rate,
        }
    ]
    if audio:
        streams.append(
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "channels": 2,
                "sample_rate": "48000",
            }
        )
    format_value = {} if duration is None else {"duration": duration}
    return {"format": format_value, "streams": streams, "chapters": []}


def _result(args: list[str], payload: dict[str, object]) -> ToolResult:
    return ToolResult(tuple(args), 0, json.dumps(payload), "")


def _ready_tools() -> dict[str, dict[str, str | bool]]:
    return {
        "ffmpeg": {
            "available": True,
            "path": "C:/tools/ffmpeg.exe",
            "version": "ffmpeg version 8.1.2-full_build-www.gyan.dev",
        },
        "ffprobe": {
            "available": True,
            "path": "C:/tools/ffprobe.exe",
            "version": "ffprobe version 8.1.2-full_build-www.gyan.dev",
        },
    }


def test_probe_normalizes_fractional_rates_and_detects_vfr():
    inspect_media = _inspect_module()
    payload = _payload(average_rate="24000/1001")

    probe = inspect_media.probe_media(
        Path("clip.mp4"), runner=lambda args: _result(args, payload)
    )
    needed, reasons = inspect_media.requires_proxy(probe)

    assert probe["duration_seconds"] == 12.5
    assert probe["video"]["real_frame_rate"] == pytest.approx(30000 / 1001)
    assert probe["video"]["average_frame_rate"] == pytest.approx(24000 / 1001)
    assert probe["video"]["variable_frame_rate"] is True
    assert needed is True
    assert reasons == ["variable-frame-rate"]


def test_probe_uses_exact_argument_list_and_preserves_non_ascii_path():
    inspect_media = _inspect_module()
    source = Path("素材 文件夹") / "原始 片段.mp4"
    observed: list[list[str]] = []

    def runner(args):
        observed.append(args)
        return _result(args, _payload())

    inspect_media.probe_media(source, runner=runner)

    assert observed == [[
        "ffprobe",
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-show_chapters",
        "-of",
        "json",
        str(source),
    ]]


def test_probe_represents_missing_audio_without_failing():
    inspect_media = _inspect_module()
    payload = _payload(audio=False)

    probe = inspect_media.probe_media(
        Path("silent.mp4"), runner=lambda args: _result(args, payload)
    )

    assert probe["audio"] is None
    assert inspect_media.requires_proxy(probe) == (False, [])


def test_probe_raises_runtime_error_containing_ffprobe_stderr():
    inspect_media = _inspect_module()

    def runner(args):
        return ToolResult(tuple(args), 1, "", "invalid media payload")

    with pytest.raises(RuntimeError, match="invalid media payload"):
        inspect_media.probe_media(Path("broken.mp4"), runner=runner)


@pytest.mark.parametrize(
    ("payload", "expected_reason"),
    [
        (_payload(codec="prores"), "unsupported-preview-codec"),
        (_payload(width=4096, height=2160), "resolution-above-4k"),
        (_payload(duration=None), "unreliable-duration"),
    ],
)
def test_requires_proxy_reports_each_supported_reason(payload, expected_reason):
    inspect_media = _inspect_module()
    probe = inspect_media.probe_media(
        Path("clip.mov"), runner=lambda args: _result(args, payload)
    )

    assert inspect_media.requires_proxy(probe) == (True, [expected_reason])


def test_build_proxy_args_uses_exact_baseline_and_path_entries():
    inspect_media = _inspect_module()
    source = Path("输入 目录") / "源 片段.mov"
    destination = Path("代理 目录") / "源 片段.mp4"

    assert inspect_media.build_proxy_args(source, destination) == [
        "ffmpeg", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?",
        "-vf", "fps=30000/1001,scale='min(1920,iw)':-2:flags=lanczos,format=yuv420p",
        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(destination),
    ]


def test_inspect_project_writes_analysis_updates_versions_and_defers_proxies(
    tmp_path: Path,
):
    inspect_media = _inspect_module()
    source = tmp_path / "原始 素材.mov"
    source.write_bytes(b"media")
    project = tmp_path / "剪辑 项目"
    init_project(project, [source])
    calls: list[list[str]] = []

    def runner(args):
        calls.append(args)
        return _result(args, _payload(codec="prores"))

    result = inspect_media.inspect_project(
        project,
        runner=runner,
        tool_status_provider=_ready_tools,
    )

    media_path = project / "analysis" / "media.json"
    proxy_map_path = project / "analysis" / "proxy-map.json"
    manifest = json.loads((project / "manifest.json").read_text(encoding="utf-8"))
    media = json.loads(media_path.read_text(encoding="utf-8"))
    proxy_map = json.loads(proxy_map_path.read_text(encoding="utf-8"))
    stage = json.loads((project / "stages" / "inspect.json").read_text(encoding="utf-8"))

    assert result.reused is False
    assert len(calls) == 1
    assert calls[0][-1] == str(source.resolve())
    assert manifest["tool_versions"] == {
        "ffmpeg": "ffmpeg version 8.1.2-full_build-www.gyan.dev",
        "ffprobe": "ffprobe version 8.1.2-full_build-www.gyan.dev",
    }
    assert manifest["artifacts"] == {
        "media": str(media_path.resolve()),
        "proxy_map": str(proxy_map_path.resolve()),
    }
    assert media["sources"][0]["proxy"] == {
        "required": True,
        "reasons": ["unsupported-preview-codec"],
        "path": None,
        "created": False,
    }
    assert proxy_map["sources"][0]["time_mapping"] == {
        "source_start_seconds": 0.0,
        "proxy_start_seconds": 0.0,
        "rate": 1.0,
    }
    assert stage["inputs"]["source:source-001"] == manifest["sources"][0]["sha256"]
    assert stage["outputs"] == {
        "media": str(media_path.resolve()),
        "proxy_map": str(proxy_map_path.resolve()),
    }


def test_inspect_project_preserves_unrelated_manifest_tool_versions(tmp_path: Path):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    manifest_path = project / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["tool_versions"]["auto-editor"] = "auto-editor 29.3.1"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    inspect_media.inspect_project(
        project,
        runner=lambda args: _result(args, _payload()),
        tool_status_provider=_ready_tools,
    )

    updated = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert updated["tool_versions"]["auto-editor"] == "auto-editor 29.3.1"


def test_inspect_project_creates_only_required_proxies_with_exact_arguments(
    tmp_path: Path,
):
    inspect_media = _inspect_module()
    source = tmp_path / "源 视频.mov"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    calls: list[list[str]] = []

    def runner(args):
        calls.append(args)
        if args[0] == "ffprobe":
            return _result(args, _payload(codec="prores"))
        Path(args[-1]).write_bytes(b"proxy")
        return ToolResult(tuple(args), 0, "", "")

    inspect_media.inspect_project(
        project,
        create_proxies=True,
        runner=runner,
        tool_status_provider=_ready_tools,
    )

    expected_destination = project / "proxies" / "source-001.mp4"
    temporary_destination = Path(calls[1][-1])
    assert calls[1] == inspect_media.build_proxy_args(
        source.resolve(), temporary_destination
    )
    assert temporary_destination != expected_destination.resolve()
    assert temporary_destination.parent == expected_destination.resolve().parent
    assert temporary_destination.name.startswith(f".{expected_destination.stem}.")
    assert temporary_destination.name.endswith(".tmp.mp4")
    media = json.loads((project / "analysis" / "media.json").read_text("utf-8"))
    assert media["sources"][0]["proxy"]["path"] == str(expected_destination.resolve())
    assert media["sources"][0]["proxy"]["created"] is True
    assert expected_destination.read_bytes() == b"proxy"
    stage = json.loads((project / "stages" / "inspect.json").read_text("utf-8"))
    assert stage["outputs"]["proxy:source-001"] == str(expected_destination.resolve())


def test_proxy_nonzero_cleans_temp_and_preserves_existing_final(tmp_path: Path):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mov"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    destination = project / "proxies" / "source-001.mp4"
    destination.write_bytes(b"existing-final")

    def runner(args):
        if args[0] == "ffprobe":
            return _result(args, _payload(codec="prores"))
        Path(args[-1]).write_bytes(b"partial")
        return ToolResult(tuple(args), 1, "", "encoder failed")

    with pytest.raises(RuntimeError, match="encoder failed"):
        inspect_media.inspect_project(
            project,
            create_proxies=True,
            runner=runner,
            tool_status_provider=_ready_tools,
        )

    assert destination.read_bytes() == b"existing-final"
    assert list(destination.parent.glob(f".{destination.stem}.*.tmp.mp4")) == []


@pytest.mark.parametrize("output_mode", ["missing", "zero"])
def test_proxy_success_without_nonzero_output_preserves_existing_final(
    tmp_path: Path, output_mode: str
):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mov"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    destination = project / "proxies" / "source-001.mp4"
    destination.write_bytes(b"existing-final")

    def runner(args):
        if args[0] == "ffprobe":
            return _result(args, _payload(codec="prores"))
        if output_mode == "zero":
            Path(args[-1]).write_bytes(b"")
        return ToolResult(tuple(args), 0, "", "")

    with pytest.raises(RuntimeError, match="nonzero output"):
        inspect_media.inspect_project(
            project,
            create_proxies=True,
            runner=runner,
            tool_status_provider=_ready_tools,
        )

    assert destination.read_bytes() == b"existing-final"
    assert list(destination.parent.glob(f".{destination.stem}.*.tmp.mp4")) == []


def test_proxy_replace_error_cleans_temp_and_preserves_existing_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mov"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    destination = project / "proxies" / "source-001.mp4"
    destination.write_bytes(b"existing-final")

    def fail_replace(_source, _destination):
        raise OSError("injected proxy replace failure")

    def runner(args):
        if args[0] == "ffprobe":
            return _result(args, _payload(codec="prores"))
        Path(args[-1]).write_bytes(b"complete-proxy")
        monkeypatch.setattr(os, "replace", fail_replace)
        return ToolResult(tuple(args), 0, "", "")

    with pytest.raises(OSError, match="injected proxy replace failure"):
        inspect_media.inspect_project(
            project,
            create_proxies=True,
            runner=runner,
            tool_status_provider=_ready_tools,
        )

    assert destination.read_bytes() == b"existing-final"
    assert list(destination.parent.glob(f".{destination.stem}.*.tmp.mp4")) == []


def test_inspect_stage_reuses_current_outputs_and_invalidates_on_proxy_config(
    tmp_path: Path,
):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    calls: list[list[str]] = []

    def runner(args):
        calls.append(args)
        return _result(args, _payload())

    first = inspect_media.inspect_project(
        project, runner=runner, tool_status_provider=_ready_tools
    )
    second = inspect_media.inspect_project(
        project, runner=runner, tool_status_provider=_ready_tools
    )
    third = inspect_media.inspect_project(
        project,
        create_proxies=True,
        runner=runner,
        tool_status_provider=_ready_tools,
    )

    assert first.reused is False
    assert second.reused is True
    assert third.reused is False
    assert len(calls) == 2


def test_deleted_proxy_invalidates_inspect_stage_and_recreates_proxy(tmp_path: Path):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mov"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    calls: list[list[str]] = []

    def runner(args):
        calls.append(args)
        if args[0] == "ffprobe":
            return _result(args, _payload(codec="prores"))
        Path(args[-1]).write_bytes(b"proxy")
        return ToolResult(tuple(args), 0, "", "")

    first = inspect_media.inspect_project(
        project,
        create_proxies=True,
        runner=runner,
        tool_status_provider=_ready_tools,
    )
    proxy_path = project / "proxies" / "source-001.mp4"
    proxy_path.unlink()
    second = inspect_media.inspect_project(
        project,
        create_proxies=True,
        runner=runner,
        tool_status_provider=_ready_tools,
    )

    assert first.reused is False
    assert second.reused is False
    assert proxy_path.read_bytes() == b"proxy"
    assert [args[0] for args in calls] == ["ffprobe", "ffmpeg", "ffprobe", "ffmpeg"]


def test_missing_json_stage_output_invalidates_inspect_stage(tmp_path: Path):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    calls: list[list[str]] = []

    def runner(args):
        calls.append(args)
        return _result(args, _payload())

    inspect_media.inspect_project(
        project, runner=runner, tool_status_provider=_ready_tools
    )
    (project / "analysis" / "media.json").unlink()
    rerun = inspect_media.inspect_project(
        project, runner=runner, tool_status_provider=_ready_tools
    )

    assert rerun.reused is False
    assert len(calls) == 2


def test_tool_full_version_change_invalidates_inspect_stage(tmp_path: Path):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    calls: list[list[str]] = []
    statuses = _ready_tools()

    def runner(args):
        calls.append(args)
        return _result(args, _payload())

    inspect_media.inspect_project(
        project, runner=runner, tool_status_provider=lambda: statuses
    )
    statuses = deepcopy(statuses)
    statuses["ffmpeg"]["version"] = "ffmpeg version 8.1.2 second-full-build"
    rerun = inspect_media.inspect_project(
        project, runner=runner, tool_status_provider=lambda: statuses
    )

    stage = json.loads((project / "stages" / "inspect.json").read_text("utf-8"))
    assert rerun.reused is False
    assert len(calls) == 2
    assert stage["inputs"]["tool:ffmpeg"] == "ffmpeg version 8.1.2 second-full-build"


@pytest.mark.parametrize(
    "statuses",
    [
        {
            **_ready_tools(),
            "ffmpeg": {"available": False, "path": "", "version": ""},
        },
        {
            **_ready_tools(),
            "ffprobe": {
                "available": True,
                "path": "C:/tools/ffprobe.exe",
                "version": "ffprobe version 8.1.1 full build",
            },
        },
        {
            **_ready_tools(),
            "ffmpeg": {
                "available": True,
                "path": "C:/tools/ffmpeg.exe",
                "version": "pending",
            },
        },
    ],
)
def test_inspect_project_fails_before_outputs_for_unready_required_tools(
    tmp_path: Path, statuses
):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])

    with pytest.raises(RuntimeError, match="requires ffmpeg and ffprobe 8.1.2"):
        inspect_media.inspect_project(
            project,
            runner=lambda args: _result(args, _payload()),
            tool_status_provider=lambda: statuses,
        )

    manifest = json.loads((project / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["tool_versions"] == {"ffmpeg": "pending", "ffprobe": "pending"}
    assert not (project / "analysis" / "media.json").exists()
    assert not (project / "stages" / "inspect.json").exists()


def test_probe_failure_still_persists_detected_required_tool_versions(tmp_path: Path):
    inspect_media = _inspect_module()
    source = tmp_path / "broken.mp4"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])

    def runner(args):
        return ToolResult(tuple(args), 1, "", "bad media")

    with pytest.raises(RuntimeError, match="bad media"):
        inspect_media.inspect_project(
            project, runner=runner, tool_status_provider=_ready_tools
        )

    manifest = json.loads((project / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["tool_versions"] == {
        "ffmpeg": "ffmpeg version 8.1.2-full_build-www.gyan.dev",
        "ffprobe": "ffprobe version 8.1.2-full_build-www.gyan.dev",
    }
    assert not (project / "stages" / "inspect.json").exists()


def test_media_analysis_validates_against_schema(tmp_path: Path):
    inspect_media = _inspect_module()
    source = tmp_path / "source.mp4"
    source.write_bytes(b"media")
    project = tmp_path / "project"
    init_project(project, [source])
    inspect_media.inspect_project(
        project,
        runner=lambda args: _result(args, _payload(audio=False)),
        tool_status_provider=_ready_tools,
    )

    analysis = json.loads((project / "analysis" / "media.json").read_text("utf-8"))
    schema = json.loads(
        (Path(__file__).parents[1] / "schemas" / "analysis.schema.json").read_text(
            "utf-8"
        )
    )
    validate(instance=analysis, schema=schema)


@pytest.mark.parametrize(
    ("target", "field", "value"),
    [
        ("root", "unexpected", True),
        ("source", "unexpected", True),
        ("probe", "duration_seconds", "12.5"),
        ("proxy", "created", "yes"),
    ],
)
def test_media_analysis_schema_rejects_extra_properties_and_wrong_types(
    tmp_path: Path, target: str, field: str, value: object
):
    schema = json.loads(
        (Path(__file__).parents[1] / "schemas" / "analysis.schema.json").read_text(
            "utf-8"
        )
    )
    source_item = {
        "source_id": "source-001",
        "source_path": str(tmp_path / "source.mp4"),
        "sha256": "0" * 64,
        "probe": {
            "path": str(tmp_path / "source.mp4"),
            "duration_seconds": 12.5,
            "video": None,
            "audio": None,
            "chapters": [],
        },
        "proxy": {"required": False, "reasons": [], "path": None, "created": False},
    }
    analysis = {"schema_version": "1.0", "sources": [source_item]}
    targets = {
        "root": analysis,
        "source": source_item,
        "probe": source_item["probe"],
        "proxy": source_item["proxy"],
    }
    targets[target][field] = value

    with pytest.raises(ValidationError):
        validate(instance=analysis, schema=schema)
