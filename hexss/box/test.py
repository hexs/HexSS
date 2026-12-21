import unittest
import numpy as np
from hexss.box import Box


class TestBoxInitAndValidation(unittest.TestCase):
    def test_empty_box_state_and_errors(self):
        b = Box()
        self.assertIsNone(b.type)
        self.assertIsNone(b.size)
        self.assertEqual(repr(b), "Box(<empty>)")

        for prop in ("xywh", "xywhn", "xyxy", "xyxyn", "xy", "wh", "xyn", "whn", "x1y1", "x1y1n"):
            with self.subTest(prop=prop):
                with self.assertRaisesRegex(ValueError, "Box is empty"):
                    _ = getattr(b, prop)

        with self.assertRaisesRegex(ValueError, "Box is empty"):
            b.move(10, 10)
        with self.assertRaisesRegex(ValueError, "Box is empty"):
            b.scale(2.0)

    def test_unknown_and_duplicate_base_forms(self):
        with self.assertRaises(TypeError):
            Box(unknown_arg=(1, 2, 3, 4))

        with self.assertRaisesRegex(ValueError, "at most one base form"):
            Box(xywh=(10, 10, 20, 20), xyxy=(0, 0, 20, 20))

        with self.assertRaisesRegex(ValueError, "at most one base form"):
            Box(xywh=(10, 10, 20, 20), x1y1wh=(0, 0, 20, 20))

        with self.assertRaisesRegex(ValueError, "at most one base form"):
            Box(points=[(0, 0), (1, 1)], xywhn=(0.5, 0.5, 0.2, 0.2))

    def test_size_validation_and_chaining(self):
        b = Box(xywhn=(0.5, 0.5, 0.2, 0.4))
        for bad_size in ((0, 100), (100, 0), (-10, 50), (50, -10)):
            with self.subTest(bad_size=bad_size):
                with self.assertRaises(ValueError):
                    b.size = bad_size

        ret = b.set_size((200, 100))
        self.assertIs(ret, b)
        self.assertEqual(b.size, (200, 100))
        np.testing.assert_allclose(b.xywh, [100.0, 50.0, 40.0, 40.0])

    def test_missing_size_raises_on_cross_unit_access(self):
        ba = Box(xywh=(50, 50, 20, 20))
        for prop in ("xywhn", "xyxyn", "xyn", "whn", "x1y1n", "x1y1whn", "pointsn"):
            with self.subTest(prop=prop):
                with self.assertRaisesRegex(ValueError, "Image size is required"):
                    _ = getattr(ba, prop)

        bn = Box(xywhn=(0.5, 0.5, 0.2, 0.2))
        for prop in ("xywh", "xyxy", "xy", "wh", "x1y1", "x1y1wh", "points"):
            with self.subTest(prop=prop):
                with self.assertRaisesRegex(ValueError, "Image size is required"):
                    _ = getattr(bn, prop)


class TestBoxConversionsAndComponents(unittest.TestCase):
    def test_base_forms_roundtrip(self):
        size = (200, 100)
        b = Box(size=size, xywh=(100, 50, 40, 20))
        self.assertEqual(b.type, "box")
        np.testing.assert_allclose(b.xywh, [100, 50, 40, 20])
        np.testing.assert_allclose(b.xyxy, [80, 40, 120, 60])
        np.testing.assert_allclose(b.xywhn, [0.5, 0.5, 0.2, 0.2])
        np.testing.assert_allclose(b.xyxyn, [0.4, 0.4, 0.6, 0.6])
        np.testing.assert_allclose(b.points, [[80, 40], [120, 40], [120, 60], [80, 60]])
        np.testing.assert_allclose(b.pointsn, [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6]])

    def test_inverted_xyxy_and_negative_wh_auto_sorted(self):
        b_abs = Box(xyxy=(120, 90, 20, 30))
        np.testing.assert_allclose(b_abs.xyxy, [20, 30, 120, 90])
        np.testing.assert_allclose(b_abs.xywh, [70, 60, 100, 60])
        self.assertAlmostEqual(b_abs.area, 6000.0)

        b_norm = Box(xyxyn=(0.8, 0.9, 0.2, 0.1))
        np.testing.assert_allclose(b_norm.xyxyn, [0.2, 0.1, 0.8, 0.9])
        np.testing.assert_allclose(b_norm.xywhn, [0.5, 0.5, 0.6, 0.8])

        b_neg_wh = Box(xywh=(50, 50, -20, -40))
        np.testing.assert_allclose(b_neg_wh.wh, [20, 40])

    def test_component_init_combinations(self):
        b1 = Box(xy=(50, 60), wh=(20, 40))
        np.testing.assert_allclose(b1.xywh, [50, 60, 20, 40])

        b2 = Box(xyn=(0.5, 0.6), whn=(0.2, 0.4))
        np.testing.assert_allclose(b2.xywhn, [0.5, 0.6, 0.2, 0.4])

        b3 = Box(x1y1=(10, 20), wh=(30, 40))
        np.testing.assert_allclose(b3.x1y1, [10, 20])
        np.testing.assert_allclose(b3.wh, [30, 40])
        np.testing.assert_allclose(b3.xywh, [25, 40, 30, 40])

        b4 = Box(x1y1n=(0.1, 0.2), whn=(0.3, 0.4))
        np.testing.assert_allclose(b4.x1y1n, [0.1, 0.2])
        np.testing.assert_allclose(b4.whn, [0.3, 0.4])
        np.testing.assert_allclose(b4.xywhn, [0.25, 0.4, 0.3, 0.4])

    def test_switching_modes_clears_stale_storage(self):
        b = Box(xywh=(10, 10, 20, 20))
        self.assertIsNotNone(b._a)
        self.assertIsNone(b._n)

        b.xywhn = (0.5, 0.5, 0.2, 0.2)
        self.assertIsNone(b._a)
        self.assertIsNotNone(b._n)
        self.assertEqual(b.type, "box")

        b.points = [(0, 0), (10, 0), (10, 10)]
        self.assertIsNone(b._a)
        self.assertIsNone(b._n)
        self.assertIsNone(b._mode)
        self.assertEqual(b.type, "polygon")


