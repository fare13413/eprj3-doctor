"""把重放结果整理成「可以放心拿来判断」的图元表。

重放只解决「哪一行生效」，不解决「这条记录还该不该算数」。这个模块补第二件事。

规则和证据等级写清楚，免得以后自己都不信：

**2026-12-12 当天更正**：本文件第一版断言「静默丢弃规则查无依据」，当天下午
拿 `pcb dump` 当判据复核后**被推翻**——「亚 0.1 mil 走线不保留」这一条是真的
（见 D2）。教训：扫自己手边 13 个文件的结论，只能说明那 13 个文件，不能推广成
「编辑器不写这种数据」。

**Z1 僵尸填充**（依据：实测）
    `POURED` 的 id 是 `["POURED", 铺铜id]`。铺铜被删掉之后，它的 `POURED`
    仍然留在活对象里。本机 13 个真实工程里有 5 个存在这种情况，最极端的一个
    只剩 1 个 `POUR` 却挂着 5 个 `POURED`。这种填充不对应任何还活着的铺铜，
    当成铜算就会虚报铺铜面积，所以剔除。

**D1 几何退化**（依据：防御性）
    零长度线、线宽 <= 0 的线、顶点少于 3 的折线。13 个真实工程里 0 例，但那
    13 个文件里同样一条亚 0.1 mil 走线都没有，而 555 板有 7 段——所以「语料里
    没有」不等于「编辑器不写」。这条只作兜底，不当成已证实的行为。

**D2 亚 0.1 mil 走线**（依据：实测，2026-12-12，判据是编辑器自己的读数）
    同一块板（555 呼吸灯练习板）在同一时刻导出 `.epro2` 并执行 `pcb dump`，
    两边走线逐段比对（方向无关）：编辑器读数 239 段，文件里 246 段。多出的
    7 段长度分别是 0.01 / 0.01 / 0.0141 / 0.07 / 0.07 / 0.099 / 0.099 mil，
    合计 0.372 mil，与两边总长之差（22034.6562 vs 22035.0284）**完全相等**；
    反过来 dump 侧一段都不多。结论：**长度 < 0.1 mil 的走线编辑器不保留**，
    工具也不该报，否则就是报出板子上不存在的东西。

    **未知区间（诚实标注）**：本次只确定「≤ 0.099 被丢、≥ 1.81 被留」，
    中间 (0.099, 1.81] 没有样本，暂按 0.1 处理。要卡准需要专门做一块
    含 0.1 / 0.2 / 0.5 / 1 mil 走线的测试板。

    **适用范围**：实测依据只覆盖铜层走线；板框与丝印没做同样的比对，
    这里按同一阈值处理，属于假设而非实测。

**没有实现的规则，以及为什么**（这条比实现了什么更重要）：

* 「首尾不重合的闭合区域一律丢弃」：**两份官方文档说法相反**，先不做。
  v3 规范 `cn/pcb/shape.md`：「单多边形为首尾重合的一条不间断的线所描述的区域。
  如果首尾不重合需要将其自动重合。」——要闭合，不丢。
  而 V4 的 `FORMATLOG`（2026-12-04 条）：「要求闭合的图元（`POUR` / `REGION` /
  `TEARDROP` / …）`path` 首尾相距超过约 `0.1` mil 或形状无法闭合时，整条丢弃。」
  本机 13 个真实工程里未闭合的 `POLY` / `REGION` / `POUR` 是 0 例，
  没有样本能判定该按哪一份走，所以先不动——宁可少扔，不可错扔。
* 「起点终点重合的圆弧丢弃」：13 个文件里 PCB 文档一条 `ARC` 都没有
  （`ARC` 只出现在 `SYMBOL` 文档里，是原理图圆弧，字段完全不同），无样本可依。
* 「空文本丢弃」：实测 0 例。

**几何退化的判定走 `geometry.py`**：路径有五种写法（含 `["R",…]` 与
`["CIRCLE",…]` 两个独立模式），早先这里「坐标数 ÷ 2」的算法会把一条合法的
`CIRCLE` 折线误判成顶点不足而删掉，官方示例工程里就有现成的反例。
"""

from __future__ import annotations

from dataclasses import dataclass

from .epro import Document, array_id
from .geometry import path_is_degenerate

