"""Read-only technical quality control for rendered deliverables."""

from __future__ import annotations

from fractions import Fraction
import hashlib
from importlib import resources
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Callable

from jsonschema import Draft202012Validator

from .analyze import parse_blackdetect, parse_freezedetect, parse_loudnorm
from .models import ProjectManifest
from .proposal import ProposalNotApproved, require_approved
from .render import _filter_escape, file_sha256
from .tooling import ToolResult, run_tool


Runner = Callable[[list[str]], ToolResult]

QC_THRESHOLDS: dict[str, float] = {
    "duration_floor_seconds": 0.100,
    "av_start_drift_seconds": 0.050,
    "integrated_lufs_min": -17.0,
    "integrated_lufs_max": -15.0,
    "true_peak_dbtp_max": -1.0,
    "unexpected_black_seconds_max": 0.250,
    "unexpected_freeze_seconds_max": 1.000,
    "subtitle_safe_margin_percent": 5.0,
}
QC_PROFILE = {"name": "web-v1", "thresholds": QC_THRESHOLDS}

_SRT_TIME = re.compile(
    r"^(?P<start>\d{1,2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*"
    r"(?P<end>\d{1,2}:\d{2}:\d{2}[,.]\d{3})(?P<settings>.*)$"
)
_PERCENT_SETTING = re.compile(
    r"(?:^|\s)(position|line|size):(-?\d+(?:\.\d+)?)%"
)
_ALIGN_SETTING = re.compile(r"(?:^|\s)align:(start|center|end)(?:\s|$)")
_BBOX_PTS = re.compile(r"\bpts_time:(?P<pts>[-+]?\d+(?:\.\d+)?)\b")
_BBOX_FIELD_MARKER = re.compile(r"\b(?P<name>x1|x2|y1|y2):")
_BBOX_COORDINATE = re.compile(r"\b(?P<name>x1|x2|y1|y2):(?P<value>-?\d+)\b")
_FLOAT_EPSILON = 1e-9


class QCExecutionError(RuntimeError):
    """The QC run could not be completed because a tool or parser failed."""


def _finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _at_most(value: float, limit: float) -> bool:
    return value <= limit or math.isclose(
        value, limit, rel_tol=0.0, abs_tol=_FLOAT_EPSILON
    )


def _at_least(value: float, limit: float) -> bool:
    return value >= limit or math.isclose(
        value, limit, rel_tol=0.0, abs_tol=_FLOAT_EPSILON
    )


def qc_passes(report: dict[str, object]) -> bool:
    """Return the deterministic pass/fail result for a completed QC report."""
    checks = report.get("checks")
    if not isinstance(checks, dict):
        return False
    required = (
        "duration_drift_seconds",
        "duration_tolerance_seconds",
        "av_start_drift_seconds",
        "integrated_lufs",
        "true_peak_dbtp",
        "unexpected_black_seconds",
        "unexpected_freeze_seconds",
    )
    if not all(_finite_number(checks.get(name)) for name in required):
        return False
    subtitles = checks.get("subtitle_errors")
    return (
        checks.get("decodable") is True
        and _at_most(
            abs(float(checks["duration_drift_seconds"])),
            float(checks["duration_tolerance_seconds"]),
        )
        and _at_most(
            abs(float(checks["av_start_drift_seconds"])),
            QC_THRESHOLDS["av_start_drift_seconds"],
        )
        and _at_least(
            float(checks["integrated_lufs"]),
            QC_THRESHOLDS["integrated_lufs_min"],
        )
        and _at_most(
            float(checks["integrated_lufs"]),
            QC_THRESHOLDS["integrated_lufs_max"],
        )
        and _at_most(
            float(checks["true_peak_dbtp"]),
            QC_THRESHOLDS["true_peak_dbtp_max"],
        )
        and _at_most(
            float(checks["unexpected_black_seconds"]),
            QC_THRESHOLDS["unexpected_black_seconds_max"],
        )
        and _at_most(
            float(checks["unexpected_freeze_seconds"]),
            QC_THRESHOLDS["unexpected_freeze_seconds_max"],
        )
        and isinstance(subtitles, list)
        and not subtitles
    )


def _canonical_hash(value: object) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _schema() -> dict[str, object]:
    resource = resources.files(__package__).joinpath("schemas", "qc.schema.json")
    value = json.loads(resource.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise QCExecutionError("QC schema root is not an object")
    return value


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}."
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        Path(temporary_name).unlink(missing_ok=True)
        raise


def _write_json_strict(path: Path, value: object) -> None:
    _write_text(
        path,
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
        + "\n",
    )


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")


def _read_json_strict(path: Path) -> object:
    return json.loads(
        path.read_text(encoding="utf-8"),
        parse_constant=_reject_json_constant,
    )


