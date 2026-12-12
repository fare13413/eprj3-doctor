"""把重放结果整理成「可以放心拿来判断」的图元表。

重放只解决「哪一行生效」，不解决「这条记录还该不该算数」。这个模块补第二件事。

规则和证据等级写清楚，免得以后自己都不信：

**Z1 僵尸填充**（依据：实测）
    `POURED` 的 id 是 `["POURED", 铺铜id]`。铺铜被删掉之后，它的 `POURED`
    仍然留在活对象里。本机 13 个真实工程里有 5 个存在这种情况，最极端的一个
    只剩 1 个 `POUR` 却挂着 5 个 `POURED`。这种填充不对应任何还活着的铺铜，
    当成铜算就会虚报铺铜面积，所以剔除。

**D1 几何退化**（依据：防御性）
    零长度线、线宽 <= 0 的线、顶点少于 3 的折线。13 个真实工程里 **0 例**——
    说明编辑器自己不写这种数据。这条只为外部生成或手工改过的文件兜底，
    免得坏数据把统计带偏。

**没有实现的规则，以及为什么**（这条比实现了什么更重要）：

* 「首尾不重合的闭合区域一律丢弃」：查无依据，而且官方
  `cn/pcb/shape.md` 写的是反过来的——「单多边形为首尾重合的一条不间断的线
  所描述的区域。如果首尾不重合需要将其自动重合。」要闭合，不要丢。
  实测 13 个文件里未闭合的 `POLY` / `REGION` / `POUR` 也是 0 例。
* 「起点终点重合的圆弧丢弃」：同样查无依据；而且 13 个文件里 PCB 文档一条
  `ARC` 都没有（`ARC` 只出现在 `SYMBOL` 文档里，是原理图圆弧，字段完全不同）。
* 「空文本丢弃」：实测 0 例。
"""

from __future__ import annotations

from dataclasses import dataclass

from .epro import Document, array_id

__all__ = [
    "Dropped",
    "Sanitized",
    "REASON_DEGENERATE_GEOMETRY",
    "REASON_ZOMBIE_POURED",
    "sanitize",
]

REASON_ZOMBIE_POURED = "僵尸填充：父级铺铜已不存在"
REASON_DEGENERATE_GEOMETRY = "几何退化：无法形成任何可判断的形状"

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


def _path_point_count(path: object) -> int:
    """数扁平路径里的坐标点个数（`[x0,y0,"L",x1,y1,…]`）。"""
    if not isinstance(path, list):
        return 0
    numbers = 0
    for value in path:
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            numbers += 1
    return numbers // 2


def _line_is_degenerate(inner: dict) -> bool:
    """零长度或线宽非正的走线。

    读不出来的字段不作为退化依据——那属于「数据不足」，交给上层如实报告，
    不能在这里悄悄少算一条线。
    """
    raw_width = inner.get("width")
    if isinstance(raw_width, (int, float)) and not isinstance(raw_width, bool):
        if raw_width <= 0:
            return True
    try:
        x0 = float(inner.get("startX"))
        y0 = float(inner.get("startY"))
        x1 = float(inner.get("endX"))
        y1 = float(inner.get("endY"))
    except (TypeError, ValueError):
        return False
    return (x1 - x0) ** 2 + (y1 - y0) ** 2 == 0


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
        if typ in _PATH_TYPES and _path_point_count(inner.get("path")) < 3:
            dropped.append(Dropped(key, typ, REASON_DEGENERATE_GEOMETRY))
            continue

        objects[key] = (typ, inner)

    return Sanitized(objects=objects, dropped=tuple(dropped))
