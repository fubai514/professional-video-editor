"""Compile approved editorial decisions into OTIO and a render specification."""

from __future__ import annotations

import hashlib
from importlib import resources
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

from jsonschema import Draft202012Validator
import opentimelineio as otio

from .atomic import stage_is_current, write_json, write_stage
from .models import ProjectManifest
from .proposal import require_approved


DEFAULT_FRAME_RATE = 30000 / 1001


def _render_spec_schema() -> dict[str, Any]:
    resource = resources.files(__package__).joinpath(
        "schemas", "render-spec.schema.json"
    )
    return json.loads(resource.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_rates(media: dict[str, object]) -> dict[str, float]:
    rates: dict[str, float] = {}
    for source in media.get("sources", []):
        if not isinstance(source, dict):
            continue
        probe = source.get("probe")
        video = probe.get("video") if isinstance(probe, dict) else None
        if not isinstance(video, dict):
            continue
        value = video.get("average_frame_rate") or video.get("real_frame_rate")
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
        ):
            rates[str(source.get("source_id"))] = float(value)
    return rates


def _effects(segment: dict[str, object]) -> dict[str, object]:
    transforms = segment.get("video_transforms", [])
    gain = segment.get("audio_gain", 0.0)
    caption = segment.get("caption_source")
    return {
        "video_transforms": transforms if isinstance(transforms, list) else [],
        "audio_gain": float(gain)
        if isinstance(gain, (int, float)) and not isinstance(gain, bool)
        else 0.0,
        "caption_source": caption if isinstance(caption, str) else None,
    }


def _audio_mix(
    approved: dict[str, object], source_urls: dict[str, str]
) -> dict[str, object]:
    audio = approved.get("audio")
    if not isinstance(audio, dict):
        audio = {}
    music = audio.get("music")
    normalized_music: dict[str, object] | None = None
    if isinstance(music, dict):
        source_id = str(music["source_id"])
        normalized_music = {
            "source_id": source_id,
            "source_url": source_urls[source_id],
            "source_in": float(music["source_in"]),
            "gain_db": float(music["gain_db"]),
            "loop": bool(music["loop"]),
        }
    return {
        "dialogue_gain_db": float(audio.get("dialogue_gain_db", 0.0)),
        "music": normalized_music,
    }


def _transition(
    segment: dict[str, object], current_duration: float, next_duration: float
) -> dict[str, object] | None:
    value = segment.get("transition")
    if not isinstance(value, dict):
        return None
    name = value.get("name")
    duration = value.get("duration")
    if not (
        isinstance(name, str)
        and name.strip()
        and isinstance(duration, (int, float))
        and not isinstance(duration, bool)
        and math.isfinite(duration)
        and 0 < float(duration) <= current_duration
        and float(duration) <= next_duration
    ):
        return None
    return {"name": name, "duration": float(duration)}


