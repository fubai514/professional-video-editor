from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ToolResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


def _bundled_executable(name: str) -> str | None:
    if name not in {"ffmpeg", "ffprobe"}:
        return None
    candidate = (
        Path(__file__).resolve().parents[2]
        / ".tools"
        / "ffmpeg-8.1.2"
        / "ffmpeg-8.1.2-essentials_build"
        / "bin"
        / f"{name}.exe"
    )
    return str(candidate) if candidate.is_file() else None


def _resolve_executable(name: str) -> str | None:
    return shutil.which(name) or _bundled_executable(name)


def run_tool(args: list[str], cwd: Path | None = None) -> ToolResult:
    command = list(args)
    if command:
        resolved = _resolve_executable(command[0])
        if resolved is not None:
            command[0] = resolved
    completed = subprocess.run(
        command,
        cwd=cwd,
        shell=False,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return ToolResult(
        args=tuple(args),
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def _version(executable: str, args: list[str]) -> dict[str, str | bool]:
    resolved = _resolve_executable(executable)
    if resolved is None:
        return {"available": False, "path": "", "version": ""}

    try:
        result = run_tool([resolved, *args])
    except OSError:
        return {"available": False, "path": resolved, "version": ""}
    first_line = next(iter((result.stdout or result.stderr).splitlines()), "")
    return {
        "available": result.returncode == 0,
        "path": resolved,
        "version": first_line,
    }


def doctor() -> dict[str, dict[str, str | bool]]:
    return {
        "ffmpeg": _version("ffmpeg", ["-version"]),
        "ffprobe": _version("ffprobe", ["-version"]),
        "nvidia-smi": _version(
            "nvidia-smi",
            ["--query-gpu=name,memory.total", "--format=csv,noheader"],
        ),
        "auto-editor": _version("auto-editor", ["--version"]),
    }
