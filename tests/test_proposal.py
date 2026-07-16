from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
from importlib import resources
import json
import math
from pathlib import Path
import threading
import zipfile

import pytest
from jsonschema import Draft202012Validator

from pve.models import MediaSource, ProjectManifest


def _proposal_module():
    try:
        import pve.proposal as proposal
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"proposal approval gate is not implemented: {exc}")
    return proposal


def _manifest() -> ProjectManifest:
    return ProjectManifest(
        schema_version="1.0",
        project_id="00000000-0000-0000-0000-000000000001",
        created_at="2026-07-15T00:00:00+00:00",
        sources=(
            MediaSource("source-001", "C:/media/one.mov", "0" * 64),
            MediaSource("source-002", "C:/media/two.mov", "1" * 64),
        ),
        tool_versions={
            "ffmpeg": "ffmpeg version 8.1.2 full build",
            "ffprobe": "ffprobe version 8.1.2 full build",
        },
    )


def _proposal_schema() -> dict[str, object]:
    schema_resource = resources.files("pve").joinpath(
        "schemas", "proposal.schema.json"
    )
    return json.loads(schema_resource.read_text(encoding="utf-8"))


def _valid_proposal() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "status": "draft",
        "goal": "A concise product story",
        "platform": "web",
        "aspect_ratio": "16:9",
        "target_duration_seconds": 12.0,
        "segments": [
            {
                "source_id": "source-001",
                "source_in": 0.0,
                "source_out": 4.0,
                "track": "V1",
                "destination_order": 0,
                "reason": "Establish the subject",
            },
            {
                "source_id": "source-002",
                "source_in": 1.0,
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
    }


def _write_project(project_dir: Path) -> None:
    project_dir.mkdir()
    (project_dir / "analysis").mkdir()
    (project_dir / "timeline").mkdir()
    (project_dir / "manifest.json").write_text(
        json.dumps(_manifest().to_dict()), encoding="utf-8"
    )
    media = {
        "schema_version": "1.0",
        "sources": [
            {"source_id": "source-001", "probe": {"duration_seconds": 10.0}},
            {"source_id": "source-002", "probe": {"duration_seconds": 8.0}},
        ],
    }
    (project_dir / "analysis" / "media.json").write_text(
        json.dumps(media), encoding="utf-8"
    )


def test_segments_reject_out_of_bounds_and_missing_reasons():
    proposal = _proposal_module()

    errors = proposal.validate_segments(
        [
            {
                "source_id": "source-001",
                "source_in": 8.0,
                "source_out": 12.0,
                "reason": "",
            }
        ],
        {"source-001": 10.0},
    )

    assert errors == [
        "segments[0].source_out exceeds source duration 10.0",
        "segments[0].reason must not be empty",
    ]


def test_unapproved_proposal_blocks_render(tmp_path: Path):
    proposal = _proposal_module()

    with pytest.raises(proposal.ProposalNotApproved):
        proposal.require_approved(tmp_path)


def test_validate_proposal_accepts_boundaries_and_known_source_ids():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][0]["source_out"] = 10.0

    assert proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    ) == []


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("target_duration_seconds", math.nan),
        ("target_duration_seconds", math.inf),
        ("source_in", math.nan),
        ("source_out", math.inf),
    ],
)
def test_validate_proposal_rejects_non_finite_numbers(field: str, invalid: float):
    proposal = _proposal_module()
    value = _valid_proposal()
    if field.startswith("source_"):
        value["segments"][0][field] = invalid
    else:
        value[field] = invalid

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert any(field in error and "finite" in error for error in errors)


def test_validate_proposal_rejects_unknown_sources_and_invalid_boundaries():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][0].update(
        {"source_id": "source-999", "source_in": -1.0, "source_out": -1.0}
    )

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert "segments[0].source_id is not in the project manifest" in errors
    assert "segments[0].source_in must be finite and nonnegative" in errors
    assert "segments[0].source_out must be greater than source_in" in errors


def test_validate_proposal_rejects_source_without_a_finite_duration():
    proposal = _proposal_module()

    errors = proposal.validate_proposal(
        _valid_proposal(), _manifest(), {"source-002": math.nan}
    )

    assert "segments[0].source_id has no finite positive source duration" in errors
    assert "segments[1].source_id has no finite positive source duration" in errors