class TestAnchorsAndAnchorWH(unittest.TestCase):
    ANCHORS = ("x1y1", "x1y2", "x2y1", "x2y2", "x1y", "x2y", "xy1", "xy2")

    def test_all_anchor_getters_and_setters_absolute(self):
        expected_initial = {
            "x1y1": (40, 20), "x1y2": (40, 80),
            "x2y1": (60, 20), "x2y2": (60, 80),
            "x1y":  (40, 50), "x2y":  (60, 50),
            "xy1":  (50, 20), "xy2":  (50, 80),
        }
        b = Box(xywh=(50, 50, 20, 60))
        for name, exp in expected_initial.items():
            with self.subTest(anchor=name):
                np.testing.assert_allclose(getattr(b, name), exp)

        # Moving each anchor keeps w/h unchanged
        for name in self.ANCHORS:
            with self.subTest(move_anchor=name):
                b_test = Box(xywh=(50, 50, 20, 60))
                setattr(b_test, name, (100, 200))
                np.testing.assert_allclose(getattr(b_test, name), [100, 200])
                np.testing.assert_allclose(b_test.wh, [20, 60])

    def test_all_anchor_getters_and_setters_normalized_without_size(self):
        for name in self.ANCHORS:
            with self.subTest(anchor_norm=name):
                bn = Box(xywhn=(0.5, 0.5, 0.2, 0.4))
                setattr(bn, f"{name}n", (0.25, 0.75))
                np.testing.assert_allclose(getattr(bn, f"{name}n"), [0.25, 0.75])
                np.testing.assert_allclose(bn.whn, [0.2, 0.4])

    def test_all_anchor_wh_and_whn_flat_and_nested(self):
        for name in self.ANCHORS:
            with self.subTest(anchor_wh=name):
                # Absolute: flat init + round-trip assignment + nested assignment
                prop_abs = f"{name}wh"
                ba = Box(**{prop_abs: (100, 200, 40, 60)})
                np.testing.assert_allclose(getattr(ba, name), [100, 200])
                np.testing.assert_allclose(ba.wh, [40, 60])
                np.testing.assert_allclose(getattr(ba, prop_abs), [100, 200, 40, 60])

                ba2 = Box()
                setattr(ba2, prop_abs, getattr(ba, prop_abs))  # flat ndarray round-trip
                np.testing.assert_allclose(ba2.xywh, ba.xywh)

                setattr(ba2, prop_abs, ((15, 25), (10, 30)))  # nested tuple input
                np.testing.assert_allclose(getattr(ba2, prop_abs), [15, 25, 10, 30])

                # Normalized: flat init + round-trip assignment + nested assignment (NO size required)
                prop_norm = f"{name}whn"
                bn = Box(**{prop_norm: (0.3, 0.7, 0.2, 0.4)})
                np.testing.assert_allclose(getattr(bn, f"{name}n"), [0.3, 0.7])
                np.testing.assert_allclose(bn.whn, [0.2, 0.4])
                np.testing.assert_allclose(getattr(bn, prop_norm), [0.3, 0.7, 0.2, 0.4])

                bn2 = Box()
                setattr(bn2, prop_norm, getattr(bn, prop_norm))  # flat ndarray round-trip
                np.testing.assert_allclose(bn2.xywhn, bn.xywhn)

                setattr(bn2, prop_norm, ((0.15, 0.25), (0.1, 0.3)))  # nested tuple input
                np.testing.assert_allclose(getattr(bn2, prop_norm), [0.15, 0.25, 0.1, 0.3])


