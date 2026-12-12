"""把嘉立创EDA工程导出的数据读成内存模型。

当前支持的输入是「导出快照」，四件一组的目录：

    board.json      pcb dump --include-copper 的几何快照
    bom.csv         原理图 BOM 导出（制表符分隔）
    placement.csv   贴装坐标导出（制表符分隔）
    gerber.zip      Gerber 制造包

原生 .eprj3 直接解析尚未实现，见 docs/立项说明.md 第 4 节。
"""

from __future__ import annotations

import csv
import io
import json
import math
import zipfile
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------- 几何模型


@dataclass(frozen=True)
class Pad:
    number: str
    net: str
    layer: int
    x: float
    y: float
    width: float
    height: float
    shape: str
    rotation: float = 0.0

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        """焊盘的外接矩形，已计入旋转。

        不处理旋转时，斜放焊盘的外接矩形会偏小，丝印压盘会漏报。
        """
        hw, hh = self.width / 2, self.height / 2
        if not self.rotation:
            return (self.x - hw, self.y - hh, self.x + hw, self.y + hh)
        rad = math.radians(self.rotation)
        c, s = math.cos(rad), math.sin(rad)
        xs, ys = [], []
        for dx, dy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)):
            xs.append(self.x + dx * c - dy * s)
            ys.append(self.y + dx * s + dy * c)
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass(frozen=True)
class Component:
    designator: str
    layer: int
    pads: tuple[Pad, ...]


@dataclass(frozen=True)
class SilkText:
    text: str
    layer: int
    visible: bool
    kind: str
    key: str
    bbox: tuple[float, float, float, float] | None
    line_width: float = 0.0

    @property
    def stroke_bbox(self) -> tuple[float, float, float, float] | None:
        """把笔画宽度算进去的丝印外框。

        快照给的 BBox 是文字外框，不含笔画左右扩展的半个线宽；
        不算进去会把「丝印边压到焊盘」判成不压。
        """
        if self.bbox is None:
            return None
        if not self.line_width:
            return self.bbox
        half = self.line_width / 2
        minx, miny, maxx, maxy = self.bbox
        return (minx - half, miny - half, maxx + half, maxy + half)


@dataclass(frozen=True)
class Track:
    net: str
    layer: int
    width: float
    length: float


@dataclass(frozen=True)
class Pour:
    net: str
    layer: int
    name: str


@dataclass(frozen=True)
class BoardSnapshot:
    components: tuple[Component, ...]
    silk: tuple[SilkText, ...]
    tracks: tuple[Track, ...]
    pours: tuple[Pour, ...]
    poured_keys: frozenset[tuple[str, int]]
    copper_layers: int
    outline_bbox: tuple[float, float, float, float] | None
    # 数据完备性：工程文件直读时，焊盘与丝印排版拿不到，必须显式声明，
    # 否则依赖它们的检查会「什么都没查到」而被当成通过。
    has_pour_data: bool = True
    has_pad_geometry: bool = True
    has_silk_geometry: bool = True

    @property
    def designators(self) -> frozenset[str]:
        return frozenset(c.designator for c in self.components)


# ---------------------------------------------------------------- BOM 模型


@dataclass(frozen=True)
class BomRow:
    line_no: str
    designators: tuple[str, ...]
    value: str
    footprint: str
    supplier_part: str
    dnp: str | None


@dataclass(frozen=True)
class Bom:
    rows: tuple[BomRow, ...]

    @property
    def designators(self) -> frozenset[str]:
        out: set[str] = set()
        for row in self.rows:
            out.update(row.designators)
        return frozenset(out)

    def row_of(self, designator: str) -> BomRow | None:
        for row in self.rows:
            if designator in row.designators:
                return row
        return None


# ---------------------------------------------------------------- 读取函数


