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


def _dropped_by_reason(view) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in view.dropped:
        out[item.reason] = out.get(item.reason, 0) + 1
    return out


def cmd_inspect(args: argparse.Namespace) -> int:
    """读一个 .epro2 工程，打印板级事实。只读，不做判断。"""
    from .board import build_pcb_view
    from .epro import read_epro2

    path = Path(args.file)
    if not path.is_file():
        print(f"不是文件：{path}", file=sys.stderr)
        return 3

    project = read_epro2(path)
    view = build_pcb_view(project)

    if args.format == "json":
        import json as _json

        payload = {
            "file": path.name,
            "title": project.title,
            "editorVersion": project.editor_version,
            "documents": len(project.documents),
            "pcb": {
                "components": [
                    {
                        "designator": c.designator,
                        "device": c.device,
                        "x": round(c.x, 3),
                        "y": round(c.y, 3),
                        "layer": c.layer,
                        "angle": c.angle,
                    }
                    for c in view.components
                ],
                "netCount": len(view.nets),
                "nets": list(view.nets),
                "trackCount": len(view.tracks),
                "padNetCount": len(view.pad_nets),
                "outlineMil": view.outline_bbox,
            },
            "sanitized": {
                "droppedCount": len(view.dropped),
                "byReason": _dropped_by_reason(view),
            },
        }
        print(_json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"工程：{project.title}（编辑器 {project.editor_version}）")
    print(f"文件：{path.name}    文档数：{len(project.documents)}")
    print()
    print(f"器件 {len(view.components)} 个：")
    for c in view.components[: args.show]:
        print(f"  {c.designator or '(无位号)':8s} {c.device[:28]:28s} x={c.x:9.3f} y={c.y:9.3f} 层{c.layer}")
    if len(view.components) > args.show:
        print(f"  …还有 {len(view.components) - args.show} 个")
    print()
    print(f"网络 {len(view.nets)} 个：{', '.join(view.nets[:10])}{' …' if len(view.nets) > 10 else ''}")
    print(f"铜层走线 {len(view.tracks)} 段；PAD_NET 关联 {len(view.pad_nets)} 条")
    if view.dropped:
        detail = "、".join(f"{reason.split('：')[0]} {n} 条" for reason, n in _dropped_by_reason(view).items())
        print(f"剔除 {len(view.dropped)} 条不该算数的记录：{detail}")
    if view.outline_bbox:
        x0, y0, x1, y1 = view.outline_bbox
        w, h = x1 - x0, y1 - y0
        print(
            f"板框包围盒：{w:.1f} × {h:.1f} mil"
            f"（{w * 0.0254:.2f} × {h * 0.0254:.2f} mm）"
        )
    else:
        print("板框：未找到 OUTLINE 层走线")
    return 0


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

    i = sub.add_parser("inspect", help="读一个 .epro2 工程，打印板级事实（只读）")
    i.add_argument("file", help=".epro2 工程归档路径")
    i.add_argument("--format", choices=("text", "json"), default="text")
    i.add_argument("--show", type=int, default=10, help="文本模式下列出前几个器件")
    i.set_defaults(func=cmd_inspect)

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
