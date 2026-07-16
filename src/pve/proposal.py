"""Validate and gate editorial proposals.

The canonical SHA-256 is an integrity checksum for accidental edits or
corruption. It is not adversarial authentication: deliberate modification
followed by recomputing the checksum is outside the approved threat model.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from importlib import resources
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .models import ProjectManifest


class ProposalNotApproved(RuntimeError):
    """Raised when downstream work does not have a valid approved proposal."""


def _schema() -> dict[str, Any]:
    schema_resource = resources.files(__package__).joinpath(
        "schemas", "proposal.schema.json"
    )
    return json.loads(schema_resource.read_text(encoding="utf-8"))


def _finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def validate_segments(
    segments: list[dict[str, object]], durations: dict[str, float]
) -> list[str]:
    errors: list[str] = []
    for index, segment in enumerate(segments):
        source_id = segment.get("source_id")
        source_in = segment.get("source_in")
        source_out = segment.get("source_out")
        reason = segment.get("reason")

        valid_in = _finite_number(source_in) and float(source_in) >= 0
        valid_out = _finite_number(source_out)
        if "source_in" in segment and not valid_in:
            errors.append(
                f"segments[{index}].source_in must be finite and nonnegative"
            )
        if "source_out" in segment and not valid_out:
            errors.append(f"segments[{index}].source_out must be finite")
        if valid_out and (not valid_in or float(source_out) <= float(source_in)):
            errors.append(
                f"segments[{index}].source_out must be greater than source_in"
            )
        duration = durations.get(str(source_id))
        if valid_out and duration is not None and float(source_out) > duration:
            errors.append(
                f"segments[{index}].source_out exceeds source duration {duration}"
            )
        if isinstance(reason, str) and not reason.strip():
            errors.append(f"segments[{index}].reason must not be empty")
    return errors


def _indexed_segment_errors(
    segments: list[tuple[int, dict[str, object]]], durations: dict[str, float]
) -> list[str]:
    errors: list[str] = []
    for original_index, segment in segments:
        for error in validate_segments([segment], durations):
            errors.append(error.replace("segments[0]", f"segments[{original_index}]"))
    return errors


def _structured_effect_errors(
    segments: list[tuple[int, dict[str, object]]],
) -> list[str]:
    errors: list[str] = []
    for segment_index, segment in segments:
        transition = segment.get("transition")
        if isinstance(transition, dict):
            duration = transition.get("duration")
            if not (_finite_number(duration) and float(duration) > 0):
                errors.append(
                    f"segments[{segment_index}].transition.duration must be "
                    "finite and positive"
                )

        if "audio_gain" in segment and not _finite_number(segment["audio_gain"]):
            errors.append(f"segments[{segment_index}].audio_gain must be finite")

        transforms = segment.get("video_transforms")
        if not isinstance(transforms, list):
            continue
        for transform_index, transform in enumerate(transforms):
            if not isinstance(transform, dict):
                continue
            name = transform.get("name")
            allowed_fields = {
                "scale": {"name", "width", "height"},
                "fade-in": {"name", "duration"},
                "fade-out": {"name", "duration"},
                "fade-to-black": {"name", "duration"},
                "freeze-frame": {"name", "time_range"},
            }.get(str(name), {"name"})
            for unexpected in sorted(set(transform) - allowed_fields):
                errors.append(
                    f"segments[{segment_index}].video_transforms"
                    f"[{transform_index}].{unexpected} is unexpected"
                )
            for field in ("width", "height"):
                if field in transform and not _finite_number(transform[field]):
                    errors.append(
                        f"segments[{segment_index}].video_transforms"
                        f"[{transform_index}].{field} must be finite"
                    )
            if name in {"fade-in", "fade-out", "fade-to-black"}:
                duration = transform.get("duration")
                if not (_finite_number(duration) and float(duration) > 0):
                    errors.append(
                        f"segments[{segment_index}].video_transforms"
                        f"[{transform_index}].duration must be finite and positive"
                    )
                elif _finite_number(segment.get("source_in")) and _finite_number(
                    segment.get("source_out")
                ) and float(duration) > (
                    float(segment["source_out"]) - float(segment["source_in"])
                ):
                    errors.append(
                        f"segments[{segment_index}].video_transforms"
                        f"[{transform_index}].duration exceeds segment duration"
                    )
            if name == "freeze-frame":
                time_range = transform.get("time_range")
                start = time_range.get("start") if isinstance(time_range, dict) else None
                duration = (
                    time_range.get("duration") if isinstance(time_range, dict) else None
                )
                if not (_finite_number(start) and float(start) >= 0):
                    errors.append(
                        f"segments[{segment_index}].video_transforms"
                        f"[{transform_index}].time_range.start must be finite and nonnegative"
                    )
                if not (_finite_number(duration) and float(duration) > 0):
                    errors.append(
                        f"segments[{segment_index}].video_transforms"
                        f"[{transform_index}].time_range.duration must be finite and positive"
                    )
                if (
                    _finite_number(start)
                    and _finite_number(duration)
                    and _finite_number(segment.get("source_in"))
                    and _finite_number(segment.get("source_out"))
                    and float(start) + float(duration)
                    > float(segment["source_out"]) - float(segment["source_in"])
                ):
                    errors.append(
                        f"segments[{segment_index}].video_transforms"
                        f"[{transform_index}].time_range exceeds segment duration"
                    )
    return errors


def _audio_errors(
    value: dict[str, object], manifest: ProjectManifest
) -> list[str]:
    audio = value.get("audio")
    if not isinstance(audio, dict):
        return []
    errors: list[str] = []
    if "dialogue_gain_db" in audio and not _finite_number(
        audio["dialogue_gain_db"]
    ):
        errors.append("audio.dialogue_gain_db must be finite")
    music = audio.get("music")
    if not isinstance(music, dict):
        return errors
    manifest_ids = {source.source_id for source in manifest.sources}
    if music.get("source_id") not in manifest_ids:
        errors.append("audio.music.source_id is not in the project manifest")
    source_in = music.get("source_in")
    if not (_finite_number(source_in) and float(source_in) >= 0):
        errors.append("audio.music.source_in must be finite and nonnegative")
    if not _finite_number(music.get("gain_db")):
        errors.append("audio.music.gain_db must be finite")
    return errors


def _schema_errors(value: object) -> list[str]:
    validator = Draft202012Validator(_schema(), format_checker=FormatChecker())
    errors: list[str] = []
    for error in sorted(validator.iter_errors(value), key=lambda item: list(item.path)):
        location = ".".join(str(part) for part in error.absolute_path) or "root"
        errors.append(f"schema {location}: {error.message}")
    return errors


def _overlap_errors(segments: list[tuple[int, dict[str, object]]]) -> list[str]:
    errors: list[str] = []
    for position, (index, segment) in enumerate(segments):
        source_in = segment.get("source_in")
        source_out = segment.get("source_out")
        if not (_finite_number(source_in) and _finite_number(source_out)):
            continue
        for prior_index, prior in segments[:position]:
            if (
                segment.get("source_id") != prior.get("source_id")
                or segment.get("track") != prior.get("track")
            ):
                continue
            prior_in = prior.get("source_in")
            prior_out = prior.get("source_out")
            if not (_finite_number(prior_in) and _finite_number(prior_out)):
                continue
            if float(source_in) < float(prior_out) and float(prior_in) < float(
                source_out
            ):
                errors.append(
                    f"segments[{index}] overlaps segments[{prior_index}] on "
                    f"{segment.get('source_id')} track {segment.get('track')}"
                )
    return errors


def validate_proposal(
    value: dict,
    manifest: ProjectManifest,
    durations: dict[str, float],
) -> list[str]:
    errors = _schema_errors(value)
    if not isinstance(value, dict):
        return errors

    target_duration = value.get("target_duration_seconds")
    if not _finite_number(target_duration):
        errors.append("target_duration_seconds must be finite")

    segments_value = value.get("segments")
    if not isinstance(segments_value, list):
        return errors
    indexed_segments = [
        (index, item)
        for index, item in enumerate(segments_value)
        if isinstance(item, dict)
    ]
    errors.extend(_indexed_segment_errors(indexed_segments, durations))
    errors.extend(_structured_effect_errors(indexed_segments))
    errors.extend(_audio_errors(value, manifest))

    manifest_ids = {source.source_id for source in manifest.sources}
    for index, segment in indexed_segments:
        source_id = segment.get("source_id")
        if source_id not in manifest_ids:
            errors.append(f"segments[{index}].source_id is not in the project manifest")
        elif not (
            _finite_number(durations.get(str(source_id)))
            and float(durations[str(source_id)]) > 0
        ):
            errors.append(
                f"segments[{index}].source_id has no finite positive source duration"
            )

    orders = [segment.get("destination_order") for _, segment in indexed_segments]
    integer_orders = [
        order
        for order in orders
        if isinstance(order, int) and not isinstance(order, bool)
    ]
    if len(integer_orders) == len(orders):
        if len(set(integer_orders)) != len(integer_orders):
            errors.append("segments destination_order values must be unique")
        if integer_orders != sorted(integer_orders):
            errors.append("segments must be sorted by destination_order")
        elif len(set(integer_orders)) != len(integer_orders):
            errors.append("segments must be sorted by destination_order")

    errors.extend(_overlap_errors(indexed_segments))
    return errors


def proposal_sha256(value: dict[str, object]) -> str:
    hashable = {key: item for key, item in value.items() if key != "approval_sha256"}
    canonical = json.dumps(
        hashable,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def load_project_context(
    project_dir: Path,
) -> tuple[ProjectManifest, dict[str, float]]:
    manifest_path = project_dir / "manifest.json"
    media_path = project_dir / "analysis" / "media.json"
    manifest = ProjectManifest.from_dict(
        json.loads(manifest_path.read_text(encoding="utf-8"))
    )
    media = json.loads(media_path.read_text(encoding="utf-8"))
    durations: dict[str, float] = {}
    for source in media["sources"]:
        duration = source["probe"]["duration_seconds"]
        if _finite_number(duration) and float(duration) > 0:
            durations[str(source["source_id"])] = float(duration)
    return manifest, durations


def _write_json_exclusive(path: Path, value: dict[str, object]) -> None:
    """Atomically install a complete JSON file without replacing an existing one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temp_name, path)
    finally:
        Path(temp_name).unlink(missing_ok=True)


