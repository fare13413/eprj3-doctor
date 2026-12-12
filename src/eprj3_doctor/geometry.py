"""单多边形 `path` 的解析——`POLY` / `REGION` / `POUR` / `FILL` 共用一套语法。

为什么要单独一层：`path` 有五种写法，而 `board.py`（算板框包围盒）和
`sanitize.py`（判几何退化）原先各自实现了一半，谁都不全。典型案例：
官方示例工程的板框是 `["R", 0, 940, 1475, 940, 0, 0]`，板框包围盒因此算不出来；
而 `["CIRCLE", cx, cy, r, isCCW]` 会被「坐标数 ÷ 2」判成顶点不足而**误删**。

规范（官方 v3 文档「多边形体系」一节，2026-12-12 核对）：

* 直线模式　`X Y L X Y X Y …`
* 圆弧模式　`startX startY ARC angle endX endY`；`CARC` 是圆心式，参数同形
* 贝塞尔　　`X1 Y1 C X2 Y2 X3 Y3 X4 Y4 …`（三阶，全是控制点）
* 矩形模式　`["R", X, Y, width, height, rot, isCCW, round]`，**独立模式，不与其他混用**
* 圆形模式　`["CIRCLE", cx, cy, r, isCCW]`，**独立模式**
* 复杂多边形 `[[单多边形1 外框], [单多边形2 内洞], …]`

关于 `R` 的 `X`/`Y`：规范写的是「左上坐标」。本地 PCB 文件 Y 轴向上，所以「左上」
意味着 `Y` 是矩形**上边**、矩形占 `y ∈ [Y - height, Y]`。这不是猜的：拿官方示例
验证，器件 y 落在 118–521，只有按这个读法（板框 y ∈ [0, 940]）器件才在板内，
另一种读法（y ∈ [940, 1880]）会把 12 个器件全推到板外。

**没算准的部分，写在这里而不是装作支持**：

* `R` 的 `rot` 非 0 时，绕 `(X, Y)` 旋转——转轴未实测（示例语料里 rot 全为 0），
  只在有旋转矩形时才有影响，板框一般是正的。
* 圆弧只取端点，圆弧真正鼓出去的那一段极值没算（圆角板框的直边仍给出真实极值）。
* 贝塞尔只取终点，中间控制点不算进极值——控制点会把包围盒撑大。
* `round`（圆角半径）不影响包围盒，忽略。
"""

from __future__ import annotations

import math

__all__ = ["path_points", "path_is_degenerate"]

Rect = tuple[float, float]


def _numbers_until_next_token(path: list, start: int) -> tuple[list[float], int]:
    """从 `start` 开始吃连续数字，返回 (数字表, 停下的位置)。"""
    out: list[float] = []
    i = start
    n = len(path)
    while i < n:
        value = path[i]
        if isinstance(value, bool) or isinstance(value, str):
            break
        try:
            out.append(float(value))
        except (TypeError, ValueError):
            break
        i += 1
    return out, i


def _rect_points(path: list) -> list[Rect]:
    """`["R", X, Y, width, height, rot, isCCW, round]` → 四个角点。"""
    values, _ = _numbers_until_next_token(path, 1)
    if len(values) < 4:
        return []
    x, y, width, height = values[:4]
    rot = values[4] if len(values) > 4 else 0.0
    corners = [(x, y), (x + width, y), (x + width, y - height), (x, y - height)]
    if not rot:
        return corners
    rad = math.radians(rot)
    cos, sin = math.cos(rad), math.sin(rad)
    return [
        (x + (cx - x) * cos - (cy - y) * sin, y + (cx - x) * sin + (cy - y) * cos)
        for cx, cy in corners
    ]


def _circle_points(path: list) -> list[Rect]:
    """`["CIRCLE", cx, cy, r, isCCW]` → 四个极值点。"""
    values, _ = _numbers_until_next_token(path, 1)
    if len(values) < 3:
        return []
    cx, cy, r = values[:3]
    return [(cx - r, cy), (cx + r, cy), (cx, cy - r), (cx, cy + r)]


def path_points(path: object) -> list[Rect]:
    """取 path 里的绝对坐标点（用于包围盒与退化判断）。

    复杂多边形（列表套列表）会把所有子多边形的点摊平返回。
    """
    if not isinstance(path, list) or not path:
        return []

    if isinstance(path[0], list):  # 复杂多边形
        out: list[Rect] = []
        for part in path:
            out.extend(path_points(part))
        return out

    first = path[0]
    if isinstance(first, str):
        token = first.upper()
        if token == "R":
            return _rect_points(path)
        if token == "CIRCLE":
            return _circle_points(path)
        return []  # 规范里没有以别的指令开头的写法，不猜

    points: list[Rect] = []
    try:
        points.append((float(path[0]), float(path[1])))
    except (IndexError, TypeError, ValueError):
        return []

    i = 2
    n = len(path)
    while i < n:
        token = path[i]
        if not isinstance(token, str):
            i += 1
            continue
        kind = token.upper()
        values, i = _numbers_until_next_token(path, i + 1)
        if kind == "L":
            for k in range(0, len(values) - 1, 2):
                points.append((values[k], values[k + 1]))
        elif kind in ("ARC", "CARC"):
            # angle endX endY —— 只取终点，圆弧鼓出去的那段不算
            if len(values) >= 3:
                points.append((values[-2], values[-1]))
        elif kind == "C":
            # 全是控制点，只取终点；中间控制点会把包围盒撑大
            if len(values) >= 2:
                points.append((values[-2], values[-1]))
    return points


def path_is_degenerate(path: object) -> bool:
    """有效点少于 3 个就无法构成任何可判断的形状（含空 path、参数不全的 R / CIRCLE）。"""
    return len(path_points(path)) < 3
