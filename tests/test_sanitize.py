"""剔除层（`sanitize`）的测试。

这一层只做两件事：剔掉父级已经不在的填充、剔掉几何上不可能成立的图元。
两条规则的证据等级不同（Z1 实测、D1 防御性），所以测试也分开写清楚：
* `TestZombiePoured` —— 实测在 5 个真实工程里出现过，必须有拦截；
* `TestDegenerateGeometry` —— 真实工程里 0 例，测试保证「真出现时不会漏掉」，
  同时也保证「字段缺失时不误删」。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from eprj3_doctor.board import build_pcb_view  # noqa: E402
from eprj3_doctor.epro import Project, parse_records, split_documents  # noqa: E402
from eprj3_doctor.sanitize import (  # noqa: E402
    REASON_DEGENERATE_GEOMETRY,
    REASON_TOO_SHORT_TRACK,
    REASON_ZOMBIE_POURED,
    sanitize,
)


def line(type_: str, id_: str | None, ticket: int, inner: object) -> str:
    outer = {"type": type_, "ticket": ticket}
    if id_ is not None:
        outer["id"] = id_
    if inner is None:
        return json.dumps(outer, ensure_ascii=False) + "|||"
    return json.dumps(outer, ensure_ascii=False) + "||" + json.dumps(inner, ensure_ascii=False) + "|"


def dochead(doc_type: str, uuid: str, client: str = "c1") -> str:
    return line("DOCHEAD", None, 1, {"docType": doc_type, "uuid": uuid, "client": client})


def build_pcb_stream(*body: str) -> list[str]:
    return [dochead("PCB", "pcb-1"), *body]


def doc_of(lines: list[str]):
    docs = split_documents(parse_records("\n".join(lines)))
    assert len(docs) == 1, docs
    return docs[0]


def project_of(lines: list[str]) -> Project:
    return Project(title="t", editor_version="v", documents=[doc_of(lines)])


def pour(pour_id: str) -> str:
    return line("POUR", pour_id, 2, {"netName": "GND", "layerId": 1, "name": "GND_TOP", "path": [[0, 0, "L", 1, 0, 1, 1]]})


def poured(pour_id: str) -> str:
    # 真实文件里数组型 id 是「转义后的 JSON 字符串」，测试照抄这个形态
    return line("POURED", json.dumps(["POURED", pour_id], separators=(",", ":")), 3, {"pourFill": []})


def copper_line(*, width: float | None = 10, start=(0.0, 0.0), end=(100.0, 0.0), layer=1) -> str:
    inner: dict[str, object] = {
        "netName": "GND",
        "layerId": layer,
        "startX": start[0],
        "startY": start[1],
        "endX": end[0],
        "endY": end[1],
    }
    if width is not None:
        inner["width"] = width
    return line("LINE", f"line{abs(hash((width, start, end, layer))) % 10**8:08d}", 2, inner)


class TestZombiePoured(unittest.TestCase):
    def test_poured_with_live_parent_is_kept(self):
        clean = sanitize(doc_of(build_pcb_stream(pour("p1"), poured("p1"))))
        self.assertEqual([t for t, _ in clean.objects.values()].count("POURED"), 1)
        self.assertEqual(clean.dropped, ())

    def test_poured_without_parent_is_dropped(self):
        clean = sanitize(doc_of(build_pcb_stream(poured("p1"))))
        self.assertEqual([t for t, _ in clean.objects.values()].count("POURED"), 0)
        self.assertEqual(len(clean.dropped), 1)
        self.assertEqual(clean.dropped[0].reason, REASON_ZOMBIE_POURED)

    def test_poured_becomes_zombie_after_parent_deleted(self):
        """铺铜被删（内层置空）之后，它的 POURED 就没人对应了。"""
        lines = build_pcb_stream(pour("p1"), poured("p1"), line("POUR", "p1", 9, None))
        clean = sanitize(doc_of(lines))
        self.assertEqual([t for t, _ in clean.objects.values()].count("POUR"), 0)
        self.assertEqual([t for t, _ in clean.objects.values()].count("POURED"), 0)
        self.assertEqual([d.reason for d in clean.dropped], [REASON_ZOMBIE_POURED])

    def test_zombie_does_not_touch_other_objects(self):
        lines = build_pcb_stream(poured("gone"), copper_line())
        clean = sanitize(doc_of(lines))
        self.assertEqual([t for t, _ in clean.objects.values()].count("LINE"), 1)
        self.assertEqual(clean.dropped_by_reason(), {REASON_ZOMBIE_POURED: 1})


class TestDegenerateGeometry(unittest.TestCase):
    def test_zero_length_line_is_dropped(self):
        clean = sanitize(doc_of(build_pcb_stream(copper_line(start=(5.0, 5.0), end=(5.0, 5.0)))))
        self.assertEqual([t for t, _ in clean.objects.values()].count("LINE"), 0)
        self.assertEqual(clean.dropped[0].reason, REASON_DEGENERATE_GEOMETRY)

    def test_zero_width_line_is_dropped(self):
        clean = sanitize(doc_of(build_pcb_stream(copper_line(width=0))))
        self.assertEqual([t for t, _ in clean.objects.values()].count("LINE"), 0)

    def test_missing_width_is_not_treated_as_degenerate(self):
        """字段缺失属于「数据不足」，不能在这里悄悄少算一条线。"""
        clean = sanitize(doc_of(build_pcb_stream(copper_line(width=None))))
        self.assertEqual([t for t, _ in clean.objects.values()].count("LINE"), 1)
        self.assertEqual(clean.dropped, ())

    def test_poly_with_two_points_is_dropped(self):
        poly = line("POLY", "poly1", 2, {"layerId": 11, "path": [0, 0, "L", 10, 10]})
        clean = sanitize(doc_of(build_pcb_stream(poly)))
        self.assertEqual([t for t, _ in clean.objects.values()].count("POLY"), 0)
        self.assertEqual(clean.dropped[0].reason, REASON_DEGENERATE_GEOMETRY)

    def test_poly_with_three_points_is_kept(self):
        poly = line("POLY", "poly1", 2, {"layerId": 11, "path": [0, 0, "L", 10, 0, 10, 10]})
        clean = sanitize(doc_of(build_pcb_stream(poly)))
        self.assertEqual([t for t, _ in clean.objects.values()].count("POLY"), 1)


class TestTooShortTrack(unittest.TestCase):
    """实体依据：同一块板同一时刻的 `.epro2` 与 `pcb dump` 逐段比对。

    编辑器读数 239 段、文件里 246 段，多出的 7 段全部 < 0.1 mil。
    所以这条不是猜的，是按编辑器自己的读数立起来的。
    """

    def test_sub_threshold_line_is_dropped(self):
        clean = sanitize(doc_of(build_pcb_stream(copper_line(end=(0.05, 0.0)))))
        self.assertEqual([t for t, _ in clean.objects.values()].count("LINE"), 0)
        self.assertEqual(clean.dropped[0].reason, REASON_TOO_SHORT_TRACK)

    def test_longest_observed_phantom_is_dropped(self):
        """实测里被丢的最长一段就是 0.099 mil，它必须被抓住。"""
        clean = sanitize(doc_of(build_pcb_stream(copper_line(end=(0.0, 0.099)))))
        self.assertEqual([d.reason for d in clean.dropped], [REASON_TOO_SHORT_TRACK])

    def test_line_above_threshold_is_kept(self):
        clean = sanitize(doc_of(build_pcb_stream(copper_line(end=(0.2, 0.0)))))
        self.assertEqual([t for t, _ in clean.objects.values()].count("LINE"), 1)
        self.assertEqual(clean.dropped, ())

    def test_reason_is_distinct_from_degenerate(self):
        """零长和「太短」分开记，方便以后按原因分别统计。"""
        clean = sanitize(
            doc_of(build_pcb_stream(copper_line(start=(1.0, 1.0), end=(1.0, 1.0)), copper_line(end=(0.05, 0.0))))
        )
        reasons = sorted(d.reason for d in clean.dropped)
        self.assertEqual(reasons, sorted([REASON_DEGENERATE_GEOMETRY, REASON_TOO_SHORT_TRACK]))


class TestPcbViewCarriesAudit(unittest.TestCase):
    def test_clean_board_drops_nothing(self):
        lines = build_pcb_stream(
            line("LAYER", json.dumps(["LAYER", 1]), 2, {"layerId": 1, "layerType": "TOP"}),
            copper_line(),
        )
        view = build_pcb_view(project_of(lines))
        self.assertEqual(len(view.tracks), 1)
        self.assertEqual(view.dropped, ())

    def test_degenerate_track_is_not_counted(self):
        lines = build_pcb_stream(
            line("LAYER", json.dumps(["LAYER", 1]), 2, {"layerId": 1, "layerType": "TOP"}),
            copper_line(),
            copper_line(start=(9.0, 9.0), end=(9.0, 9.0)),
        )
        view = build_pcb_view(project_of(lines))
        self.assertEqual(len(view.tracks), 1)
        self.assertEqual(len(view.dropped), 1)
        self.assertEqual(view.dropped[0].type, "LINE")


if __name__ == "__main__":
    unittest.main()
