from __future__ import annotations

import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable

from .atomic import stage_is_current, write_json, write_stage
from .models import ProjectManifest
from .tooling import ToolResult, doctor, run_tool


Runner = Callable[[list[str]], ToolResult]
ToolStatusProvider = Callable[[], dict[str, dict[str, str | bool]]]

PROXY_PROFILE = "h264-1080p-30000-over-1001-v1"


@dataclass(frozen=True)
class SourceSummary:
    source_id: str
    codec: str
    resolution: str
    proxy_required: bool
    proxy_reasons: tuple[str, ...]


@dataclass(frozen=True)
class InspectionSummary:
    reused: bool
    sources: tuple[SourceSummary, ...]


def _rate(value: object) -> float:
    try:
        return float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError):
        return 0.0


def _duration(value: object) -> float | None:
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def probe_media(path: Path, runner: Runner = run_tool) -> dict[str, object]:
    args = [
        "ffprobe",
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-show_chapters",
        "-of",
        "json",
        str(path),
    ]
    result = runner(args)
    if result.returncode != 0:
        detail = result.stderr.strip() or "ffprobe exited without an error message"
        raise RuntimeError(f"ffprobe failed for {path}: {detail}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe returned invalid JSON for {path}: {exc}") from exc

    streams = payload.get("streams", [])
    video_stream = next(
        (item for item in streams if item.get("codec_type") == "video"), None
    )
    audio_stream = next(
        (item for item in streams if item.get("codec_type") == "audio"), None
    )

    video: dict[str, object] | None = None
    if video_stream is not None:
        real_rate = _rate(video_stream.get("r_frame_rate", "0/0"))
        average_rate = _rate(video_stream.get("avg_frame_rate", "0/0"))
        video = {
            "index": int(video_stream.get("index", 0)),
            "codec_name": str(video_stream.get("codec_name", "unknown")),
            "width": int(video_stream.get("width", 0)),
            "height": int(video_stream.get("height", 0)),
            "real_frame_rate": real_rate,
            "average_frame_rate": average_rate,
            "variable_frame_rate": (
                real_rate > 0
                and average_rate > 0
                and abs(real_rate - average_rate) > 0.001
            ),
        }

    audio: dict[str, object] | None = None
    if audio_stream is not None:
        audio = {
            "index": int(audio_stream.get("index", 0)),
            "codec_name": str(audio_stream.get("codec_name", "unknown")),
            "channels": int(audio_stream.get("channels", 0)),
            "sample_rate": int(audio_stream.get("sample_rate", 0)),
        }

    return {
        "path": str(path),
        "duration_seconds": _duration(payload.get("format", {}).get("duration")),
        "video": video,
        "audio": audio,
        "chapters": payload.get("chapters", []),
    }