def approve_proposal(project_dir: Path, proposal_path: Path) -> Path:
    value = json.loads(proposal_path.read_text(encoding="utf-8"))
    manifest, durations = load_project_context(project_dir)
    errors = validate_proposal(value, manifest, durations)
    if isinstance(value, dict) and value.get("status") != "draft":
        errors.append("proposal status must be draft before approval")
    if errors:
        raise ValueError("\n".join(errors))

    destination = project_dir / "timeline" / "proposal-approved.json"
    approved = deepcopy(value)
    approved["status"] = "approved"
    approved["approved_at"] = datetime.now(timezone.utc).isoformat()
    approved["approval_sha256"] = proposal_sha256(approved)
    approved_errors = validate_proposal(approved, manifest, durations)
    if approved_errors:
        raise ValueError("\n".join(approved_errors))
    try:
        _write_json_exclusive(destination, approved)
    except FileExistsError as exc:
        raise FileExistsError(
            f"approved proposal already exists: {destination}"
        ) from exc
    return destination


def require_approved(project_dir: Path) -> dict[str, object]:
    path = project_dir / "timeline" / "proposal-approved.json"
    if not path.exists():
        raise ProposalNotApproved(f"approved proposal does not exist: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ProposalNotApproved("approved proposal schema root is not an object")
        actual_hash = value.get("approval_sha256")
        expected_hash = proposal_sha256(value)
        if actual_hash != expected_hash:
            raise ProposalNotApproved("approved proposal hash does not match")
        manifest, durations = load_project_context(project_dir)
        errors = validate_proposal(value, manifest, durations)
        if value.get("status") != "approved":
            errors.append("proposal status is not approved")
        if errors:
            raise ProposalNotApproved("; ".join(errors))
    except ProposalNotApproved:
        raise
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ProposalNotApproved(f"approved proposal is invalid: {exc}") from exc
    return value
