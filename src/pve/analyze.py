from __future__ import annotations

import ctypes
import hashlib
import importlib
import json
import math
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Callable

from .atomic import stage_is_current, write_json, write_stage
from .models import ProjectManifest
from .tooling import ToolResult, run_tool


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
_SILENCE_START = re.compile(rf"\bsilence_start:\s*({_NUMBER})\b")
_SILENCE_END = re.compile(
    rf"\bsilence_end:\s*({_NUMBER})\s*\|\s*silence_duration:\s*({_NUMBER})\b"
)
_BLACK = re.compile(
    rf"\bblack_start:\s*({_NUMBER})\s+"
    rf"black_end:\s*({_NUMBER})\s+black_duration:\s*({_NUMBER})\b"
)
_FREEZE_START = re.compile(rf"\blavfi\.freezedetect\.freeze_start:\s*({_NUMBER})\b")
_FREEZE_DURATION = re.compile(
    rf"\blavfi\.freezedetect\.freeze_duration:\s*({_NUMBER})\b"
)
_FREEZE_END = re.compile(rf"\blavfi\.freezedetect\.freeze_end:\s*({_NUMBER})\b")
_LOUDNESS_KEYS = {
    "input_i",
    "input_tp",
    "input_lra",
    "input_thresh",
    "output_i",
    "output_tp",
    "output_lra",
    "output_thresh",
    "normalization_type",
    "target_offset",
}

Runner = Callable[[list[str]], ToolResult]

# Imported lazily so parsing and CLI startup never initialize video/ML libraries.
open_video = None
SceneManager = None
AdaptiveDetector = None
WhisperModel = None
_CUDA_DIRECTORY_HANDLES: list[object] = []
_CUDA_DLL_HANDLES: list[object] = []


class FFmpegAnalysisError(RuntimeError):
    def __init__(self, failures: list[str], raw_logs: dict[str, str]):
        super().__init__(f"ffmpeg analysis failed: {', '.join(failures)}")
        self.raw_logs = raw_logs


class TranscriptionFallbackError(RuntimeError):
    def __init__(self, attempt_errors: list[dict[str, str]]):
        super().__init__(
            "local transcription failed after CUDA and CPU fallback attempts"
        )
        self.attempt_errors = attempt_errors


def parse_silencedetect(log: str) -> list[dict[str, float]]:
    intervals: list[dict[str, float]] = []
    pending_start: float | None = None
    for line in log.splitlines():
        start = _SILENCE_START.search(line)
        if start is not None:
            pending_start = float(start.group(1))
        end = _SILENCE_END.search(line)
        if end is not None and pending_start is not None:
            intervals.append(
                {
                    "start": pending_start,
                    "end": float(end.group(1)),
                    "duration": float(end.group(2)),
                }
            )
            pending_start = None
    return intervals


def parse_blackdetect(log: str) -> list[dict[str, float]]:
    return [
        {
            "start": float(match.group(1)),
            "end": float(match.group(2)),
            "duration": float(match.group(3)),
        }
        for match in _BLACK.finditer(log)
    ]


def parse_freezedetect(log: str) -> list[dict[str, float]]:
    intervals: list[dict[str, float]] = []
    start: float | None = None
    duration: float | None = None
    for line in log.splitlines():
        start_match = _FREEZE_START.search(line)
        if start_match is not None:
            start = float(start_match.group(1))
            duration = None
        duration_match = _FREEZE_DURATION.search(line)
        if duration_match is not None:
            duration = float(duration_match.group(1))
        end_match = _FREEZE_END.search(line)
        if end_match is not None and start is not None:
            end = float(end_match.group(1))
            intervals.append(
                {
                    "start": start,
                    "end": end,
                    "duration": duration if duration is not None else end - start,
                }
            )
            start = None
            duration = None
    return intervals


def parse_loudnorm(log: str) -> dict[str, object]:
    decoder = json.JSONDecoder()
    for offset, character in enumerate(log):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(log[offset:])
        except json.JSONDecodeError:
            continue
        if not isinstance(value, dict) or not _LOUDNESS_KEYS.issubset(value):
            continue
        normalized: dict[str, object] = {}
        for key in _LOUDNESS_KEYS:
            item = value[key]
            if key == "normalization_type":
                normalized[key] = item
                continue
            measurement = float(item)
            normalized[key] = measurement if math.isfinite(measurement) else None
        return normalized
    return {}


