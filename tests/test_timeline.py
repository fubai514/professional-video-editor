from __future__ import annotations

import json
import hashlib
from importlib import resources
from pathlib import Path
import zipfile

import pytest
from jsonschema import Draft202012Validator

from pve.models import MediaSource, ProjectManifest


def _timeline_module():
    try:
        import pve.timeline as timeline
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"timeline compilation is not implemented: {exc}")
    return timeline


def _write_approved_project(project: Path) -> dict[str, object]:
    from pve.proposal import proposal_sha256

    project.mkdir()
    (project / "analysis").mkdir()
    (project / "timeline").mkdir()
    sources = (
        MediaSource("source-001", "C:/素材 目录/原片 一.mov", "0" * 64),
        MediaSource("source-002", "C:/media/two.mov", "1" * 64),
    )
    manifest = ProjectManifest(
        schema_version="1.0",
        project_id="00000000-0000-0000-0000-000000000001",
        created_at="2026-07-15T00:00:00+00:00",
        sources=sources,
        tool_versions={"ffmpeg": "pending", "ffprobe": "pending"},
    )
    (project / "manifest.json").write_text(
        json.dumps(manifest.to_dict()), encoding="utf-8"
    )
    media = {
        "schema_version": "1.0",
        "sources": [
            {
                "source_id": "source-001",
                "probe": {
                    "duration_seconds": 10.0,
                    "video": {"average_frame_rate": 30000 / 1001},
                },
            },
            {
                "source_id": "source-002",
                "probe": {
                    "duration_seconds": 8.0,
                    "video": {"average_frame_rate": 30000 / 1001},
                },
            },
        ],
    }
    (project / "analysis" / "media.json").write_text(
        json.dumps(media), encoding="utf-8"
    )
    approved = {
        "schema_version": "1.0",
        "status": "approved",
        "goal": "A concise product story",
        "platform": "web",
        "aspect_ratio": "16:9",
        "target_duration_seconds": 6.0,
        "segments": [
            {
                "source_id": "source-001",
                "source_in": 1.0,
                "source_out": 4.0,
                "track": "V1",
                "destination_order": 0,
                "reason": "Establish the subject",
            },
            {
                "source_id": "source-002",
                "source_in": 2.0,
                "source_out": 5.0,
                "track": "V1",
                "destination_order": 1,
                "reason": "Show the result",
            },
        ],
        "audio": {},
        "captions": {},
        "color": {},
        "graphics": {},
        "exports": [],
        "cloud_operations": [],
        "approved_at": "2026-07-15T01:00:00+00:00",
    }
    approved["approval_sha256"] = proposal_sha256(approved)
    (project / "timeline" / "proposal-approved.json").write_text(
        json.dumps(approved), encoding="utf-8"
    )
    return approved


def test_compile_timeline_preserves_source_ranges(tmp_path: Path):
    timeline = _timeline_module()
    import opentimelineio as otio

    project = tmp_path / "project"
    _write_approved_project(project)

    otio_path, render_path = timeline.compile_timeline(project)
    compiled = otio.adapters.read_from_file(str(otio_path))
    clips = list(compiled.find_clips())

    assert len(clips) == 2
    assert clips[0].source_range.start_time.to_seconds() == 1.0
    assert clips[0].source_range.duration.to_seconds() == 3.0
    assert clips[0].media_reference.target_url == "C:/素材 目录/原片 一.mov"
    assert render_path.name == "render-spec.json"


