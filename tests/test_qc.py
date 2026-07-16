from __future__ import annotations

from importlib import resources
import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from pve.models import MediaSource, ProjectManifest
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
    source = project / "source.mp4"
    source.write_bytes(b"immutable source")
    manifest = ProjectManifest(
        schema_version="1.0",
        project_id="00000000-0000-0000-0000-000000000009",
        created_at="2026-07-15T00:00:00+00:00",
        sources=(MediaSource("source-001", str(source), "0" * 64),),
        tool_versions={"ffmpeg": "pending", "ffprobe": "pending"},
    )
    (project / "analysis").mkdir()
    (project / "manifest.json").write_text(
        json.dumps(manifest.to_dict()), encoding="utf-8"
    )
    (project / "analysis" / "media.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "sources": [
                    {
                        "source_id": "source-001",
                        "probe": {"duration_seconds": 10.0},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    approved = {
        "schema_version": "1.0",
        "status": "approved",
        "goal": "QC fixture",
        "platform": "web",
        "aspect_ratio": "16:9",
        "target_duration_seconds": 2.0,
        "segments": [
            {
                "source_id": "source-001",
                "source_in": 0.0,
                "source_out": 2.0,
                "track": "V1",
                "destination_order": 0,
                "reason": "QC fixture",
            }
        ],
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
                "source_url": str(source),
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
    _sync_render_stage(project, render)
    return project, render


def _sync_render_stage(project: Path, render: Path) -> None:
    spec_path = project / "timeline" / "render-spec.json"
    approved = json.loads(
        (project / "timeline" / "proposal-approved.json").read_text("utf-8")
    )
    stage = {
        "schema_version": "1.0",
        "stage": "render",
        "inputs": {
            "render_spec": hashlib.sha256(spec_path.read_bytes()).hexdigest(),
            "proposal:approved": approved["approval_sha256"],
            "tool:ffmpeg": "ffmpeg version 8.1.2 full build",
        },
        "outputs": {"render": str(render.resolve())},
    }
    (project / "stages" / "render.json").write_text(
        json.dumps(stage), encoding="utf-8"
    )


def _set_approved_transforms(
    project: Path, transforms: list[dict[str, object]]
) -> tuple[dict[str, object], dict[str, object]]:
    approved_path = project / "timeline" / "proposal-approved.json"
    spec_path = project / "timeline" / "render-spec.json"
    approved = json.loads(approved_path.read_text("utf-8"))
    approved["segments"][0]["video_transforms"] = transforms
    approved["approval_sha256"] = proposal_sha256(approved)
    approved_path.write_text(json.dumps(approved), encoding="utf-8")
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["proposal_sha256"] = approved["approval_sha256"]
    spec["segments"][0]["video_transforms"] = transforms
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    render = Path(spec["target"]["output_path"])
    _sync_render_stage(project, render)
    return approved, spec


def _set_approved_caption(project: Path, caption: Path) -> None:
    approved_path = project / "timeline" / "proposal-approved.json"
    spec_path = project / "timeline" / "render-spec.json"
    approved = json.loads(approved_path.read_text("utf-8"))
    approved["segments"][0]["caption_source"] = str(caption)
    approved["approval_sha256"] = proposal_sha256(approved)
    approved_path.write_text(json.dumps(approved), encoding="utf-8")
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["proposal_sha256"] = approved["approval_sha256"]
    spec["segments"][0]["caption_source"] = str(caption)
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    _sync_render_stage(project, Path(spec["target"]["output_path"]))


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
    assert set(stage) == {
        "schema_version",
        "stage",
        "inputs",
        "outputs",
        "output_hashes",
    }
    assert stage["output_hashes"] == {
        "report": qc.file_sha256(json_path),
        "summary": qc.file_sha256(markdown_path),
    }
    assert saved["measurements"]["integrated_lufs"] == saved["checks"][
        "integrated_lufs"
    ]
    assert saved["measurements"]["true_peak_dbtp"] == saved["checks"][
        "true_peak_dbtp"
    ]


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


@pytest.mark.parametrize(
    "tampering",
    [
        "seconds",
        "status",
        "findings",
        "nan",
        "markdown",
        "empty-markdown",
        "stage-empty-outputs",
        "stage-wrong-paths",
        "stage-extra-field",
        "stage-output-hash",
    ],
)
def test_qc_cache_rejects_cross_inconsistent_or_stale_artifacts(
    tmp_path: Path, tampering: str
):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    qc.qc_render(project, render, runner=_successful_runner([]))
    report_path = project / "qc" / "qc-report.json"
    markdown_path = project / "qc" / "qc-report.md"
    stage_path = project / "stages" / "qc.json"
    report = json.loads(report_path.read_text("utf-8"))
    stage = json.loads(stage_path.read_text("utf-8"))
    if tampering == "seconds":
        report["checks"]["unexpected_black_seconds"] = 0.0
        report_path.write_text(json.dumps(report), encoding="utf-8")
        stage["output_hashes"]["report"] = qc.file_sha256(report_path)
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering == "status":
        report["status"] = "failed"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        stage["output_hashes"]["report"] = qc.file_sha256(report_path)
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering == "findings":
        report["findings"] = [
            {"code": "invented", "message": "stale", "ranges": []}
        ]
        report_path.write_text(json.dumps(report), encoding="utf-8")
        stage["output_hashes"]["report"] = qc.file_sha256(report_path)
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering == "nan":
        raw = report_path.read_text("utf-8").replace(
            '"duration_drift_seconds": 0.0',
            '"duration_drift_seconds": NaN',
        )
        report_path.write_text(raw, encoding="utf-8")
        stage["output_hashes"]["report"] = qc.file_sha256(report_path)
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering in {"markdown", "empty-markdown"}:
        markdown_path.write_text(
            "stale markdown" if tampering == "markdown" else "", encoding="utf-8"
        )
        stage["output_hashes"]["summary"] = qc.file_sha256(markdown_path)
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering == "stage-empty-outputs":
        stage["outputs"] = {}
        stage["output_hashes"] = {}
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering == "stage-wrong-paths":
        stage["outputs"] = {
            "report": str(project / "manifest.json"),
            "summary": str(project / "manifest.json"),
        }
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering == "stage-extra-field":
        stage["unexpected"] = True
        stage_path.write_text(json.dumps(stage), encoding="utf-8")
    elif tampering == "stage-output-hash":
        stage["output_hashes"]["report"] = "0" * 64
        stage_path.write_text(json.dumps(stage), encoding="utf-8")

    calls: list[list[str]] = []
    restored = qc.qc_render(project, render, runner=_successful_runner(calls))

    assert len(calls) == 5
    assert restored["status"] == "passed"
    assert restored["findings"] == []
    assert restored["checks"]["unexpected_black_seconds"] == 0.25


def test_explicit_effect_declarations_are_part_of_the_qc_profile_hash(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    first_calls: list[list[str]] = []
    first = qc.qc_render(project, render, runner=_successful_runner(first_calls))
    _set_approved_transforms(project, [{"name": "fade-in", "duration": 0.25}])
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


@pytest.mark.parametrize("detector", ["blackdetect", "freezedetect"])
def test_complete_interval_followed_by_partial_detector_event_is_a_parse_crash(
    tmp_path: Path, detector: str
):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    successful = _successful_runner([])

    def runner(args):
        result = successful(args)
        joined = " ".join(args)
        if detector == "blackdetect" and "blackdetect=" in joined:
            return ToolResult(
                tuple(args),
                0,
                "",
                "black_start:0 black_end:0.25 black_duration:0.25\nblack_start:1",
            )
        if detector == "freezedetect" and "freezedetect=" in joined:
            return ToolResult(
                tuple(args),
                0,
                "",
                "lavfi.freezedetect.freeze_start: 0\n"
                "lavfi.freezedetect.freeze_duration: 1\n"
                "lavfi.freezedetect.freeze_end: 1\n"
                "lavfi.freezedetect.freeze_start: 2",
            )
        return result

    with pytest.raises(qc.QCExecutionError, match="incomplete interval"):
        qc.qc_render(project, render, runner=runner)


def test_ffprobe_falls_back_to_valid_real_rate_when_average_is_zero_over_zero():
    qc = _qc_module()
    payload = json.loads(_probe_json())
    payload["streams"][0]["avg_frame_rate"] = "0/0"
    payload["streams"][0]["r_frame_rate"] = "30000/1001"

    parsed = qc._parse_probe(json.dumps(payload))

    assert parsed["frame_rate"] == pytest.approx(30000 / 1001)


def test_silent_loudnorm_negative_infinity_is_a_completed_failed_qc(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    successful = _successful_runner([])

    def runner(args):
        result = successful(args)
        if "loudnorm=" in " ".join(args):
            return ToolResult(
                tuple(args),
                0,
                "",
                _loudness_json(integrated=float("-inf"), peak=float("-inf")),
            )
        return result

    report = qc.qc_render(project, render, runner=runner)

    assert report["status"] == "failed"
    assert report["checks"]["integrated_lufs"] is None
    assert report["checks"]["true_peak_dbtp"] is None
    assert qc.qc_passes(report) is False
    assert "unavailable" in (project / "qc" / "qc-report.md").read_text("utf-8")
    assert "Infinity" not in (project / "qc" / "qc-report.json").read_text("utf-8")


def test_float_artifacts_at_inclusive_thresholds_do_not_fail_qc():
    qc = _qc_module()
    report = _passing_report()
    report["checks"].update(
        {
            "duration_drift_seconds": 2.1 - 2.0,
            "duration_tolerance_seconds": 0.1,
            "av_start_drift_seconds": 0.05000000000000001,
            "unexpected_black_seconds": 0.25000000000000006,
            "unexpected_freeze_seconds": 1.0000000000000002,
        }
    )

    assert qc.qc_passes(report) is True
    report["checks"]["unexpected_black_seconds"] = 0.2500001
    assert qc.qc_passes(report) is False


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
    transforms = [
        {"name": "fade-in", "duration": 0.4},
        {"name": "freeze-frame", "time_range": {"start": 1.0, "duration": 0.5}},
    ]
    approved, spec = _set_approved_transforms(project, transforms)

    allowed = qc._declared_effect_ranges(approved, spec)

    assert allowed == {
        "black": [{"start": 0.0, "end": 0.4}],
        "freeze": [{"start": 1.0, "end": 1.5}],
    }


def test_spec_only_effect_tampering_is_rejected_before_tools_run(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    spec_path = project / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["segments"][0]["video_transforms"] = [
        {"name": "fade-in", "duration": 0.5}
    ]
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    with pytest.raises(qc.QCExecutionError, match="approved proposal"):
        qc.qc_render(
            project,
            render,
            runner=lambda _args: pytest.fail("tampered spec ran tools"),
        )


def test_output_range_tampering_is_rejected_before_any_qc_tool(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    spec_path = project / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["segments"][0]["output_range"]["start"] = 0.25
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    _sync_render_stage(project, render)

    with pytest.raises(qc.QCExecutionError, match="approved proposal"):
        qc.qc_render(
            project,
            render,
            runner=lambda _args: pytest.fail("tampered output mapping ran tools"),
        )


def test_segment_source_url_must_match_manifest_before_any_qc_tool(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    spec_path = project / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["segments"][0]["source_url"] = str(project / "wrong source.mp4")
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    _sync_render_stage(project, render)

    with pytest.raises(qc.QCExecutionError, match="manifest source"):
        qc.qc_render(
            project,
            render,
            runner=lambda _args: pytest.fail("unbound source ran QC tools"),
        )


def test_segment_source_url_accepts_resolved_manifest_unicode_space_path(
    tmp_path: Path,
):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    source = project / "素材 片段 source.mp4"
    source.write_bytes(b"immutable unicode source")
    manifest_path = project / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["sources"][0]["path"] = str(source)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    spec_path = project / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text("utf-8"))
    spec["segments"][0]["source_url"] = str(source.resolve())
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    _sync_render_stage(project, render)
    calls: list[list[str]] = []

    report = qc.qc_render(project, render, runner=_successful_runner(calls))

    assert report["status"] == "passed"
    assert len(calls) == 5


@pytest.mark.parametrize("tampering", ["spec-hash", "output-path"])
def test_render_stage_provenance_mismatch_is_rejected_before_tools(
    tmp_path: Path, tampering: str
):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    stage_path = project / "stages" / "render.json"
    stage = json.loads(stage_path.read_text("utf-8"))
    if tampering == "spec-hash":
        stage["inputs"]["render_spec"] = "0" * 64
    else:
        stage["outputs"]["render"] = str(project / "renders" / "other.mp4")
    stage_path.write_text(json.dumps(stage), encoding="utf-8")

    with pytest.raises(qc.QCExecutionError, match="render stage"):
        qc.qc_render(
            project,
            render,
            runner=lambda _args: pytest.fail("bad render provenance ran tools"),
        )


def test_freeze_time_range_is_segment_local_and_offsets_second_segment():
    qc = _qc_module()
    transform = {
        "name": "freeze-frame",
        "time_range": {"start": 0.5, "duration": 0.25},
    }
    approved = {
        "segments": [
            {
                "source_id": "one",
                "source_in": 0.0,
                "source_out": 2.0,
                "video_transforms": [],
            },
            {
                "source_id": "two",
                "source_in": 0.0,
                "source_out": 2.0,
                "video_transforms": [transform],
            },
        ]
    }
    spec = {
        "segments": [
            {
                "source_id": "one",
                "source_range": {"start": 0.0, "duration": 2.0},
                "output_range": {"start": 0.0, "duration": 2.0},
                "video_transforms": [],
            },
            {
                "source_id": "two",
                "source_range": {"start": 0.0, "duration": 2.0},
                "output_range": {"start": 2.0, "duration": 2.0},
                "video_transforms": [transform],
            },
        ]
    }

    assert qc._declared_effect_ranges(approved, spec)["freeze"] == [
        {"start": 2.5, "end": 2.75}
    ]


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
    }
    assert all("cue_id" in error and "range" in error for error in errors)


def test_caption_anchor_is_not_used_as_a_safe_box_heuristic():
    qc = _qc_module()
    cue = {
        "id": "box-1",
        "track": "captions",
        "start": 1.0,
        "end": 2.0,
        "text": "wide caption",
        "position_percent": 5.0,
        "size_percent": 20.0,
        "align": "center",
        "line_percent": 90.0,
    }

    assert qc.validate_subtitle_cues([cue], safe_margin_percent=5.0) == []


def _caption_runner(calls: list[list[str]], bbox_log: str):
    successful = _successful_runner(calls)

    def runner(args: list[str]) -> ToolResult:
        if "bbox=min_val=16" in " ".join(args):
            calls.append(args)
            return ToolResult(tuple(args), 0, "", bbox_log)
        return successful(args)

    return runner


@pytest.mark.parametrize(
    ("bbox", "expected_status"),
    [
        ((96, 1824, 54, 1026), "passed"),
        ((95, 1824, 54, 1026), "failed"),
    ],
)
def test_libass_bbox_uses_pixel_safe_area_and_unicode_filter_escaping(
    tmp_path: Path, bbox: tuple[int, int, int, int], expected_status: str
):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    caption = tmp_path / "字幕 it's [final],v1.srt"
    caption.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nUnicode 字幕\n", encoding="utf-8"
    )
    _set_approved_caption(project, caption)
    x1, x2, y1, y2 = bbox
    bbox_log = (
        f"[Parsed_bbox_1] n:0 pts:12 pts_time:0.5 "
        f"x1:{x1} x2:{x2} y1:{y1} y2:{y2} "
        f"w:{x2 - x1} h:{y2 - y1} crop=1"
    )
    calls: list[list[str]] = []

    report = qc.qc_render(project, render, runner=_caption_runner(calls, bbox_log))

    assert report["status"] == expected_status
    bbox_call = next(call for call in calls if "bbox=min_val=16" in " ".join(call))
    filter_graph = bbox_call[bbox_call.index("-vf") + 1]
    assert "subtitles=filename=" in filter_graph
    assert "\\:" in filter_graph and "\\'" in filter_graph and "\\[" in filter_graph
    errors = report["checks"]["subtitle_errors"]
    if expected_status == "failed":
        assert errors[0]["code"] == "unsafe-box"
        assert errors[0]["range"] == {"start": 0.0, "end": 1.0}
    else:
        assert errors == []


def test_incomplete_libass_bbox_log_is_an_execution_error(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    caption = tmp_path / "caption.srt"
    caption.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nCaption\n", encoding="utf-8"
    )
    _set_approved_caption(project, caption)

    with pytest.raises(qc.QCExecutionError, match="bbox"):
        qc.qc_render(
            project,
            render,
            runner=_caption_runner([], "[Parsed_bbox_1] n:0 pts_time:0.5 x1:10"),
        )


def test_bbox_allows_empty_lead_gap_and_trailing_frames(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    caption = tmp_path / "caption.srt"
    caption.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nFirst\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\nSecond\n",
        encoding="utf-8",
    )
    _set_approved_caption(project, caption)
    bbox_log = "\n".join(
        [
            "[Parsed_bbox_1] n:0 pts_time:0.5",
            "[Parsed_bbox_1] n:1 pts_time:1.5 x1:96 x2:500 y1:900 y2:1026",
            "[Parsed_bbox_1] n:2 pts_time:2.5",
            "[Parsed_bbox_1] n:3 pts_time:3.5 x1:96 x2:500 y1:900 y2:1026",
            "[Parsed_bbox_1] n:4 pts_time:4.0",
        ]
    )

    report = qc.qc_render(project, render, runner=_caption_runner([], bbox_log))

    assert report["status"] == "passed"
    assert report["checks"]["subtitle_errors"] == []


def test_bbox_empty_active_frames_report_caption_not_rendered(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    caption = tmp_path / "caption.srt"
    caption.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nMissing caption pixels\n",
        encoding="utf-8",
    )
    _set_approved_caption(project, caption)

    report = qc.qc_render(
        project,
        render,
        runner=_caption_runner([], "[Parsed_bbox_1] n:0 pts_time:0.5"),
    )

    assert report["status"] == "failed"
    assert report["checks"]["subtitle_errors"] == [
        {
            "code": "not-rendered",
            "message": "caption cue produced no rendered pixels",
            "cue_id": "1",
            "track": "captions",
            "range": {"start": 0.0, "end": 1.0},
        }
    ]
    assert report["findings"][-1]["code"] == "subtitle-not-rendered"


def test_caption_content_hash_change_invalidates_qc_cache(tmp_path: Path):
    qc = _qc_module()
    project, render = _write_qc_project(tmp_path)
    caption = tmp_path / "caption.srt"
    caption.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nFirst\n", encoding="utf-8"
    )
    _set_approved_caption(project, caption)
    bbox_log = (
        "[Parsed_bbox_1] n:0 pts:12 pts_time:0.5 "
        "x1:96 x2:500 y1:900 y2:1026 w:404 h:126 crop=1"
    )
    qc.qc_render(project, render, runner=_caption_runner([], bbox_log))
    caption.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nChanged\n", encoding="utf-8"
    )
    calls: list[list[str]] = []

    qc.qc_render(project, render, runner=_caption_runner(calls, bbox_log))

    assert len(calls) == 6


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
    first_cues, first_errors = qc._parse_srt(first, "captions", 0.0)
    second_cues, second_errors = qc._parse_srt(second, "captions", 0.0)

    errors = first_errors + second_errors + qc.validate_subtitle_cues(
        first_cues + second_cues
    )

    overlap = next(error for error in errors if error["code"] == "overlap")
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
