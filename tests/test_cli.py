from pathlib import Path

import pytest


def test_version_prints_plugin_version(capsys):
    try:
        from pve.cli import main
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"pve CLI is not implemented: {exc}")

    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == "0.1.0"


def test_init_creates_project_and_prints_manifest_path(tmp_path: Path, capsys):
    from pve.cli import main

    source = tmp_path / "原始 素材.mp4"
    source.write_bytes(b"media")
    project_dir = tmp_path / "剪辑 项目"

    assert main(["init", str(project_dir), str(source)]) == 0
    assert capsys.readouterr().out.strip() == str(project_dir / "manifest.json")
    assert (project_dir / "manifest.json").exists()
    assert source.read_bytes() == b"media"