__all__ = [
    "Dropped",
    "Sanitized",
    "REASON_DEGENERATE_GEOMETRY",
    "REASON_TOO_SHORT_TRACK",
    "REASON_ZOMBIE_POURED",
    "TOO_SHORT_MIL",
    "sanitize",
]

REASON_ZOMBIE_POURED = "僵尸填充：父级铺铜已不存在"
REASON_DEGENERATE_GEOMETRY = "几何退化：无法形成任何可判断的形状"
REASON_TOO_SHORT_TRACK = "亚 0.1 mil 走线：编辑器不保留"

# 编辑器丢弃走线的长度阈值（mil）。实测依据见模块文档 D2。
TOO_SHORT_MIL = 0.1

# 会按路径点数判断退化的类型（path 是扁平坐标表）
_PATH_TYPES = frozenset({"POLY"})


@dataclass(frozen=True)
class Dropped:
    id: str
    type: str
    reason: str


@dataclass(frozen=True)
class Sanitized:
    """活对象表，已经剔掉不该算数的记录。"""

    objects: dict[str, tuple[str, dict]]
    dropped: tuple[Dropped, ...] = ()

    def of_type(self, *types: str) -> list[tuple[str, dict]]:
        """同 `Document.of_type`，但只返回干净的记录。"""
        wanted = set(types)
        return [
            (key, inner)
            for key, (typ, inner) in self.objects.items()
            if typ in wanted and isinstance(inner, dict)
        ]

    def dropped_by_reason(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self.dropped:
            out[item.reason] = out.get(item.reason, 0) + 1
        return out


def _line_geometry(inner: dict) -> tuple[float, float] | None:
    """返回 (长度, 线宽)；字段读不出来就返回 None（交给上层按「数据不足」处理）。"""
    try:
        x0 = float(inner.get("startX"))
        y0 = float(inner.get("startY"))
        x1 = float(inner.get("endX"))
        y1 = float(inner.get("endY"))
        width = float(inner.get("width"))
    except (TypeError, ValueError):
        return None
    return (((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5, width)


def _line_is_degenerate(inner: dict) -> bool:
    """线宽非正、或长度恰好为 0 的走线。

    读不出来的字段不作为退化依据——那属于「数据不足」，交给上层如实报告，
    不能在这里悄悄少算一条线。
    """
    geo = _line_geometry(inner)
    if geo is None:
        return False
    length, width = geo
    return width <= 0 or length == 0


def _line_is_too_short(inner: dict) -> bool:
    """长度在 (0, 0.1) mil 之间的走线——编辑器不保留，工具也不该报。

    长度恰好为 0 的那类由 `_line_is_degenerate` 先接走，理由分开记，
    便于以后按原因分别统计。
    """
    geo = _line_geometry(inner)
    if geo is None:
        return False
    length, _ = geo
    return 0 < length < TOO_SHORT_MIL


def sanitize(doc: Document) -> Sanitized:
    """对一份文档做 Z1 + D1 两条剔除，返回干净对象表与剔除清单。"""
    live = doc.replay()
    pour_ids = {key for key, (typ, _) in live.items() if typ == "POUR"}

    objects: dict[str, tuple[str, dict]] = {}
    dropped: list[Dropped] = []

    for key, (typ, inner) in live.items():
        if not isinstance(inner, dict):
            # 非对象型内层（数组/字符串）原样保留，避免这一层替别人做决定
            objects[key] = (typ, inner)
            continue

        # Z1 僵尸填充
        if typ == "POURED":
            parts = array_id(key)
            parent = parts[1] if len(parts) > 1 else ""
            if parent not in pour_ids:
                dropped.append(Dropped(key, typ, REASON_ZOMBIE_POURED))
                continue

        # D1 几何退化
        if typ == "LINE" and _line_is_degenerate(inner):
            dropped.append(Dropped(key, typ, REASON_DEGENERATE_GEOMETRY))
            continue
        # D2 亚 0.1 mil 走线
        if typ == "LINE" and _line_is_too_short(inner):
            dropped.append(Dropped(key, typ, REASON_TOO_SHORT_TRACK))
            continue
        if typ in _PATH_TYPES and path_is_degenerate(inner.get("path")):
            dropped.append(Dropped(key, typ, REASON_DEGENERATE_GEOMETRY))
            continue

        objects[key] = (typ, inner)

    return Sanitized(objects=objects, dropped=tuple(dropped))
