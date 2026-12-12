"""`.eprj3` 文件夹工程的读取测试。

夹具全部现场合成，不入库：

* 官方示例工程（github.com/easyeda/easyeda-eprj3-format 的 `example/eprj3-example`）
  仓库没有 LICENSE，不适合复制进本仓库，只在 README 里记一次本机集成对照结果；
* 合成夹具用**真实数据的字段形状**——`POUR` 的 id 是裸 uuid，`POURED` 的 id 是
  `["POURED", <铺铜 uuid>]`（2026-12-12 从 555 板实测确认），别按想当然写。

最有价值的一条是「同一份设计，两种容器给出同一结论」：
`.eprj3` 与 `.epro2` 读出来的板级模型必须逐字段相等。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from eprj3_doctor.epro import (  # noqa: E402
    open_project,
    read_eprj3,
    read_epro2,
)
from eprj3_doctor.native import board_from_project  # noqa: E402


def line(type_: str, id_: str | None, ticket: int, inner: object) -> str:
    outer = {"type": type_, "ticket": ticket}
    if id_ is not None:
        outer["id"] = id_
    if inner is None:
        return json.dumps(outer, ensure_ascii=False) + "|||"
    return json.dumps(outer, ensure_ascii=False) + "||" + json.dumps(inner, ensure_ascii=False) + "|"


def dochead(doc_type: str, uuid: str, client: str = "c1") -> str:
    return line("DOCHEAD", None, 1, {"docType": doc_type, "uuid": uuid, "client": client})


# 一块「像 555 板」的最小 PCB：铜层、器件、走线、铺铜、板框，外加一条
# 0.05 mil 的退化走线（应当被剔除层吃掉，两种容器要丢得一样多）。
PCB_STREAM = "\n".join(
    [
        dochead("PCB", "pcb-uuid"),
        line("LAYER", '["LAYER",1]', 1, {"layerType": "TOP", "use": True}),
        line("LAYER", '["LAYER",2]', 1, {"layerType": "BOTTOM", "use": True}),
        line("LAYER", '["LAYER",11]', 1, {"layerType": "OUTLINE", "use": True}),
        line("LAYER", '["LAYER",15]', 1, {"layerType": "SIGNAL", "use": False}),
        line("LAYER", '["LAYER",16]', 1, {"layerType": "SIGNAL", "use": False}),
        line("COMPONENT", "comp-1", 1, {"x": 100.0, "y": -200.0, "layerId": 1}),
        line("COMPONENT", "comp-2", 1, {"x": 300.0, "y": -200.0, "layerId": 2}),
        line("ATTR", "a1", 1, {"parentId": "comp-1", "key": "Designator", "value": "R1"}),
        line("ATTR", "a2", 1, {"parentId": "comp-2", "key": "Designator", "value": "C1"}),
        line("NET", '["NET","GND"]', 1, {}),
        line(
            "LINE",
            "t1",
            1,
            {
                "layerId": 1,
                "netName": "GND",
                "startX": 0,
                "startY": 0,
                "endX": 30,
                "endY": 40,
                "width": 10,
            },
        ),
        line(
            "LINE",
            "t-short",
            1,
            {
                "layerId": 1,
                "netName": "GND",
                "startX": 0,
                "startY": 0,
                "endX": 0.05,
                "endY": 0,
                "width": 10,
            },
        ),
        line("POUR", "pour-1", 1, {"netName": "GND", "layerId": 1, "name": "GND@1"}),
        line("POUR", "pour-2", 1, {"netName": "VCC", "layerId": 1, "name": "VCC@1"}),
        line("POURED", '["POURED","pour-1"]', 1, {"pourFill": [[0, 0, 1, 1]]}),
        line("POURED", '["POURED","pour-2"]', 1, {"pourFill": []}),
        line(
            "POLY",
            "p1",
            1,
            {"layerId": 11, "path": [0, 0, "L", 0, -1000, 2000, -1000, 2000, 0]},
        ),
    ]
)

SCH_STREAM = "\n".join(
    [
        dochead("SCH_PAGE", "sch-uuid"),
        line("META", "META", 1, {"title": "P1"}),
        line("COMPONENT", "sc-1", 1, {"x": 0, "y": 0}),
    ]
)

PANEL_STREAM = "\n".join(
    [
        dochead("PANEL", "panel-uuid"),
        line("META", "META", 1, {"title": "Panel1"}),
    ]
)


def write_eprj3(root: Path, name: str = "Demo", index: bool = True) -> Path:
    """按官方目录结构落一个 `.eprj3` 工程。"""
    proj = root / f"{name}.eprj3"
    (proj / "pcb").mkdir(parents=True)
    (proj / "sch" / "Schematic1").mkdir(parents=True)
    (proj / "panel").mkdir(parents=True)
    if index:
        (proj / f"{name}.eprj3").write_text(
            json.dumps({"name": name, "format": "folder"}, ensure_ascii=False), encoding="utf-8"
        )
    (proj / "pcb" / "PCB1.epcb2").write_text(PCB_STREAM, encoding="utf-8")
    (proj / "sch" / "Schematic1" / "P1.esch2").write_text(SCH_STREAM, encoding="utf-8")
    (proj / "panel" / "Panel1.epan2").write_text(PANEL_STREAM, encoding="utf-8")
    return proj


def write_epro2(root: Path, name: str = "Demo") -> Path:
    """同一份设计打成 `.epro2` 归档，用来和 `.eprj3` 对答案。"""
    out = root / f"{name}.epro2"
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr(
            "project2.json",
            json.dumps({"title": name, "editorVersion": "4.1.100"}),
        )
        zf.writestr(f"{name}.epru", "\n".join([PCB_STREAM, SCH_STREAM, PANEL_STREAM]))
    return out


class TestReadEprj3(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_index_gives_project_name(self):
        proj = read_eprj3(write_eprj3(self.root, "我的板子"))
        self.assertEqual(proj.title, "我的板子")

    def test_all_document_domains_are_read(self):
        proj = read_eprj3(write_eprj3(self.root))
        kinds = {d.doc_type for d in proj.documents}
        self.assertEqual(kinds, {"PCB", "SCH_PAGE", "PANEL"})

    def test_pcb_document_is_found(self):
        proj = read_eprj3(write_eprj3(self.root))
        self.assertIsNotNone(proj.pcb)
        self.assertEqual(proj.pcb.uuid, "pcb-uuid")

    def test_missing_index_falls_back_to_folder_name(self):
        """索引丢了只该影响工程名，不该连图一起读不出来。"""
        proj = read_eprj3(write_eprj3(self.root, "Fallback", index=False))
        self.assertEqual(proj.title, "Fallback")
        self.assertIsNotNone(proj.pcb)

    def test_corrupt_index_falls_back_to_folder_name(self):
        proj_dir = write_eprj3(self.root, "Broken")
        (proj_dir / "Broken.eprj3").write_text("{ 这不是 JSON", encoding="utf-8")
        proj = read_eprj3(proj_dir)
        self.assertEqual(proj.title, "Broken")

    def test_folder_without_sources_raises(self):
        empty = self.root / "Empty.eprj3"
        empty.mkdir()
        with self.assertRaises(ValueError):
            read_eprj3(empty)

    def test_file_path_raises(self):
        not_dir = self.root / "x.eprj3"
        not_dir.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            read_eprj3(not_dir)


class TestOpenProject(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_directory_goes_to_eprj3(self):
        proj = open_project(write_eprj3(self.root, "Dir"))
        self.assertEqual(proj.title, "Dir")

    def test_zip_goes_to_epro2(self):
        proj = open_project(write_epro2(self.root, "Zip"))
        self.assertEqual(proj.title, "Zip")

    def test_bare_index_file_gets_actionable_error(self):
        """直接拖进索引文件是最容易犯的错，报错要说清楚该怎么办。"""
        bare = self.root / "Only.eprj3"
        bare.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            open_project(bare)
        self.assertIn("工程文件夹", str(ctx.exception))

    def test_missing_path_raises(self):
        with self.assertRaises(ValueError):
            open_project(self.root / "nope.epro2")


class TestSameAnswerFromBothContainers(unittest.TestCase):
    """同一份设计，`.eprj3` 与 `.epro2` 必须给出同一个板级模型。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.from_folder = board_from_project(read_eprj3(write_eprj3(self.root)))
        self.from_zip = board_from_project(read_epro2(write_epro2(self.root)))

    def tearDown(self):
        self._tmp.cleanup()

    def test_components_match(self):
        self.assertEqual(self.from_folder.components, self.from_zip.components)
        self.assertEqual(
            {c.designator for c in self.from_folder.components}, {"R1", "C1"}
        )

    def test_tracks_match(self):
        self.assertEqual(self.from_folder.tracks, self.from_zip.tracks)
        # 0.05 mil 那条被剔除层吃掉，只剩 50 mil 那条
        self.assertEqual(len(self.from_folder.tracks), 1)
        self.assertAlmostEqual(self.from_folder.tracks[0].length, 50.0)

    def test_pours_and_filled_keys_match(self):
        self.assertEqual(self.from_folder.pours, self.from_zip.pours)
        self.assertEqual(len(self.from_folder.pours), 2)
        # pour-2 的 pourFill 是空数组 —— 定义了但没材料化，不算数
        self.assertEqual(self.from_folder.poured_keys, frozenset({("GND", 1)}))

    def test_copper_layers_count_only_enabled_ones(self):
        # TOP/BOTTOM 启用；两条 SIGNAL 是 use:false 的内层声明，不能数进去
        self.assertEqual(self.from_folder.copper_layers, 2)
        self.assertEqual(self.from_folder.copper_layers, self.from_zip.copper_layers)

    def test_outline_matches(self):
        self.assertEqual(self.from_folder.outline_bbox, self.from_zip.outline_bbox)
        self.assertEqual(self.from_folder.outline_bbox, (0.0, -1000.0, 2000.0, 0.0))

    def test_geometry_gaps_are_the_same(self):
        """两种容器都缺焊盘与丝印几何，跳过报告要一致。"""
        for snap in (self.from_folder, self.from_zip):
            self.assertTrue(snap.has_pour_data)
            self.assertFalse(snap.has_pad_geometry)
            self.assertFalse(snap.has_silk_geometry)


class TestCheckDirectoryDiscovery(unittest.TestCase):
    """`check <目录>` 要能找到工程，不管文件夹名带不带 `.eprj3` 后缀。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_folder_with_suffix_is_found(self):
        from eprj3_doctor.cli import _build_context

        write_eprj3(self.root, "Suffixed")
        ctx = _build_context(self.root)
        self.assertIsNotNone(ctx.board)
        self.assertEqual(len(ctx.board.components), 2)

    def test_folder_without_suffix_but_with_index_is_found(self):
        """官方示例的文件夹名就没带后缀，不该因为这点什么都不读。"""
        from eprj3_doctor.cli import _build_context

        proj = write_eprj3(self.root, "NoSuffix")
        proj.rename(self.root / "NoSuffix")
        ctx = _build_context(self.root)
        self.assertIsNotNone(ctx.board)
        self.assertEqual(len(ctx.board.components), 2)


if __name__ == "__main__":
    unittest.main()