def requires_proxy(probe: dict[str, object]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    video = probe.get("video")
    if not isinstance(video, dict):
        reasons.append("unsupported-preview-codec")
    else:
        if video.get("variable_frame_rate") is True:
            reasons.append("variable-frame-rate")
        if video.get("codec_name") != "h264":
            reasons.append("unsupported-preview-codec")
        if int(video.get("width", 0)) > 3840 or int(video.get("height", 0)) > 2160:
            reasons.append("resolution-above-4k")
    if probe.get("duration_seconds") is None:
        reasons.append("unreliable-duration")
    return bool(reasons), reasons


def build_proxy_args(source: Path, destination: Path) -> list[str]:
    return [
        "ffmpeg",
        "-y",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-vf",
        "fps=30000/1001,scale='min(1920,iw)':-2:flags=lanczos,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "18",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(destination),
    ]


def _render_proxy(source: Path, destination: Path, runner: Runner) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        dir=destination.parent,
        prefix=f".{destination.stem}.",
        suffix=f".tmp{destination.suffix}",
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        result = runner(build_proxy_args(source, temporary))
        if result.returncode != 0:
            detail = result.stderr.strip() or "ffmpeg exited without an error message"
            raise RuntimeError(f"proxy creation failed for {source}: {detail}")
        if not temporary.exists() or temporary.stat().st_size <= 0:
            raise RuntimeError(
                f"proxy creation produced no nonzero output for {source}: {temporary}"
            )
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _required_versions(
    statuses: dict[str, dict[str, str | bool]],
) -> dict[str, str]:
    versions: dict[str, str] = {}
    failures: list[str] = []
    for name in ("ffmpeg", "ffprobe"):
        status = statuses.get(name, {})
        version = str(status.get("version", ""))
        ready = status.get("available") is True and re.match(
            rf"^{name} version 8\.1\.2(?!\d)", version
        ) is not None
        if not ready or version == "pending":
            failures.append(f"{name}={version or 'unavailable'}")
        else:
            versions[name] = version
    if failures:
        raise RuntimeError(
            "inspection requires ffmpeg and ffprobe 8.1.2; " + ", ".join(failures)
        )
    return versions


def _stage_inputs(
    manifest: ProjectManifest,
    create_proxies: bool,
    versions: dict[str, str],
) -> dict[str, str]:
    inputs = {
        f"source:{source.source_id}": source.sha256 for source in manifest.sources
    }
    inputs["proxy:config"] = json.dumps(
        {"create_proxies": create_proxies, "profile": PROXY_PROFILE},
        sort_keys=True,
        separators=(",", ":"),
    )
    inputs.update({f"tool:{name}": value for name, value in versions.items()})
    return inputs


def _summaries(analysis: dict[str, object], *, reused: bool) -> InspectionSummary:
    summaries = []
    for item in analysis["sources"]:
        video = item["probe"]["video"] or {}
        proxy = item["proxy"]
        summaries.append(
            SourceSummary(
                source_id=item["source_id"],
                codec=str(video.get("codec_name", "none")),
                resolution=f"{video.get('width', 0)}x{video.get('height', 0)}",
                proxy_required=proxy["required"],
                proxy_reasons=tuple(proxy["reasons"]),
            )
        )
    return InspectionSummary(reused=reused, sources=tuple(summaries))


def _updated_manifest(
    manifest: ProjectManifest,
    versions: dict[str, str],
    media_path: Path,
    proxy_map_path: Path,
) -> ProjectManifest:
    return ProjectManifest(
        schema_version=manifest.schema_version,
        project_id=manifest.project_id,
        created_at=manifest.created_at,
        sources=manifest.sources,
        tool_versions={**manifest.tool_versions, **versions},
        artifacts={
            **manifest.artifacts,
            "media": str(media_path),
            "proxy_map": str(proxy_map_path),
        },
    )


def _manifest_with_versions(
    manifest: ProjectManifest,
    versions: dict[str, str],
) -> ProjectManifest:
    return ProjectManifest(
        schema_version=manifest.schema_version,
        project_id=manifest.project_id,
        created_at=manifest.created_at,
        sources=manifest.sources,
        tool_versions={**manifest.tool_versions, **versions},
        artifacts=manifest.artifacts,
    )


def inspect_project(
    project_dir: Path,
    *,
    create_proxies: bool = False,
    runner: Runner = run_tool,
    tool_status_provider: ToolStatusProvider = doctor,
) -> InspectionSummary:
    project_dir = project_dir.resolve()
    manifest_path = project_dir / "manifest.json"
    if not manifest_path.exists():
        raise RuntimeError(f"project manifest does not exist: {manifest_path}")
    manifest = ProjectManifest.from_dict(
        json.loads(manifest_path.read_text(encoding="utf-8"))
    )
    versions = _required_versions(tool_status_provider())
    manifest = _manifest_with_versions(manifest, versions)
    write_json(manifest_path, manifest.to_dict())
    media_path = (project_dir / "analysis" / "media.json").resolve()
    proxy_map_path = (project_dir / "analysis" / "proxy-map.json").resolve()
    outputs = {"media": str(media_path), "proxy_map": str(proxy_map_path)}
    inputs = _stage_inputs(manifest, create_proxies, versions)

    if stage_is_current(project_dir, "inspect", inputs):
        updated_manifest = _updated_manifest(
            manifest, versions, media_path, proxy_map_path
        )
        write_json(manifest_path, updated_manifest.to_dict())
        analysis = json.loads(media_path.read_text(encoding="utf-8"))
        return _summaries(analysis, reused=True)

    analysis_sources: list[dict[str, object]] = []
    mapping_sources: list[dict[str, object]] = []
    for source in manifest.sources:
        source_path = Path(source.path)
        probe = probe_media(source_path, runner=runner)
        proxy_required, reasons = requires_proxy(probe)
        proxy_path: Path | None = None
        if create_proxies and proxy_required:
            proxy_path = (project_dir / "proxies" / f"{source.source_id}.mp4").resolve()
            _render_proxy(source_path, proxy_path, runner)
            outputs[f"proxy:{source.source_id}"] = str(proxy_path)
        analysis_sources.append(
            {
                "source_id": source.source_id,
                "source_path": source.path,
                "sha256": source.sha256,
                "probe": probe,
                "proxy": {
                    "required": proxy_required,
                    "reasons": reasons,
                    "path": str(proxy_path) if proxy_path is not None else None,
                    "created": proxy_path is not None,
                },
            }
        )
        mapping_sources.append(
            {
                "source_id": source.source_id,
                "source_path": source.path,
                "proxy_path": str(proxy_path) if proxy_path is not None else None,
                "time_mapping": {
                    "source_start_seconds": 0.0,
                    "proxy_start_seconds": 0.0,
                    "rate": 1.0,
                },
            }
        )

    analysis: dict[str, object] = {
        "schema_version": "1.0",
        "sources": analysis_sources,
    }
    proxy_map: dict[str, object] = {
        "schema_version": "1.0",
        "sources": mapping_sources,
    }
    write_json(media_path, analysis)
    write_json(proxy_map_path, proxy_map)
    updated_manifest = _updated_manifest(manifest, versions, media_path, proxy_map_path)
    write_json(manifest_path, updated_manifest.to_dict())
    write_stage(project_dir, "inspect", inputs, outputs)
    return _summaries(analysis, reused=False)
