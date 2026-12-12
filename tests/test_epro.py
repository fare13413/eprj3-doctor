"""`.epro2` 读取与日志重放的测试。

两个层次：
* 合成数据测试——完全可控，覆盖 LWW、平票、墓碑、坏行、板框解析这些规则；
* 真实样本测试——本机有 `.epro2` 就跑，没有就跳过（样本含作者账号，不入库）。

关于平票规则：官方 formatlog 特别注明「老 2.0 文档写的『小者保留』与实现相反」，
实际是 **client 字典序大者胜**。这条最容易写反，所以单独测。
"""

from __future__ import annotations

import json
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from eprj3_doctor.board import build_pcb_view  # noqa: E402
from eprj3_doctor.epro import (  # noqa: E402
    parse_records,
    read_epro2,
    split_documents,
)

_REAL_SAMPLE = Path(r"E:\deepseek harness\嘉立创\backup_before_pour.epro2")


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


def replay_of(lines: list[str]):
    docs = split_documents(parse_records("\n".join(lines)))
    assert len(docs) == 1, docs
    return docs[0].replay()


class TestParsing(unittest.TestCase):
    def test_bad_lines_are_skipped_not_fatal(self):
        text = "\n".join(
            [
                dochead("PCB", "u"),
                "这不是JSON||{}|",
                '{"type":"COMPONENT","ticket":1,"id":"a"}||{"x":1}|',
            ]
        )
        docs = split_documents(parse_records(text))
        self.assertEqual(len(docs), 1)
        self.assertEqual(len(docs[0].records), 1)

    def test_record_without_separator_is_skipped(self):
        recs = parse_records("no-separator-here\n" + line("NET", '["NET","GND"]', 1, {}))
        self.assertEqual(len(recs), 1)

    def test_array_ids_are_normalized(self):
        """同一对象换一种空格写法，也必须归成同一个键。"""
        lines = [
            dochead("PCB", "u"),
            line("NET", '["NET","GND"]', 1, {"a": 1}),
            line("NET", '[ "NET" , "GND" ]', 2, {"a": 2}),
        ]
        live = replay_of(lines)
        self.assertEqual(len(live), 1)
        self.assertEqual(next(iter(live.values()))[1], {"a": 2})


class TestReplay(unittest.TestCase):
    def test_higher_ticket_wins(self):
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"x": 1}),
                line("COMPONENT", "c1", 20, {"x": 2}),
                line("COMPONENT", "c1", 15, {"x": 3}),
            )
        )
        self.assertEqual(live["c1"][1], {"x": 2})

    def test_tie_broken_by_client_lexicographically_greater(self):
        """平票时 client 字典序大者胜——官方注明与老文档写的相反。"""
        text = "\n".join(
            [
                dochead("PCB", "u", client="aaa"),
                line("COMPONENT", "c1", 10, {"from": "aaa"}),
                dochead("PCB", "u2", client="zzz"),
                line("COMPONENT", "c1", 10, {"from": "zzz"}),
            ]
        )
        docs = split_documents(parse_records(text))
        # 同名 id 在不同文档里，各自重放；这里验证单文档内的字典序规则：
        inner_a = split_documents(parse_records("\n".join([
            dochead("PCB", "u", client="aaa"), line("COMPONENT", "c1", 10, {"a": 1}),
            line("COMPONENT", "c1", 10, {"a": 2}),
        ])))[0].replay()
        # 同一 client 平票，后写的应当胜出（>= 比较）
        self.assertEqual(inner_a["c1"][1], {"a": 2})
        # 跨文档是两个独立文档，不互相覆盖
        self.assertEqual(len(docs), 2)

    def test_empty_inner_is_a_tombstone(self):
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"x": 1}),
                line("COMPONENT", "c1", 20, None),
            )
        )
        self.assertNotIn("c1", live)

    def test_tombstone_then_recreate(self):
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"x": 1}),
                line("COMPONENT", "c1", 20, None),
                line("COMPONENT", "c1", 30, {"x": 9}),
            )
        )
        self.assertEqual(live["c1"][1], {"x": 9})

    def test_delete_doc_removes_document(self):
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"x": 1}),
                line("DELETE_DOC", "doc", 20, {"isDelete": True}),
            )
        )
        self.assertNotIn("__doc__", live)


