"""Numerical checks on film response, without color cards or downloaded examples."""
import math
import unittest

import numpy as np

from cutforge.film import PARAMS, apply_film


def expose(rgb, op, **params):
    return apply_film(rgb, op, params, 17, 1, True)


def impulse(n=129):
    frame = np.zeros((n, n, 3), dtype=np.float32)
    frame[n//2, n//2] = 8
    return frame


def correlation(a, b):
    return np.corrcoef(a.ravel(), b.ravel())[0, 1]


class FilmTests(unittest.TestCase):
    def test_float_output_zero_amount_and_no_mutation(self):
        rgb = np.random.default_rng(1223).uniform(-.4, 4, (27, 39, 4))[..., :3]
        initial = rgb.copy()
        for op in PARAMS:
            bypass = apply_film(rgb, op, {"amount": 0}, 0, 0, False)
            np.testing.assert_array_equal(bypass, initial.astype(np.float32))
            actual = expose(rgb, op)
            self.assertEqual(actual.dtype, np.float32)
            self.assertEqual(actual.shape, rgb.shape)
            self.assertTrue(np.isfinite(actual).all())
            self.assertFalse(np.shares_memory(rgb, actual))
        np.testing.assert_array_equal(rgb, initial)

    def test_legacy_gamma_round_trip_and_exposure(self):
        source = np.full((40, 50, 3), .4, np.float32)
        source[18:23, 20:25, :] = 1.2
        source[0, 0] = -.05
        decoded = np.sign(source) * np.abs(source) ** 2.4
        for op in PARAMS:
            expected = apply_film(decoded, op, {}, 0, 0, True)
            result = apply_film(source, op, {}, 0, 0, False)
            np.testing.assert_allclose(np.sign(result) * np.abs(result)**2.4, expected, atol=5e-7)

    def test_ap1_and_legacy_red_luminance(self):
        # A unit red source has Y=0.2722287 in ACEScg and Y=0.2126 in Rec.709.
        src = np.zeros((53, 53, 3), dtype=np.float32)
        src[26, 26] = (1, 0, 0)
        params = {"threshold": .24, "knee": 0}
        for op in ("halation", "bloom"):
            linear = apply_film(src, op, params, 0, 0, True)
            legacy = apply_film(src, op, params, 0, 0, False)
            self.assertGreater(linear[26, 27, 0], 0)
            np.testing.assert_array_equal(legacy, src)

    def test_reject_invalid_parameters(self):
        src = impulse(9)
        cases = [
            ("bloom", {"radius": 0}), ("halation", {"knee": 1.01}),
            ("bloom", {"threshold": float("nan")}), ("bloom", {"size": 1}),
            ("bloom", {"amount": 1.0001}), ("grain", {"amount": -.01}),
            ("grain", {"chroma": True}), ("grain", {"seed": -1}), ("other", {}),
        ]
        for op, params in cases:
            with self.subTest(op=op, params=params), self.assertRaises(ValueError):
                expose(src, op, **params)
        with self.assertRaises(ValueError):
            expose(src[..., :2], "grain")
        with self.assertRaises(ValueError):
            expose(src.astype(np.uint8), "halation")
        src[0, 0] = np.inf
        with self.assertRaises(ValueError):
            expose(src, "bloom")

    def test_grain_independent_frames_nodes_and_seed(self):
        rgb = np.full((181, 237, 3), .18, np.float32)
        def render(t=9, i=1, seed=8):
            return apply_film(rgb, "grain", {"seed": seed}, t, i, True)
        first = render()
        for other in (render(t=10), render(i=2), render(seed=4)):
            self.assertLess(abs(correlation(first, other)), .07)
        np.testing.assert_array_equal(first, render())

    def test_grain_exposure_dependence_and_mean(self):
        def gray(level):
            img = np.full((311, 266, 3), level, np.float32)
            return expose(img, "grain", amount=.015)
        middle = gray(.18)
        self.assertAlmostEqual(float(np.mean(middle)), .18, delta=.0006)
        self.assertAlmostEqual(float(np.std(middle)), .015, delta=.001)
        self.assertLess(np.std(gray(.018)), .35 * np.std(middle))
        self.assertLess(np.std(gray(1.8)), .35 * np.std(middle))
        self.assertFalse(gray(0).any())
        self.assertLess(float(gray(-.03).max()), 0)

    def test_grain_spatial_scale_and_color_correlation(self):
        source = np.full((250, 319, 3), .18, np.float32)
        neutral = expose(source, "grain", chroma=0)
        np.testing.assert_array_equal(neutral[..., 0], neutral[..., 2])
        colored = expose(source, "grain", chroma=.5)
        self.assertAlmostEqual(correlation(colored[..., 0], colored[..., 2]), .75, delta=.04)
        def neighbor(size, roughness):
            out = expose(source, "grain", size=size, roughness=roughness)
            return correlation(out[:, 1:], out[:, :-1])
        self.assertGreater(neighbor(2, .5), neighbor(.5, .5) + .25)
        self.assertGreater(neighbor(1, 1), neighbor(1, 0) + .35)

    def test_bloom_conserves_each_channel_including_edges(self):
        rgb = np.zeros((101, 129, 3), np.float32)
        rgb[0, 0] = [4, 1, .8]
        rgb[0, -1] = [1, 3, .35]
        rgb[45, 28] = [2, .3, .6]
        rgb[-1, -19] = [2, 1, 4]
        for radius in (.25, .9, 1.45, 11.2, 54, 256):
            bloom = expose(rgb, "bloom", amount=1, radius=radius, threshold=.2, knee=.35)
            np.testing.assert_allclose(bloom.sum((0, 1), dtype=np.float64),
                                       rgb.sum((0, 1), dtype=np.float64), rtol=2e-6)
            self.assertLess(bloom[0, 0, 0], rgb[0, 0, 0])
            self.assertGreater(bloom[0, 1, 0], 0)
            self.assertGreaterEqual(bloom.min(), -1e-7)

    def test_bloom_predicted_psf_variance_and_tail(self):
        src = impulse(261)
        radius = 10
        bloom = expose(src, "bloom", threshold=0, amount=1, radius=radius)[..., 0]
        x2 = np.arange(-130, 131, dtype=np.float64)**2
        second_moment = np.sum(bloom * x2[None, :]) / np.sum(bloom, dtype=np.float64)
        expected = radius**2 * (.52*.21**2 + .33*.72**2 + .15*1.86**2)
        self.assertAlmostEqual(second_moment, expected, delta=.001)
        self.assertGreater(bloom[130, 170], 0)
        np.testing.assert_allclose(bloom[130, :], bloom[:, 130], atol=2e-7)

    def test_wavelength_dependent_reflected_halation(self):
        src = impulse(191)
        halo = expose(src, "halation", radius=10, threshold=0) - src
        totals = halo.sum((0, 1), dtype=np.float64)
        self.assertGreater(totals[0], 3*totals[1])
        self.assertGreater(totals[1], 4*totals[2])
        coordinate = np.arange(-95, 96, dtype=np.float64)
        rms = np.sqrt((halo * (coordinate**2)[None, :, None]).sum((0, 1)) / totals)
        self.assertGreater(rms[0], 1.45*rms[1])
        self.assertGreater(rms[1], 1.4*rms[2])
        src[..., :2] = 0
        blue = expose(src, "halation", radius=5, threshold=0)
        self.assertFalse(blue[..., :2].any())
        self.assertGreater(blue[95, 98, 2], 0)

    def test_soft_knee_uniform_field_and_threshold(self):
        for op in ("halation", "bloom"):
            for h, w in ((1, 1), (1, 3), (10, 31)):
                flat = np.full((h, w, 3), [2, .5, .4], np.float32)
                np.testing.assert_allclose(expose(flat, op), flat, atol=2e-6)
            threshold = impulse(31) * .125
            np.testing.assert_array_equal(expose(threshold, op, threshold=1, knee=0), threshold)
            soft = expose(threshold, op, threshold=1, knee=.2)
            self.assertGreater(soft[15, 16, 0], 0)
            dim = threshold * .5
            np.testing.assert_array_equal(expose(dim, op, threshold=1, knee=.2), dim)

    def test_no_radius_popping_at_kernel_transition(self):
        src = impulse()
        radius = math.sqrt(2) / .72
        left = expose(src, "bloom", radius=radius - .00001)
        right = expose(src, "bloom", radius=radius + .00001)
        np.testing.assert_allclose(left, right, atol=1e-5)


if __name__ == "__main__":
    unittest.main()
