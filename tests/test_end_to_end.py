from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from conftest import cli, write_fixture_proposal


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _offline_transcript(path: Path, model_name: str, device: str) -> dict[str, object]:
    return {
        "requested_model": model_name,
        "model": model_name,
        "device": device,
        "compute_type": "int8",
        "device_errors": [],
        "language": "en",
        "language_probability": 1.0,
        "duration_seconds": 12.0,
        "segments": [
            {
                "id": 0,
                "start": 0.5,
                "end": 2.5,
                "text": "deterministic local fixture",
                "words": [],
            }
        ],
    }


def _prepare_analysis(
    project: Path,
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pve.analyze as analyze

    monkeypatch.setattr(analyze, "transcribe", _offline_transcript)
    assert cli(["init", str(project), str(source)]) == 0
    assert cli(["inspect", str(project)]) == 0
    assert cli(["analyze", str(project), "--model", "tiny", "--device", "cpu"]) == 0


def test_approved_edit_runs_end_to_end(
    tmp_path: Path,
    generated_media: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    project = tmp_path / "project"
    assert {path.name for path in generated_media.parent.iterdir()} == {
        "talking-head.mp4",
        "scene-cuts.mp4",
        "vfr-phone.mp4",
        "music.wav",
    }
    source_hash = _sha256(generated_media)
    _prepare_analysis(project, generated_media, monkeypatch)
    proposal = write_fixture_proposal(project, status="draft")
    assert cli(["approve", str(project), str(proposal)]) == 0
    assert cli(["compile", str(project)]) == 0
    assert cli(["render", str(project)]) == 0
    render = next((project / "renders").glob("*.mp4"))
    assert cli(["qc", str(project), str(render)]) == 0

    assert (project / "timeline" / "timeline.otio").is_file()
    assert (project / "timeline" / "proposal-approved.json").is_file()
    assert (project / "logs" / "render-pass2-args.json").is_file()
    assert json.loads((project / "qc" / "qc-report.json").read_text("utf-8"))[
        "status"
    ] == "passed"
    assert _sha256(generated_media) == source_hash


def test_render_fails_before_proposal_approval(
    tmp_path: Path,
    generated_media: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    project = tmp_path / "unapproved"
    _prepare_analysis(project, generated_media, monkeypatch)
    write_fixture_proposal(project, status="draft")

    assert cli(["render", str(project)]) == 2
    assert not list((project / "renders").glob("*.mp4"))


def test_second_analysis_reuses_completed_stages(
    tmp_path: Path,
    generated_media: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import pve.analyze as analyze

    project = tmp_path / "resume"
    _prepare_analysis(project, generated_media, monkeypatch)
    result_path = project / "analysis" / "sources" / "source-001.json"
    initial_hash = _sha256(result_path)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("a current analysis stage must be reused")

    monkeypatch.setattr(analyze, "analyze_ffmpeg", unexpected)
    monkeypatch.setattr(analyze, "detect_scenes", unexpected)
    monkeypatch.setattr(analyze, "transcribe", unexpected)

    assert cli(["analyze", str(project), "--model", "tiny", "--device", "cpu"]) == 0
    aggregate = json.loads((project / "analysis" / "analysis.json").read_text("utf-8"))
    assert aggregate["summary"] == {
        "completed": [],
        "reused": ["source-001"],
        "failed": [],
    }
    assert _sha256(result_path) == initial_hash


def test_revising_only_draft_does_not_rerun_media_analysis(
    tmp_path: Path,
    generated_media: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    project = tmp_path / "revision"
    source_hash = _sha256(generated_media)
    _prepare_analysis(project, generated_media, monkeypatch)
    analysis_source = project / "analysis" / "sources" / "source-001.json"
    scene_and_transcript_hash = _sha256(analysis_source)
    proposal_path = write_fixture_proposal(project, status="draft")
    proposal = json.loads(proposal_path.read_text("utf-8"))
    proposal["goal"] = "Requested revision: shorten and sharpen the opening"
    proposal_path.write_text(
        json.dumps(proposal, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    assert cli(["approve", str(project), str(proposal_path)]) == 0
    assert cli(["compile", str(project)]) == 0
    assert _sha256(analysis_source) == scene_and_transcript_hash
    assert _sha256(generated_media) == source_hash