def test_compile_creates_default_tracks_and_complete_render_spec(tmp_path: Path):
    timeline = _timeline_module()
    import opentimelineio as otio

    project = tmp_path / "剪辑 项目"
    approved = _write_approved_project(project)

    otio_path, render_path = timeline.compile_timeline(project)
    compiled = otio.adapters.read_from_file(str(otio_path))
    render = json.loads(render_path.read_text(encoding="utf-8"))

    assert [(track.name, track.kind) for track in compiled.tracks] == [
        ("Video", otio.schema.TrackKind.Video),
        ("Dialogue", otio.schema.TrackKind.Audio),
    ]
    assert render["schema_version"] == "1.0"
    assert render["proposal_sha256"] == approved["approval_sha256"]
    assert len(render["inspected_media_sha256"]) == 64
    assert render["audio_mix"] == {
        "dialogue_gain_db": 0.0,
        "music": None,
    }
    assert render["target"] == {
        "width": 1920,
        "height": 1080,
        "frame_rate": pytest.approx(30000 / 1001),
        "codec": "h264",
        "encoder": "auto",
        "output_path": str((project / "renders" / "final.mp4").resolve()),
    }
    assert render["segments"][0] == {
        "source_id": "source-001",
        "source_url": "C:/素材 目录/原片 一.mov",
        "source_range": {"start": 1.0, "duration": 3.0},
        "output_range": {"start": 0.0, "duration": 3.0},
        "transition": None,
        "video_transforms": [],
        "audio_gain": 0.0,
        "caption_source": None,
    }
    Draft202012Validator(_render_schema()).validate(render)


def _render_schema() -> dict[str, object]:
    return json.loads(
        resources.files("pve")
        .joinpath("schemas", "render-spec.schema.json")
        .read_text(encoding="utf-8")
    )


@pytest.mark.parametrize(("duration", "created"), [(3.0, True), (3.001, False)])
def test_transition_is_created_only_when_it_fits_both_adjacent_clips(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    duration: float,
    created: bool,
):
    timeline = _timeline_module()
    import opentimelineio as otio

    project = tmp_path / f"transition-{duration}"
    approved = _write_approved_project(project)
    approved["segments"][0]["transition"] = {
        "name": "dissolve",
        "duration": duration,
    }
    monkeypatch.setattr(timeline, "require_approved", lambda _project: approved)

    otio_path, render_path = timeline.compile_timeline(project)
    compiled = otio.adapters.read_from_file(str(otio_path))
    transitions = list(
        compiled.find_children(descended_from_type=otio.schema.Transition)
    )
    render = json.loads(render_path.read_text(encoding="utf-8"))

    assert bool(transitions) is created
    assert (render["segments"][0]["transition"] is not None) is created
    if created:
        transition = transitions[0]
        assert transition.transition_type == otio.schema.TransitionTypes.SMPTE_Dissolve
        assert transition.duration().to_seconds() == pytest.approx(duration)
        assert render["segments"][1]["output_range"]["start"] == pytest.approx(0.0)
    else:
        assert render["segments"][1]["output_range"]["start"] == 3.0


def test_ffmpeg_effects_are_preserved_in_clip_metadata_and_render_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    timeline = _timeline_module()
    import opentimelineio as otio

    project = tmp_path / "effects"
    approved = _write_approved_project(project)
    approved["segments"][0].update(
        {
            "video_transforms": [{"name": "scale", "width": 1280, "height": 720}],
            "audio_gain": -3.5,
            "caption_source": "C:/字幕/中文.srt",
        }
    )
    monkeypatch.setattr(timeline, "require_approved", lambda _project: approved)

    otio_path, render_path = timeline.compile_timeline(project)
    clip = otio.adapters.read_from_file(str(otio_path)).find_clips()[0]
    effects = clip.metadata["pve"]["effects"]
    render_effects = json.loads(render_path.read_text("utf-8"))["segments"][0]

    assert effects["audio_gain"] == -3.5
    assert effects["caption_source"] == "C:/字幕/中文.srt"
    assert dict(effects["video_transforms"][0]) == {
        "name": "scale",
        "width": 1280,
        "height": 720,
    }
    assert render_effects["video_transforms"] == [
        {"name": "scale", "width": 1280, "height": 720}
    ]
    assert render_effects["audio_gain"] == -3.5
    assert render_effects["caption_source"] == "C:/字幕/中文.srt"


