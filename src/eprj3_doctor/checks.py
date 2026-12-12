"""检查项。一项一个函数，统一签名 (Context) -> list[Finding]。

严重级只有三档：
    error  阻断，退出码 2
    warn   告警，退出码 1
    info   仅提示，不影响退出码

证据等级写在 docs/立项说明.md 的规则清单里，代码里不重复表述为结论。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .model import Bom, BoardSnapshot

__all__ = ["Context", "Finding", "Skip", "CHECKS", "SPECS", "run_checks", "exit_code_for"]


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str
    title: str
    detail: str
    evidence: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Skip:
    """一项检查因为「缺数据」没跑。

    必须显式报出来：缺数据时如果静默返回空结果，读的人会当成「这一项通过了」，
    那比不检查更危险。
    """

    rule_id: str
    title: str
    reason: str


@dataclass
class Context:
    board: BoardSnapshot | None = None
    bom: Bom | None = None
    placement: frozenset[str] | None = None
    gerber_names: frozenset[str] | None = None


# ------------------------------------------------------------------ 工具


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


# ------------------------------------------------------------------ 检查项


def check_pour_filled(ctx: Context) -> list[Finding]:
    """EPRJ-001 铺铜定义与填充结果是否对得上。

    只看数据本身：定义了哪些铺铜、实际存在多少块材料化铜。
    对不上就提示「可能需要 rebuild」——不说这是 EDA 的缺陷，
    因为官方文档明确铺铜填充参与连通性判定，缺的往往是填充这一步。
    """
    if ctx.board is None:
        return []
    board = ctx.board
    if not board.pours:
        return []

    missing = [p for p in board.pours if (p.net, p.layer) not in board.poured_keys]
    if not missing:
        return []

    detail = "、".join(f"{p.name or '(未命名)'}@{p.layer}层[{p.net}]" for p in missing)
    return [
        Finding(
            rule_id="EPRJ-001",
            severity="warn",
            title="铺铜已定义但没有填充结果",
            detail=(
                f"共定义 {len(board.pours)} 个铺铜，其中 {len(missing)} 个没有对应的"
                f"材料化铜：{detail}。若此时直接跑连接性检查，这些铺铜覆盖的焊盘"
                f"会被判为未连接。"
            ),
            evidence={
                "pours": len(board.pours),
                "poured": len(board.poured_keys),
                "missing": [f"{p.name}@{p.layer}:{p.net}" for p in missing],
            },
        )
    ]


def check_bom_vs_pcb(ctx: Context) -> list[Finding]:
    """EPRJ-020 原理图 BOM 与 PCB 贴装集合是否一致。

    标记为 DNP 的行是「明确不贴」的，本就不该出现在 PCB 上，不参与比对。
    原始导出没有 DNP 列时，这些件会被当成应贴件报出来——这正是要拦的情况：
    BOM 没告诉贴片厂「这几个不贴」。
    """
    if ctx.bom is None or ctx.placement is None:
        return []

    populated: set[str] = set()
    dnp_designators: set[str] = set()
    for row in ctx.bom.rows:
        if row.dnp == "YES":
            dnp_designators.update(row.designators)
        else:
            populated.update(row.designators)

    pcb_set = ctx.placement
    only_bom = sorted(populated - pcb_set)
    only_pcb = sorted(pcb_set - populated)
    if not only_bom and not only_pcb:
        return []

    parts = []
    if only_bom:
        parts.append(f"BOM 说要贴而 PCB 没有：{', '.join(only_bom)}")
    if only_pcb:
        parts.append(f"PCB 有而 BOM 没有：{', '.join(only_pcb)}")
    dnp_note = (
        f"（另有 {len(dnp_designators)} 个位号已标记不贴，未计入）" if dnp_designators else ""
    )
    return [
        Finding(
            rule_id="EPRJ-020",
            severity="error",
            title="BOM 与 PCB 的器件集合不一致",
            detail=(
                f"BOM 中应贴 {len(populated)} 个位号{dnp_note}，PCB 共 {len(pcb_set)} 个。"
                + "；".join(parts)
                + "。照这份 BOM 下单会多买料或漏贴。"
            ),
            evidence={
                "only_in_bom": only_bom,
                "only_on_pcb": only_pcb,
                "dnp_excluded": sorted(dnp_designators),
            },
        )
    ]


def check_merged_row(ctx: Context) -> list[Finding]:
    """EPRJ-021 同一行里的位号贴装状态是否一致。

    BOM 按「同值同封装」合并行。如果一行里既有要贴的、又有不贴的，
    贴片厂拿到「数量 2」无法判断该贴几片。
    """
    if ctx.bom is None or ctx.placement is None:
        return []
    findings = []
    for row in ctx.bom.rows:
        on = [d for d in row.designators if d in ctx.placement]
        off = [d for d in row.designators if d not in ctx.placement]
        if on and off:
            findings.append(
                Finding(
                    rule_id="EPRJ-021",
                    severity="error",
                    title="一行里的位号贴装状态不一致",
                    detail=(
                        f"第 {row.line_no} 行（{row.value} / {row.footprint}）数量为 "
                        f"{len(row.designators)}，其中 {', '.join(on)} 要贴、"
                        f"{', '.join(off)} 不贴。按行下单无法决定贴几片。"
                    ),
                    evidence={
                        "line": row.line_no,
                        "value": row.value,
                        "populated": on,
                        "not_populated": off,
                    },
                )
            )
    return findings


def check_silk_over_pad(ctx: Context) -> list[Finding]:
    """EPRJ-030 位号丝印是否压到焊盘上。"""
    if ctx.board is None:
        return []
    board = ctx.board
    findings = []
    # 顶层丝印(3) 对 顶层焊盘(1)；底层同理，先做顶层。
    for text in board.silk:
        if text.kind != "attribute" or text.key != "Designator":
            continue
        if not text.visible or text.layer != 3:
            continue
        box = text.stroke_bbox
        if box is None:
            continue
        for comp in board.components:
            for pad in comp.pads:
                if pad.layer != 1:
                    continue
                if _overlap(box, pad.bbox):
                    findings.append(
                        Finding(
                            rule_id="EPRJ-030",
                            severity="warn",
                            title="位号丝印压到焊盘",
                            detail=(
                                f'位号 "{text.text}" 的丝印框压到 {comp.designator}.{pad.number} '
                                f"（焊盘 {pad.net or '无网络'}）。丝印在裸铜上会被工艺裁掉。"
                            ),
                            evidence={
                                "text": text.text,
                                "pad": f"{comp.designator}.{pad.number}",
                                "net": pad.net,
                            },
                        )
                    )
    return findings


# 两层板该有的层，缺任一即为制造包不完整
_REQUIRED_LAYER_SUFFIXES = {
    ".GTL": "顶层线路",
    ".GBL": "底层线路",
    ".GTO": "顶层丝印",
    ".GBO": "底层丝印",
    ".GTS": "顶层阻焊",
    ".GBS": "底层阻焊",
    ".GKO": "板框",
}


def check_gerber_package(ctx: Context) -> list[Finding]:
    """EPRJ-040 Gerber 包是否包含两层板应有的全部层与钻孔文件。"""
    if ctx.gerber_names is None:
        return []
    names = ctx.gerber_names
    upper = {n.upper(): n for n in names}

    missing = [
        f"{suffix}（{desc}）"
        for suffix, desc in _REQUIRED_LAYER_SUFFIXES.items()
        if not any(n.endswith(suffix.upper()) for n in upper)
    ]
    drill_count = sum(1 for n in upper if n.endswith(".DRL"))
    if drill_count == 0:
        missing.append(".DRL（钻孔文件）")

    if not missing:
        return []
    return [
        Finding(
            rule_id="EPRJ-040",
            severity="error",
            title="Gerber 包缺层",
            detail="缺少：" + "、".join(missing) + "。这样的包打不出完整的两层板。",
            evidence={"missing": missing, "files": sorted(names)},
        )
    ]


CHECKS: tuple[Callable[[Context], list[Finding]], ...] = (
    check_pour_filled,
    check_bom_vs_pcb,
    check_merged_row,
    check_silk_over_pad,
    check_gerber_package,
)


# ------------------------------------------------------------------ 数据前置条件
#
# 每项检查都会先问一句「我需要的输入在不在」。缺就报「跳过 + 原因」，
# 绝不静默返回空结果——空结果会被读成「这项通过了」。


def _need_pour(ctx: Context) -> str | None:
    if ctx.board is None:
        return "没有板级数据（board.json 或工程文件）"
    if not ctx.board.has_pour_data:
        return "板级数据里没有铺铜信息"
    return None


def _need_bom_and_placement(ctx: Context) -> str | None:
    if ctx.bom is None:
        return "没有 BOM（bom.csv）"
    if ctx.placement is None:
        return "没有贴装坐标（placement.csv）"
    return None


def _need_pad_and_silk(ctx: Context) -> str | None:
    if ctx.board is None:
        return "没有板级数据（board.json 或工程文件）"
    if not (ctx.board.has_pad_geometry and ctx.board.has_silk_geometry):
        return (
            "工程文件不含焊盘几何与丝印排版（焊盘在封装文档里是局部坐标，"
            "丝印位置由编辑器自动排版决定），这一项需要 board.json 快照"
        )
    return None


def _need_gerber(ctx: Context) -> str | None:
    if ctx.gerber_names is None:
        return "没有 Gerber 包（gerber.zip）"
    return None


SPECS: tuple[tuple[str, str, Callable[[Context], list[Finding]], Callable[[Context], str | None]], ...] = (
    ("EPRJ-001", "铺铜定义与填充结果是否对得上", check_pour_filled, _need_pour),
    ("EPRJ-020", "BOM 与 PCB 器件集合是否一致", check_bom_vs_pcb, _need_bom_and_placement),
    ("EPRJ-021", "同一行内贴装状态是否一致", check_merged_row, _need_bom_and_placement),
    ("EPRJ-030", "位号丝印是否压焊盘", check_silk_over_pad, _need_pad_and_silk),
    ("EPRJ-040", "Gerber 包是否缺层", check_gerber_package, _need_gerber),
)

_SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}


def run_checks(
    ctx: Context,
    only: frozenset[str] | None = None,
    skips: list[Skip] | None = None,
) -> list[Finding]:
    """跑全部检查。

    `skips` 传一个列表进来，缺数据而没跑的检查会以 `Skip` 追加进去。
    """
    findings: list[Finding] = []
    for rule_id, title, func, require in SPECS:
        if only and rule_id not in only:
            continue
        reason = require(ctx)
        if reason is not None:
            if skips is not None:
                skips.append(Skip(rule_id, title, reason))
            continue
        findings.extend(func(ctx))
    findings.sort(key=lambda f: (_SEVERITY_ORDER.get(f.severity, 9), f.rule_id))
    return findings


def exit_code_for(findings: list[Finding]) -> int:
    if any(f.severity == "error" for f in findings):
        return 2
    if any(f.severity == "warn" for f in findings):
        return 1
    return 0
