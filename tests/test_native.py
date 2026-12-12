"""工程文件直读（`native.py`）的测试。

这里锁住两条最容易退化的行为：

1. **「POURED 存在」不等于「铺铜已填充」**。555 板的文件里有 5 条 POURED，
   其中 3 条 `pourFill` 是空数组，编辑器只认 2 块材料化铜。如果按「记录还在」
   判断，EPRJ-001 就永远不报——恰好漏掉它最该抓的那类问题。
2. **缺数据必须报「跳过」，不能静默通过**。工程文件里没有焊盘几何和丝印排版，
   EPRJ-030 因此没跑；这个事实要让读结果的人看见。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from eprj3_doctor.checks import Context, run_checks  # noqa: E402
from eprj3_doctor.epro import Project, parse_records, split_documents  # noqa: E402
from eprj3_doctor.native import board_from_project  # noqa: E402


def line(type_: str, id_: str | None, ticket: int, inner: object) -> str:
    outer = {"type": type_, "ticket": ticket}
    if id_ is not None:
        outer["id"] = id_
    if inner is None:
        return json.dumps(outer, ensure_ascii=False) + "|||"
    return json.dumps(outer, ensure_ascii=False) + "||" + json.dumps(inner, ensure_ascii=False) + "|"


def project_of(*body: str) -> Project:
    head = line("DOCHEAD", None, 1, {"docType": "PCB", "uuid": "pcb-1", "client": "c1"})
    docs = split_documents(parse_records("\n".join([head, *body])))
    return Project(title="t", editor_version="4.1.100", documents=docs)


def pour(name: str, net: str, layer: int = 1) -> str:
    return line(
        "POUR",
        f"pour-{name}",
        2,
        {"netName": net, "layerId": layer, "name": name, "path": [[0, 0, "L", 1, 0, 1, 1]]},
    )


def poured(pour_id: str, fills: int) -> str:
    body = [{"fill": True, "path": [[0, 0, "L", 1, 0, 1, 1]]} for _ in range(fills)]
    return line("POURED", json.dumps(["POURED", pour_id], separators=(",", ":")), 3, {"pourFill": body})


def layer(layer_id: int, layer_type: str, use: bool = True) -> str:
    return line(
        "LAYER",
        json.dumps(["LAYER", layer_id]),
        2,
        {"layerId": layer_id, "layerType": layer_type, "use": use},
    )


def component(uuid: str) -> str:
    return line("COMPONENT", uuid, 2, {"layerId": 1, "x": 0, "y": 0, "angle": 0, "attrs": {}})


def attr_designator(parent: str, name: str) -> str:
    return line("ATTR", f"{parent}a1", 2, {"parentId": parent, "key": "Designator", "value": name})


class TestPourFilledState(unittest.TestCase):
    def test_empty_pourfill_does_not_count_as_materialized(self):
        board = board_from_project(
            project_of(
                pour("P1", "GND"),
                pour("P2", "VSYS"),
                poured("pour-P1", fills=3),
                poured("pour-P2", fills=0),
            )
        )
        self.assertEqual(len(board.pours), 2)
        self.assertEqual(board.poured_keys, frozenset({("GND", 1)}))

    def test_eprj001_fires_for_pour_without_fill(self):
        project = project_of(
            pour("P1", "GND"),
            pour("P2", "VSYS"),
            poured("pour-P1", fills=2),
            poured("pour-P2", fills=0),
            pour("P3", "VBAT"),
            poured("pour-P3", fills=0),
        )
        findings = run_checks(Context(board=board_from_project(project)))
        pour_findings = [f for f in findings if f.rule_id == "EPRJ-001"]
        self.assertEqual(len(pour_findings), 1)
        self.assertIn("P2", pour_findings[0].detail)
        self.assertIn("P3", pour_findings[0].detail)
        self.assertNotIn("P1", pour_findings[0].detail)

    def test_all_filled_gives_no_finding(self):
        project = project_of(pour("P1", "GND"), poured("pour-P1", fills=1))
        findings = run_checks(Context(board=board_from_project(project)))
        self.assertEqual([f for f in findings if f.rule_id == "EPRJ-001"], [])


class TestBoardFacts(unittest.TestCase):
    def test_designators_come_from_attr(self):
        board = board_from_project(
            project_of(component("c1"), component("c2"), attr_designator("c1", "R1"), attr_designator("c2", "R2"))
        )
        self.assertEqual(board.designators, frozenset({"R1", "R2"}))

    def test_copper_layer_count(self):
        board = board_from_project(
            project_of(layer(1, "TOP"), layer(2, "BOTTOM"), layer(3, "TOP_SILK"), layer(11, "OUTLINE"))
        )
        self.assertEqual(board.copper_layers, 2)

    def test_unused_inner_layers_are_not_counted(self):
        """两层板会声明 32 个 SIGNAL 内层但一个都不启用；数它们会得出 34。"""
        board = board_from_project(
            project_of(
                layer(1, "TOP"),
                layer(2, "BOTTOM"),
                layer(15, "SIGNAL", use=False),
                layer(16, "SIGNAL", use=False),
            )
        )
        self.assertEqual(board.copper_layers, 2)

    def test_four_layer_board_counts_enabled_inner_layers(self):
        board = board_from_project(
            project_of(
                layer(1, "TOP"),
                layer(2, "BOTTOM"),
                layer(15, "SIGNAL", use=True),
                layer(16, "SIGNAL", use=True),
            )
        )
        self.assertEqual(board.copper_layers, 4)


class TestCapabilityHonesty(unittest.TestCase):
    def test_native_board_declares_missing_geometry(self):
        board = board_from_project(project_of())
        self.assertTrue(board.has_pour_data)
        self.assertFalse(board.has_pad_geometry)
        self.assertFalse(board.has_silk_geometry)
        self.assertEqual(board.silk, ())

    def test_silk_check_is_reported_as_skipped_not_passed(self):
        board = board_from_project(project_of(pour("P1", "GND"), poured("pour-P1", fills=1)))
        skips = []
        findings = run_checks(Context(board=board), skips=skips)
        skipped_ids = {s.rule_id for s in skips}
        self.assertIn("EPRJ-030", skipped_ids)
        self.assertNotIn("EPRJ-001", skipped_ids)
        silk_skip = next(s for s in skips if s.rule_id == "EPRJ-030")
        self.assertIn("焊盘", silk_skip.reason)
        self.assertEqual([f for f in findings if f.rule_id == "EPRJ-030"], [])

    def test_missing_bom_is_reported_as_skipped(self):
        skips = []
        run_checks(Context(), skips=skips)
        self.assertEqual(
            {s.rule_id for s in skips}, {"EPRJ-001", "EPRJ-020", "EPRJ-021", "EPRJ-030", "EPRJ-040"}
        )

    def test_only_filter_limits_skips(self):
        skips = []
        run_checks(Context(), only=frozenset({"EPRJ-040"}), skips=skips)
        self.assertEqual([s.rule_id for s in skips], ["EPRJ-040"])


if __name__ == "__main__":
    unittest.main()