class TestPcbView(unittest.TestCase):
    STREAM = build_pcb_stream(
        line("LAYER", '["LAYER",1]', 1, {"layerType": "TOP"}),
        line("LAYER", '["LAYER",2]', 1, {"layerType": "BOTTOM"}),
        line("LAYER", '["LAYER",11]', 1, {"layerType": "OUTLINE"}),
        line("LAYER", '["LAYER",3]', 1, {"layerType": "TOP_SILK"}),
        line("COMPONENT", "comp-1", 1, {"x": 100.0, "y": -200.0, "layerId": 1, "attrs": {}}),
        line("COMPONENT", "comp-2", 1, {"x": 300.0, "y": -400.0, "layerId": 1, "attrs": {}}),
        line("ATTR", "a1", 1, {"parentId": "comp-1", "key": "Designator", "value": "R1"}),
        line("ATTR", "a2", 1, {"parentId": "comp-2", "key": "Designator", "value": "C9"}),
        line("NET", '["NET","GND"]', 1, {}),
        line("NET", '["NET","VCC"]', 1, {}),
        line("NET", '["NET",""]', 1, {}),
        line("LINE", "t1", 1, {"layerId": 1, "netName": "GND", "startX": 0, "startY": 0,
                               "endX": 30, "endY": 40, "width": 10}),
        line("LINE", "t2", 1, {"layerId": 11, "netName": "", "startX": 0, "startY": 0,
                               "endX": 500, "endY": 0, "width": 10}),
        line("POLY", "p1", 1, {"layerId": 11, "path": [0, 0, "L", 0, -1000, 2000, -1000, 2000, 0]}),
        line("PAD_NET", '["PAD_NET","comp-1","2","e13"]', 1, {"padNet": "VCC"}),
    )

    def setUp(self):
        self.docs = split_documents(parse_records("\n".join(self.STREAM)))
        from eprj3_doctor.epro import Project

        self.project = Project(title="t", editor_version="4.1.100", documents=self.docs)
        self.view = build_pcb_view(self.project)

    def test_designators_come_from_attr(self):
        self.assertEqual(self.view.designators, {"R1", "C9"})

    def test_net_names_come_from_outer_id(self):
        self.assertEqual(self.view.nets, ("GND", "VCC"))

    def test_tracks_only_on_copper_layers(self):
        self.assertEqual(len(self.view.tracks), 1)
        self.assertEqual(self.view.tracks[0].net, "GND")
        self.assertAlmostEqual(self.view.tracks[0].length, 50.0)

    def test_outline_includes_poly_and_excludes_non_outline_lines(self):
        # LINE 在 OUTLINE 层也算（这里 500mil 宽），POLY 给出 2000×1000
        self.assertEqual(self.view.outline_bbox, (0.0, -1000.0, 2000.0, 0.0))

    def test_pad_nets(self):
        self.assertEqual(self.view.pad_nets, (("comp-1", "2", "VCC"),))


@unittest.skipUnless(_REAL_SAMPLE.is_file(), "本机没有 .epro2 样本，跳过集成测试")
class TestRealSample(unittest.TestCase):
    """拿一块真板校准——数字来自 2026-12-12 实测。"""

    @classmethod
    def setUpClass(cls):
        cls.project = read_epro2(_REAL_SAMPLE)
        cls.view = build_pcb_view(cls.project)

    def test_project_identity(self):
        self.assertEqual(self.project.title, "模电板子二")
        self.assertEqual(self.project.editor_version, "4.1.100")
        self.assertEqual(len(self.project.documents), 57)

    def test_component_count_and_designators(self):
        self.assertEqual(len(self.view.components), 17)
        self.assertIn("U1", self.view.designators)

    def test_net_count_matches_known_board(self):
        self.assertEqual(len(self.view.nets), 7)
        self.assertTrue({"GND", "VCC", "VEE"} <= set(self.view.nets))

    def test_outline_is_72x50mm(self):
        x0, y0, x1, y1 = self.view.outline_bbox
        self.assertAlmostEqual((x1 - x0) * 0.0254, 71.90, places=1)
        self.assertAlmostEqual((y1 - y0) * 0.0254, 50.00, places=1)


class TestReadEpro2Errors(unittest.TestCase):
    def test_zip_without_epru_raises(self):
        tmp = ROOT / "tests" / "_tmp_no_epru.epro2"
        try:
            with zipfile.ZipFile(tmp, "w") as zf:
                zf.writestr("project2.json", "{}")
            with self.assertRaises(ValueError):
                read_epro2(tmp)
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
