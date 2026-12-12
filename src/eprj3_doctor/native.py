"""从工程文件本身（`.epro2` / `.eprj3`）构造板级模型。

为什么要单独一层：六项检查吃的是 `BoardSnapshot`，而 `BoardSnapshot` 原先只能
从 `pcb dump` 快照来。这层把工程文件也翻译成同一个模型，检查代码一行不用改。

**能力边界（重要，不要用静默通过掩盖）**

工程文件里有、能可靠拿到的：

* 器件位号与层（`ATTR[key=Designator]` 的 `parentId` 指回 `COMPONENT`）
* 铜层走线（`LINE` 的 `netName` / `layerId` / 起止点 / 线宽）
* 铺铜定义（`POUR`）与材料化结果（`POURED`，id 里带铺铜 id）
* 板框包围盒、铜层数

工程文件里**没有**、或需要复刻编辑器内部算法才能得到的：

* **焊盘几何**：`PAD` 只存在于 `FOOTPRINT` 文档里，是封装局部坐标，要按器件位姿
  （位置/角度/镜像）变换到板坐标才能用。
* **丝印文字外框**：555 板的 PCB 文档里**一条 `STRING` 都没有**，丝印文字全是
  `ATTR`；而这些 `ATTR` 的 `x` / `y` 是 `null`，位置由编辑器的自动排版规则决定。
  要算出来等于复刻编辑器排版 + 字模宽度，做不到「可复现」这个要求。

所以这两项的 `has_*_geometry` 置 `False`，由 `checks.py` 报「跳过 + 原因」，
而不是让检查悄悄跑出一个空结果。EPRJ-030 因此仍需要 `board.json` 快照。
"""

from __future__ import annotations

from pathlib import Path

from .board import build_pcb_view
from .epro import Project, array_id, open_project
from .model import BoardSnapshot, Component, Pour, Track
from .sanitize import sanitize

__all__ = ["board_from_project", "load_native_board"]

_COPPER_TYPES = {"TOP", "BOTTOM", "SIGNAL"}


def board_from_project(project: Project) -> BoardSnapshot:
    """把工程文件翻译成板级模型。不含焊盘与丝印几何，见模块文档。"""
    view = build_pcb_view(project)  # 已经过剔除层，走线是干净的
    doc = project.pcb
    if doc is None:
        raise ValueError("工程里没有 PCB 文档")

    components = tuple(
        Component(designator=c.designator, layer=c.layer, pads=()) for c in view.components
    )

    tracks = tuple(
        Track(net=t.net, layer=t.layer, width=t.width, length=t.length) for t in view.tracks
    )

    clean = sanitize(doc)
    pours = tuple(
        Pour(
            net=str(inner.get("netName") or ""),
            layer=int(inner.get("layerId") or 0),
            name=str(inner.get("name") or ""),
        )
        for _, inner in clean.of_type("POUR")
    )

    # POURED 的 id 是 ["POURED", 铺铜id]；去 POUR 上取网络和层。
    #
    # 关键一点（2026-12-12 实测，555 板）：**POURED 存在 ≠ 铺铜已填充**。
    # 那块板文件里有 5 条 POURED，但 POUR3/POUR4/POUR5 的 `pourFill` 是空数组，
    # 而编辑器 `pcb dump` 只报 2 块材料化铜；两边一比，正好对上 EPRJ-001 报的
    # 「5 个铺铜里 3 个没有材料化铜」。所以「已填充」的判据是
    # **`pourFill` 非空**，不是「POURED 记录还在」。
    by_id = {key: inner for key, inner in clean.of_type("POUR")}
    poured_keys = set()
    for key, inner in clean.of_type("POURED"):
        fills = inner.get("pourFill")
        if not isinstance(fills, list) or not fills:
            continue  # 定义了但一格铜都没填出来，不算材料化
        parts = array_id(key)
        parent = parts[1] if len(parts) > 1 else ""
        pour = by_id.get(parent)
        if pour is None:
            # sanitize 已经剔掉僵尸填充，理论上到不了这里；真到了就不硬猜
            continue
        poured_keys.add((str(pour.get("netName") or ""), int(pour.get("layerId") or 0)))

    # 铜层数只能数「真正启用的」层：LAYER 里 32 个 SIGNAL 是内层声明，多数
    # `use: false`（两层板一个都没启用）。按 layerType 直接数会得出 34 这种错值。
    copper_layers = sum(
        1
        for _, inner in clean.of_type("LAYER")
        if str(inner.get("layerType") or "").upper() in _COPPER_TYPES and inner.get("use")
    )

    return BoardSnapshot(
        components=components,
        silk=(),
        tracks=tracks,
        pours=pours,
        poured_keys=frozenset(poured_keys),
        copper_layers=copper_layers,
        outline_bbox=view.outline_bbox,
        has_pour_data=True,
        has_pad_geometry=False,
        has_silk_geometry=False,
    )


def load_native_board(path: Path) -> BoardSnapshot:
    """从一份工程（`.epro2` 归档或 `.eprj3` 文件夹）构造板级模型。"""
    return board_from_project(open_project(path))
