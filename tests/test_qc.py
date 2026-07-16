from __future__ import annotations

from importlib import resources
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from pve.proposal import proposal_sha256
from pve.tooling import ToolResult


def _qc_module():
    try:
        import pve.qc as qc
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"pve.qc is not implemented: {exc}")
    return qc


def _passing_report() -> dict[str, object]:
    return {
        "checks": {
            "decodable": True,
            "duration_drift_seconds": 0.100,
            "duration_tolerance_seconds": 0.100,
            "av_start_drift_seconds": 0.050,
            "integrated_lufs": -17.0,
            "true_peak_dbtp": -1.0,
            "unexpected_black_seconds": 0.250,
            "unexpected_freeze_seconds": 1.000,
            "subtitle_errors": [],
        }
    }


def test_qc_passes_accepts_every_inclusive_boundary():
    qc = _qc_module()

    assert qc.qc_passes(_passing_report()) is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("decodable", False),
        ("duration_drift_seconds", 0.100001),
        ("av_start_drift_seconds", 0.050001),
        ("integrated_lufs", -17.000001),
        ("integrated_lufs", -14.999999),
        ("true_peak_dbtp", -0.999999),
        ("unexpected_black_seconds", 0.250001),
        ("unexpected_freeze_seconds", 1.000001),
        ("subtitle_errors", [{"code": "overlap"}]),
    ],
)
def test_qc_passes_rejects_values_outside_each_threshold(field, value):
    qc = _qc_module()
    report = _passing_report()
    report["checks"][field] = value

    assert qc.qc_passes(report) is False


def test_qc_passes_is_false_for_malformed_or_nonfinite_measurements():
    qc = _qc_module()

    assert qc.qc_passes({}) is False
    report = _passing_report()
    report["checks"]["integrated_lufs"] = float("nan")
    assert qc.qc_passes(report) is False