def test_validate_proposal_requires_sorted_unique_destination_order():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][0]["destination_order"] = 1
    value["segments"][1]["destination_order"] = 1

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert "segments destination_order values must be unique" in errors
    assert "segments must be sorted by destination_order" in errors


def test_validate_proposal_rejects_overlapping_ranges_on_same_source_and_track():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][1].update(
        {
            "source_id": "source-001",
            "source_in": 3.0,
            "source_out": 6.0,
        }
    )

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert "segments[1] overlaps segments[0] on source-001 track V1" in errors


def test_segment_semantic_errors_preserve_original_array_indices():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"] = [value["segments"][0], "not-an-object", value["segments"][1]]
    value["segments"][2]["source_id"] = "source-999"

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert "segments[2].source_id is not in the project manifest" in errors
    assert "segments[1].source_id is not in the project manifest" not in errors


@pytest.mark.parametrize(
    "object_name",
    [
        "root",
        "segment",
        "audio",
        "captions",
        "color",
        "graphics",
        "export",
        "cloud_operation",
    ],
)
def test_schema_owned_objects_reject_extra_properties(object_name: str):
    _proposal_module()
    schema = _proposal_schema()
    value = _valid_proposal()
    value["cloud_operations"] = [
        {
            "operation": "remote transcription",
            "explanation": "Requested for this one source",
            "user_approved": True,
        }
    ]
    value["exports"] = [{"name": "review", "format": "mp4"}]
    targets = {
        "root": value,
        "segment": value["segments"][0],
        "audio": value["audio"],
        "captions": value["captions"],
        "color": value["color"],
        "graphics": value["graphics"],
        "export": value["exports"][0],
        "cloud_operation": value["cloud_operations"][0],
    }
    targets[object_name]["undeclared"] = True

    assert list(Draft202012Validator(schema).iter_errors(value))


def test_schema_requires_export_name_and_format():
    _proposal_module()
    schema = _proposal_schema()
    value = _valid_proposal()
    value["exports"] = [{}]

    messages = [
        error.message for error in Draft202012Validator(schema).iter_errors(value)
    ]

    assert any("'name' is a required property" in message for message in messages)
    assert any("'format' is a required property" in message for message in messages)


def test_schema_accepts_closed_structured_segment_effects():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][0].update(
        {
            "transition": {"name": "dissolve", "duration": 0.5},
            "video_transforms": [
                {"name": "scale", "width": 1280, "height": 720}
            ],
            "audio_gain": -3.5,
            "caption_source": "C:/字幕/中文.srt",
        }
    )

    assert proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    ) == []


def test_schema_accepts_closed_timed_qc_effect_declarations():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][0]["video_transforms"] = [
        {"name": "fade-in", "duration": 0.25},
        {"name": "fade-out", "duration": 0.5},
        {"name": "fade-to-black", "duration": 0.75},
        {
            "name": "freeze-frame",
            "time_range": {"start": 1.0, "duration": 0.4},
        },
    ]

    assert proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    ) == []


@pytest.mark.parametrize(
    "transform",
    [
        {"name": "fade-in", "duration": 0.0},
        {"name": "fade-out", "duration": math.inf},
        {"name": "fade-to-black", "duration": math.nan},
        {"name": "freeze-frame", "time_range": {"start": -0.1, "duration": 0.5}},
        {"name": "freeze-frame", "time_range": {"start": 0.0, "duration": math.inf}},
        {"name": "freeze-frame", "time_range": {"start": 3.9, "duration": 0.2}},
        {"name": "fade-in", "duration": 0.25, "unexpected": True},
    ],
)
def test_qc_effect_declarations_reject_invalid_or_open_values(transform):
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][0]["video_transforms"] = [transform]

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert errors
    assert any(
        "video_transforms[0]" in error or "unexpected" in error
        for error in errors
    )


def test_validate_proposal_accepts_manifest_bound_music_contract():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["audio"] = {
        "notes": "Keep dialogue clear",
        "dialogue_gain_db": -2.5,
        "music": {
            "source_id": "source-002",
            "source_in": 0.5,
            "gain_db": -15.0,
            "loop": True,
        },
    }

    assert proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    ) == []


def test_validate_proposal_rejects_unknown_music_source_id():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["audio"] = {
        "music": {
            "source_id": "source-999",
            "source_in": 0.0,
            "gain_db": -12.0,
            "loop": False,
        }
    }

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert "audio.music.source_id is not in the project manifest" in errors


