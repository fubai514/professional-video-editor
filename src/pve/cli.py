from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import __version__
from .project import init_project
from .tooling import doctor


def _required_tool_ready(name: str, status: dict[str, str | bool]) -> bool:
    version_prefix = rf"^{re.escape(name)} version 8\.1\.2(?!\d)"
    return status["available"] is True and re.match(
        version_prefix,
        str(status["version"]),
    ) is not None


def _write_json(value: dict[str, dict[str, str | bool]]) -> None:
    payload = f"{json.dumps(value, ensure_ascii=False)}\n".encode("utf-8")
    binary_stdout = getattr(sys.stdout, "buffer", None)
    if binary_stdout is None:
        sys.stdout.write(payload.decode("utf-8"))
        return
    sys.stdout.flush()
    binary_stdout.write(payload)
    binary_stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pve")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version")
    init = sub.add_parser("init")
    init.add_argument("project", type=Path)
    init.add_argument("sources", nargs="+", type=Path)
    doctor_parser = sub.add_parser("doctor")
    doctor_parser.add_argument("--json", action="store_true", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "init":
        init_project(args.project, args.sources)
        print(args.project / "manifest.json")
        return 0
    if args.command == "doctor":
        result = doctor()
        _write_json(result)
        required_tools_ready = all(
            _required_tool_ready(name, result[name])
            for name in ("ffmpeg", "ffprobe")
        )
        return 0 if required_tools_ready else 2
    raise AssertionError(f"unhandled command: {args.command}")