def _write_qc_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "QC 项目"
    for name in ("timeline", "qc", "logs", "stages", "renders"):
        (project / name).mkdir(parents=True, exist_ok=True)
    approved = {
        "schema_version": "1.0",
        "status": "approved",
        "goal": "QC fixture",
        "platform": "web",
        "aspect_ratio": "16:9",
        "target_duration_seconds": 2.0,
        "segments": [],
        "audio": {},
        "captions": {},
        "color": {},
        "graphics": {},
        "exports": [],
        "cloud_operations": [],
        "approved_at": "2026-07-15T00:00:00+00:00",
    }
    approved["approval_sha256"] = proposal_sha256(approved)
    (project / "timeline" / "proposal-approved.json").write_text(
        json.dumps(approved), encoding="utf-8"
    )
    render = project / "renders" / "成品 final.mp4"
    render.write_bytes(b"render-v1")
    spec = {
        "schema_version": "1.0",
        "proposal_sha256": approved["approval_sha256"],
        "inspected_media_sha256": "b" * 64,
        "target": {
            "width": 1920,
            "height": 1080,
            "frame_rate": 25.0,
            "codec": "h264",
            "encoder": "libx264",
            "output_path": str(render),
        },
        "audio_mix": {"dialogue_gain_db": 0.0, "music": None},
        "segments": [
            {
                "source_id": "source-001",
                "source_url": "C:/素材/source.mp4",
                "source_range": {"start": 0.0, "duration": 2.0},
                "output_range": {"start": 0.0, "duration": 2.0},
                "transition": None,
                "video_transforms": [],
                "audio_gain": 0.0,
                "caption_source": None,
            }
        ],
    }
    (project / "timeline" / "render-spec.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )
    return project, render


def _probe_json(*, duration: float = 2.0) -> str:
    return json.dumps(
        {
            "format": {"duration": str(duration)},
            "streams": [
                {
                    "codec_type": "video",
                    "start_time": "0.000",
                    "avg_frame_rate": "25/1",
                    "r_frame_rate": "25/1",
                },
                {"codec_type": "audio", "start_time": "0.050"},
            ],
        }
    )


def _loudness_json(*, integrated: float = -16.0, peak: float = -1.5) -> str:
    return json.dumps(
        {
            "input_i": str(integrated),
            "input_tp": str(peak),
            "input_lra": "3.0",
            "input_thresh": "-26.0",
            "output_i": str(integrated),
            "output_tp": str(peak),
            "output_lra": "3.0",
            "output_thresh": "-26.0",
            "normalization_type": "linear",
            "target_offset": "0.0",
        }
    )


def _successful_runner(calls: list[list[str]]):
    def runner(args: list[str]) -> ToolResult:
        calls.append(args)
        if args[0] == "ffprobe":
            return ToolResult(tuple(args), 0, _probe_json(), "probe raw")
        joined = " ".join(args)
        if "loudnorm=" in joined:
            return ToolResult(tuple(args), 0, "", _loudness_json())
        if "blackdetect=" in joined:
            return ToolResult(tuple(args), 0, "", "black_start:0 black_end:0.25 black_duration:0.25")
        if "freezedetect=" in joined:
            return ToolResult(
                tuple(args),
                0,
                "",
                "lavfi.freezedetect.freeze_start: 0\n"
                "lavfi.freezedetect.freeze_duration: 1\n"
                "lavfi.freezedetect.freeze_end: 1",
            )
        return ToolResult(tuple(args), 0, "decode stdout", "decode stderr")

    return runner


def test_qc_render_runs_complete_tools_writes_schema_valid_reports_logs_and_stage(
    tmp_path: Path,
):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    calls: list[list[str]] = []

    report = qc.qc_render(project, render, runner=_successful_runner(calls))

    assert report["status"] == "passed"
    assert qc.qc_passes(report) is True
    assert len(calls) == 5
    assert all(isinstance(call, list) for call in calls)
    assert all(str(render.resolve()) in call for call in calls)
    decode = next(call for call in calls if "-xerror" in call)
    assert decode[-3:] == ["null", "-"] or decode[-2:] == ["null", "-"]
    assert {call[0] for call in calls} == {"ffmpeg", "ffprobe"}

    json_path = project / "qc" / "qc-report.json"
    markdown_path = project / "qc" / "qc-report.md"
    saved = json.loads(json_path.read_text(encoding="utf-8"))
    schema = json.loads(
        resources.files("pve")
        .joinpath("schemas", "qc.schema.json")
        .read_text(encoding="utf-8")
    )
    Draft202012Validator(schema).validate(saved)
    assert markdown_path.read_text(encoding="utf-8").startswith("# QC Report")
    assert (project / "logs" / "qc-probe-stdout.txt").read_text("utf-8") == _probe_json()
    assert (project / "logs" / "qc-decode-stderr.txt").read_text("utf-8") == "decode stderr"
    stage = json.loads((project / "stages" / "qc.json").read_text("utf-8"))
    assert set(stage["inputs"]) == {"render:sha256", "qc:profile"}
    assert set(stage["outputs"]) == {"report", "summary"}


def test_qc_render_reuses_only_valid_reports_with_same_render_and_profile(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    calls: list[list[str]] = []
    first = qc.qc_render(project, render, runner=_successful_runner(calls))

    def no_tools(_args):
        pytest.fail("valid QC cache executed a tool")

    second = qc.qc_render(project, render, runner=no_tools)
    assert second == first

    (project / "qc" / "qc-report.json").write_text("{broken", encoding="utf-8")
    rerun_calls: list[list[str]] = []
    qc.qc_render(project, render, runner=_successful_runner(rerun_calls))
    assert len(rerun_calls) == 5

    render.write_bytes(b"render-v2")
    changed_calls: list[list[str]] = []
    qc.qc_render(project, render, runner=_successful_runner(changed_calls))
    assert len(changed_calls) == 5


def test_explicit_effect_declarations_are_part_of_the_qc_profile_hash(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    first_calls: list[list[str]] = []
    first = qc.qc_render(project, render, runner=_successful_runner(first_calls))
    spec_path = project / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["segments"][0]["video_transforms"] = [
        {"name": "fade", "time_range": {"start": 0.0, "duration": 0.25}}
    ]
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    changed_calls: list[list[str]] = []

    second = qc.qc_render(project, render, runner=_successful_runner(changed_calls))

    assert len(changed_calls) == 5
    assert second["profile"]["sha256"] != first["profile"]["sha256"]


def test_tool_spawn_or_probe_parse_crash_writes_no_completed_report_or_stage(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)

    def spawn_crash(_args):
        raise OSError("spawn exploded")

    with pytest.raises(qc.QCExecutionError, match="spawn exploded"):
        qc.qc_render(project, render, runner=spawn_crash)
    assert not (project / "qc" / "qc-report.json").exists()


def test_malformed_detector_event_is_a_parse_crash_not_an_empty_pass(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    successful = _successful_runner([])

    def runner(args):
        result = successful(args)
        if "blackdetect=" in " ".join(args):
            return ToolResult(tuple(args), 0, "", "black_start:0 missing end")
        return result

    with pytest.raises(qc.QCExecutionError, match="parse crashed"):
        qc.qc_render(project, render, runner=runner)
    assert not (project / "qc" / "qc-report.json").exists()
    assert not (project / "stages" / "qc.json").exists()

    def invalid_probe(args):
        if args[0] == "ffprobe":
            return ToolResult(tuple(args), 0, "not json", "")
        return ToolResult(tuple(args), 0, "", "")

    with pytest.raises(qc.QCExecutionError, match="ffprobe"):
        qc.qc_render(project, render, runner=invalid_probe)
    assert not (project / "qc" / "qc-report.json").exists()


def test_completed_decode_failure_is_a_failed_report_not_an_execution_crash(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    calls: list[list[str]] = []
    successful = _successful_runner(calls)

    def runner(args):
        result = successful(args)
        if "-xerror" in args:
            return ToolResult(tuple(args), 1, "", "corrupt packet at 00:00:01")
        return result

    report = qc.qc_render(project, render, runner=runner)

    assert report["status"] == "failed"
    assert report["checks"]["decodable"] is False
    assert report["findings"][0]["code"] == "decode-failed"
    assert (project / "qc" / "qc-report.json").exists()


def test_declared_effect_ranges_are_subtracted_exactly_without_broad_tolerance():
    qc = _qc_module()
    detected = [{"start": 0.0, "end": 0.6, "duration": 0.6}]

    assert qc._unexpected_ranges(detected, [{"start": 0.0, "end": 0.6}]) == []
    assert qc._unexpected_ranges(detected, [{"start": 0.0, "end": 0.3}]) == [
        {"start": 0.3, "end": 0.6, "duration": 0.3}
    ]


def test_only_matching_declared_fade_and_freeze_effects_exempt_findings(tmp_path: Path):
    qc = _qc_module()
    project, _render = _write_qc_project(tmp_path)
    spec_path = project / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["segments"][0]["video_transforms"] = [
        {"name": "fade", "time_range": {"start": 0.0, "duration": 0.4}},
        {"name": "freeze-frame", "time_range": {"start": 1.0, "duration": 0.5}},
    ]

    allowed = qc._declared_effect_ranges(spec)

    assert allowed == {
        "black": [{"start": 0.0, "end": 0.4}],
        "freeze": [{"start": 1.0, "end": 1.5}],
    }


def test_caption_validation_reports_cue_identity_and_affected_time_ranges():
    qc = _qc_module()
    cues = [
        {
            "id": "1",
            "track": "captions-en",
            "start": 1.0,
            "end": 2.0,
            "text": "line 1\nline 2\nline 3",
            "position_percent": 2.0,
        },
        {
            "id": "2",
            "track": "captions-en",
            "start": 1.5,
            "end": 1.5,
            "text": "overlap",
        },
    ]

    errors = qc.validate_subtitle_cues(cues, safe_margin_percent=5.0)

    assert {error["code"] for error in errors} == {
        "non-positive-duration",
        "overlap",
        "too-many-lines",
        "unsafe-margin",
    }
    assert all("cue_id" in error and "range" in error for error in errors)


def test_no_caption_sources_produce_a_deterministic_empty_caption_result(tmp_path: Path):
    qc = _qc_module()
    project, _render = _write_qc_project(tmp_path)
    spec = json.loads((project / "timeline" / "render-spec.json").read_text("utf-8"))

    assert qc._inspect_subtitles(spec) == {
        "sources": [],
        "cue_count": 0,
        "errors": [],
    }


def test_separate_subtitle_sources_are_checked_on_the_same_output_track(tmp_path: Path):
    qc = _qc_module()
    first = tmp_path / "first.srt"
    second = tmp_path / "second.srt"
    first.write_text("1\n00:00:00,000 --> 00:00:01,000\nFirst\n", encoding="utf-8")
    second.write_text("1\n00:00:00,500 --> 00:00:01,500\nSecond\n", encoding="utf-8")
    spec = {
        "segments": [
            {
                "output_range": {"start": 0.0, "duration": 2.0},
                "caption_source": str(first),
            },
            {
                "output_range": {"start": 0.0, "duration": 2.0},
                "caption_source": str(second),
            },
        ]
    }

    result = qc._inspect_subtitles(spec)

    overlap = next(error for error in result["errors"] if error["code"] == "overlap")
    assert overlap["track"] == "captions"
    assert overlap["range"] == {"start": 0.5, "end": 1.5}


def test_cli_qc_returns_zero_three_or_two_for_pass_fail_or_crash(
    tmp_path: Path, capsys, monkeypatch
):
    from pve.cli import main

    project = tmp_path / "project"
    render = tmp_path / "render.mp4"
    passing = _passing_report()
    monkeypatch.setattr("pve.cli.qc_render", lambda *_args: passing)
    assert main(["qc", str(project), str(render)]) == 0

    failing = _passing_report()
    failing["checks"]["true_peak_dbtp"] = -0.5
    monkeypatch.setattr("pve.cli.qc_render", lambda *_args: failing)
    assert main(["qc", str(project), str(render)]) == 3

    def crash(*_args):
        raise OSError("ffprobe spawn failed")

    monkeypatch.setattr("pve.cli.qc_render", crash)
    assert main(["qc", str(project), str(render)]) == 2
    assert "qc failed: ffprobe spawn failed" in capsys.readouterr().err


def test_qc_schema_is_packaged():
    schema_resource = resources.files("pve").joinpath("schemas", "qc.schema.json")

    assert schema_resource.is_file()
    Draft202012Validator.check_schema(json.loads(schema_resource.read_text("utf-8")))