def analyze_ffmpeg(path: Path, runner: Runner = run_tool) -> dict[str, object]:
    commands = {
        "silence": [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-af",
            "silencedetect=noise=-35dB:d=0.45",
            "-f",
            "null",
            "-",
        ],
        "visual": [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-vf",
            "blackdetect=d=0.10:pix_th=0.10,freezedetect=n=-50dB:d=1.0",
            "-an",
            "-f",
            "null",
            "-",
        ],
        "loudness": [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-af",
            "loudnorm=I=-16:LRA=11:TP=-1.5:print_format=json",
            "-f",
            "null",
            "-",
        ],
    }
    results = {name: runner(args) for name, args in commands.items()}
    raw_logs = {name: result.stderr for name, result in results.items()}
    failures = [name for name, result in results.items() if result.returncode != 0]
    if failures:
        raise FFmpegAnalysisError(failures, raw_logs)
    return {
        "silence": parse_silencedetect(raw_logs["silence"]),
        "black_frames": parse_blackdetect(raw_logs["visual"]),
        "freezes": parse_freezedetect(raw_logs["visual"]),
        "loudness": parse_loudnorm(raw_logs["loudness"]),
        "raw_logs": raw_logs,
    }


def detect_scenes(path: Path) -> list[dict[str, float]]:
    video_factory = open_video
    manager_class = SceneManager
    detector_class = AdaptiveDetector
    if video_factory is None or manager_class is None or detector_class is None:
        from scenedetect import SceneManager as installed_manager
        from scenedetect import open_video as installed_open_video
        from scenedetect.detectors import AdaptiveDetector as installed_detector

        video_factory = installed_open_video
        manager_class = installed_manager
        detector_class = installed_detector
    video = video_factory(str(path))
    manager = manager_class()
    manager.add_detector(detector_class())
    manager.detect_scenes(video=video)
    scenes: list[dict[str, float]] = []
    for start_time, end_time in manager.get_scene_list():
        start = float(start_time.get_seconds())
        end = float(end_time.get_seconds())
        scenes.append({"start": start, "end": end, "duration": end - start})
    return scenes


def choose_device(requested: str, nvidia_available: bool) -> tuple[str, str]:
    if requested == "cpu" or not nvidia_available:
        return "cpu", "int8"
    return "cuda", "float16"


def _nvidia_available() -> bool:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return False
    try:
        result = run_tool(
            [
                executable,
                "--query-gpu=name,memory.total",
                "--format=csv,noheader",
            ]
        )
    except OSError:
        return False
    return result.returncode == 0


def _normalized_transcript(
    model: object,
    path: Path,
    *,
    requested_model: str,
    actual_model: str,
    device: str,
    compute_type: str,
    device_errors: list[dict[str, str]],
) -> dict[str, object]:
    segment_iter, info = model.transcribe(
        str(path), word_timestamps=True, vad_filter=True
    )
    segments: list[dict[str, object]] = []
    for segment in segment_iter:
        words = [
            {
                "start": float(word.start),
                "end": float(word.end),
                "word": str(word.word),
                "probability": float(word.probability),
            }
            for word in (segment.words or [])
        ]
        segments.append(
            {
                "id": int(segment.id),
                "start": float(segment.start),
                "end": float(segment.end),
                "text": str(segment.text),
                "words": words,
            }
        )
    return {
        "requested_model": requested_model,
        "model": actual_model,
        "device": device,
        "compute_type": compute_type,
        "device_errors": device_errors,
        "language": getattr(info, "language", None),
        "language_probability": getattr(info, "language_probability", None),
        "duration_seconds": getattr(info, "duration", None),
        "segments": segments,
    }


def _is_gpu_failure(exc: Exception) -> bool:
    detail = f"{type(exc).__name__}: {exc}".casefold()
    return any(
        marker in detail
        for marker in ("cuda", "cudnn", "cublas", "gpu", "out of memory")
    )


