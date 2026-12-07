"""对真实工程夹具的检查用例。

夹具全部来自一块真实做过的板子（555 呼吸灯练习板，projectUuid
33a0c946cf8841658001345e2f0e2af9），不是伪造数据：
  board.json     修丝印之前的几何快照，天然带缺陷
  bom.csv        原理图原始导出（UTF-16LE），有合并行问题
  bom-fixed.csv  按贴装状态拆开后的修正版，用于验证「修好之后不再报」
  placement.csv  贴装坐标（26 个器件）
  gerber.zip     Gerber 制造包（15 个文件）

运行：
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from eprj3_doctor.checks import (  # noqa: E402
    Context,
    check_bom_vs_pcb,
    check_gerber_package,
    check_merged_row,
    check_pour_filled,
    check_silk_over_pad,
    exit_code_for,
    run_checks,
)
from eprj3_doctor.model import (  # noqa: E402
    load_bom,
    load_board,
    load_gerber_names,
    load_placement,
)

FIXTURE = ROOT / "tests" / "fixtures" / "555-breathing"


def make_context(bom_name: str = "bom.csv") -> Context:
    return Context(
        board=load_board(FIXTURE / "board.json"),
        bom=load_bom(FIXTURE / bom_name),
        placement=load_placement(FIXTURE / "placement.csv"),
        gerber_names=load_gerber_names(FIXTURE / "gerber.zip"),
    )


class TestModelLoading(unittest.TestCase):
    def test_raw_bom_is_utf16_and_parses(self):
        """原始导出是 UTF-16LE，必须能读，且读出 24 行。"""
        bom = load_bom(FIXTURE / "bom.csv")
        self.assertEqual(len(bom.rows), 24)
        self.assertEqual(len(bom.designators), 31)

    def test_placement_has_26(self):
        self.assertEqual(len(load_placement(FIXTURE / "placement.csv")), 26)

    def test_board_snapshot_basics(self):
        board = load_board(FIXTURE / "board.json")
        self.assertEqual(len(board.components), 26)
        self.assertEqual(board.copper_layers, 2)

    def test_gerber_has_all_layers(self):
        names = load_gerber_names(FIXTURE / "gerber.zip")
        self.assertEqual(len(names), 15)
        self.assertTrue(any(n.endswith(".GTL") for n in names))


class TestBomChecks(unittest.TestCase):
    def test_eprj020_finds_five_missing_on_pcb(self):
        findings = check_bom_vs_pcb(make_context())
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].rule_id, "EPRJ-020")
        self.assertEqual(findings[0].severity, "error")
        self.assertEqual(findings[0].evidence["only_in_bom"], ["C1", "R3", "R4", "R5", "R7"])

    def test_eprj021_catches_merged_r7_r9_row(self):
        findings = check_merged_row(make_context())
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.rule_id, "EPRJ-021")
        self.assertEqual(f.evidence["line"], "16")
        self.assertEqual(f.evidence["populated"], ["R9"])
        self.assertEqual(f.evidence["not_populated"], ["R7"])

    def test_fixed_bom_reports_nothing(self):
        """按贴装状态拆开后，这两项应当不再报——证明检查判定的是真问题。"""
        ctx = make_context("bom-fixed.csv")
        self.assertEqual(check_bom_vs_pcb(ctx), [])
        self.assertEqual(check_merged_row(ctx), [])


class TestBoardChecks(unittest.TestCase):
    def test_eprj001_pours_without_fill(self):
        findings = check_pour_filled(make_context())
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].evidence["pours"], 5)
        nets = sorted(f.split("@")[1].split(":")[1] for f in findings[0].evidence["missing"])
        self.assertEqual(nets, ["+5V", "VBAT", "VSYS"])

    def test_eprj030_finds_silk_over_pad(self):
        findings = check_silk_over_pad(make_context())
        texts = sorted(f.evidence["text"] for f in findings)
        # 线上检查器报了 3 处（D2 / R1 / U4）；本实现按快照 BBox 加笔画宽度判定，
        # D2 那处间隙 1.98 mil 判不重叠，因此只稳定复现 2 处。差异已写入 README。
        self.assertEqual(texts, ["R1", "U4"])


class TestGerberChecks(unittest.TestCase):
    def test_complete_package_passes(self):
        self.assertEqual(check_gerber_package(make_context()), [])

    def test_missing_layer_is_caught(self):
        tmp = FIXTURE.parent / "_tmp_partial.zip"
        try:
            with zipfile.ZipFile(tmp, "w") as zf:
                zf.writestr("Gerber_TopLayer.GTL", "x")
                zf.writestr("Drill_NPTH_Through.DRL", "x")
            ctx = Context(gerber_names=load_gerber_names(tmp))
            findings = check_gerber_package(ctx)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].severity, "error")
            self.assertIn("底层线路", "".join(findings[0].evidence["missing"]))
        finally:
            tmp.unlink(missing_ok=True)


class TestExitCodes(unittest.TestCase):
    def test_clean_bom_still_warns(self):
        """修好 BOM 后仍有丝印告警，退出码应当是 1 而不是 0 或 2。"""
        findings = run_checks(make_context("bom-fixed.csv"))
        self.assertEqual(exit_code_for(findings), 1)

    def test_raw_bom_blocks(self):
        findings = run_checks(make_context())
        self.assertEqual(exit_code_for(findings), 2)

    def test_only_filter(self):
        findings = run_checks(make_context(), only=frozenset({"EPRJ-020"}))
        self.assertEqual([f.rule_id for f in findings], ["EPRJ-020"])


if __name__ == "__main__":
    unittest.main()
