from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import __version__
from .analyze import analyze_project
from .inspect_media import inspect_project
from .project import init_project
from .proposal import approve_proposal, load_project_context, validate_proposal
from .qc import qc_passes, qc_render
from .render import render_project
from .timeline import compile_timeline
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
    inspect_parser = sub.add_parser("inspect")
    inspect_parser.add_argument("project", type=Path)
    inspect_parser.add_argument("--create-proxies", action="store_true")
    analyze_parser = sub.add_parser("analyze")
    analyze_parser.add_argument("project", type=Path)
    analyze_parser.add_argument("--model", default="large-v3")
    analyze_parser.add_argument(
        "--device", choices=("auto", "cuda", "cpu"), default="auto"
    )
    analyze_parser.add_argument("--force", action="store_true")
    validate_parser = sub.add_parser("validate-proposal")
    validate_parser.add_argument("project", type=Path)
    validate_parser.add_argument("file", type=Path)
    approve_parser = sub.add_parser("approve")
    approve_parser.add_argument("project", type=Path)
    approve_parser.add_argument("file", type=Path)
    compile_parser = sub.add_parser("compile")
    compile_parser.add_argument("project", type=Path)
    render_parser = sub.add_parser("render")
    render_parser.add_argument("project", type=Path)
    render_parser.add_argument("--dry-run", action="store_true")
    qc_parser = sub.add_parser("qc")
    qc_parser.add_argument("project", type=Path)
    qc_parser.add_argument("render", type=Path)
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
    if args.command == "inspect":
        try:
            summary = inspect_project(
                args.project,
                create_proxies=args.create_proxies,
            )
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"inspect failed: {exc}", file=sys.stderr)
            return 2
        print("SOURCE CODEC RESOLUTION PROXY")
        for source in summary.sources:
            proxy = (
                f"yes ({','.join(source.proxy_reasons)})"
                if source.proxy_required
                else "no"
            )
            print(
                f"{source.source_id} {source.codec} {source.resolution} proxy: {proxy}"
            )
        if summary.reused:
            print("inspect stage reused")
        return 0
    if args.command == "analyze":
        try:
            output_path = analyze_project(
                args.project,
                args.model,
                args.device,
                force=args.force,
            )
            analysis = json.loads(output_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"analyze failed: {exc}", file=sys.stderr)
            return 2
        summary = analysis["summary"]
        for status in ("completed", "reused", "failed"):
            source_ids = summary[status]
            print(f"{status}: {', '.join(source_ids) if source_ids else 'none'}")
        return 2 if summary["failed"] else 0
    if args.command == "validate-proposal":
        try:
            value = json.loads(args.file.read_text(encoding="utf-8"))
            manifest, durations = load_project_context(args.project)
            errors = validate_proposal(value, manifest, durations)
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            print(f"validate-proposal failed: {exc}", file=sys.stderr)
            return 2
        if errors:
            for error in errors:
                print(error, file=sys.stderr)
            return 2
        print("proposal is valid")
        return 0
    if args.command == "approve":
        try:
            approved_path = approve_proposal(args.project, args.file)
            approved = json.loads(approved_path.read_text(encoding="utf-8"))
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            print(f"approve failed: {exc}", file=sys.stderr)
            return 2
        print(approved_path)
        print(approved["approval_sha256"])
        return 0
    if args.command == "compile":
        try:
            otio_path, render_path = compile_timeline(args.project)
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            RuntimeError,
            json.JSONDecodeError,
        ) as exc:
            print(f"compile failed: {exc}", file=sys.stderr)
            return 2
        print(otio_path)
        print(render_path)
        return 0
    if args.command == "render":
        try:
            result = render_project(args.project, dry_run=args.dry_run)
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            RuntimeError,
            json.JSONDecodeError,
        ) as exc:
            print(f"render failed: {exc}", file=sys.stderr)
            return 2
        if isinstance(result, list):
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result)
        return 0
    if args.command == "qc":
        try:
            report = qc_render(args.project, args.render)
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            RuntimeError,
            json.JSONDecodeError,
        ) as exc:
            print(f"qc failed: {exc}", file=sys.stderr)
            return 2
        print(args.project / "qc" / "qc-report.json")
        return 0 if qc_passes(report) else 3
    raise AssertionError(f"unhandled command: {args.command}")
