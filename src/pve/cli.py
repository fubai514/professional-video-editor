from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import __version__
from .project import init_project
from .tooling import doctor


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
        print(json.dumps(result, ensure_ascii=False))
        required_tools_ready = all(
            result[name]["available"] is True
            and "8.1.2" in str(result[name]["version"])
            for name in ("ffmpeg", "ffprobe")
        )
        return 0 if required_tools_ready else 2
    raise AssertionError(f"unhandled command: {args.command}")
