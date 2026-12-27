import unittest

import numpy as np

from cutforge.monitor import dashboard
from cutforge.scopes import measure, COLORS


class TestMonitor(unittest.TestCase):
    def test_dashboard_panels_and_no_mutation(self):
        img = np.empty((180, 320, 3), np.float32)
        img[:, :160] = -.25
        img[:, 160:] = 1.25
        data, false = measure(img)
        before = {k: v.copy() for k, v in data.items() if isinstance(v, np.ndarray)}
        sheet = dashboard(img, data, false, 145)
        self.assertEqual(sheet.size, (1536, 900))
        self.assertEqual(sheet.mode, "RGB")
        pixels = np.asarray(sheet)
        np.testing.assert_array_equal(pixels[220, 120], [0]*3)
        np.testing.assert_array_equal(pixels[220, 500], [255]*3)
        np.testing.assert_array_equal(pixels[220, 700], np.rint(COLORS[0]*255))
        np.testing.assert_array_equal(pixels[220, 1100], np.rint(COLORS[-1]*255))
        self.assertEqual((img.min(), img.max()), (-.25, 1.25))
        for key, value in before.items():
            np.testing.assert_array_equal(data[key], value)

    def test_waveform_orientation_and_75_percent_targets(self):
        img = np.full((96, 192, 3), .25, np.float32)
        img[:, 96:] = .75
        data, false = measure(img)
        pixels = np.asarray(dashboard(img, data, false, 7))
        # The left half is darker; its trace must be lower than the right half.
        self.assertGreater(pixels[759:766, 120:165, 1].max(), 140)
        self.assertLess(pixels[600:606, 120:165, 1].max(), 80)
        self.assertGreater(pixels[600:608, 465:501, 1].max(), 140)
        # Isolated red at 75% plots above and left of the Cb/Cr origin.
        img[:] = [.75, 0., 0.]
        data, false = measure(img)
        red = np.asarray(dashboard(img, data, false, 7))
        patch = red[575:582, 807:814].astype(int)
        self.assertTrue((patch.min(axis=2) > 110).any())

    def test_portrait_and_mismatched_counts(self):
        img = np.full((320, 180, 3), .5, np.float32)
        data, false = measure(img, "p3d65")
        out = np.asarray(dashboard(img, data, false, 0))
        self.assertLess(out[280, 80].max(), 12)
        self.assertGreater(out[280, 320].min(), 120)
        with self.assertRaises(ValueError):
            dashboard(img, data, false[:, :-1], 0)
        with self.assertRaises(ValueError):
            dashboard(img, dict(data, histogram=data["histogram"][:3]), false, 0)
