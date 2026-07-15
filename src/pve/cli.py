from __future__ import annotations

import argparse
from pathlib import Path

from . import __version__
from .project import init_project


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pve")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version")
    init = sub.add_parser("init")
    init.add_argument("project", type=Path)
    init.add_argument("sources", nargs="+", type=Path)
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
    raise AssertionError(f"unhandled command: {args.command}")
