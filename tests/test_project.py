import json
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import ValidationError, validate


def test_init_project_hashes_source_without_modifying_it(tmp_path: Path):
    try:
        from pve.project import init_project
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"project initialization is not implemented: {exc}")

    source = tmp_path / "原始 素材.mp4"
    source.write_bytes(b"media")
    before = source.stat()

    manifest = init_project(tmp_path / "edit", [source])

    after = source.stat()
    assert manifest.schema_version == "1.0"
    assert manifest.sources[0].path == str(source.resolve())
    assert manifest.sources[0].sha256 == (
        "721c9525ade2ea8903d343ef25cf68b9bf4ab0aad56bb7b01fbe48d09bc7fcf4"
    )
    assert (tmp_path / "edit" / "manifest.json").exists()
    assert before.st_size == after.st_size
    assert source.read_bytes() == b"media"


def test_stage_is_current_requires_matching_inputs_and_existing_outputs(tmp_path: Path):
    try:
        from pve.atomic import stage_is_current, write_stage
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"atomic stage records are not implemented: {exc}")

    project_dir = tmp_path / "剪辑项目"
    output = project_dir / "analysis" / "镜头.json"
    inputs = {"source": "source-digest"}

    record = write_stage(project_dir, "analysis", inputs, {"analysis": str(output)})

    assert record == project_dir / "stages" / "analysis.json"
    assert not stage_is_current(project_dir, "analysis", inputs)
    output.parent.mkdir(parents=True)
    output.write_text("{}", encoding="utf-8")
    assert stage_is_current(project_dir, "analysis", inputs)
    assert not stage_is_current(project_dir, "analysis", {"source": "changed"})


def test_write_json_preserves_target_and_cleans_temp_on_serialization_failure(
    tmp_path: Path,
):
    from pve.atomic import write_json

    target = tmp_path / "manifest.json"
    original = b'{"state":"original"}\n'
    target.write_bytes(original)

    with pytest.raises(TypeError):
        write_json(target, {"unsupported": object()})

    assert target.read_bytes() == original
    assert list(tmp_path.glob(f".{target.name}.*")) == []


def test_write_json_preserves_target_and_cleans_temp_on_replace_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import pve.atomic

    target = tmp_path / "manifest.json"
    original = b'{"state":"original"}\n'
    target.write_bytes(original)

    def fail_replace(source, destination):
        raise OSError("injected replace failure")

    monkeypatch.setattr(pve.atomic.os, "replace", fail_replace)

    with pytest.raises(OSError, match="injected replace failure"):
        pve.atomic.write_json(target, {"state": "new"})

    assert target.read_bytes() == original
    assert list(tmp_path.glob(f".{target.name}.*")) == []


def test_manifest_round_trips_and_validates_against_schema(tmp_path: Path):
    from pve.models import ProjectManifest
    from pve.project import init_project

    source = tmp_path / "输入.mov"
    source.write_bytes(b"frames")
    project_dir = tmp_path / "project"

    manifest = init_project(project_dir, [source])
    persisted = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))
    schema_path = Path(__file__).parents[1] / "schemas" / "manifest.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    validate(instance=persisted, schema=schema)
    assert ProjectManifest.from_dict(persisted) == manifest
    assert persisted["tool_versions"] == {
        "ffmpeg": "pending",
        "ffprobe": "pending",
    }
    assert persisted["artifacts"] == {}


@pytest.mark.parametrize("object_name", ["root", "source"])
def test_manifest_schema_rejects_undeclared_fields(tmp_path: Path, object_name: str):
    from pve.project import init_project

    source = tmp_path / "source.mov"
    source.write_bytes(b"frames")
    project_dir = tmp_path / "project"
    init_project(project_dir, [source])
    persisted = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))
    schema_path = Path(__file__).parents[1] / "schemas" / "manifest.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    invalid = deepcopy(persisted)
    target = invalid if object_name == "root" else invalid["sources"][0]
    target["undeclared"] = "not allowed"

    with pytest.raises(ValidationError):
        validate(instance=invalid, schema=schema)


@pytest.mark.parametrize("field", ["tool_versions", "artifacts"])
def test_manifest_schema_rejects_non_string_map_values(tmp_path: Path, field: str):
    from pve.project import init_project

    source = tmp_path / "source.mov"
    source.write_bytes(b"frames")
    project_dir = tmp_path / "project"
    init_project(project_dir, [source])
    persisted = json.loads((project_dir / "manifest.json").read_text(encoding="utf-8"))
    schema_path = Path(__file__).parents[1] / "schemas" / "manifest.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    invalid = deepcopy(persisted)
    invalid[field]["invalid"] = 123

    with pytest.raises(ValidationError):
        validate(instance=invalid, schema=schema)
