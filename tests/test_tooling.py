import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def test_run_tool_passes_argument_list_without_shell():
    try:
        from pve.tooling import run_tool
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"safe tool execution is not implemented: {exc}")

    completed = SimpleNamespace(returncode=0, stdout="ok", stderr="")

    with (
        patch("pve.tooling.shutil.which", return_value="ffprobe"),
        patch("pve.tooling.subprocess.run", return_value=completed) as mock_run,
    ):
        result = run_tool(["ffprobe", "C:/素材/a b.mp4"])

    assert result.stdout == "ok"
    assert mock_run.call_args.kwargs["shell"] is False
    assert mock_run.call_args.args[0] == ["ffprobe", "C:/素材/a b.mp4"]


def test_run_tool_uses_verified_bundled_ffmpeg_when_path_lookup_fails(
    monkeypatch,
):
    import pve.tooling as tooling

    completed = SimpleNamespace(returncode=0, stdout="ok", stderr="")
    monkeypatch.setattr(tooling.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        tooling,
        "_bundled_executable",
        lambda name: f"C:/verified/ffmpeg-8.1.2/bin/{name}.exe",
        raising=False,
    )

    with patch("pve.tooling.subprocess.run", return_value=completed) as mock_run:
        result = tooling.run_tool(["ffmpeg", "-version"])

    assert mock_run.call_args.args[0] == [
        "C:/verified/ffmpeg-8.1.2/bin/ffmpeg.exe",
        "-version",
    ]
    assert result.args == ("ffmpeg", "-version")


def test_run_tool_executes_a_real_process_in_the_requested_directory(tmp_path: Path):
    from pve.tooling import run_tool

    script = (
        "import pathlib, sys; "
        "sys.stdout.buffer.write((str(pathlib.Path.cwd()) + '|\u7d20材').encode('utf-8'))"
    )

    result = run_tool([sys.executable, "-c", script], cwd=tmp_path)

    assert result.args == (sys.executable, "-c", script)
    assert result.returncode == 0
    assert result.stdout == f"{tmp_path.resolve()}|素材"
    assert result.stderr == ""


def test_doctor_reports_full_first_lines_and_missing_optional_tools():
    from pve.tooling import doctor

    paths = {
        "ffmpeg": "C:/tools/ffmpeg.exe",
        "ffprobe": "C:/tools/ffprobe.exe",
        "nvidia-smi": None,
        "auto-editor": None,
    }
    completed = {
        "C:/tools/ffmpeg.exe": SimpleNamespace(
            returncode=0,
            stdout="ffmpeg version 8.1.2-full build\nconfiguration details\n",
            stderr="",
        ),
        "C:/tools/ffprobe.exe": SimpleNamespace(
            returncode=0,
            stdout="",
            stderr="ffprobe version 8.1.2-full build\nwarning details\n",
        ),
    }

    with (
        patch("pve.tooling.shutil.which", side_effect=paths.get),
        patch(
            "pve.tooling.subprocess.run",
            side_effect=lambda args, **_kwargs: completed[args[0]],
        ) as mock_run,
    ):
        result = doctor()

    assert result == {
        "ffmpeg": {
            "available": True,
            "path": "C:/tools/ffmpeg.exe",
            "version": "ffmpeg version 8.1.2-full build",
        },
        "ffprobe": {
            "available": True,
            "path": "C:/tools/ffprobe.exe",
            "version": "ffprobe version 8.1.2-full build",
        },
        "nvidia-smi": {"available": False, "path": "", "version": ""},
        "auto-editor": {"available": False, "path": "", "version": ""},
    }
    assert [call.args[0] for call in mock_run.call_args_list] == [
        ["C:/tools/ffmpeg.exe", "-version"],
        ["C:/tools/ffprobe.exe", "-version"],
    ]


def test_doctor_handles_an_available_tool_with_empty_version_output():
    from pve.tooling import doctor

    completed = SimpleNamespace(returncode=0, stdout="", stderr="")
    with (
        patch("pve.tooling.shutil.which", side_effect=lambda name: f"C:/bin/{name}"),
        patch("pve.tooling.subprocess.run", return_value=completed),
    ):
        result = doctor()

    assert all(item["available"] is True for item in result.values())
    assert all(item["version"] == "" for item in result.values())
