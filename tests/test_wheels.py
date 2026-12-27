"""Independent numerical references for CutForge primary and log wheels."""
import unittest

import numpy as np

from cutforge.wheels import check, process


class TestWheels(unittest.TestCase):
    def test_neutral_preserves_values_outside_display_range_and_strided_inputs(self):
        rgba = np.random.default_rng(323).uniform(-.125, 5, size=(263, 269, 4)).astype(np.float32)
        source = rgba[..., :3]
        for op in ("wheels", "log_wheels"):
            check({"op": op})
            rendered = process(source, {"op": op}, 0)
            self.assertEqual(rendered.dtype, np.float32)
            self.assertFalse(np.shares_memory(rendered, source))
            np.testing.assert_array_equal(rendered, source)

    def test_primary_lift_gamma_gain_closed_form(self):
        data = np.array([[-.5, 0, .18], [.25, 1., 4.]], np.float32)
        node = {"op": "wheels", "lift": {"master": .125},
                "gamma": {"master": 1}, "gain": {"master": 1}}
        check(node)
        expected = data.astype(float)*.875+.125
        expected = np.sign(expected)*np.sqrt(np.abs(expected))*2
        np.testing.assert_allclose(process(data, node, 0), expected, rtol=0, atol=3e-7)
        self.assertLess(process(data, node, 0)[0, 0], 0)

    def test_log_zone_partition_and_half_stop_boundaries(self):
        stops = np.array([-6., -2., 0., 2., 6.])
        values = (.18*2**stops).astype(np.float32)
        data = np.repeat(values[:, None], 3, axis=1)
        node = {"op": "log_wheels", "low": -2, "high": 2, "softness": 1,
                "shadows": {"master": 2}, "mids": {"master": -1}, "highlights": {"master": 1}}
        check(node)
        expected = data * np.exp2([2., .5, -1., 0., 1.])[:, None]
        np.testing.assert_allclose(process(data, node, 0, "linear", True), expected, atol=4e-7)
        node.update(low=-.2, high=.2, softness=3)
        for name in ("shadows", "mids", "highlights"):
            node[name] = {"master": -1}
        np.testing.assert_array_equal(process(data, node, 0), data/2)

    def test_color_preserves_weighted_luma_both_encodings(self):
        rgb = np.random.default_rng(33).uniform(-.05, 1.5, (17, 33, 3)).astype(np.float32)
        weights = [(False, [.2126, .7152, .0722]),
                   (True, [.2722287168, .6740817658, .0536895174])]
        for linear, w in weights:
            for op, zones in [("wheels", ["lift", "gamma", "gain"]),
                              ("log_wheels", ["shadows", "mids", "highlights"])]:
                for key in zones:
                    node = {"op": op, key: {"hue": 33, "strength": .7}}
                    result = process(rgb, node, 0, "linear", linear)
                    self.assertGreater(float(np.max(np.abs(result-rgb))), 1e-4)
                    np.testing.assert_allclose(result@w, rgb@w, rtol=0, atol=4e-7)
            # A red lift at black with neutral master has a closed-form direction.
            node = {"op": "wheels", "lift": {"hue": 0, "strength": 1}}
            result = process(np.zeros((1, 3), np.float32), node, 0, "linear", linear)
            np.testing.assert_allclose(result[0], .18*(np.array([1., 0., 0.])-w[0]), atol=4e-8)

    def test_log_luminance_selects_AP1_or_709(self):
        red = np.array([[1., 0., 0.]], np.float32)
        node = {"op": "log_wheels", "low": -2, "high": .42, "softness": .1,
                "highlights": {"master": 1}}
        check(node)
        # Red falls above the transition in AP1 and below it in Rec.709.
        np.testing.assert_array_equal(process(red, node, 0, "linear", True), red*2)
        np.testing.assert_array_equal(process(red, node, 0, "linear", False), red)

    def test_animated_hue_strength_master_and_cutoffs(self):
        node = {"op": "wheels", "gain": {"master": [[0, 0], [10, 1]],
                "strength": [[0, 0], [10, 1]], "hue": [[0, 350], [10, 370]]}}
        check(node)
        gray = np.full((4, 3), .18, np.float32)
        expected = process(gray, {"op": "wheels", "gain": {
            "master": .5, "strength": .5, "hue": 0}}, 0)
        np.testing.assert_array_equal(process(gray, node, 5, "smooth"), expected)
        np.testing.assert_array_equal(process(gray, node, 9, "hold"), gray)
        node = {"op": "log_wheels", "low": [[0, -1], [8, 1]], "high": 2,
                "shadows": {"master": -1}, "softness": [[0, .1], [8, .2]]}
        check(node)
        np.testing.assert_array_equal(process(gray, node, 0), gray)
        np.testing.assert_array_equal(process(gray, node, 8), gray/2)

    def test_bad_controls_and_crossing_limits(self):
        for bad in [
            {"op": "wheels", "gamma": {"master": 3}},
            {"op": "log_wheels", "shadows": {"strength": True}},
            {"op": "log_wheels", "highlights": {"strength": -.01}},
            {"op": "log_wheels", "low": [[0, -1], [5, 1]], "high": .5},
            {"op": "log_wheels", "softness": 0},
            {"op": "wheels", "lift": {"hue": float("nan")}},
            {"op": "wheels", "gamma": {"strength": [[4, .1], [4, .9]]}},
            {"op": "wheels", "gain": {"unknown": 3}},
        ]:
            with self.subTest(node=bad), self.assertRaises(ValueError):
                check(bad)
