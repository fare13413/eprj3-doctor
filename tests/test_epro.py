"""`.epro2` 读取与日志重放的测试。

两个层次：
* 合成数据测试——完全可控，覆盖 LWW、平票、墓碑、坏行、板框解析这些规则；
* 真实样本测试——本机有 `.epro2` 就跑，没有就跳过（样本含作者账号，不入库）。

关于平票规则：V3 规范写的是「client 小者保留」，而 V4 的 FORMATLOG 明说
「老 2.0 文档『小者保留』的写法与实现相反，不可照抄」，实际是 **client 字典序大者胜**。
这条最容易写反，所以单独测。注意本机 942 个真实文档里平票 0 例——
这一条只能靠官方文档立住，测试只能保证「实现跟文档一致」。
"""

from __future__ import annotations

import json
import os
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


def _real_sample() -> Path | None:
    """真实样本路径，只从环境变量 `EPRJ3_DOCTOR_SAMPLE` 取。

    这里原先硬编码了一个本机绝对路径——等于把私人目录结构推到公开仓库里，
    2026-12-12 审计时发现并改掉。真实工程含作者账号，本来就不入库，
    所以改成「设了环境变量才跑集成测试」，没设就跳过。

    注意：`TestRealSample` 里的断言是**按模电板子二这块板标定的**（57 文档 /
    17 器件 / 7 网络 / 71.90 × 50.00 mm）。换成别的板子就会失败，那不代表代码错，
    只代表标定值对不上。所以设的时候要指向那块板的 `.epro2`：

        EPRJ3_DOCTOR_SAMPLE=<路径>/backup_before_pour.epro2
    """
    raw = os.environ.get("EPRJ3_DOCTOR_SAMPLE")
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_file() else None


_REAL_SAMPLE = _real_sample()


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
        """平票时 client 字典序大者胜——官方注明与老文档写的相反。

        要真的测到这条，两个 DOCHEAD 必须是**同一份文档**（docType + uuid 相同），
        记录才会被合到一起判优；uuid 不同就是两份文档，各判各的。
        """
        for order in (("aaa", "zzz"), ("zzz", "aaa")):
            with self.subTest(order=order):
                text = "\n".join(
                    [
                        dochead("PCB", "same-uuid", client=order[0]),
                        line("COMPONENT", "c1", 10, {"from": order[0]}),
                        dochead("PCB", "same-uuid", client=order[1]),
                        line("COMPONENT", "c1", 10, {"from": order[1]}),
                    ]
                )
                docs = split_documents(parse_records(text))
                self.assertEqual(len(docs), 1)
                # zzz > aaa，所以不管谁先写，留下的都是 zzz 那条
                self.assertEqual(docs[0].replay()["c1"][1], {"from": "zzz"})

    def test_ticket_beats_client(self):
        """ticket 优先于 client：client 大的 ticket 小，也得让位。"""
        text = "\n".join(
            [
                dochead("PCB", "same-uuid", client="zzz"),
                line("COMPONENT", "c1", 10, {"from": "zzz-t10"}),
                dochead("PCB", "same-uuid", client="aaa"),
                line("COMPONENT", "c1", 20, {"from": "aaa-t20"}),
            ]
        )
        docs = split_documents(parse_records(text))
        self.assertEqual(docs[0].replay()["c1"][1], {"from": "aaa-t20"})

    def test_same_client_same_ticket_last_wins(self):
        """同一终端连写两条平票记录，以最后一条为准（日志只追加）。"""
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"a": 1}),
                line("COMPONENT", "c1", 10, {"a": 2}),
            )
        )
        self.assertEqual(live["c1"][1], {"a": 2})

    def test_records_carry_their_own_client(self):
        """平票判优要用记录级 client，所以要能区分两个 DOCHEAD。"""
        text = "\n".join(
            [
                dochead("PCB", "same-uuid", client="aaa"),
                line("COMPONENT", "c1", 1, {"a": 1}),
                dochead("PCB", "same-uuid", client="zzz"),
                line("COMPONENT", "c2", 1, {"a": 2}),
            ]
        )
        docs = split_documents(parse_records(text))
        self.assertEqual(len(docs), 1)
        self.assertEqual({r.client for r in docs[0].records}, {"aaa", "zzz"})

    def test_distinct_uuids_are_not_merged(self):
        """uuid 不同的文档各自重放，不互相覆盖。"""
        text = "\n".join(
            [
                dochead("PCB", "u1", client="aaa"),
                line("COMPONENT", "c1", 10, {"a": 1}),
                dochead("PCB", "u2", client="zzz"),
                line("COMPONENT", "c1", 10, {"a": 2}),
            ]
        )
        self.assertEqual(len(split_documents(parse_records(text))), 2)

    def test_empty_uuid_documents_are_not_merged(self):
        """uuid 为空时不能合并，否则一批匿名文档会被并成一份。"""
        text = "\n".join(
            [
                dochead("PCB", ""),
                line("COMPONENT", "c1", 1, {"a": 1}),
                dochead("PCB", ""),
                line("COMPONENT", "c2", 1, {"a": 2}),
            ]
        )
        self.assertEqual(len(split_documents(parse_records(text))), 2)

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

    def test_delete_doc_removes_every_record(self):
        """文档级删除要让整篇文档的图元一起消失，不是只删一条。"""
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"x": 1}),
                line("NET", '["NET","GND"]', 11, {}),
                line("DELETE_DOC", "doc", 20, {"isDelete": True}),
            )
        )
        self.assertEqual(live, {})

    def test_delete_doc_empty_payload_does_not_delete(self):
        """官方提醒：`DELETE_DOC` 载荷发空串会被判成未删除，文档会「复活」。"""
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"x": 1}),
                line("DELETE_DOC", "doc", 20, None),
            )
        )
        self.assertIn("c1", live)

    def test_delete_doc_undone_by_later_ticket(self):
        """撤销删除：后一条 isDelete=false 的标记应当把文档留活。"""
        live = replay_of(
            build_pcb_stream(
                line("COMPONENT", "c1", 10, {"x": 1}),
                line("DELETE_DOC", "doc", 20, {"isDelete": True}),
                line("DELETE_DOC", "doc", 30, {"isDelete": False}),
            )
        )
        self.assertIn("c1", live)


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


