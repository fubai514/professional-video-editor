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
from .atomic import stage_is_current, write_json, write_stage
from .proposal import proposal_sha256
from .render import file_sha256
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
_PERCENT_SETTING = re.compile(r"(?:^|\s)(position|line):(-?\d+(?:\.\d+)?)%")


class QCExecutionError(RuntimeError):
    """The QC run could not be completed because a tool or parser failed."""


def _finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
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
        and abs(float(checks["duration_drift_seconds"]))
        <= float(checks["duration_tolerance_seconds"])
        and abs(float(checks["av_start_drift_seconds"]))
        <= QC_THRESHOLDS["av_start_drift_seconds"]
        and QC_THRESHOLDS["integrated_lufs_min"]
        <= float(checks["integrated_lufs"])
        <= QC_THRESHOLDS["integrated_lufs_max"]
        and float(checks["true_peak_dbtp"])
        <= QC_THRESHOLDS["true_peak_dbtp_max"]
        and float(checks["unexpected_black_seconds"])
        <= QC_THRESHOLDS["unexpected_black_seconds_max"]
        and float(checks["unexpected_freeze_seconds"])
        <= QC_THRESHOLDS["unexpected_freeze_seconds_max"]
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
        frame_rate = _fraction(
            video.get("avg_frame_rate") or video.get("r_frame_rate")
        )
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
    spec: dict[str, object],
) -> dict[str, list[dict[str, float]]]:
    """Collect only explicitly timed render-spec fade/freeze effects."""
    allowed: dict[str, list[dict[str, float]]] = {"black": [], "freeze": []}
    segments = spec.get("segments")
    if not isinstance(segments, list):
        return allowed
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        output_range = segment.get("output_range")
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
        transforms = segment.get("video_transforms")
        if not isinstance(transforms, list):
            continue
        for effect in transforms:
            if not isinstance(effect, dict):
                continue
            name = str(effect.get("name", "")).lower()
            category = None
            if name in {"fade", "fade-in", "fade-out", "fade-to-black"}:
                category = "black"
            elif name in {"freeze", "freeze-frame"}:
                category = "freeze"
            if category is None:
                continue
            explicit = _range(effect.get("time_range"))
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
        }
        for setting, raw_value in _PERCENT_SETTING.findall(match.group("settings")):
            cue[f"{setting}_percent"] = float(raw_value)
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
        for field in ("position_percent", "line_percent"):
            if field not in cue:
                continue
            value = float(cue[field])
            if not safe_margin_percent <= value <= 100.0 - safe_margin_percent:
                errors.append(
                    _subtitle_error(
                        "unsafe-margin",
                        f"caption {field} is outside the configured safe margin",
                        cue,
                    )
                )
    return errors


def _inspect_subtitles(spec: dict[str, object]) -> dict[str, object]:
    sources: list[str] = []
    cues: list[dict[str, object]] = []
    parse_errors: list[dict[str, object]] = []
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
        parse_errors.extend(errors)
    errors = parse_errors + validate_subtitle_cues(
        cues,
        safe_margin_percent=QC_THRESHOLDS["subtitle_safe_margin_percent"],
    )
    return {"sources": sources, "cue_count": len(cues), "errors": errors}


def _finding(code: str, message: str, ranges: list[dict[str, float]] | None = None) -> dict[str, object]:
    return {"code": code, "message": message, "ranges": ranges or []}