def _write_otio(path: Path, timeline: otio.schema.Timeline) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.stem}.", suffix=path.suffix
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        otio.adapters.write_to_file(timeline, str(temporary))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_render_spec(value: dict[str, object]) -> None:
    json.dumps(value, ensure_ascii=False, allow_nan=False)
    errors = sorted(
        Draft202012Validator(_render_spec_schema()).iter_errors(value),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        messages = []
        for error in errors:
            location = ".".join(str(part) for part in error.absolute_path) or "root"
            messages.append(f"render spec {location}: {error.message}")
        raise ValueError("\n".join(messages))


def _compile_values(
    approved: dict[str, object],
    manifest: ProjectManifest,
    media: dict[str, object],
    project_dir: Path,
    inspected_hash: str,
) -> tuple[otio.schema.Timeline, dict[str, object]]:
    source_urls = {source.source_id: source.path for source in manifest.sources}
    rates = _source_rates(media)
    segments = list(approved["segments"])
    frame_rate = next(
        (
            rates[str(item["source_id"])]
            for item in segments
            if str(item["source_id"]) in rates
        ),
        DEFAULT_FRAME_RATE,
    )

    result = otio.schema.Timeline(name="Approved Edit")
    video = otio.schema.Track(name="Video", kind=otio.schema.TrackKind.Video)
    dialogue = otio.schema.Track(name="Dialogue", kind=otio.schema.TrackKind.Audio)
    result.tracks.extend([video, dialogue])
    render_segments: list[dict[str, object]] = []
    output_start = 0.0

    for index, item in enumerate(segments):
        segment = dict(item)
        source_id = str(segment["source_id"])
        source_in = float(segment["source_in"])
        duration = float(segment["source_out"]) - source_in
        source_rate = rates.get(source_id, frame_rate)
        effects = _effects(segment)
        clip = otio.schema.Clip(
            name=f"{source_id}:{index}",
            media_reference=otio.schema.ExternalReference(
                target_url=source_urls[source_id]
            ),
            source_range=otio.opentime.TimeRange(
                start_time=otio.opentime.RationalTime.from_seconds(
                    source_in, source_rate
                ),
                duration=otio.opentime.RationalTime.from_seconds(
                    duration, source_rate
                ),
            ),
            metadata={"pve": {"effects": effects}},
        )
        video.append(clip)

        transition = None
        if index + 1 < len(segments):
            next_item = segments[index + 1]
            next_duration = float(next_item["source_out"]) - float(
                next_item["source_in"]
            )
            transition = _transition(segment, duration, next_duration)
            if transition is not None:
                half_duration = float(transition["duration"]) / 2
                video.append(
                    otio.schema.Transition(
                        name=str(transition["name"]),
                        transition_type=otio.schema.TransitionTypes.SMPTE_Dissolve,
                        in_offset=otio.opentime.RationalTime.from_seconds(
                            half_duration, frame_rate
                        ),
                        out_offset=otio.opentime.RationalTime.from_seconds(
                            half_duration, frame_rate
                        ),
                    )
                )

        render_segments.append(
            {
                "source_id": source_id,
                "source_url": source_urls[source_id],
                "source_range": {"start": source_in, "duration": duration},
                "output_range": {"start": output_start, "duration": duration},
                "transition": transition,
                **effects,
            }
        )
        output_start += duration
        if transition is not None:
            output_start -= float(transition["duration"])

    render_spec: dict[str, object] = {
        "schema_version": "1.0",
        "proposal_sha256": str(approved["approval_sha256"]),
        "inspected_media_sha256": inspected_hash,
        "target": {
            "width": 1920,
            "height": 1080,
            "frame_rate": frame_rate,
            "codec": "h264",
            "encoder": "auto",
            "output_path": str((project_dir / "renders" / "final.mp4").resolve()),
        },
        "audio_mix": _audio_mix(approved, source_urls),
        "segments": render_segments,
    }
    return result, render_spec


def compile_timeline(project_dir: Path) -> tuple[Path, Path]:
    """Compile an approved proposal without reading or modifying source media."""
    approved = require_approved(project_dir)
    project_dir = project_dir.resolve()
    manifest_path = project_dir / "manifest.json"
    media_path = project_dir / "analysis" / "media.json"
    manifest = ProjectManifest.from_dict(
        json.loads(manifest_path.read_text(encoding="utf-8"))
    )
    media = json.loads(media_path.read_text(encoding="utf-8"))
    inspected_hash = _sha256(media_path)
    inputs = {
        "proposal:approved": str(approved["approval_sha256"]),
        "analysis:media": inspected_hash,
    }
    otio_path = project_dir / "timeline" / "timeline.otio"
    render_path = project_dir / "timeline" / "render-spec.json"
    outputs = {"otio": str(otio_path), "render_spec": str(render_path)}
    if (
        otio_path.exists()
        and render_path.exists()
        and stage_is_current(project_dir, "compile", inputs)
    ):
        return otio_path, render_path

    compiled, render_spec = _compile_values(
        approved, manifest, media, project_dir, inspected_hash
    )
    _validate_render_spec(render_spec)
    _write_otio(otio_path, compiled)
    write_json(render_path, render_spec)
    write_stage(project_dir, "compile", inputs, outputs)
    return otio_path, render_path
