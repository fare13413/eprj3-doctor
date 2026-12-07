"""命令行入口。

用法：
    python -m eprj3_doctor check <目录> [--format text|json] [--only EPRJ-020,...] [--no-redact]

目录里按文件名自动识别四种输入：
    board.json / bom.csv / placement.csv / gerber.zip
缺哪个就跳过依赖它的检查，并在结果里说明跳过了什么。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .checks import Context, exit_code_for, run_checks
from .model import load_bom, load_board, load_gerber_names, load_placement
from .report import render_json, render_text

_EXIT_LABEL = {0: "通过", 1: "通过（有告警）", 2: "未通过（有阻断项）"}


def _build_context(target: Path) -> tuple[Context, list[str]]:
    ctx = Context()
    skipped: list[str] = []

    board = target / "board.json"
    if board.exists():
        ctx.board = load_board(board)
    else:
        skipped.append("board.json（跳过 EPRJ-001 / EPRJ-030）")

    bom = target / "bom.csv"
    if bom.exists():
        ctx.bom = load_bom(bom)
    else:
        skipped.append("bom.csv（跳过 EPRJ-020 / EPRJ-021）")

    placement = target / "placement.csv"
    if placement.exists():
        ctx.placement = load_placement(placement)
    else:
        skipped.append("placement.csv（跳过 EPRJ-020 / EPRJ-021）")

    gerber = target / "gerber.zip"
    if gerber.exists():
        ctx.gerber_names = load_gerber_names(gerber)
    else:
        skipped.append("gerber.zip（跳过 EPRJ-040）")

    return ctx, skipped


def cmd_check(args: argparse.Namespace) -> int:
    target = Path(args.target)
    if not target.is_dir():
        print(f"不是目录：{target}", file=sys.stderr)
        return 3

    ctx, skipped = _build_context(target)
    if skipped and args.format == "text":
        for note in skipped:
            print(f"注意：未找到 {note}", file=sys.stderr)

    only = frozenset(s.strip() for s in args.only.split(",")) if args.only else None
    findings = run_checks(ctx, only=only)

    if args.format == "json":
        print(render_json(findings, target, no_redact=args.no_redact))
    else:
        print(render_text(findings, target, no_redact=args.no_redact))
    return exit_code_for(findings)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="eprj3-doctor",
        description="嘉立创EDA 工程离线体检工具（当前支持导出快照输入）",
    )
    p.add_argument("--version", action="version", version=f"eprj3-doctor {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="对一个导出快照目录跑全部检查")
    c.add_argument("target", help="含 board.json / bom.csv / placement.csv / gerber.zip 的目录")
    c.add_argument("--format", choices=("text", "json"), default="text")
    c.add_argument("--only", default="", help="只跑这些规则，逗号分隔，如 EPRJ-020,EPRJ-021")
    c.add_argument("--no-redact", action="store_true", help="输出原始路径（默认打码）")
    c.set_defaults(func=cmd_check)

    return p


def _ensure_utf8_stdout() -> None:
    """Windows 控制台默认不是 UTF-8，中文输出会乱码；CI 日志同样受影响。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