def _prepare_windows_cuda_runtime() -> None:
    if os.name != "nt" or _CUDA_DLL_HANDLES:
        return

    directory_handles: list[object] = []
    try:
        packages = [
            importlib.import_module("nvidia.cuda_runtime"),
            importlib.import_module("nvidia.cublas"),
            importlib.import_module("nvidia.cudnn"),
        ]
        directories = [Path(package.__file__).parent / "bin" for package in packages]
        if not all(directory.is_dir() for directory in directories):
            return
        directory_handles = [
            os.add_dll_directory(str(directory)) for directory in directories
        ]
        dll_handles = [
            ctypes.WinDLL(name)
            for name in (
                "cudart64_12.dll",
                "cublasLt64_12.dll",
                "cublas64_12.dll",
                "cudnn64_9.dll",
            )
        ]
    except (AttributeError, ImportError, OSError):
        for handle in directory_handles:
            close = getattr(handle, "close", None)
            if close is not None:
                close()
        return

    _CUDA_DIRECTORY_HANDLES.extend(directory_handles)
    _CUDA_DLL_HANDLES.extend(dll_handles)


def transcribe(path: Path, model_name: str, device: str) -> dict[str, object]:
    selected_device, compute_type = choose_device(device, _nvidia_available())
    model_class = WhisperModel
    if model_class is None:
        if selected_device == "cuda":
            _prepare_windows_cuda_runtime()
        from faster_whisper import WhisperModel as installed_model

        model_class = installed_model
    device_errors: list[dict[str, str]] = []
    try:
        model = model_class(
            model_name, device=selected_device, compute_type=compute_type
        )
        return _normalized_transcript(
            model,
            path,
            requested_model=model_name,
            actual_model=model_name,
            device=selected_device,
            compute_type=compute_type,
            device_errors=device_errors,
        )
    except Exception as exc:
        if selected_device != "cuda" or not _is_gpu_failure(exc):
            raise
        device_errors.append(
            {
                "device": "cuda",
                "error_type": type(exc).__name__,
                "message": str(exc),
            }
        )
    try:
        fallback_model = model_class("medium", device="cpu", compute_type="int8")
        return _normalized_transcript(
            fallback_model,
            path,
            requested_model=model_name,
            actual_model="medium",
            device="cpu",
            compute_type="int8",
            device_errors=device_errors,
        )
    except Exception as exc:
        fallback_error = {
            "device": "cpu",
            "error_type": type(exc).__name__,
            "message": str(exc),
        }
        raise TranscriptionFallbackError(
            [*device_errors, fallback_error]
        ) from exc


def _configuration(model_name: str, device: str) -> dict[str, object]:
    return {
        "model": model_name,
        "device": device,
        "ffmpeg": {
            "silencedetect": "noise=-35dB:d=0.45",
            "blackdetect": "d=0.10:pix_th=0.10",
            "freezedetect": "n=-50dB:d=1.0",
            "loudnorm": "I=-16:LRA=11:TP=-1.5:print_format=json",
        },
        "scenes": {"detector": "AdaptiveDetector", "settings": "defaults"},
        "transcript": {"word_timestamps": True, "vad_filter": True},
    }


def _hash_configuration(configuration: dict[str, object]) -> str:
    encoded = json.dumps(
        configuration, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}."
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(value)
        os.replace(temporary_name, path)
    except BaseException:
        Path(temporary_name).unlink(missing_ok=True)
        raise


def _write_raw_logs(
    project_dir: Path, source_id: str, raw_logs: dict[str, str]
) -> dict[str, str]:
    outputs: dict[str, str] = {}
    for name in ("silence", "visual", "loudness"):
        path = (project_dir / "logs" / f"{source_id}-{name}.log").resolve()
        _write_text(path, raw_logs.get(name, ""))
        outputs[f"log:{name}"] = str(path)
    return outputs


def _updated_analysis_manifest(
    manifest: ProjectManifest, analysis_path: Path
) -> ProjectManifest:
    return ProjectManifest(
        schema_version=manifest.schema_version,
        project_id=manifest.project_id,
        created_at=manifest.created_at,
        sources=manifest.sources,
        tool_versions=manifest.tool_versions,
        artifacts={**manifest.artifacts, "analysis": str(analysis_path)},
    )


