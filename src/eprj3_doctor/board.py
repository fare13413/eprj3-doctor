"""把 PCB 文档的重放结果解释成「板上的东西」。

只解释结构，不做判断。单位：V4 的 PCB 坐标是 mil（见官方 formatlog）。

已知的层号约定（实测）：layerId 1 = 顶层铜、2 = 底层铜、3 = 顶层丝印。
其余层从 LAYER 记录的 `layerType` 读，不写死。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .epro import Document, Project

__all__ = ["BoardComponent", "BoardTrack", "PcbView", "build_pcb_view"]

# 铜层判定（实测 layerType 取值：TOP / BOTTOM / SIGNAL(=内层)）
_COPPER_LAYER_TYPES = {"TOP", "BOTTOM", "SIGNAL"}


def _poly_points(path: object) -> list[tuple[float, float]]:
    """从 POLY 的 path 里取可靠的绝对坐标点。

    path 形如 `[x0, y0, "L", x1, y1, "L", …]`，也可能夹 `"ARC"` / `"CIRCLE"`。
    只取「起始点」和 `"L"` 之后的坐标对——它们的含义是确定的；
    ARC / CIRCLE 的参数含义尚未核实，一律跳过而不是猜。
    圆角板框的直边会给出真实的极值，跳过圆角不影响外框尺寸。
    """
    if not isinstance(path, list) or len(path) < 2:
        return []
    pts: list[tuple[float, float]] = []
    i = 0
    if not isinstance(path[0], str):
        try:
            pts.append((float(path[0]), float(path[1])))
        except (TypeError, ValueError):
            pass
        i = 2
    n = len(path)
    while i < n:
        token = path[i]
        if isinstance(token, str):
            i += 1
            if token.upper() == "L":
                while i + 1 < n and not isinstance(path[i], str):
                    try:
                        pts.append((float(path[i]), float(path[i + 1])))
                    except (TypeError, ValueError):
                        pass
                    i += 2
            else:
                while i < n and not isinstance(path[i], str):
                    i += 1
        else:
            i += 1
    return pts


def _array_id(key: str) -> list[str]:
    try:
        value = json.loads(key)
    except json.JSONDecodeError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


@dataclass(frozen=True)
class BoardComponent:
    designator: str
    uuid: str
    x: float
    y: float
    layer: int
    angle: float
    device: str


@dataclass(frozen=True)
class BoardTrack:
    net: str
    layer: int
    width: float
    length: float


@dataclass(frozen=True)
class PcbView:
    components: tuple[BoardComponent, ...]
    nets: tuple[str, ...]
    tracks: tuple[BoardTrack, ...]
    pad_nets: tuple[tuple[str, str, str], ...]
    layer_types: dict[int, str]
    outline_bbox: tuple[float, float, float, float] | None

    @property
    def designators(self) -> frozenset[str]:
        return frozenset(c.designator for c in self.components if c.designator)


def _device_name(attrs: dict) -> str:
    raw = attrs.get("DeviceName")
    if isinstance(raw, str):
        try:
            return str(json.loads(raw).get("name") or "")
        except json.JSONDecodeError:
            return raw
    return ""


def _build_layers(doc: Document) -> tuple[dict[int, str], dict[int, int]]:
    """返回 layerId -> layerType，以及 layerId -> 铜厚层序号（不区分时为空）。"""
    types: dict[int, str] = {}
    for key, inner in doc.of_type("LAYER"):
        parts = _array_id(key)
        if len(parts) < 2 or not parts[1].isdigit():
            continue
        types[int(parts[1])] = str(inner.get("layerType") or "").upper()
    return types


def build_pcb_view(project: Project) -> PcbView:
    doc = project.pcb
    if doc is None:
        raise ValueError("工程里没有 PCB 文档")

    layer_types = _build_layers(doc)

    # 位号在 ATTR 里，parentId 指回器件
    designators: dict[str, str] = {}
    for _, attr in doc.of_type("ATTR"):
        if attr.get("key") == "Designator":
            parent = str(attr.get("parentId") or "")
            value = str(attr.get("value") or "")
            if parent and value:
                designators[parent] = value

    components = []
    for key, comp in doc.of_type("COMPONENT"):
        attrs = comp.get("attrs") if isinstance(comp.get("attrs"), dict) else {}
        components.append(
            BoardComponent(
                designator=designators.get(key, ""),
                uuid=key,
                x=float(comp.get("x") or 0),
                y=float(comp.get("y") or 0),
                layer=int(comp.get("layerId") or 0),
                angle=float(comp.get("angle") or 0),
                device=_device_name(attrs),
            )
        )
    components.sort(key=lambda c: (c.designator == "", c.designator))

    nets: list[str] = []
    for key, _ in doc.of_type("NET"):
        parts = _array_id(key)
        if len(parts) >= 2:
            nets.append(parts[1])
    nets = sorted(n for n in set(nets) if n)

    tracks = []
    for _, line in doc.of_type("LINE"):
        layer = int(line.get("layerId") or 0)
        if layer_types.get(layer, "") not in _COPPER_LAYER_TYPES:
            continue
        x0, y0 = float(line.get("startX") or 0), float(line.get("startY") or 0)
        x1, y1 = float(line.get("endX") or 0), float(line.get("endY") or 0)
        tracks.append(
            BoardTrack(
                net=str(line.get("netName") or ""),
                layer=layer,
                width=float(line.get("width") or 0),
                length=((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5,
            )
        )

    pad_nets: list[tuple[str, str, str]] = []
    for key, inner in doc.of_type("PAD_NET"):
        parts = _array_id(key)
        comp = parts[1] if len(parts) > 1 else ""
        pad = parts[2] if len(parts) > 2 else ""
        pad_nets.append((comp, pad, str(inner.get("padNet") or "")))

    # 板框：OUTLINE 层上的 LINE 与 POLY 一起取包围盒
    xs: list[float] = []
    ys: list[float] = []
    for _, line in doc.of_type("LINE"):
        layer = int(line.get("layerId") or 0)
        if layer_types.get(layer, "") != "OUTLINE":
            continue
        for kx, ky in (("startX", "startY"), ("endX", "endY")):
            xs.append(float(line.get(kx) or 0))
            ys.append(float(line.get(ky) or 0))
    for _, poly in doc.of_type("POLY"):
        layer = int(poly.get("layerId") or 0)
        if layer_types.get(layer, "") != "OUTLINE":
            continue
        for px, py in _poly_points(poly.get("path")):
            xs.append(px)
            ys.append(py)
    outline = (min(xs), min(ys), max(xs), max(ys)) if xs and ys else None

    return PcbView(
        components=tuple(components),
        nets=tuple(nets),
        tracks=tuple(tracks),
        pad_nets=tuple(pad_nets),
        layer_types=layer_types,
        outline_bbox=outline,
    )