def test_structured_editing_fields_pass_through_real_approval_gate(
    tmp_path: Path,
):
    timeline = _timeline_module()
    import opentimelineio as otio
    from pve.proposal import approve_proposal

    project = tmp_path / "真实批准 项目"
    draft = _write_approved_project(project)
    (project / "timeline" / "proposal-approved.json").unlink()
    draft["status"] = "draft"
    draft.pop("approved_at")
    draft.pop("approval_sha256")
    draft["segments"][0].update(
        {
            "transition": {"name": "dissolve", "duration": 1.0},
            "video_transforms": [
                {"name": "scale", "width": 1280, "height": 720}
            ],
            "audio_gain": -3.5,
            "caption_source": "C:/字幕/中文.srt",
        }
    )
    draft_path = tmp_path / "结构化 草案.json"
    draft_path.write_text(json.dumps(draft), encoding="utf-8")

    approve_proposal(project, draft_path)
    otio_path, render_path = timeline.compile_timeline(project)
    compiled = otio.adapters.read_from_file(str(otio_path))
    transitions = compiled.find_children(
        descended_from_type=otio.schema.Transition
    )
    effects = compiled.find_clips()[0].metadata["pve"]["effects"]
    render = json.loads(render_path.read_text(encoding="utf-8"))

    assert len(transitions) == 1
    assert transitions[0].duration().to_seconds() == pytest.approx(1.0)
    assert effects["audio_gain"] == -3.5
    assert effects["caption_source"] == "C:/字幕/中文.srt"
    assert dict(effects["video_transforms"][0]) == {
        "name": "scale",
        "width": 1280,
        "height": 720,
    }
    assert render["segments"][0]["transition"] == {
        "name": "dissolve",
        "duration": 1.0,
    }
    assert render["segments"][0]["audio_gain"] == -3.5


def test_timed_qc_effects_pass_through_real_approval_and_compile(tmp_path: Path):
    timeline = _timeline_module()
    from pve.proposal import approve_proposal

    project = tmp_path / "timed-effects"
    draft = _write_approved_project(project)
    (project / "timeline" / "proposal-approved.json").unlink()
    draft["status"] = "draft"
    draft.pop("approved_at")
    draft.pop("approval_sha256")
    transforms = [
        {"name": "fade-in", "duration": 0.25},
        {"name": "fade-to-black", "duration": 0.5},
        {
            "name": "freeze-frame",
            "time_range": {"start": 1.0, "duration": 0.4},
        },
    ]
    draft["segments"][0]["video_transforms"] = transforms
    draft_path = tmp_path / "timed-effects.json"
    draft_path.write_text(json.dumps(draft), encoding="utf-8")

    approve_proposal(project, draft_path)
    _otio_path, render_path = timeline.compile_timeline(project)
    render = json.loads(render_path.read_text(encoding="utf-8"))

    assert render["segments"][0]["video_transforms"] == transforms
    Draft202012Validator(_render_schema()).validate(render)


def test_compile_binds_stage_to_proposal_and_inspected_media_hashes(tmp_path: Path):
    timeline = _timeline_module()
    project = tmp_path / "project"
    approved = _write_approved_project(project)
    media_path = project / "analysis" / "media.json"

    timeline.compile_timeline(project)
    stage = json.loads((project / "stages" / "compile.json").read_text("utf-8"))

    assert stage["inputs"] == {
        "proposal:approved": approved["approval_sha256"],
        "analysis:media": hashlib.sha256(media_path.read_bytes()).hexdigest(),
    }
    assert set(stage["outputs"]) == {"otio", "render_spec"}


def test_compile_reuses_only_when_inputs_match_and_both_outputs_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    timeline = _timeline_module()
    project = tmp_path / "project"
    _write_approved_project(project)
    otio_path, render_path = timeline.compile_timeline(project)
    original_otio = otio_path.read_bytes()
    original_render = render_path.read_bytes()

    def unexpected_write(*_args, **_kwargs):
        raise AssertionError("current compile stage should be reused")

    monkeypatch.setattr(timeline, "_write_otio", unexpected_write)
    assert timeline.compile_timeline(project) == (otio_path, render_path)
    assert otio_path.read_bytes() == original_otio
    assert render_path.read_bytes() == original_render