def _findings(checks: dict[str, object]) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    if checks["decodable"] is not True:
        findings.append(_finding("decode-failed", "full decode did not reach EOF"))
    if abs(float(checks["duration_drift_seconds"])) > float(
        checks["duration_tolerance_seconds"]
    ):
        findings.append(_finding("duration-drift", "render duration drift exceeds tolerance"))
    if abs(float(checks["av_start_drift_seconds"])) > QC_THRESHOLDS[
        "av_start_drift_seconds"
    ]:
        findings.append(_finding("av-start-drift", "audio/video starts differ by more than 50 ms"))
    loudness = float(checks["integrated_lufs"])
    if not QC_THRESHOLDS["integrated_lufs_min"] <= loudness <= QC_THRESHOLDS[
        "integrated_lufs_max"
    ]:
        findings.append(_finding("integrated-loudness", "integrated loudness is outside the web range"))
    if float(checks["true_peak_dbtp"]) > QC_THRESHOLDS["true_peak_dbtp_max"]:
        findings.append(_finding("true-peak", "true peak exceeds -1.0 dBTP"))
    black = checks["unexpected_black_intervals"]
    if float(checks["unexpected_black_seconds"]) > QC_THRESHOLDS[
        "unexpected_black_seconds_max"
    ]:
        findings.append(_finding("unexpected-black", "unexpected black interval exceeds 250 ms", black))
    freezes = checks["unexpected_freeze_intervals"]
    if float(checks["unexpected_freeze_seconds"]) > QC_THRESHOLDS[
        "unexpected_freeze_seconds_max"
    ]:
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
    lines = [
        "# QC Report",
        "",
        f"Status: **{str(report['status']).upper()}**",
        "",
        f"Render: `{report['render']['path']}`",
        f"Duration drift: {checks['duration_drift_seconds']:.6f} s",
        f"A/V start drift: {checks['av_start_drift_seconds']:.6f} s",
        f"Integrated loudness: {checks['integrated_lufs']:.2f} LUFS",
        f"True peak: {checks['true_peak_dbtp']:.2f} dBTP",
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
    render_hash: str,
    profile_hash: str,
) -> dict[str, object] | None:
    report_path = project_dir / "qc" / "qc-report.json"
    summary_path = project_dir / "qc" / "qc-report.md"
    try:
        if not stage_is_current(project_dir, "qc", inputs):
            return None
        if summary_path.stat().st_size <= 0:
            return None
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            return None
        Draft202012Validator(_schema()).validate(report)
        if report["render"]["sha256"] != render_hash:
            return None
        if report["profile"]["sha256"] != profile_hash:
            return None
        expected_status = "passed" if qc_passes(report) else "failed"
        if report["status"] != expected_status:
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
        approved = json.loads(
            (project_dir / "timeline" / "proposal-approved.json").read_text(
                encoding="utf-8"
            )
        )
        spec = json.loads(
            (project_dir / "timeline" / "render-spec.json").read_text(
                encoding="utf-8"
            )
        )
        if not isinstance(approved, dict) or approved.get("status") != "approved":
            raise QCExecutionError("QC requires an approved proposal")
        if approved.get("approval_sha256") != proposal_sha256(approved):
            raise QCExecutionError("approved proposal hash does not match")
        if not isinstance(spec, dict) or spec.get("proposal_sha256") != approved.get(
            "approval_sha256"
        ):
            raise QCExecutionError("render spec is not bound to the approved proposal")
    except QCExecutionError:
        raise
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise QCExecutionError(f"QC project inputs could not be parsed: {exc}") from exc

    render_hash = file_sha256(render_path)
    allowed = _declared_effect_ranges(spec)
    profile_hash = _canonical_hash(
        {"profile": QC_PROFILE, "declared_effect_ranges": allowed}
    )
    inputs = {"render:sha256": render_hash, "qc:profile": profile_hash}
    cached = _valid_cached_report(
        project_dir, inputs, render_hash, profile_hash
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
        integrated = loudness.get("input_i")
        true_peak = loudness.get("input_tp")
        if not (_finite_number(integrated) and _finite_number(true_peak)):
            raise ValueError("loudnorm JSON lacks finite input_i/input_tp")
        black = parse_blackdetect(visual_black.stderr)
        freezes = parse_freezedetect(visual_freeze.stderr)
        if "black_start" in visual_black.stderr and not black:
            raise ValueError("blackdetect log contains an incomplete interval")
        if "freeze_start" in visual_freeze.stderr and not freezes:
            raise ValueError("freezedetect log contains an incomplete interval")
    except (TypeError, ValueError, OverflowError) as exc:
        raise QCExecutionError(f"FFmpeg QC output parse crashed: {exc}") from exc

    unexpected_black = _unexpected_ranges(black, allowed["black"])
    unexpected_freezes = _unexpected_ranges(freezes, allowed["freeze"])
    subtitles = _inspect_subtitles(spec)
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
        "integrated_lufs": float(integrated),
        "true_peak_dbtp": float(true_peak),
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
    write_json(report_path, report)
    _write_text(summary_path, _markdown(report))
    write_stage(
        project_dir,
        "qc",
        inputs,
        {"report": str(report_path), "summary": str(summary_path)},
    )
    return report
