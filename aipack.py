#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AIPack v3.12 OSS Clean.

Local, lossless project/ZIP/file -> TXT parts -> check -> restore.
No network. No model calls. Not an encryption tool.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from aipack_core_codec import json_dumps
from aipack_project_texts import (
    run_project_texts_pack,
    run_project_texts_check,
    run_project_texts_restore,
    run_project_texts_roundtrip_check,
    run_project_texts_file_roundtrip_check,
    run_project_texts_selftest,
    inspect_project_texts,
)

VERSION = "3.12 OSS-clean"


def _print(data: Dict[str, Any]) -> None:
    print(json_dumps(data))


def cmd_version(args: argparse.Namespace) -> int:
    print(f"AIPack {VERSION}")
    return 0


def cmd_texts(args: argparse.Namespace) -> int:
    report = run_project_texts_pack(
        Path(args.source),
        max_texts=args.max_texts,
        max_mb_per_text=args.max_mb_per_text,
        clean=args.clean,
        force=args.force,
    )
    print(report.get("decision", "PROJECT_TEXTS_READY"))
    print("out_dir:", report.get("out_dir"))
    print("upload_dir:", report.get("upload_dir"))
    _print(report)
    return 0 if report.get("ok") else 2


def cmd_check_texts(args: argparse.Namespace) -> int:
    report = run_project_texts_check(Path(args.source))
    report["inspect"] = inspect_project_texts(Path(args.source))
    print(report.get("decision", "PROJECT_TEXTS_CHECK_PASS"))
    _print(report)
    return 0 if report.get("ok") else 2


def cmd_restore_texts(args: argparse.Namespace) -> int:
    if args.extract and args.no_extract:
        raise SystemExit("--extract and --no-extract cannot be used together")
    if args.extract:
        extract = True
    elif args.no_extract:
        extract = False
    else:
        info = inspect_project_texts(Path(args.source))
        extract = info.get("recommended_restore") != "file"
    report = run_project_texts_restore(
        Path(args.source),
        out=Path(args.out) if args.out else None,
        extract=extract,
        force=args.force,
        keep_manifest=args.keep_manifest,
    )
    print(report.get("decision", "PROJECT_TEXTS_RESTORE_PASS"))
    print("output:", report.get("output"))
    _print(report)
    return 0 if report.get("ok") else 2


def cmd_roundtrip(args: argparse.Namespace) -> int:
    p = Path(args.source)
    if p.is_file():
        report = run_project_texts_file_roundtrip_check(
            p,
            max_texts=args.max_texts,
            max_mb_per_text=args.max_mb_per_text,
            clean=True,
        )
    else:
        report = run_project_texts_roundtrip_check(
            p,
            max_texts=args.max_texts,
            max_mb_per_text=args.max_mb_per_text,
            clean=True,
        )
    print(report.get("decision", "PROJECT_TEXTS_ROUNDTRIP_PASS"))
    _print(report)
    return 0 if report.get("ok") else 2


def cmd_inspect(args: argparse.Namespace) -> int:
    report = inspect_project_texts(Path(args.source))
    print(report.get("decision", "PROJECT_TEXTS_INSPECT_DONE"))
    _print(report)
    return 0 if report.get("ok") else 2


def cmd_selftest(args: argparse.Namespace) -> int:
    report = run_project_texts_selftest(Path.cwd(), clean=args.clean)
    print(report.get("decision", "PROJECT_TEXTS_SELFTEST_DONE"))
    _print(report)
    return 0 if report.get("ok") else 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="AIPack: lossless project/ZIP/file to TXT parts and restore")
    p.add_argument("--version", action="store_true", help="show version and exit")
    sub = p.add_subparsers(dest="command")

    t = sub.add_parser("texts", help="project folder / ZIP / file -> AIPack TXT parts")
    t.add_argument("source")
    t.add_argument("--max-texts", type=int, default=3)
    t.add_argument("--max-mb-per-text", type=float, default=None)
    t.add_argument("--clean", action="store_true", help="remove existing output folder first")
    t.add_argument("--force", action="store_true", help="overwrite existing output")
    t.set_defaults(func=cmd_texts)

    c = sub.add_parser("check-texts", help="verify AIPack TXT parts before restore")
    c.add_argument("source")
    c.set_defaults(func=cmd_check_texts)

    r = sub.add_parser("restore-texts", help="restore from AIPack TXT parts")
    r.add_argument("source")
    r.add_argument("--out", default=None)
    r.add_argument("--force", action="store_true")
    r.add_argument("--keep-manifest", action="store_true")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--extract", action="store_true", help="force folder extraction")
    g.add_argument("--no-extract", action="store_true", help="restore original archive/file bytes")
    r.set_defaults(func=cmd_restore_texts)

    rt = sub.add_parser("roundtrip", help="run source -> TXT -> restore verification")
    rt.add_argument("source")
    rt.add_argument("--max-texts", type=int, default=3)
    rt.add_argument("--max-mb-per-text", type=float, default=None)
    rt.set_defaults(func=cmd_roundtrip)

    i = sub.add_parser("inspect-texts", help="inspect TXT package restore type")
    i.add_argument("source")
    i.set_defaults(func=cmd_inspect)

    s = sub.add_parser("selftest", help="run built-in roundtrip tests")
    s.add_argument("--clean", action="store_true")
    s.set_defaults(func=cmd_selftest)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.version:
        return cmd_version(args)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