@pytest.mark.parametrize("missing", ["otio", "render"])
def test_missing_compile_output_invalidates_stage(
    tmp_path: Path, missing: str
):
    timeline = _timeline_module()
    project = tmp_path / missing
    _write_approved_project(project)
    otio_path, render_path = timeline.compile_timeline(project)
    (otio_path if missing == "otio" else render_path).unlink()

    returned = timeline.compile_timeline(project)

    assert returned == (otio_path, render_path)
    assert otio_path.exists()
    assert render_path.exists()


def test_inspected_media_change_invalidates_compile_stage(tmp_path: Path):
    timeline = _timeline_module()
    project = tmp_path / "project"
    _write_approved_project(project)
    timeline.compile_timeline(project)
    stage_path = project / "stages" / "compile.json"
    first_hash = json.loads(stage_path.read_text("utf-8"))["inputs"]["analysis:media"]
    media_path = project / "analysis" / "media.json"
    media = json.loads(media_path.read_text("utf-8"))
    media["note"] = "hash input changed"
    media_path.write_text(json.dumps(media), encoding="utf-8")

    timeline.compile_timeline(project)
    second_hash = json.loads(stage_path.read_text("utf-8"))["inputs"]["analysis:media"]

    assert second_hash != first_hash


def test_compile_does_not_reuse_stage_with_omitted_output_records(tmp_path: Path):
    timeline = _timeline_module()
    project = tmp_path / "project"
    _write_approved_project(project)
    otio_path, render_path = timeline.compile_timeline(project)
    stage_path = project / "stages" / "compile.json"
    stage = json.loads(stage_path.read_text("utf-8"))
    stage["outputs"] = {}
    stage_path.write_text(json.dumps(stage), encoding="utf-8")
    render_path.unlink()

    timeline.compile_timeline(project)

    assert otio_path.exists()
    assert render_path.exists()


def test_compile_rejects_approved_proposal_hash_and_schema_tampering(tmp_path: Path):
    timeline = _timeline_module()
    from pve.proposal import ProposalNotApproved, proposal_sha256

    project = tmp_path / "hash"
    approved = _write_approved_project(project)
    approved_path = project / "timeline" / "proposal-approved.json"
    approved["goal"] = "tampered without hash"
    approved_path.write_text(json.dumps(approved), encoding="utf-8")
    with pytest.raises(ProposalNotApproved, match="hash"):
        timeline.compile_timeline(project)

    approved["approval_sha256"] = proposal_sha256(approved)
    approved["undeclared"] = True
    approved["approval_sha256"] = proposal_sha256(approved)
    approved_path.write_text(json.dumps(approved), encoding="utf-8")
    with pytest.raises(ProposalNotApproved, match="schema"):
        timeline.compile_timeline(project)


def test_compile_does_not_modify_source_media(tmp_path: Path):
    timeline = _timeline_module()
    project = tmp_path / "project"
    approved = _write_approved_project(project)
    source = tmp_path / "immutable source.mov"
    source.write_bytes(b"immutable-media")
    manifest_path = project / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["sources"][0]["path"] = str(source)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    timeline.compile_timeline(project)

    assert source.read_bytes() == b"immutable-media"
    assert approved["status"] == "approved"


def test_cli_compile_prints_artifact_paths(tmp_path: Path, capsys):
    _timeline_module()
    from pve.cli import main

    project = tmp_path / "project"
    _write_approved_project(project)

    assert main(["compile", str(project)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        str((project / "timeline" / "timeline.otio").resolve()),
        str((project / "timeline" / "render-spec.json").resolve()),
    ]


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_render_spec_schema_is_packaged_and_present_in_built_wheel(tmp_path: Path):
    _timeline_module()
    schema = _render_schema()
    Draft202012Validator.check_schema(schema)

    from setuptools import build_meta

    wheel_name = build_meta.build_wheel(
        str(tmp_path),
        config_settings={
            "--global-option": [
                "build",
                "--build-base",
                str(tmp_path / "build"),
                "bdist_wheel",
            ]
        },
    )
    with zipfile.ZipFile(tmp_path / wheel_name) as wheel:
        assert "pve/schemas/render-spec.schema.json" in wheel.namelist()
