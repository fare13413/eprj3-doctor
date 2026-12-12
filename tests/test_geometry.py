"""`path` 语法解析的测试。

覆盖五种写法，各自对应一个真实事故或真实数据：

* `R` 矩形模式——官方示例工程的板框就是它，早先算不出包围盒；
* `CIRCLE` 圆形模式——早先被「坐标数 ÷ 2」误判成退化而删掉；
* 复杂多边形（列表套列表）——`FILL` 的 path 就是这种；
* `ARC` / `C` ——只取终点，别把中间控制点算进极值。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from eprj3_doctor.geometry import path_is_degenerate, path_points  # noqa: E402


def bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


class TestLineMode(unittest.TestCase):
    def test_start_point_and_L_segments(self):
        pts = path_points([0, 0, "L", 10, 0, "L", 10, 5])
        self.assertEqual(pts, [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0)])


class TestRectMode(unittest.TestCase):
    """`["R", X, Y, width, height, rot, isCCW, round]`，X/Y 是左上角。"""

    def test_official_example_outline(self):
        """官方示例工程的真实数据：1475 × 940 mil。"""
        pts = path_points(["R", 0, 940, 1475, 940, 0, 0])
        self.assertEqual(bbox(pts), (0.0, 0.0, 1475.0, 940.0))

    def test_y_is_the_top_edge_not_the_bottom(self):
        """Y 是左上角的 Y，所以矩形往下长（y 向上时即 y 减小）。"""
        pts = path_points(["R", 100, 500, 200, 300, 0, 0])
        self.assertEqual(bbox(pts), (100.0, 200.0, 300.0, 500.0))

    def test_rotation_is_applied(self):
        """rot 非 0 时包围盒会变大——转轴未实测，只验证确实转了。"""
        flat = bbox(path_points(["R", 0, 100, 100, 100, 0, 0]))
        turned = bbox(path_points(["R", 0, 100, 100, 100, 45, 0]))
        self.assertEqual(flat, (0.0, 0.0, 100.0, 100.0))
        self.assertGreater(turned[2] - turned[0], flat[2] - flat[0] - 1e-9)

    def test_missing_params_are_degenerate_not_crash(self):
        self.assertEqual(path_points(["R"]), [])
        self.assertTrue(path_is_degenerate(["R"]))
        self.assertTrue(path_is_degenerate(["R", 0, 0]))


class TestCircleMode(unittest.TestCase):
    def test_extremes(self):
        self.assertEqual(
            bbox(path_points(["CIRCLE", 100, 200, 5, 1])), (95.0, 195.0, 105.0, 205.0)
        )

    def test_circle_is_not_degenerate(self):
        """这条是回归测试：早先「坐标数 ÷ 2」会把圆判成只有 2 个点。"""
        self.assertFalse(path_is_degenerate(["CIRCLE", 100, 200, 5, 1]))


class TestArcAndBezier(unittest.TestCase):
    def test_arc_takes_its_end_point(self):
        pts = path_points([0, 0, "ARC", 90, 10, 10])
        self.assertEqual(pts, [(0.0, 0.0), (10.0, 10.0)])

    def test_carc_same_shape(self):
        pts = path_points([0, 0, "CARC", 90, 10, 10])
        self.assertEqual(pts, [(0.0, 0.0), (10.0, 10.0)])

    def test_bezier_takes_only_the_end_point(self):
        """中间控制点会把包围盒撑大，所以不算进极值。"""
        pts = path_points([0, 0, "C", 10, 100, 20, 100, 30, 0])
        self.assertEqual(pts, [(0.0, 0.0), (30.0, 0.0)])
        self.assertEqual(bbox(pts), (0.0, 0.0, 30.0, 0.0))


class TestComplexPolygon(unittest.TestCase):
    def test_nested_polygons_are_flattened(self):
        path = [
            [0, 0, "L", 100, 0, "L", 100, 100],
            [10, 10, "L", 20, 10, "L", 20, 20],
        ]
        pts = path_points(path)
        self.assertEqual(len(pts), 6)
        self.assertEqual(bbox(pts), (0.0, 0.0, 100.0, 100.0))

    def test_rect_inside_complex_polygon(self):
        pts = path_points([["R", 0, 50, 50, 50, 0, 0]])
        self.assertEqual(bbox(pts), (0.0, 0.0, 50.0, 50.0))


class TestDegenerate(unittest.TestCase):
    def test_empty(self):
        for path in (None, [], "x", {}, [0], [0, 0]):
            with self.subTest(path=path):
                self.assertTrue(path_is_degenerate(path))

    def test_unknown_leading_token_is_not_guessed(self):
        self.assertEqual(path_points(["REKT", 0, 0, 10, 10]), [])
        self.assertTrue(path_is_degenerate(["REKT", 0, 0, 10, 10]))

    def test_two_point_line_is_degenerate(self):
        self.assertTrue(path_is_degenerate([0, 0, "L", 10, 0]))

    def test_triangle_is_fine(self):
        self.assertFalse(path_is_degenerate([0, 0, "L", 10, 0, "L", 5, 10]))


if __name__ == "__main__":
    unittest.main()