def _run_logged(
    project_dir: Path,
    name: str,
    args: list[str],
    runner: Runner,
    *,
    allow_nonzero: bool = False,
) -> ToolResult:
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        raise QCExecutionError(f"{name} command is not a string argv list")
    try:
        result = runner(args)
    except (OSError, ValueError, RuntimeError) as exc:
        raise QCExecutionError(f"{name} tool spawn crashed: {exc}") from exc
    logs = project_dir / "logs"
    _write_text(
        logs / f"qc-{name}-args.json",
        json.dumps(args, ensure_ascii=False, indent=2) + "\n",
    )
    _write_text(logs / f"qc-{name}-stdout.txt", result.stdout)
    _write_text(logs / f"qc-{name}-stderr.txt", result.stderr)
    if result.returncode != 0 and not allow_nonzero:
        detail = result.stderr.strip() or result.stdout.strip() or "no diagnostic"
        raise QCExecutionError(
            f"{name} tool exited {result.returncode}: {detail}"
        )
    return result


def _fraction(value: object) -> float:
    try:
        result = float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError) as exc:
        raise QCExecutionError(f"ffprobe returned invalid frame rate: {value}") from exc
    if not math.isfinite(result) or result <= 0:
        raise QCExecutionError(f"ffprobe returned invalid frame rate: {value}")
    return result


