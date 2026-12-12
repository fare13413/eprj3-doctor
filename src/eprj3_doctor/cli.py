"""命令行入口。

用法：
    python -m eprj3_doctor check <目录> [--format text|json] [--only EPRJ-020,...] [--no-redact]
    python -m eprj3_doctor inspect <.eprj3 文件夹 | .epro2 归档> [--format text|json]

目录里按文件名自动识别四种输入：
    board.json / bom.csv / placement.csv / gerber.zip
板级数据还可以放一个 `*.eprj3` 工程文件夹或 `*.epro2` 归档，直接读工程本身，
不必先导 board.json。缺哪个就跳过依赖它的检查，并在结果里说明跳过了什么。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .checks import Context, Skip, exit_code_for, run_checks
from .model import load_bom, load_board, load_gerber_names, load_placement
from .report import render_json, render_text

_EXIT_LABEL = {0: "通过", 1: "通过（有告警）", 2: "未通过（有阻断项）"}


def _looks_like_eprj3(path: Path) -> bool:
    """是不是一个 `.eprj3` 工程目录。

    两种都认：目录名以 `.eprj3` 结尾，或者目录里直接放着 `*.eprj3` 索引文件。
    后者是为了官方示例那种「文件夹名没带后缀」的情况——照规范它该带，
    但把下载下来的示例目录拖进检查目录时，不该因为少个后缀就什么都不读。
    """
    if not path.is_dir():
        return False
    if path.suffix.lower() == ".eprj3":
        return True
    return next(iter(path.glob("*.eprj3")), None) is not None


def _build_context(target: Path) -> Context:
    """按文件名收集输入。

    板级数据有三个来源，优先用信息更全的那个：
    `board.json`（pcb dump 快照，含焊盘与丝印排版）优先；
    其次目录里的 `*.eprj3` 工程文件夹（原生格式，每个文档一份纯文本，便于 diff）；
    最后 `*.epro2` 归档（同样能读器件/走线/铺铜，但焊盘几何与丝印排版都没有）。
    """
    from .native import load_native_board

    ctx = Context()

    board_json = target / "board.json"
    eprj3_dirs = sorted(p for p in target.iterdir() if _looks_like_eprj3(p))
    epro2_files = sorted(target.glob("*.epro2"))
    if board_json.exists():
        ctx.board = load_board(board_json)
    elif eprj3_dirs:
        ctx.board = load_native_board(eprj3_dirs[0])
    elif epro2_files:
        ctx.board = load_native_board(epro2_files[0])

    bom = target / "bom.csv"
    if bom.exists():
        ctx.bom = load_bom(bom)

    placement = target / "placement.csv"
    if placement.exists():
        ctx.placement = load_placement(placement)

    gerber = target / "gerber.zip"
    if gerber.exists():
        ctx.gerber_names = load_gerber_names(gerber)

    return ctx


def cmd_check(args: argparse.Namespace) -> int:
    target = Path(args.target)
    if not target.is_dir():
        print(f"不是目录：{target}", file=sys.stderr)
        return 3

    ctx = _build_context(target)
    only = frozenset(s.strip() for s in args.only.split(",") if s.strip()) if args.only else None

    skips: list[Skip] = []
    findings = run_checks(ctx, only=only, skips=skips)

    if args.format == "json":
        print(render_json(findings, target, no_redact=args.no_redact, skips=skips))
    else:
        print(render_text(findings, target, no_redact=args.no_redact, skips=skips))
    return exit_code_for(findings)


def _dropped_by_reason(view) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in view.dropped:
        out[item.reason] = out.get(item.reason, 0) + 1
    return out


def cmd_inspect(args: argparse.Namespace) -> int:
    """读一个 `.epro2` 归档或 `.eprj3` 工程文件夹，打印板级事实。只读，不做判断。"""
    from .board import build_pcb_view
    from .epro import open_project

    path = Path(args.file)
    if not path.exists():
        print(f"不存在：{path}", file=sys.stderr)
        return 3
    try:
        project = open_project(path)
    except (ValueError, OSError) as exc:
        print(f"读不出来：{exc}", file=sys.stderr)
        return 3
    view = build_pcb_view(project)
    label = path.name + ("/" if path.is_dir() else "")

    if args.format == "json":
        import json as _json

        payload = {
            "file": label,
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

    print(f"工程：{project.title}（编辑器 {project.editor_version or '未记录'}）")
    print(f"输入：{label}    文档数：{len(project.documents)}")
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
        description="嘉立创EDA 工程离线体检工具（直接读 .eprj3 / .epro2，也能读导出快照）",
    )
    p.add_argument("--version", action="version", version=f"eprj3-doctor {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="对一个目录跑全部检查")
    c.add_argument(
        "target",
        help="含 board.json / bom.csv / placement.csv / gerber.zip 或 *.eprj3 / *.epro2 的目录",
    )
    c.add_argument("--format", choices=("text", "json"), default="text")
    c.add_argument("--only", default="", help="只跑这些规则，逗号分隔，如 EPRJ-020,EPRJ-021")
    c.add_argument("--no-redact", action="store_true", help="输出原始路径（默认打码）")
    c.set_defaults(func=cmd_check)

    i = sub.add_parser("inspect", help="读一个工程，打印板级事实（只读）")
    i.add_argument("file", help=".eprj3 工程文件夹，或 .epro2 归档")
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