class TestPolygonsAndOperations(unittest.TestCase):
    def test_polygon_validation_and_immutability(self):
        for bad_pts in ([], [1, 2, 3], [[1, 2, 3]]):
            with self.subTest(bad_pts=bad_pts):
                with self.assertRaises(ValueError):
                    Box(points=bad_pts)

        src = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]])
        b = Box(points=src)
        src[0, 0] = 999.0
        self.assertEqual(b.points[0, 0], 0.0)

        out = b.points
        out[0, 0] = -999.0
        self.assertEqual(b.points[0, 0], 0.0)

    def test_polygon_xyn_and_whn_setters_preserve_polygon(self):
        b = Box(pointsn=[(0.1, 0.1), (0.5, 0.1), (0.5, 0.3), (0.1, 0.3)])
        self.assertEqual(b.type, "polygon")

        b.xyn = (0.5, 0.5)
        self.assertEqual(b.type, "polygon")
        np.testing.assert_allclose(b.xyn, [0.5, 0.5])
        np.testing.assert_allclose(b.whn, [0.4, 0.2])

        b.whn = (0.8, 0.4)
        self.assertEqual(b.type, "polygon")
        np.testing.assert_allclose(b.xyn, [0.5, 0.5])
        np.testing.assert_allclose(b.whn, [0.8, 0.4])

    def test_polygon_xy_and_wh_setters_preserve_norm_storage(self):
        b = Box(size=(100, 200), pointsn=[(0.1, 0.1), (0.5, 0.1), (0.5, 0.3), (0.1, 0.3)])
        b.xy = (50, 100)
        self.assertIsNotNone(b._pointsn)
        self.assertIsNone(b._points)
        np.testing.assert_allclose(b.xy, [50, 100])

        b.wh = (60, 80)
        self.assertIsNotNone(b._pointsn)
        self.assertIsNone(b._points)
        np.testing.assert_allclose(b.wh, [60, 80])
        np.testing.assert_allclose(b.xy, [50, 100])

    def test_move_box_and_polygon_preserves_storage(self):
        # Normalized box without size
        bn = Box(xywhn=(0.3, 0.4, 0.2, 0.2))
        bn.move(0.1, -0.1)
        np.testing.assert_allclose(bn.xywhn, [0.4, 0.3, 0.2, 0.2])

        # Normalized box with size: both normalized=True and normalized=False
        bn2 = Box(size=(200, 100), xywhn=(0.5, 0.5, 0.2, 0.2))
        bn2.move(0.1, 0.2, normalized=True)
        np.testing.assert_allclose(bn2.xywhn, [0.6, 0.7, 0.2, 0.2])
        bn2.move(20, -10, normalized=False)
        np.testing.assert_allclose(bn2.xywhn, [0.7, 0.6, 0.2, 0.2])
        self.assertEqual(bn2._mode, "n")

        # Absolute box with normalized=True
        ba = Box(size=(200, 100), xywh=(100, 50, 40, 20))
        ba.move(0.1, 0.2, normalized=True)
        np.testing.assert_allclose(ba.xywh, [120, 70, 40, 20])
        self.assertEqual(ba._mode, "a")

        # Absolute polygon moved with normalized=True keeps _points storage
        bp = Box(size=(200, 100), points=[(0, 0), (20, 0), (20, 10)])
        bp.move(0.5, 0.5, normalized=True)
        self.assertIsNotNone(bp._points)
        self.assertIsNone(bp._pointsn)
        np.testing.assert_allclose(bp.points, [[100, 50], [120, 50], [120, 60]])

    def test_scale_about_bbox_center_vs_vertex_centroid(self):
        # Square with extra collinear vertex on top edge
        pts1 = [(0, 0), (10, 0), (10, 10), (0, 10)]
        pts2 = [(0, 0), (5, 0), (10, 0), (10, 10), (0, 10)]

        p1 = Box(points=pts1).scale(2.0, about_bbox_center=True)
        p2 = Box(points=pts2).scale(2.0, about_bbox_center=True)
        np.testing.assert_allclose(p1.xyxy, [-5, -5, 15, 15])
        np.testing.assert_allclose(p2.xyxy, [-5, -5, 15, 15])

        # Vertex centroid mode shifts toward top edge when extra top vertex exists
        p2_centroid = Box(points=pts2).scale(2.0, about_bbox_center=False)
        np.testing.assert_allclose(p2_centroid.xyxy, [-5, -4, 15, 16])

    def test_area_bbox_area_aspect_and_copy(self):
        # Right triangle (10 x 20): true area = 100, bbox_area = 200
        tri = Box(points=[(0, 0), (10, 0), (0, 20)])
        self.assertAlmostEqual(tri.area, 100.0)
        self.assertAlmostEqual(tri.bbox_area, 200.0)
        self.assertAlmostEqual(tri.aspect, 0.5)

        # Degenerate zero-height box -> inf aspect
        flat = Box(xywh=(10, 10, 20, 0))
        self.assertEqual(flat.aspect, float("inf"))

        # Deep copy independence
        tri_copy = tri.copy()
        tri_copy.move(50, 50)
        np.testing.assert_allclose(tri.x1y1, [0, 0])
        np.testing.assert_allclose(tri_copy.x1y1, [50, 50])


if __name__ == "__main__":
    unittest.main(verbosity=2)
