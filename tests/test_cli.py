import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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


def test_doctor_json_succeeds_with_exact_required_versions_and_missing_optionals(
    capsys,
):
    from pve.cli import main

    paths = {
        "ffmpeg": "C:/tools/ffmpeg.exe",
        "ffprobe": "C:/tools/ffprobe.exe",
        "nvidia-smi": None,
        "auto-editor": None,
    }

    def completed(args, **_kwargs):
        executable = Path(args[0]).stem
        return SimpleNamespace(
            returncode=0,
            stdout=f"{executable} version 8.1.2 full build 素材\n",
            stderr="",
        )

    with (
        patch("pve.tooling.shutil.which", side_effect=paths.get),
        patch("pve.tooling.subprocess.run", side_effect=completed),
    ):
        returncode = main(["doctor", "--json"])

    output = capsys.readouterr().out
    assert returncode == 0
    assert "素材" in output
    assert json.loads(output)["ffmpeg"]["version"] == (
        "ffmpeg version 8.1.2 full build 素材"
    )


@pytest.mark.parametrize(
    ("ffmpeg_path", "ffmpeg_version"),
    [
        (None, ""),
        ("C:/tools/ffmpeg.exe", "ffmpeg version 8.1.1 full build"),
    ],
)
def test_doctor_json_fails_when_a_required_tool_is_missing_or_wrong_version(
    ffmpeg_path,
    ffmpeg_version,
    capsys,
):
    from pve.cli import main

    paths = {
        "ffmpeg": ffmpeg_path,
        "ffprobe": "C:/tools/ffprobe.exe",
        "nvidia-smi": None,
        "auto-editor": None,
    }

    def completed(args, **_kwargs):
        version = (
            ffmpeg_version
            if Path(args[0]).stem == "ffmpeg"
            else "ffprobe version 8.1.2 full build"
        )
        return SimpleNamespace(returncode=0, stdout=f"{version}\n", stderr="")

    with (
        patch("pve.tooling.shutil.which", side_effect=paths.get),
        patch("pve.tooling.subprocess.run", side_effect=completed),
    ):
        returncode = main(["doctor", "--json"])

    output = json.loads(capsys.readouterr().out)
    assert returncode == 2
    assert output["ffmpeg"]["available"] is (ffmpeg_path is not None)