def _positive_float(value: object, label: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise QCExecutionError(f"ffprobe returned invalid {label}: {value}") from exc
    if not math.isfinite(result) or result <= 0:
        raise QCExecutionError(f"ffprobe returned invalid {label}: {value}")
    return result


def _start_time(stream: dict[str, object]) -> float:
    value = stream.get("start_time", 0.0)
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise QCExecutionError(f"ffprobe returned invalid stream start: {value}") from exc
    if not math.isfinite(result):
        raise QCExecutionError(f"ffprobe returned invalid stream start: {value}")
    return result


def _parse_probe(raw: str) -> dict[str, float]:
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise TypeError("root is not an object")
        streams = payload["streams"]
        if not isinstance(streams, list):
            raise TypeError("streams is not an array")
        video = next(
            item
            for item in streams
            if isinstance(item, dict) and item.get("codec_type") == "video"
        )
        audio = next(
            (
                item
                for item in streams
                if isinstance(item, dict) and item.get("codec_type") == "audio"
            ),
            None,
        )
        duration = _positive_float(payload["format"]["duration"], "duration")
        frame_rate = None
        for candidate in (
            video.get("avg_frame_rate"),
            video.get("r_frame_rate"),
        ):
            try:
                frame_rate = _fraction(candidate)
                break
            except QCExecutionError:
                continue
        if frame_rate is None:
            raise QCExecutionError("ffprobe returned no valid video frame rate")
        video_start = _start_time(video)
        audio_start = _start_time(audio) if isinstance(audio, dict) else video_start
    except QCExecutionError:
        raise
    except (json.JSONDecodeError, KeyError, StopIteration, TypeError) as exc:
        raise QCExecutionError(f"ffprobe output parse crashed: {exc}") from exc
    return {
        "duration_seconds": duration,
        "frame_rate": frame_rate,
        "video_start_seconds": video_start,
        "audio_start_seconds": audio_start,
    }


def _expected_duration(spec: dict[str, object]) -> float:
    segments = spec.get("segments")
    if not isinstance(segments, list) or not segments:
        raise QCExecutionError("render spec has no segments")
    duration = 0.0
    try:
        for index, segment in enumerate(segments):
            if not isinstance(segment, dict):
                raise TypeError(f"segment {index} is not an object")
            source_range = segment["source_range"]
            duration += float(source_range["duration"])
            if index > 0:
                prior = segments[index - 1]
                transition = prior.get("transition")
                if isinstance(transition, dict):
                    duration -= float(transition["duration"])
    except (KeyError, TypeError, ValueError) as exc:
        raise QCExecutionError(f"render spec duration parse crashed: {exc}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise QCExecutionError("render spec expected duration is not positive")
    return duration


def _range(value: object, *, base: float = 0.0) -> dict[str, float] | None:
    if not isinstance(value, dict):
        return None
    try:
        start = float(value["start"]) + base
        duration = float(value["duration"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in (start, duration)) or duration <= 0:
        return None
    return {"start": start, "end": start + duration}


def _declared_effect_ranges(
    approved: dict[str, object],
    spec: dict[str, object],
) -> dict[str, list[dict[str, float]]]:
    """Collect effects that match the approved proposal and compiled mapping."""
    allowed: dict[str, list[dict[str, float]]] = {"black": [], "freeze": []}
    approved_segments = approved.get("segments")
    render_segments = spec.get("segments")
    if not isinstance(approved_segments, list) or not isinstance(
        render_segments, list
    ) or len(approved_segments) != len(render_segments):
        raise QCExecutionError(
            "render spec segment mapping does not match approved proposal"
        )
    expected_output_start = 0.0
    for index, (approved_segment, render_segment) in enumerate(
        zip(approved_segments, render_segments, strict=True)
    ):
        if not isinstance(approved_segment, dict) or not isinstance(
            render_segment, dict
        ):
            raise QCExecutionError("render spec segment mapping is not an object")
        approved_transforms = approved_segment.get("video_transforms", [])
        render_transforms = render_segment.get("video_transforms", [])
        source_range = render_segment.get("source_range")
        output_range = render_segment.get("output_range")
        try:
            segment_duration = float(approved_segment["source_out"]) - float(
                approved_segment["source_in"]
            )
            expected_transition = (
                approved_segment.get("transition")
                if index + 1 < len(approved_segments)
                else None
            )
            mapping_matches = (
                render_segment.get("source_id") == approved_segment.get("source_id")
                and isinstance(source_range, dict)
                and isinstance(output_range, dict)
                and math.isclose(
                    float(source_range["start"]),
                    float(approved_segment["source_in"]),
                    rel_tol=0.0,
                    abs_tol=_FLOAT_EPSILON,
                )
                and math.isclose(
                    float(source_range["duration"]),
                    segment_duration,
                    rel_tol=0.0,
                    abs_tol=_FLOAT_EPSILON,
                )
                and math.isclose(
                    float(output_range["start"]),
                    expected_output_start,
                    rel_tol=0.0,
                    abs_tol=_FLOAT_EPSILON,
                )
                and math.isclose(
                    float(output_range["duration"]),
                    segment_duration,
                    rel_tol=0.0,
                    abs_tol=_FLOAT_EPSILON,
                )
                and render_segment.get("transition") == expected_transition
                and render_transforms == approved_transforms
                and float(render_segment.get("audio_gain", 0.0))
                == float(approved_segment.get("audio_gain", 0.0))
                and render_segment.get("caption_source")
                == approved_segment.get("caption_source")
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise QCExecutionError(
                f"render spec segment {index} mapping is invalid: {exc}"
            ) from exc
        if not mapping_matches:
            raise QCExecutionError(
                f"render spec segment {index} does not match approved proposal"
            )
        expected_output_start += segment_duration
        if isinstance(expected_transition, dict):
            expected_output_start -= float(expected_transition["duration"])
        output_start = (
            float(output_range.get("start", 0.0))
            if isinstance(output_range, dict)
            else 0.0
        )
        output_duration = (
            float(output_range.get("duration", 0.0))
            if isinstance(output_range, dict)
            else 0.0
        )
        transforms = approved_transforms
        if not isinstance(transforms, list):
            raise QCExecutionError("approved proposal video_transforms is not an array")
        for effect in transforms:
            if not isinstance(effect, dict):
                continue
            name = str(effect.get("name", "")).lower()
            category = None
            if name in {"fade-in", "fade-out", "fade-to-black"}:
                category = "black"
            elif name == "freeze-frame":
                category = "freeze"
            if category is None:
                continue
            explicit = _range(
                effect.get("time_range"),
                base=output_start if name == "freeze-frame" else 0.0,
            )
            if explicit is None and _finite_number(effect.get("duration")):
                duration = float(effect["duration"])
                if duration > 0:
                    start = output_start
                    if name in {"fade-out", "fade-to-black"}:
                        start = output_start + output_duration - duration
                    explicit = {"start": start, "end": start + duration}
            if explicit is not None:
                allowed[category].append(explicit)
    for values in allowed.values():
        values.sort(key=lambda item: (item["start"], item["end"]))
    return allowed


def _expected_audio_mix(
    approved: dict[str, object], manifest: ProjectManifest
) -> dict[str, object]:
    audio = approved.get("audio")
    if not isinstance(audio, dict):
        audio = {}
    music = audio.get("music")
    normalized_music: dict[str, object] | None = None
    if isinstance(music, dict):
        urls = {source.source_id: source.path for source in manifest.sources}
        source_id = str(music["source_id"])
        normalized_music = {
            "source_id": source_id,
            "source_url": urls[source_id],
            "source_in": float(music["source_in"]),
            "gain_db": float(music["gain_db"]),
            "loop": bool(music["loop"]),
        }
    return {
        "dialogue_gain_db": float(audio.get("dialogue_gain_db", 0.0)),
        "music": normalized_music,
    }


def _validate_segment_sources(
    approved: dict[str, object],
    spec: dict[str, object],
    manifest: ProjectManifest,
) -> None:
    approved_segments = approved.get("segments")
    render_segments = spec.get("segments")
    if not isinstance(approved_segments, list) or not isinstance(
        render_segments, list
    ) or len(approved_segments) != len(render_segments):
        raise QCExecutionError("render spec segment mapping does not match approved proposal")
    manifest_sources = {
        source.source_id: Path(source.path).resolve() for source in manifest.sources
    }
    for index, (approved_segment, render_segment) in enumerate(
        zip(approved_segments, render_segments, strict=True)
    ):
        if not isinstance(approved_segment, dict) or not isinstance(
            render_segment, dict
        ):
            raise QCExecutionError("render spec segment mapping is not an object")
        source_id = approved_segment.get("source_id")
        expected = manifest_sources.get(str(source_id))
        source_url = render_segment.get("source_url")
        if (
            expected is None
            or render_segment.get("source_id") != source_id
            or not isinstance(source_url, str)
            or os.path.normcase(str(Path(source_url).resolve()))
            != os.path.normcase(str(expected))
        ):
            raise QCExecutionError(
                f"render spec segment {index} is not bound to its manifest source"
            )


def _caption_hashes(spec: dict[str, object]) -> dict[str, str]:
    segments = spec.get("segments")
    if not isinstance(segments, list):
        raise QCExecutionError("render spec segments are missing")
    sources = sorted(
        {
            str(segment["caption_source"])
            for segment in segments
            if isinstance(segment, dict)
            and isinstance(segment.get("caption_source"), str)
            and segment.get("caption_source")
        }
    )
    hashes: dict[str, str] = {}
    for source in sources:
        path = Path(source)
        if path.is_symlink() or not path.is_file():
            raise QCExecutionError(f"caption source is not a regular file: {path}")
        hashes[source] = file_sha256(path)
    return hashes


def _validate_render_stage(
    project_dir: Path,
    render_path: Path,
    spec_hash: str,
    approved_hash: str,
) -> dict[str, object]:
    try:
        stage = _read_json_strict(project_dir / "stages" / "render.json")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise QCExecutionError(f"render stage is missing or invalid: {exc}") from exc
    if not isinstance(stage, dict):
        raise QCExecutionError("render stage root is not an object")
    stage_inputs = stage.get("inputs")
    if (
        stage.get("schema_version") != "1.0"
        or stage.get("stage") != "render"
        or not isinstance(stage_inputs, dict)
        or stage_inputs.get("render_spec") != spec_hash
        or stage_inputs.get("proposal:approved") != approved_hash
        or stage.get("outputs") != {"render": str(render_path)}
    ):
        raise QCExecutionError("render stage does not bind current approval/spec/output")
    return stage


def _unexpected_ranges(
    detected: list[dict[str, float]],
    declared: list[dict[str, float]],
) -> list[dict[str, float]]:
    """Subtract declared ranges; no blanket timing tolerance is applied."""
    unexpected: list[dict[str, float]] = []
    for interval in detected:
        pieces = [(float(interval["start"]), float(interval["end"]))]
        for allowance in declared:
            allowed_start = float(allowance["start"])
            allowed_end = float(allowance["end"])
            next_pieces: list[tuple[float, float]] = []
            for start, end in pieces:
                if allowed_end <= start or allowed_start >= end:
                    next_pieces.append((start, end))
                    continue
                if start < allowed_start:
                    next_pieces.append((start, min(end, allowed_start)))
                if end > allowed_end:
                    next_pieces.append((max(start, allowed_end), end))
            pieces = next_pieces
        unexpected.extend(
            {"start": start, "end": end, "duration": end - start}
            for start, end in pieces
            if end > start
        )
    return unexpected


def _srt_seconds(value: str) -> float:
    hours, minutes, seconds = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _parse_srt(path: Path, track: str, base: float) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return [], [
            {
                "code": "subtitle-read-error",
                "message": f"could not read subtitle source {path}: {exc}",
                "cue_id": "file",
                "track": track,
                "range": {"start": base, "end": base},
            }
        ]
    cues: list[dict[str, object]] = []
    errors: list[dict[str, object]] = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip()) if text.strip() else []
    for block_index, block in enumerate(blocks, start=1):
        lines = block.splitlines()
        cue_id = str(block_index)
        time_index = 0
        if lines and _SRT_TIME.match(lines[0]) is None:
            cue_id = lines[0].strip() or cue_id
            time_index = 1
        match = _SRT_TIME.match(lines[time_index]) if time_index < len(lines) else None
        if match is None:
            errors.append(
                {
                    "code": "invalid-cue-timing",
                    "message": "subtitle cue has no valid SRT time range",
                    "cue_id": cue_id,
                    "track": track,
                    "range": {"start": base, "end": base},
                }
            )
            continue
        cue: dict[str, object] = {
            "id": cue_id,
            "track": track,
            "start": base + _srt_seconds(match.group("start")),
            "end": base + _srt_seconds(match.group("end")),
            "text": "\n".join(lines[time_index + 1 :]),
            "local_start": _srt_seconds(match.group("start")),
            "local_end": _srt_seconds(match.group("end")),
        }
        for setting, raw_value in _PERCENT_SETTING.findall(match.group("settings")):
            cue[f"{setting}_percent"] = float(raw_value)
        alignment = _ALIGN_SETTING.search(match.group("settings"))
        if alignment is not None:
            cue["align"] = alignment.group(1)
        cues.append(cue)
    return cues, errors


def _subtitle_error(
    code: str,
    message: str,
    cue: dict[str, object],
) -> dict[str, object]:
    start = float(cue.get("start", 0.0))
    end = float(cue.get("end", start))
    return {
        "code": code,
        "message": message,
        "cue_id": str(cue.get("id", "unknown")),
        "track": str(cue.get("track", "unknown")),
        "range": {"start": start, "end": end},
    }


def validate_subtitle_cues(
    cues: list[dict[str, object]],
    *,
    safe_margin_percent: float = 5.0,
) -> list[dict[str, object]]:
    del safe_margin_percent
    errors: list[dict[str, object]] = []
    prior_end: dict[str, float] = {}
    for cue in sorted(
        cues,
        key=lambda item: (str(item.get("track", "")), float(item.get("start", 0.0))),
    ):
        start = float(cue.get("start", 0.0))
        end = float(cue.get("end", start))
        track = str(cue.get("track", "unknown"))
        if not (math.isfinite(start) and math.isfinite(end) and end > start):
            errors.append(
                _subtitle_error(
                    "non-positive-duration",
                    "caption cue must have a positive duration",
                    cue,
                )
            )
        if track in prior_end and start < prior_end[track]:
            errors.append(
                _subtitle_error(
                    "overlap",
                    "caption cue overlaps the preceding cue on the same track",
                    cue,
                )
            )
        prior_end[track] = max(prior_end.get(track, -math.inf), end)
        if len(str(cue.get("text", "")).splitlines()) > 2:
            errors.append(
                _subtitle_error(
                    "too-many-lines",
                    "caption cue contains more than two lines",
                    cue,
                )
            )
    return errors


def _bbox_errors(
    project_dir: Path,
    render_path: Path,
    spec: dict[str, object],
    sources: list[str],
    cues_by_source: dict[str, list[dict[str, object]]],
    runner: Runner,
) -> list[dict[str, object]]:
    target = spec.get("target")
    if not isinstance(target, dict):
        raise QCExecutionError("render spec target is missing for subtitle bbox")
    width = int(target["width"])
    height = int(target["height"])
    frame_rate = float(target["frame_rate"])
    margin = QC_THRESHOLDS["subtitle_safe_margin_percent"] / 100.0
    left_limit = width * margin
    right_limit = width * (1.0 - margin)
    top_limit = height * margin
    bottom_limit = height * (1.0 - margin)
    errors: list[dict[str, object]] = []
    for source_index, source in enumerate(sources):
        source_cues = cues_by_source[source]
        if not source_cues:
            continue
        duration = max(float(cue["local_end"]) for cue in source_cues)
        filter_graph = (
            f"subtitles=filename={_filter_escape(source)},bbox=min_val=16"
        )
        result = _run_logged(
            project_dir,
            f"subtitle-bbox-{source_index}",
            [
                "ffmpeg",
                "-hide_banner",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                f"color=c=black:s={width}x{height}:r={frame_rate}:d={duration}",
                "-vf",
                filter_graph,
                "-an",
                "-f",
                "null",
                "-",
            ],
            runner,
        )
        marker_lines = [
            line
            for line in result.stderr.splitlines()
            if "Parsed_bbox_" in line and "pts_time:" in line
        ]
        if not marker_lines:
            raise QCExecutionError(
                f"subtitle bbox output for {source} is incomplete or unparseable"
            )
        frames: list[tuple[float, dict[str, float] | None]] = []
        for line in marker_lines:
            pts_match = _BBOX_PTS.search(line)
            field_markers = _BBOX_FIELD_MARKER.findall(line)
            if pts_match is None:
                raise QCExecutionError(
                    f"subtitle bbox output for {source} is incomplete or unparseable"
                )
            pts = float(pts_match.group("pts"))
            if not field_markers:
                frames.append((pts, None))
                continue
            coordinates = _BBOX_COORDINATE.findall(line)
            coordinate_names = [name for name, _value in coordinates]
            if (
                len(field_markers) != 4
                or len(coordinates) != 4
                or set(field_markers) != {"x1", "x2", "y1", "y2"}
                or len(set(coordinate_names)) != 4
            ):
                raise QCExecutionError(
                    f"subtitle bbox output for {source} contains a partial bbox frame"
                )
            frames.append(
                (pts, {name: float(value) for name, value in coordinates})
            )
        covered: set[tuple[str, float, float]] = set()
        for pts, box in frames:
            if box is None:
                continue
            active = [
                cue
                for cue in source_cues
                if _at_least(pts, float(cue["local_start"]))
                and pts < float(cue["local_end"])
            ]
            if not active:
                raise QCExecutionError(
                    f"subtitle bbox pts {pts} has no active cue in {source}"
                )
            x1, x2, y1, y2 = (
                box[name] for name in ("x1", "x2", "y1", "y2")
            )
            for cue in active:
                covered.add(
                    (str(cue["id"]), float(cue["start"]), float(cue["end"]))
                )
                if not (
                    _at_least(x1, left_limit)
                    and _at_most(x2, right_limit)
                    and _at_least(y1, top_limit)
                    and _at_most(y2, bottom_limit)
                ):
                    error = _subtitle_error(
                        "unsafe-box",
                        "libass caption pixels cross the configured safe area",
                        cue,
                    )
                    if error not in errors:
                        errors.append(error)
        for cue in source_cues:
            identity = (str(cue["id"]), float(cue["start"]), float(cue["end"]))
            local_start = float(cue["local_start"])
            local_end = float(cue["local_end"])
            if (
                math.isfinite(local_start)
                and math.isfinite(local_end)
                and local_end > local_start
                and identity not in covered
            ):
                errors.append(
                    _subtitle_error(
                        "not-rendered",
                        "caption cue produced no rendered pixels",
                        cue,
                    )
                )
    return errors


def _inspect_subtitles(
    spec: dict[str, object],
    *,
    project_dir: Path | None = None,
    render_path: Path | None = None,
    runner: Runner | None = None,
) -> dict[str, object]:
    sources: list[str] = []
    cues: list[dict[str, object]] = []
    parse_errors: list[dict[str, object]] = []
    cues_by_source: dict[str, list[dict[str, object]]] = {}
    segments = spec.get("segments")
    if not isinstance(segments, list):
        segments = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        caption = segment.get("caption_source")
        if not isinstance(caption, str) or not caption:
            continue
        if caption not in sources:
            sources.append(caption)
        output_range = segment.get("output_range")
        base = (
            float(output_range.get("start", 0.0))
            if isinstance(output_range, dict)
            else 0.0
        )
        parsed, errors = _parse_srt(Path(caption), "captions", base)
        cues.extend(parsed)
        cues_by_source.setdefault(caption, []).extend(parsed)
        parse_errors.extend(errors)
    errors = parse_errors + validate_subtitle_cues(
        cues,
        safe_margin_percent=QC_THRESHOLDS["subtitle_safe_margin_percent"],
    )
    if sources:
        if project_dir is None or render_path is None or runner is None:
            raise QCExecutionError("subtitle bbox inspection requires QC tool context")
        errors.extend(
            _bbox_errors(
                project_dir,
                render_path,
                spec,
                sources,
                cues_by_source,
                runner,
            )
        )
    return {"sources": sources, "cue_count": len(cues), "errors": errors}


def _finding(code: str, message: str, ranges: list[dict[str, float]] | None = None) -> dict[str, object]:
    return {"code": code, "message": message, "ranges": ranges or []}


def _findings(checks: dict[str, object]) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    if checks["decodable"] is not True:
        findings.append(_finding("decode-failed", "full decode did not reach EOF"))
    if not _at_most(
        abs(float(checks["duration_drift_seconds"])),
        float(checks["duration_tolerance_seconds"]),
    ):
        findings.append(_finding("duration-drift", "render duration drift exceeds tolerance"))
    if not _at_most(
        abs(float(checks["av_start_drift_seconds"])),
        QC_THRESHOLDS["av_start_drift_seconds"],
    ):
        findings.append(_finding("av-start-drift", "audio/video starts differ by more than 50 ms"))
    loudness = checks["integrated_lufs"]
    if not _finite_number(loudness) or not (
        _at_least(float(loudness), QC_THRESHOLDS["integrated_lufs_min"])
        and _at_most(float(loudness), QC_THRESHOLDS["integrated_lufs_max"])
    ):
        findings.append(_finding("integrated-loudness", "integrated loudness is outside the web range"))
    peak = checks["true_peak_dbtp"]
    if not _finite_number(peak) or not _at_most(
        float(peak), QC_THRESHOLDS["true_peak_dbtp_max"]
    ):
        findings.append(_finding("true-peak", "true peak exceeds -1.0 dBTP"))
    black = checks["unexpected_black_intervals"]
    if not _at_most(
        float(checks["unexpected_black_seconds"]),
        QC_THRESHOLDS["unexpected_black_seconds_max"],
    ):
        findings.append(_finding("unexpected-black", "unexpected black interval exceeds 250 ms", black))
    freezes = checks["unexpected_freeze_intervals"]
    if not _at_most(
        float(checks["unexpected_freeze_seconds"]),
        QC_THRESHOLDS["unexpected_freeze_seconds_max"],
    ):
        findings.append(_finding("unexpected-freeze", "unexpected freeze interval exceeds one second", freezes))
    for error in checks["subtitle_errors"]:
        findings.append(
            _finding(
                f"subtitle-{error['code']}",
                str(error["message"]),
                [error["range"]],
            )
        )
    return findings


def _markdown(report: dict[str, object]) -> str:
    checks = report["checks"]
    findings = report["findings"]
    loudness = checks["integrated_lufs"]
    loudness_text = (
        f"{float(loudness):.2f} LUFS" if _finite_number(loudness) else "unavailable"
    )
    peak = checks["true_peak_dbtp"]
    peak_text = f"{float(peak):.2f} dBTP" if _finite_number(peak) else "unavailable"
    lines = [
        "# QC Report",
        "",
        f"Status: **{str(report['status']).upper()}**",
        "",
        f"Render: `{report['render']['path']}`",
        f"Duration drift: {checks['duration_drift_seconds']:.6f} s",
        f"A/V start drift: {checks['av_start_drift_seconds']:.6f} s",
        f"Integrated loudness: {loudness_text}",
        f"True peak: {peak_text}",
        "",
        "## Findings",
        "",
    ]
    if not findings:
        lines.append("None.")
    else:
        for finding in findings:
            lines.append(f"- {finding['code']}: {finding['message']}")
    return "\n".join(lines) + "\n"


def _valid_cached_report(
    project_dir: Path,
    inputs: dict[str, str],
    render_path: Path,
    render_hash: str,
    profile_hash: str,
    allowed: dict[str, list[dict[str, float]]],
) -> dict[str, object] | None:
    report_path = project_dir / "qc" / "qc-report.json"
    summary_path = project_dir / "qc" / "qc-report.md"
    stage_path = project_dir / "stages" / "qc.json"
    expected_outputs = {
        "report": str(report_path),
        "summary": str(summary_path),
    }
    try:
        stage = _read_json_strict(stage_path)
        if not isinstance(stage, dict) or set(stage) != {
            "schema_version",
            "stage",
            "inputs",
            "outputs",
            "output_hashes",
        }:
            return None
        if (
            stage.get("schema_version") != "1.0"
            or stage.get("stage") != "qc"
            or stage.get("inputs") != inputs
            or stage.get("outputs") != expected_outputs
            or not isinstance(stage.get("output_hashes"), dict)
            or set(stage["output_hashes"]) != {"report", "summary"}
        ):
            return None
        for name, path in (("report", report_path), ("summary", summary_path)):
            if path.is_symlink() or not path.is_file() or path.stat().st_size <= 0:
                return None
            if stage["output_hashes"].get(name) != file_sha256(path):
                return None
        report = _read_json_strict(report_path)
        if not isinstance(report, dict):
            return None
        Draft202012Validator(_schema()).validate(report)
        if report["render"] != {
            "path": str(render_path),
            "sha256": render_hash,
        }:
            return None
        if report["profile"]["sha256"] != profile_hash:
            return None
        if report["profile"].get("name") != QC_PROFILE["name"] or report[
            "profile"
        ].get("thresholds") != QC_THRESHOLDS:
            return None
        measurements = report["measurements"]
        if (
            measurements.get("allowed_black_ranges") != allowed["black"]
            or measurements.get("allowed_freeze_ranges") != allowed["freeze"]
        ):
            return None
        unexpected_black = _unexpected_ranges(
            measurements["black_intervals"], allowed["black"]
        )
        unexpected_freeze = _unexpected_ranges(
            measurements["freeze_intervals"], allowed["freeze"]
        )
        expected_checks: dict[str, object] = {
            "decodable": measurements["decode_returncode"] == 0,
            "duration_drift_seconds": measurements["duration_seconds"]
            - measurements["expected_duration_seconds"],
            "duration_tolerance_seconds": max(
                QC_THRESHOLDS["duration_floor_seconds"],
                1.0 / measurements["frame_rate"],
            ),
            "av_start_drift_seconds": abs(
                measurements["audio_start_seconds"]
                - measurements["video_start_seconds"]
            ),
            "integrated_lufs": measurements["integrated_lufs"],
            "true_peak_dbtp": measurements["true_peak_dbtp"],
            "unexpected_black_seconds": max(
                (item["duration"] for item in unexpected_black), default=0.0
            ),
            "unexpected_black_intervals": unexpected_black,
            "unexpected_freeze_seconds": max(
                (item["duration"] for item in unexpected_freeze), default=0.0
            ),
            "unexpected_freeze_intervals": unexpected_freeze,
            "subtitle_errors": measurements["subtitles"]["errors"],
        }
        if report["checks"] != expected_checks:
            return None
        expected_findings = _findings(expected_checks)
        expected_status = "passed" if qc_passes(report) else "failed"
        if (
            report["status"] != expected_status
            or report["findings"] != expected_findings
            or summary_path.read_text(encoding="utf-8") != _markdown(report)
        ):
            return None
        return report
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    except Exception:
        return None


def qc_render(
    project_dir: Path,
    render_path: Path,
    *,
    runner: Runner = run_tool,
) -> dict[str, object]:
    """Run structured QC without modifying the rendered media."""
    project_dir = project_dir.resolve()
    render_path = render_path.resolve()
    if not render_path.is_file():
        raise QCExecutionError(f"rendered file does not exist: {render_path}")
    try:
        approved = require_approved(project_dir)
        spec = json.loads(
            (project_dir / "timeline" / "render-spec.json").read_text(
                encoding="utf-8"
            )
        )
        if not isinstance(spec, dict) or spec.get("proposal_sha256") != approved.get(
            "approval_sha256"
        ):
            raise QCExecutionError("render spec is not bound to the approved proposal")
        manifest_value = _read_json_strict(project_dir / "manifest.json")
        if not isinstance(manifest_value, dict):
            raise QCExecutionError("project manifest root is not an object")
        manifest = ProjectManifest.from_dict(manifest_value)
    except QCExecutionError:
        raise
    except (
        OSError,
        ProposalNotApproved,
        TypeError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        raise QCExecutionError(f"QC project inputs could not be parsed: {exc}") from exc

    _validate_segment_sources(approved, spec, manifest)
    allowed = _declared_effect_ranges(approved, spec)
    if spec.get("audio_mix") != _expected_audio_mix(approved, manifest):
        raise QCExecutionError("render spec audio mapping does not match approved proposal")
    target = spec.get("target")
    if not isinstance(target, dict) or Path(str(target.get("output_path"))).resolve() != render_path:
        raise QCExecutionError("render spec output path does not match QC render")
    spec_path = project_dir / "timeline" / "render-spec.json"
    spec_hash = file_sha256(spec_path)
    render_stage = _validate_render_stage(
        project_dir,
        render_path,
        spec_hash,
        str(approved["approval_sha256"]),
    )
    render_hash = file_sha256(render_path)
    caption_hashes = _caption_hashes(spec)
    profile_hash = _canonical_hash(
        {
            "profile": QC_PROFILE,
            "approved_sha256": approved["approval_sha256"],
            "render_spec_sha256": spec_hash,
            "render_stage": render_stage,
            "caption_source_sha256": caption_hashes,
            "declared_effect_ranges": allowed,
        }
    )
    inputs = {"render:sha256": render_hash, "qc:profile": profile_hash}
    cached = _valid_cached_report(
        project_dir, inputs, render_path, render_hash, profile_hash, allowed
    )
    if cached is not None:
        return cached

    probe_args = [
        "ffprobe",
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(render_path),
    ]
    probe_result = _run_logged(project_dir, "probe", probe_args, runner)
    probe = _parse_probe(probe_result.stdout)

    decode_result = _run_logged(
        project_dir,
        "decode",
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(render_path),
            "-map",
            "0",
            "-f",
            "null",
            "-",
        ],
        runner,
        allow_nonzero=True,
    )
    loudness_result = _run_logged(
        project_dir,
        "loudness",
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-i",
            str(render_path),
            "-af",
            "loudnorm=I=-16:LRA=11:TP=-1.5:print_format=json",
            "-vn",
            "-f",
            "null",
            "-",
        ],
        runner,
    )
    visual_black = _run_logged(
        project_dir,
        "blackdetect",
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-i",
            str(render_path),
            "-vf",
            "blackdetect=d=0.10:pix_th=0.10",
            "-an",
            "-f",
            "null",
            "-",
        ],
        runner,
    )
    visual_freeze = _run_logged(
        project_dir,
        "freezedetect",
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-i",
            str(render_path),
            "-vf",
            "freezedetect=n=-50dB:d=1.0",
            "-an",
            "-f",
            "null",
            "-",
        ],
        runner,
    )

    try:
        loudness = parse_loudnorm(loudness_result.stderr)
        if not loudness:
            raise ValueError("loudnorm JSON measurement object was not found")
        integrated = loudness.get("input_i")
        true_peak = loudness.get("input_tp")
        integrated = float(integrated) if _finite_number(integrated) else None
        true_peak = float(true_peak) if _finite_number(true_peak) else None
        black = parse_blackdetect(visual_black.stderr)
        freezes = parse_freezedetect(visual_freeze.stderr)
        black_starts = visual_black.stderr.count("black_start:")
        black_ends = visual_black.stderr.count("black_end:")
        black_durations = visual_black.stderr.count("black_duration:")
        if not (
            black_starts == black_ends == black_durations == len(black)
        ):
            raise ValueError("blackdetect log contains an incomplete interval")
        freeze_starts = visual_freeze.stderr.count("freeze_start:")
        freeze_ends = visual_freeze.stderr.count("freeze_end:")
        freeze_durations = visual_freeze.stderr.count("freeze_duration:")
        if not (
            freeze_starts == freeze_ends == freeze_durations == len(freezes)
        ):
            raise ValueError("freezedetect log contains an incomplete interval")
    except (TypeError, ValueError, OverflowError) as exc:
        raise QCExecutionError(f"FFmpeg QC output parse crashed: {exc}") from exc

    unexpected_black = _unexpected_ranges(black, allowed["black"])
    unexpected_freezes = _unexpected_ranges(freezes, allowed["freeze"])
    subtitles = _inspect_subtitles(
        spec,
        project_dir=project_dir,
        render_path=render_path,
        runner=runner,
    )
    expected_duration = _expected_duration(spec)
    duration_drift = probe["duration_seconds"] - expected_duration
    duration_tolerance = max(
        QC_THRESHOLDS["duration_floor_seconds"], 1.0 / probe["frame_rate"]
    )
    checks: dict[str, object] = {
        "decodable": decode_result.returncode == 0,
        "duration_drift_seconds": duration_drift,
        "duration_tolerance_seconds": duration_tolerance,
        "av_start_drift_seconds": abs(
            probe["audio_start_seconds"] - probe["video_start_seconds"]
        ),
        "integrated_lufs": integrated,
        "true_peak_dbtp": true_peak,
        "unexpected_black_seconds": max(
            (item["duration"] for item in unexpected_black), default=0.0
        ),
        "unexpected_black_intervals": unexpected_black,
        "unexpected_freeze_seconds": max(
            (item["duration"] for item in unexpected_freezes), default=0.0
        ),
        "unexpected_freeze_intervals": unexpected_freezes,
        "subtitle_errors": subtitles["errors"],
    }
    report: dict[str, object] = {
        "schema_version": "1.0",
        "status": "failed",
        "profile": {
            "name": QC_PROFILE["name"],
            "sha256": profile_hash,
            "thresholds": dict(QC_THRESHOLDS),
        },
        "render": {"path": str(render_path), "sha256": render_hash},
        "measurements": {
            **probe,
            "expected_duration_seconds": expected_duration,
            "decode_returncode": decode_result.returncode,
            "integrated_lufs": integrated,
            "true_peak_dbtp": true_peak,
            "black_intervals": black,
            "freeze_intervals": freezes,
            "allowed_black_ranges": allowed["black"],
            "allowed_freeze_ranges": allowed["freeze"],
            "subtitles": subtitles,
        },
        "checks": checks,
        "findings": [],
    }
    report["findings"] = _findings(checks)
    report["status"] = "passed" if qc_passes(report) else "failed"
    try:
        Draft202012Validator(_schema()).validate(report)
    except Exception as exc:
        raise QCExecutionError(f"QC report schema validation crashed: {exc}") from exc

    report_path = project_dir / "qc" / "qc-report.json"
    summary_path = project_dir / "qc" / "qc-report.md"
    _write_json_strict(report_path, report)
    _write_text(summary_path, _markdown(report))
    _write_json_strict(
        project_dir / "stages" / "qc.json",
        {
            "schema_version": "1.0",
            "stage": "qc",
            "inputs": inputs,
            "outputs": {"report": str(report_path), "summary": str(summary_path)},
            "output_hashes": {
                "report": file_sha256(report_path),
                "summary": file_sha256(summary_path),
            },
        },
    )
    return report