@pytest.mark.parametrize(
    ("field", "invalid", "message"),
    [
        ("dialogue_gain_db", math.nan, "audio.dialogue_gain_db must be finite"),
        ("dialogue_gain_db", math.inf, "audio.dialogue_gain_db must be finite"),
        ("source_in", math.nan, "audio.music.source_in must be finite and nonnegative"),
        ("source_in", -1.0, "audio.music.source_in must be finite and nonnegative"),
        ("gain_db", -math.inf, "audio.music.gain_db must be finite"),
    ],
)
def test_validate_proposal_rejects_invalid_music_numbers(
    field: str, invalid: float, message: str
):
    proposal = _proposal_module()
    value = _valid_proposal()
    value["audio"] = {
        "dialogue_gain_db": invalid if field == "dialogue_gain_db" else 0.0,
        "music": {
            "source_id": "source-002",
            "source_in": invalid if field == "source_in" else 0.0,
            "gain_db": invalid if field == "gain_db" else -12.0,
            "loop": False,
        },
    }

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert message in errors


def test_schema_rejects_unknown_structured_effect_fields():
    proposal = _proposal_module()
    value = _valid_proposal()
    value["segments"][0]["video_transforms"] = [
        {
            "name": "scale",
            "width": 1280,
            "height": 720,
            "shell_filter": "unapproved",
        }
    ]

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert any("shell_filter" in error and "unexpected" in error for error in errors)


@pytest.mark.parametrize(
    ("field", "invalid", "message"),
    [
        ("transition", math.nan, "transition.duration must be finite and positive"),
        ("transition", math.inf, "transition.duration must be finite and positive"),
        ("transition", 0.0, "transition.duration must be finite and positive"),
        ("audio_gain", math.nan, "audio_gain must be finite"),
        ("audio_gain", -math.inf, "audio_gain must be finite"),
        ("transform_width", math.nan, "video_transforms[0].width must be finite"),
        ("transform_height", math.inf, "video_transforms[0].height must be finite"),
    ],
)
def test_validate_proposal_rejects_nonfinite_structured_effect_numbers(
    field: str, invalid: float, message: str
):
    proposal = _proposal_module()
    value = _valid_proposal()
    if field == "transition":
        value["segments"][0]["transition"] = {
            "name": "dissolve",
            "duration": invalid,
        }
    elif field == "audio_gain":
        value["segments"][0]["audio_gain"] = invalid
    else:
        value["segments"][0]["video_transforms"] = [
            {
                "name": "scale",
                "width": invalid if field == "transform_width" else 1280,
                "height": invalid if field == "transform_height" else 720,
            }
        ]

    errors = proposal.validate_proposal(
        value, _manifest(), {"source-001": 10.0, "source-002": 8.0}
    )

    assert f"segments[0].{message}" in errors


def test_approve_creates_hashed_copy_without_modifying_input(tmp_path: Path):
    proposal = _proposal_module()
    project = tmp_path / "project"
    _write_project(project)
    proposal_path = tmp_path / "editorial-draft.json"
    original = json.dumps(_valid_proposal(), indent=1).encode()
    proposal_path.write_bytes(original)

    approved_path = proposal.approve_proposal(project, proposal_path)
    approved = json.loads(approved_path.read_text(encoding="utf-8"))

    assert proposal_path.read_bytes() == original
    assert approved_path == project / "timeline" / "proposal-approved.json"
    assert approved["status"] == "approved"
    assert approved["approved_at"].endswith("+00:00")
    canonical_value = {k: v for k, v in approved.items() if k != "approval_sha256"}
    canonical = json.dumps(
        canonical_value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    assert approved["approval_sha256"] == hashlib.sha256(canonical).hexdigest()
    assert proposal.require_approved(project) == approved


def test_approval_copy_is_immutable_when_destination_exists(tmp_path: Path):
    proposal = _proposal_module()
    project = tmp_path / "project"
    _write_project(project)
    proposal_path = tmp_path / "draft.json"
    proposal_path.write_text(json.dumps(_valid_proposal()), encoding="utf-8")
    destination = project / "timeline" / "proposal-approved.json"
    destination.write_bytes(b"existing approval")

    with pytest.raises(FileExistsError):
        proposal.approve_proposal(project, proposal_path)

    assert destination.read_bytes() == b"existing approval"


def test_concurrent_approvals_atomically_create_only_one_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    proposal = _proposal_module()
    project = tmp_path / "project"
    _write_project(project)
    proposal_path = tmp_path / "draft.json"
    proposal_path.write_text(json.dumps(_valid_proposal()), encoding="utf-8")
    destination = project / "timeline" / "proposal-approved.json"
    original_exists = Path.exists
    both_checked = threading.Barrier(2)

    def synchronized_exists(path: Path) -> bool:
        if path == destination:
            result = original_exists(path)
            both_checked.wait(timeout=5)
            return result
        return original_exists(path)

    monkeypatch.setattr(Path, "exists", synchronized_exists)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(proposal.approve_proposal, project, proposal_path)
            for _ in range(2)
        ]
    results = []
    errors = []
    for future in futures:
        try:
            results.append(future.result())
        except Exception as exc:
            errors.append(exc)

    assert results == [destination]
    assert len(errors) == 1
    assert isinstance(errors[0], FileExistsError)
    monkeypatch.undo()
    assert proposal.require_approved(project)["status"] == "approved"