class TestOutlineInRectMode(unittest.TestCase):
    """矩形模式的板框要能算出包围盒（官方示例工程就是这个形状）。"""

    @staticmethod
    def view_of(*body: str):
        from eprj3_doctor.epro import Project

        docs = split_documents(parse_records("\n".join(build_pcb_stream(*body))))
        return build_pcb_view(Project(title="t", editor_version="", documents=docs))

    def test_rect_poly_on_outline_layer(self):
        view = self.view_of(
            line("LAYER", '["LAYER",11]', 1, {"layerType": "OUTLINE"}),
            line("POLY", "p1", 1, {"layerId": 11, "path": ["R", 0, 940, 1475, 940, 0, 0]}),
        )
        self.assertEqual(view.outline_bbox, (0.0, 0.0, 1475.0, 940.0))

    def test_polytype_board_outline_without_layer(self):
        """`polyType` 也是板框判据——只看层号会漏掉这种写法。"""
        view = self.view_of(
            line("LAYER", '["LAYER",11]', 1, {"layerType": "OUTLINE"}),
            line(
                "POLY",
                "p1",
                1,
                {"layerId": 11, "polyType": "BOARD_OUTLINE", "path": ["R", 0, 10, 100, 20, 0, 0]},
            ),
        )
        self.assertEqual(view.outline_bbox, (0.0, -10.0, 100.0, 10.0))

    def test_rect_outline_is_not_dropped_as_degenerate(self):
        view = self.view_of(
            line("LAYER", '["LAYER",11]', 1, {"layerType": "OUTLINE"}),
            line("POLY", "p1", 1, {"layerId": 11, "path": ["R", 0, 940, 1475, 940, 0, 0]}),
        )
        self.assertEqual(view.dropped, ())


@unittest.skipUnless(
    _REAL_SAMPLE is not None,
    "未设置 EPRJ3_DOCTOR_SAMPLE（需指向模电板子二的 .epro2），跳过真实样本集成测试",
)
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
