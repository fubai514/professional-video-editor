"""Build deterministic FFmpeg graphs and render approved timelines safely."""

from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from .atomic import stage_is_current, write_json, write_stage
from .models import ProjectManifest
from .proposal import require_approved
from .timeline import _validate_render_spec
from .tooling import ToolResult, run_tool


LOUDNORM_TARGET = "I=-16:LRA=11:TP=-1.5"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _number(value: object) -> str:
    number = float(value)
    return f"{number:.12g}"


def _frame_rate(value: object) -> str:
    fraction = Fraction(str(value)).limit_denominator(100_000)
    return (
        str(fraction.numerator)
        if fraction.denominator == 1
        else f"{fraction.numerator}/{fraction.denominator}"
    )


def _filter_escape(value: str) -> str:
    """Escape a filename for FFmpeg filter data, never for a command shell."""
    escaped = value.replace("\\", "\\\\")
    for character in (":", "'", "[", "]", ",", ";"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped


def _loudnorm_filter(spec: dict[str, object]) -> str:
    measurements = spec.get("_loudnorm_measurements")
    if isinstance(measurements, dict):
        return (
            f"loudnorm={LOUDNORM_TARGET}"
            f":measured_I={measurements['input_i']}"
            f":measured_TP={measurements['input_tp']}"
            f":measured_LRA={measurements['input_lra']}"
            f":measured_thresh={measurements['input_thresh']}"
            f":offset={measurements['target_offset']}:linear=true"
        )
    return f"loudnorm={LOUDNORM_TARGET}:print_format=json"


def _append_segment_filters(
    graph: list[str],
    segment: dict[str, object],
    input_index: int,
    segment_index: int,
    target: dict[str, object],
) -> tuple[str, str]:
    source_range = segment["source_range"]
    start = _number(source_range["start"])
    duration = _number(source_range["duration"])
    width = int(target["width"])
    height = int(target["height"])
    rate = _frame_rate(target["frame_rate"])

    video_filters = [
        f"trim=start={start}:duration={duration}",
        "setpts=PTS-STARTPTS",
    ]
    transforms = segment.get("video_transforms", [])
    for transform in transforms:
        if isinstance(transform, dict) and transform.get("name") == "scale":
            video_filters.append(
                f"scale={int(transform['width'])}:{int(transform['height'])}"
            )
    video_filters.extend(
        [
            f"fps={rate}",
            f"scale={width}:{height}:force_original_aspect_ratio=decrease",
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2",
            "setsar=1",
            "format=yuv420p",
        ]
    )
    video_filters.append("settb=AVTB")
    video_label = f"v{segment_index}"
    timed_effects = [
        item
        for item in transforms
        if isinstance(item, dict)
        and item.get("name")
        in {"fade-in", "fade-out", "fade-to-black", "freeze-frame"}
    ]
    caption = segment.get("caption_source")
    if not timed_effects:
        if isinstance(caption, str) and caption:
            video_filters.append(f"subtitles=filename={_filter_escape(caption)}")
        graph.append(f"[{input_index}:v]{','.join(video_filters)}[{video_label}]")
    else:
        current = f"{video_label}base"
        graph.append(f"[{input_index}:v]{','.join(video_filters)}[{current}]")
        freeze_index = 0
        effect_index = 0
        clip_duration = float(source_range["duration"])
        frame_rate = float(target["frame_rate"])
        for effect in timed_effects:
            name = str(effect["name"])
            if name == "freeze-frame":
                time_range = effect["time_range"]
                start_seconds = float(time_range["start"])
                freeze_duration = float(time_range["duration"])
                first_frame = int(round(start_seconds * frame_rate))
                last_frame = max(
                    first_frame,
                    math.ceil((start_seconds + freeze_duration) * frame_rate) - 1,
                )
                main = f"{video_label}freeze{freeze_index}main"
                reference = f"{video_label}freeze{freeze_index}ref"
                output = f"{video_label}freeze{freeze_index}"
                graph.append(f"[{current}]split=2[{main}][{reference}]")
                graph.append(
                    f"[{main}][{reference}]freezeframes="
                    f"first={first_frame}:last={last_frame}:replace={first_frame}"
                    f"[{output}]"
                )
                freeze_index += 1
            else:
                effect_duration = float(effect["duration"])
                fade_type = "in" if name == "fade-in" else "out"
                start_seconds = 0.0 if fade_type == "in" else clip_duration - effect_duration
                output = f"{video_label}effect{effect_index}"
                graph.append(
                    f"[{current}]fade=t={fade_type}:st={_number(start_seconds)}:"
                    f"d={_number(effect_duration)}[{output}]"
                )
                effect_index += 1
            current = output
        if isinstance(caption, str) and caption:
            graph.append(
                f"[{current}]subtitles=filename={_filter_escape(caption)}[{video_label}]"
            )
        else:
            graph.append(f"[{current}]null[{video_label}]")

    audio_label = _append_audio_filter(
        graph, segment, input_index, segment_index
    )
    return video_label, audio_label


def _append_audio_filter(
    graph: list[str],
    segment: dict[str, object],
    input_index: int,
    segment_index: int,
) -> str:
    source_range = segment["source_range"]
    start = _number(source_range["start"])
    duration = _number(source_range["duration"])
    gain = _number(segment.get("audio_gain", 0.0))
    audio_label = f"a{segment_index}"
    graph.append(
        f"[{input_index}:a]atrim=start={start}:duration={duration},"
        f"asetpts=PTS-STARTPTS,volume={gain}dB[{audio_label}]"
    )
    return audio_label


def _combine_segments(
    graph: list[str], segments: list[dict[str, object]]
) -> tuple[str, str]:
    video_label = "v0"
    audio_label = "a0"
    accumulated_duration = float(segments[0]["source_range"]["duration"])
    for index in range(1, len(segments)):
        transition = segments[index - 1].get("transition")
        next_video = f"v{index}"
        next_audio = f"a{index}"
        combined_video = f"vc{index}"
        combined_audio = f"ac{index}"
        next_duration = float(segments[index]["source_range"]["duration"])
        if isinstance(transition, dict):
            duration = float(transition["duration"])
            offset = accumulated_duration - duration
            graph.append(
                f"[{video_label}][{next_video}]"
                f"xfade=transition=fade:duration={_number(duration)}:"
                f"offset={_number(offset)}[{combined_video}]"
            )
            graph.append(
                f"[{audio_label}][{next_audio}]"
                f"acrossfade=d={_number(duration)}[{combined_audio}]"
            )
            accumulated_duration += next_duration - duration
        else:
            graph.append(
                f"[{video_label}][{next_video}]concat=n=2:v=1:a=0[{combined_video}]"
            )
            graph.append(
                f"[{audio_label}][{next_audio}]concat=n=2:v=0:a=1[{combined_audio}]"
            )
            accumulated_duration += next_duration
        video_label = combined_video
        audio_label = combined_audio
    return video_label, audio_label


def _combine_audio(
    graph: list[str], segments: list[dict[str, object]]
) -> str:
    audio_label = "a0"
    for index in range(1, len(segments)):
        transition = segments[index - 1].get("transition")
        combined_audio = f"ac{index}"
        if isinstance(transition, dict):
            graph.append(
                f"[{audio_label}][a{index}]"
                f"acrossfade=d={_number(transition['duration'])}[{combined_audio}]"
            )
        else:
            graph.append(
                f"[{audio_label}][a{index}]concat=n=2:v=0:a=1[{combined_audio}]"
            )
        audio_label = combined_audio
    return audio_label


def _output_duration(segments: list[dict[str, object]]) -> float:
    duration = float(segments[0]["source_range"]["duration"])
    for index in range(1, len(segments)):
        transition = segments[index - 1].get("transition")
        duration += float(segments[index]["source_range"]["duration"])
        if isinstance(transition, dict):
            duration -= float(transition["duration"])
    return duration


def _mix_audio(
    graph: list[str],
    dialogue_label: str,
    audio_mix: dict[str, object],
    input_indices: dict[str, int],
    output_duration: float,
) -> str:
    dialogue_gain = _number(audio_mix.get("dialogue_gain_db", 0.0))
    graph.append(f"[{dialogue_label}]volume={dialogue_gain}dB[dialogue]")
    music = audio_mix.get("music")
    if not isinstance(music, dict):
        return "dialogue"
    source = str(music["source_url"])
    source_in = _number(music["source_in"])
    music_gain = _number(music["gain_db"])
    graph.append(
        f"[{input_indices[source]}:a]"
        f"atrim=start={source_in}:duration={_number(output_duration)},"
        f"asetpts=PTS-STARTPTS,volume={music_gain}dB[music]"
    )
    graph.append(
        "[dialogue][music]amix=inputs=2:duration=first:normalize=0[mixed]"
    )
    return "mixed"


def build_render_args(spec: dict[str, object]) -> list[str]:
    """Return one deterministic, shell-free FFmpeg argument vector."""
    target = spec.get("target")
    segments_value = spec.get("segments")
    if not isinstance(target, dict) or not isinstance(segments_value, list):
        raise ValueError("render spec requires target and segments")
    segments = [item for item in segments_value if isinstance(item, dict)]
    if len(segments) != len(segments_value) or not segments:
        raise ValueError("render spec requires at least one valid segment")

    sources: list[str] = []
    for segment in segments:
        source = str(segment["source_url"])
        if source not in sources:
            sources.append(source)
    audio_mix = spec.get("audio_mix")
    if not isinstance(audio_mix, dict):
        audio_mix = {"dialogue_gain_db": 0.0, "music": None}
    music = audio_mix.get("music")
    looping_sources: set[str] = set()
    if isinstance(music, dict):
        music_source = str(music["source_url"])
        if music_source not in sources:
            sources.append(music_source)
        if music.get("loop") is True:
            looping_sources.add(music_source)
    input_indices = {source: index for index, source in enumerate(sources)}

    args = ["ffmpeg", "-hide_banner", "-nostdin", "-y"]
    for source in sources:
        if source in looping_sources:
            args.extend(["-stream_loop", "-1"])
        args.extend(["-i", source])

    graph: list[str] = []
    analysis_pass = spec.get("_analysis_pass") is True
    if analysis_pass:
        for index, segment in enumerate(segments):
            _append_audio_filter(
                graph,
                segment,
                input_indices[str(segment["source_url"])],
                index,
            )
        audio_label = _combine_audio(graph, segments)
    else:
        for index, segment in enumerate(segments):
            _append_segment_filters(
                graph,
                segment,
                input_indices[str(segment["source_url"])],
                index,
                target,
            )
        video_label, audio_label = _combine_segments(graph, segments)
        graph.append(f"[{video_label}]null[vout]")
    audio_label = _mix_audio(
        graph,
        audio_label,
        audio_mix,
        input_indices,
        _output_duration(segments),
    )
    if spec.get("_web_loudnorm", True):
        graph.append(f"[{audio_label}]{_loudnorm_filter(spec)}[aout]")
    else:
        graph.append(f"[{audio_label}]anull[aout]")

    args.extend(["-filter_complex", ";".join(graph)])
    if analysis_pass:
        args.extend(["-map", "[aout]", "-vn", "-f", "null", "-"])
        return args

    encoder = str(target.get("encoder", "libx264"))
    if encoder == "auto":
        encoder = str(spec.get("_detected_encoder", "libx264"))
    args.extend(
        [
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            encoder,
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            str(target["output_path"]),
        ]
    )
    return args


def _is_same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def _validate_paths(spec: dict[str, object], manifest: ProjectManifest) -> Path:
    target = spec["target"]
    output = Path(str(target["output_path"])).resolve()
    manifest_sources = {
        source.source_id: Path(source.path) for source in manifest.sources
    }
    audio_mix = spec.get("audio_mix")
    music = audio_mix.get("music") if isinstance(audio_mix, dict) else None
    if isinstance(music, dict):
        expected_music = manifest_sources.get(str(music["source_id"]))
        actual_music = Path(str(music["source_url"]))
        if expected_music is None or not _is_same_path(expected_music, actual_music):
            raise ValueError(
                "render spec music source is not bound to its manifest source_id"
            )
    sources = [Path(source.path) for source in manifest.sources]
    sources.extend(Path(str(item["source_url"])) for item in spec["segments"])
    if any(_is_same_path(output, source) for source in sources):
        raise ValueError("render output path must not equal a source path")
    return output


def _required_builds(manifest: ProjectManifest) -> tuple[str, str]:
    builds = []
    failures = []
    for name in ("ffmpeg", "ffprobe"):
        build = str(manifest.tool_versions.get(name, "pending"))
        if build == "pending" or re.match(
            rf"^{name} version 8\.1\.2(?!\d)", build
        ) is None:
            failures.append(f"{name}={build}")
        builds.append(build)
    if failures:
        raise RuntimeError(
            "render requires detected ffmpeg and ffprobe 8.1.2; "
            + ", ".join(failures)
        )
    return builds[0], builds[1]


def _write_pass_logs(project_dir: Path, number: int, result: ToolResult) -> None:
    write_json(project_dir / "logs" / f"render-pass{number}-args.json", list(result.args))
    stderr_path = project_dir / "logs" / f"render-pass{number}-stderr.txt"
    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.write_text(result.stderr, encoding="utf-8", newline="\n")


def _loudnorm_measurements(stderr: str) -> dict[str, str]:
    required = (
        "input_i",
        "input_tp",
        "input_lra",
        "input_thresh",
        "target_offset",
    )
    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []
    for match in re.finditer(r"\{", stderr):
        try:
            value, _end = decoder.raw_decode(stderr[match.start() :])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            candidates.append(value)
    for value in reversed(candidates):
        if all(key in value for key in required):
            return {key: str(value[key]) for key in required}
    raise RuntimeError("FFmpeg loudnorm analysis did not return complete measurements")


def _detect_encoder() -> str:
    result = run_tool(["ffmpeg", "-hide_banner", "-encoders"])
    if result.returncode == 0 and re.search(r"\bh264_nvenc\b", result.stdout):
        smoke = run_tool(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=64x64:d=0.04",
                "-frames:v",
                "1",
                "-an",
                "-c:v",
                "h264_nvenc",
                "-f",
                "null",
                "-",
            ]
        )
        if smoke.returncode == 0:
            return "h264_nvenc"
    return "libx264"