def test_require_approved_rejects_hash_tampering(tmp_path: Path):
    proposal = _proposal_module()
    project = tmp_path / "project"
    _write_project(project)
    proposal_path = tmp_path / "draft.json"
    proposal_path.write_text(json.dumps(_valid_proposal()), encoding="utf-8")
    approved_path = proposal.approve_proposal(project, proposal_path)
    approved = json.loads(approved_path.read_text(encoding="utf-8"))
    approved["goal"] = "tampered"
    approved_path.write_text(json.dumps(approved), encoding="utf-8")

    with pytest.raises(proposal.ProposalNotApproved, match="hash"):
        proposal.require_approved(project)


def test_require_approved_revalidates_schema_and_semantics_after_rehash(
    tmp_path: Path,
):
    proposal = _proposal_module()
    project = tmp_path / "project"
    _write_project(project)
    proposal_path = tmp_path / "draft.json"
    proposal_path.write_text(json.dumps(_valid_proposal()), encoding="utf-8")
    approved_path = proposal.approve_proposal(project, proposal_path)
    approved = json.loads(approved_path.read_text(encoding="utf-8"))
    approved["segments"][0]["source_out"] = 99.0
    approved["approval_sha256"] = proposal.proposal_sha256(approved)
    approved_path.write_text(json.dumps(approved), encoding="utf-8")

    with pytest.raises(proposal.ProposalNotApproved, match="source duration"):
        proposal.require_approved(project)


def test_cli_validates_and_approves_proposals(tmp_path: Path, capsys):
    _proposal_module()
    from pve.cli import main

    project = tmp_path / "project"
    _write_project(project)
    invalid_path = tmp_path / "invalid.json"
    invalid = _valid_proposal()
    invalid["segments"][0]["reason"] = ""
    invalid_path.write_text(json.dumps(invalid), encoding="utf-8")

    assert main(["validate-proposal", str(project), str(invalid_path)]) == 2
    assert "segments[0].reason must not be empty" in capsys.readouterr().err

    valid_path = tmp_path / "valid.json"
    valid_path.write_text(json.dumps(_valid_proposal()), encoding="utf-8")
    assert main(["validate-proposal", str(project), str(valid_path)]) == 0
    assert capsys.readouterr().out.strip() == "proposal is valid"

    assert main(["approve", str(project), str(valid_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == str(project / "timeline" / "proposal-approved.json")
    assert len(lines[1]) == 64


def test_cli_reports_non_object_proposal_instead_of_crashing(tmp_path: Path, capsys):
    _proposal_module()
    from pve.cli import main

    project = tmp_path / "project"
    _write_project(project)
    proposal_path = tmp_path / "not-an-object.json"
    proposal_path.write_text("[]", encoding="utf-8")

    assert main(["validate-proposal", str(project), str(proposal_path)]) == 2
    assert "schema root" in capsys.readouterr().err


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_proposal_schema_is_packaged_and_present_in_built_wheel(tmp_path: Path):
    _proposal_module()
    packaged_schema = resources.files("pve").joinpath(
        "schemas", "proposal.schema.json"
    )
    assert packaged_schema.is_file()
    Draft202012Validator.check_schema(json.loads(packaged_schema.read_text("utf-8")))

    from setuptools import build_meta

    wheel_name = build_meta.build_wheel(str(tmp_path))
    with zipfile.ZipFile(tmp_path / wheel_name) as wheel:
        assert "pve/schemas/proposal.schema.json" in wheel.namelist()