def _bbox(raw: dict | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    return (raw["MinX"], raw["MinY"], raw["MaxX"], raw["MaxY"])


def _read_text(path: Path) -> str:
    """按 BOM 前缀判断编码。

    嘉立创EDA 导出的 BOM 是 UTF-16LE（带 BOM），而 CLI 再导出的可能是 UTF-8，
    两种都真实存在，不能只认一种。
    """
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16-le").lstrip("\ufeff")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16-be").lstrip("\ufeff")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def _dict_rows(path: Path):
    text = _read_text(path)
    return list(csv.DictReader(io.StringIO(text), delimiter="\t"))


def load_board(path: Path) -> BoardSnapshot:
    data = json.loads(path.read_text(encoding="utf-8-sig"))

    components = []
    for raw in data.get("components") or []:
        pads = tuple(
            Pad(
                number=str(p.get("padNumber", "")),
                net=p.get("net") or "",
                layer=int(p.get("layer") or 0),
                x=float(p.get("x") or 0),
                y=float(p.get("y") or 0),
                width=float(p.get("width") or 0),
                height=float(p.get("height") or 0),
                shape=str(p.get("shape") or ""),
                rotation=float(p.get("rotation") or 0),
            )
            for p in raw.get("pads") or []
        )
        components.append(
            Component(
                designator=raw.get("designator") or "",
                layer=int(raw.get("layer") or 0),
                pads=pads,
            )
        )

    silk = []
    for raw in data.get("silk") or []:
        silk.append(
            SilkText(
                text=raw.get("Text") or "",
                layer=int(raw.get("Layer") or 0),
                visible=bool(raw.get("visible")),
                kind=raw.get("Kind") or "",
                key=raw.get("Key") or "",
                bbox=_bbox(raw.get("BBox")),
                line_width=float(raw.get("lineWidth") or 0),
            )
        )

    copper = data.get("copper") or {}
    tracks = []
    for raw in copper.get("lines") or []:
        x0, y0 = float(raw.get("startX") or 0), float(raw.get("startY") or 0)
        x1, y1 = float(raw.get("endX") or 0), float(raw.get("endY") or 0)
        length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
        tracks.append(
            Track(
                net=raw.get("net") or "",
                layer=int(raw.get("layer") or 0),
                width=float(raw.get("lineWidth") or 0),
                length=length,
            )
        )

    pours = tuple(
        Pour(net=raw.get("net") or "", layer=int(raw.get("layer") or 0), name=raw.get("pourName") or "")
        for raw in copper.get("pours") or []
    )
    poured_keys = frozenset(
        (raw.get("net") or "", int(raw.get("layer") or 0)) for raw in copper.get("poured") or []
    )

    outline = data.get("outline") or {}
    ob = outline.get("bbox") or {}

    return BoardSnapshot(
        components=tuple(components),
        silk=tuple(silk),
        tracks=tuple(tracks),
        pours=pours,
        poured_keys=poured_keys,
        copper_layers=int(data.get("copperLayers") or 0),
        outline_bbox=(
            (float(ob["minX"]), float(ob["minY"]), float(ob["maxX"]), float(ob["maxY"]))
            if ob
            else None
        ),
    )


def load_bom(path: Path) -> Bom:
    rows = []
    for raw in _dict_rows(path):
        designators = tuple(
            d.strip() for d in (raw.get("Designator") or "").split(",") if d.strip()
        )
        if not designators:
            continue
        dnp = (raw.get("DNP") or "").strip().upper() or None
        rows.append(
            BomRow(
                line_no=(raw.get("No.") or "").strip(),
                designators=designators,
                value=(raw.get("Value") or raw.get("Comment") or "").strip(),
                footprint=(raw.get("Footprint") or "").strip(),
                supplier_part=(raw.get("Supplier Part") or "").strip(),
                dnp=dnp,
            )
        )
    return Bom(rows=tuple(rows))


def load_placement(path: Path) -> frozenset[str]:
    out = set()
    for raw in _dict_rows(path):
        d = (raw.get("Designator") or "").strip()
        if d:
            out.add(d)
    return frozenset(out)


def load_gerber_names(path: Path) -> frozenset[str]:
    with zipfile.ZipFile(path) as zf:
        return frozenset(Path(n).name for n in zf.namelist())
