import io
import json
from pathlib import Path
import sys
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


def test_doctor_json_accepts_required_versions_with_build_suffixes(capsys):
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
            stdout=(
                f"{executable} version 8.1.2-full_build-www.gyan.dev\n"
                "configuration details\n"
            ),
            stderr="",
        )

    with (
        patch("pve.tooling.shutil.which", side_effect=paths.get),
        patch("pve.tooling.subprocess.run", side_effect=completed),
    ):
        returncode = main(["doctor", "--json"])

    output = json.loads(capsys.readouterr().out)
    assert returncode == 0
    assert output["ffmpeg"]["version"].endswith("-full_build-www.gyan.dev")
    assert output["ffprobe"]["version"].endswith("-full_build-www.gyan.dev")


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
        patch("pve.tooling._bundled_executable", return_value=None),
        patch("pve.tooling.subprocess.run", side_effect=completed),
    ):
        returncode = main(["doctor", "--json"])

    output = json.loads(capsys.readouterr().out)
    assert returncode == 2
    assert output["ffmpeg"]["available"] is (ffmpeg_path is not None)


@pytest.mark.parametrize(
    ("required_tool", "near_collision"),
    [
        ("ffmpeg", "8.1.20"),
        ("ffprobe", "18.1.2"),
    ],
)
def test_doctor_json_rejects_required_version_near_collisions(
    required_tool,
    near_collision,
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
        version = near_collision if executable == required_tool else "8.1.2"
        return SimpleNamespace(
            returncode=0,
            stdout=f"{executable} version {version} full build\n",
            stderr="",
        )

    with (
        patch("pve.tooling.shutil.which", side_effect=paths.get),
        patch("pve.tooling.subprocess.run", side_effect=completed),
    ):
        returncode = main(["doctor", "--json"])

    assert returncode == 2
    assert json.loads(capsys.readouterr().out)[required_tool]["available"] is True


def test_doctor_json_writes_utf8_bytes_through_legacy_encoded_stdout(monkeypatch):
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

    encoded_output = io.BytesIO()
    legacy_stdout = io.TextIOWrapper(encoded_output, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", legacy_stdout)

    with (
        patch("pve.tooling.shutil.which", side_effect=paths.get),
        patch("pve.tooling.subprocess.run", side_effect=completed),
    ):
        returncode = main(["doctor", "--json"])

    legacy_stdout.flush()
    raw_output = encoded_output.getvalue()
    assert returncode == 0
    assert "素材".encode("utf-8") in raw_output
    assert json.loads(raw_output.decode("utf-8"))["ffprobe"]["version"].endswith(
        "素材"
    )


@pytest.mark.parametrize(
    ("failure_mode", "expected_version"),
    [
        ("spawn-error", ""),
        ("nonzero", "driver unavailable"),
    ],
)
def test_doctor_json_keeps_required_success_when_optional_tool_fails(
    failure_mode,
    expected_version,
    capsys,
):
    from pve.cli import main

    paths = {
        "ffmpeg": "C:/tools/ffmpeg.exe",
        "ffprobe": "C:/tools/ffprobe.exe",
        "nvidia-smi": "C:/tools/nvidia-smi.exe",
        "auto-editor": None,
    }

    def completed(args, **_kwargs):
        executable = Path(args[0]).stem
        if executable in {"ffmpeg", "ffprobe"}:
            return SimpleNamespace(
                returncode=0,
                stdout=f"{executable} version 8.1.2 full build\n",
                stderr="",
            )
        if failure_mode == "spawn-error":
            raise OSError("not a valid Win32 application")
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="driver unavailable\nmore details\n",
        )

    with (
        patch("pve.tooling.shutil.which", side_effect=paths.get),
        patch("pve.tooling.subprocess.run", side_effect=completed),
    ):
        returncode = main(["doctor", "--json"])

    output = json.loads(capsys.readouterr().out)
    assert returncode == 0
    assert output["nvidia-smi"] == {
        "available": False,
        "path": "C:/tools/nvidia-smi.exe",
        "version": expected_version,
    }


def test_inspect_cli_prints_concise_source_table(tmp_path: Path, capsys, monkeypatch):
    from pve.cli import main

    project = tmp_path / "project"
    project.mkdir()
    summary = SimpleNamespace(
        reused=False,
        sources=(
            SimpleNamespace(
                source_id="source-001",
                codec="h264",
                resolution="1920x1080",
                proxy_required=False,
                proxy_reasons=(),
            ),
        ),
    )
    monkeypatch.setattr("pve.cli.inspect_project", lambda *_args, **_kwargs: summary)

    assert main(["inspect", str(project)]) == 0
    output = capsys.readouterr()
    assert "source-001" in output.out
    assert "h264" in output.out
    assert "1920x1080" in output.out
    assert "proxy: no" in output.out
    assert output.err == ""


def test_inspect_cli_passes_create_proxies_and_reports_failure(
    tmp_path: Path, capsys, monkeypatch
):
    from pve.cli import main

    project = tmp_path / "project"
    project.mkdir()
    observed: list[tuple[Path, bool]] = []

    def fail(project_dir, *, create_proxies):
        observed.append((project_dir, create_proxies))
        raise RuntimeError("requires ffmpeg and ffprobe 8.1.2")

    monkeypatch.setattr("pve.cli.inspect_project", fail)

    assert main(["inspect", str(project), "--create-proxies"]) == 2
    output = capsys.readouterr()
    assert observed == [(project, True)]
    assert output.out == ""
    assert "inspect failed: requires ffmpeg and ffprobe 8.1.2" in output.err