def analyze_project(
    project_dir: Path,
    model_name: str = "large-v3",
    device: str = "auto",
    *,
    force: bool = False,
) -> Path:
    project_dir = project_dir.resolve()
    manifest_path = project_dir / "manifest.json"
    media_path = project_dir / "analysis" / "media.json"
    if not manifest_path.exists():
        raise RuntimeError(f"project manifest does not exist: {manifest_path}")
    if not media_path.exists():
        raise RuntimeError(f"media analysis does not exist: {media_path}")
    manifest = ProjectManifest.from_dict(
        json.loads(manifest_path.read_text(encoding="utf-8"))
    )
    media = json.loads(media_path.read_text(encoding="utf-8"))
    media_sources = {
        item.get("source_id"): item for item in media.get("sources", [])
    }
    for source in manifest.sources:
        media_source = media_sources.get(source.source_id)
        if media_source is None or media_source.get("sha256") != source.sha256:
            raise RuntimeError(
                f"media analysis is stale or missing for source: {source.source_id}"
            )

    configuration = _configuration(model_name, device)
    configuration_hash = _hash_configuration(configuration)
    analysis_dir = (project_dir / "analysis").resolve()
    aggregate_path = (analysis_dir / "analysis.json").resolve()
    aggregate_sources: list[dict[str, object]] = []
    summary: dict[str, list[str]] = {
        "completed": [],
        "reused": [],
        "failed": [],
    }

    for source in manifest.sources:
        inputs = {
            "source_sha256": source.sha256,
            "config_sha256": configuration_hash,
        }
        result_path = (
            analysis_dir / "sources" / f"{source.source_id}.json"
        ).resolve()
        if not force and stage_is_current(analysis_dir, source.source_id, inputs):
            reused = json.loads(result_path.read_text(encoding="utf-8"))
            aggregate_sources.append({**reused, "status": "reused"})
            summary["reused"].append(source.source_id)
            continue
        stage_path = analysis_dir / "stages" / f"{source.source_id}.json"
        stage_path.unlink(missing_ok=True)

        current_analyzer = "ffmpeg"
        raw_logs: dict[str, str] = {}
        try:
            ffmpeg = analyze_ffmpeg(Path(source.path))
            raw_logs = dict(ffmpeg.pop("raw_logs"))
            log_outputs = _write_raw_logs(project_dir, source.source_id, raw_logs)
            current_analyzer = "scenes"
            scenes = detect_scenes(Path(source.path))
            current_analyzer = "transcript"
            transcript = transcribe(Path(source.path), model_name, device)
            record: dict[str, object] = {
                "schema_version": "1.0",
                "source_id": source.source_id,
                "source_path": source.path,
                "source_sha256": source.sha256,
                "config_sha256": configuration_hash,
                "status": "completed",
                "analysis": {
                    "ffmpeg": ffmpeg,
                    "scenes": scenes,
                    "transcript": transcript,
                },
            }
            write_json(result_path, record)
            write_stage(
                analysis_dir,
                source.source_id,
                inputs,
                {"analysis": str(result_path), **log_outputs},
            )
            aggregate_sources.append(record)
            summary["completed"].append(source.source_id)
        except Exception as exc:
            if isinstance(exc, FFmpegAnalysisError):
                raw_logs = exc.raw_logs
            if raw_logs:
                _write_raw_logs(project_dir, source.source_id, raw_logs)
            if isinstance(exc, TranscriptionFallbackError):
                errors = [
                    {"analyzer": current_analyzer, **item}
                    for item in exc.attempt_errors
                ]
            else:
                errors = [
                    {
                        "analyzer": current_analyzer,
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                ]
            aggregate_sources.append(
                {
                    "schema_version": "1.0",
                    "source_id": source.source_id,
                    "source_path": source.path,
                    "source_sha256": source.sha256,
                    "config_sha256": configuration_hash,
                    "status": "failed",
                    "errors": errors,
                }
            )
            summary["failed"].append(source.source_id)

    aggregate: dict[str, object] = {
        "schema_version": "1.0",
        "config": configuration,
        "config_sha256": configuration_hash,
        "sources": aggregate_sources,
        "summary": summary,
    }
    write_json(aggregate_path, aggregate)
    write_json(
        manifest_path,
        _updated_analysis_manifest(manifest, aggregate_path).to_dict(),
    )
    return aggregate_path