def _run_checked(project_dir: Path, number: int, args: list[str]) -> ToolResult:
    result = run_tool(args)
    _write_pass_logs(project_dir, number, result)
    if result.returncode != 0:
        detail = result.stderr.strip() or "ffmpeg exited without an error message"
        raise RuntimeError(f"render pass {number} failed: {detail}")
    return result


def _is_nonzero_regular_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def render_project(project_dir: Path, dry_run: bool = False) -> Path | list[str]:
    """Render a valid spec bound to an intact approved proposal."""
    project_dir = project_dir.resolve()
    approved = require_approved(project_dir)
    spec_path = project_dir / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError("render spec root must be an object")
    _validate_render_spec(spec)
    if spec["proposal_sha256"] != approved["approval_sha256"]:
        raise ValueError("render spec proposal hash does not match approved proposal")
    manifest = ProjectManifest.from_dict(
        json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))
    )
    output = _validate_paths(spec, manifest)

    prepared = deepcopy(spec)
    prepared["_web_loudnorm"] = approved.get("platform") == "web"
    if dry_run:
        return build_render_args(prepared)

    ffmpeg_build, _ffprobe_build = _required_builds(manifest)
    inputs = {
        "render_spec": file_sha256(spec_path),
        "proposal:approved": str(approved["approval_sha256"]),
        "tool:ffmpeg": ffmpeg_build,
    }
    if stage_is_current(project_dir, "render", inputs) and _is_nonzero_regular_file(
        output
    ):
        return output
    (project_dir / "stages" / "render.json").unlink(missing_ok=True)

    target = prepared["target"]
    if target.get("encoder") == "auto":
        prepared["_detected_encoder"] = _detect_encoder()

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        if prepared["_web_loudnorm"]:
            analysis_spec = deepcopy(prepared)
            analysis_spec["_analysis_pass"] = True
            analysis_result = _run_checked(
                project_dir, 1, build_render_args(analysis_spec)
            )
            prepared["_loudnorm_measurements"] = _loudnorm_measurements(
                analysis_result.stderr
            )

        fd, temporary_name = tempfile.mkstemp(
            dir=output.parent,
            prefix=f".{output.stem}.",
            suffix=f".tmp{output.suffix}",
        )
        os.close(fd)
        temporary = Path(temporary_name)
        prepared["target"]["output_path"] = str(temporary)
        pass_number = 2 if prepared["_web_loudnorm"] else 1
        _run_checked(project_dir, pass_number, build_render_args(prepared))
        if not temporary.exists() or temporary.stat().st_size <= 0:
            raise RuntimeError(
                f"render produced no nonzero output: {temporary}"
            )
        os.replace(temporary, output)
        temporary = None
        write_stage(
            project_dir,
            "render",
            inputs,
            {"render": str(output)},
        )
        return output
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
