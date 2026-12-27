"""Exercise the public API with real, local, deterministic MJPEG streams."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

from cutforge.vision import analyze, stabilize, track


def _clip(path, frames):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 24., (192, 128))
    if not writer.isOpened():
        raise RuntimeError("OpenCV MJPEG writer is required for this test")
    try:
        for frame in frames:
            writer.write(frame)
    finally:
        writer.release()
    return path


def _flat(value):
    return np.full((128, 192, 3), value, np.uint8)


def _moving():
    texture = np.random.default_rng(184).integers(15, 251, (24, 32, 3), dtype=np.uint8)
    for i in range(36):
        frame = _flat(37)
        x, y = 12+3*i, 16+i
        frame[y:y+24, x:x+32] = texture
        yield frame
    yield _flat(37)


class TestVision(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="cutforge-vision-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "source.avi"

    def test_cuts_scopes_warnings(self):
        _clip(self.path, map(_flat, [49]*24 + [0]*8 + [255]*16))
        result = analyze(self.path)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["cuts"], [24, 32])
        self.assertEqual([s["duration"] for s in result["shots"]], [24, 8, 16])
        self.assertEqual(result["warnings"], [
            {"start": 0, "duration": 24, "type": "freeze"},
            {"start": 24, "duration": 8, "type": "black"},
            {"start": 32, "duration": 16, "type": "freeze"},
        ])
        scopes = result["scopes"]
        self.assertAlmostEqual(scopes["white_clip_pct"], 100/3, places=3)
        self.assertAlmostEqual(scopes["black_clip_pct"], 100/6, places=3)
        self.assertEqual(sum(scopes["luma_histogram"]), 192*128*48)
        self.assertEqual(np.sum(scopes["waveform"]), 192*128*48)
        self.assertEqual(scopes["p01_p50_p99"]["Y"], [0, 49, 255])

    def test_samples_starts_and_one_frame_flash(self):
        _clip(self.path, map(_flat, [50]*8+[220]+[50]*7+[165]*12))
        self.assertEqual(analyze(self.path)["cuts"], [16])
        result = analyze(self.path, start=4, step=2, duration=21)
        self.assertEqual(result["cuts"], [16])
        self.assertEqual(result["samples"], 11)
        self.assertEqual(result["frames"], 21)
        self.assertEqual([s["duration"] for s in result["shots"]], [12, 9])
        self.assertEqual(analyze(self.path, start=15, duration=2)["cuts"], [16])
        self.assertTrue(analyze(self.path, start=26, duration=8)["truncated"])

    def test_track_and_loss(self):
        _clip(self.path, _moving())
        result = track(self.path, [24, 20, 32, 24], start=4)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["lost_at"], 36)
        self.assertEqual(result["frames"], 32)
        self.assertGreater(min(result["confidence"]), .75)
        for k, ((i, x), (j, y)) in enumerate(zip(result["x"], result["y"])):
            self.assertEqual((i, j), (k, k))
            self.assertAlmostEqual(192*x, 40+3*k, delta=1)
            self.assertAlmostEqual(128*y, 32+k, delta=1)
        short = track(self.path, [12, 16, 32, 24], duration=5)
        self.assertIsNone(short["lost_at"])
        self.assertEqual(short["frames"], 5)

    def test_stabilization_reduces_camera_jitter(self):
        canvas = np.random.default_rng(1986).integers(20, 238, (128, 228, 3), dtype=np.uint8)
        shifts = np.array([0, 4, 0, -3]*12)
        _clip(self.path, (canvas[:, 15-s:207-s] for s in shifts))
        out = stabilize(self.path, radius=6)
        json.dumps(out, allow_nan=False)
        self.assertGreater(out["scale"], 1)
        self.assertLess(out["scale"], 1.18)
        self.assertFalse(out["limited"])
        self.assertEqual(out["resets"], [])
        normalized = np.array(out["x"])[:, 1] - .5
        self.assertLess(np.std(shifts*out["scale"] + normalized*192), np.std(shifts)*.25)
        self.assertTrue((np.abs(normalized) <= (out["scale"]-1)/2 + 1e-6).all())

    def test_invalid_input_and_loss_of_detail(self):
        _clip(self.path, [_flat(65)]*6)
        with self.assertRaises(ValueError):
            analyze(self.path, step=0)
        with self.assertRaises(ValueError):
            analyze(self.path, duration=True)
        with self.assertRaises(ValueError):
            analyze(self.path, start=10000)
        with self.assertRaises(ValueError):
            track(self.path, [5, 5, 30, 24])
        with self.assertRaises(ValueError):
            track(self.path, [180, 5, 30, 24])
        with self.assertRaises(ValueError):
            stabilize(self.path, radius=0)
        result = stabilize(self.path)
        self.assertEqual(result["scale"], 1.)
        self.assertEqual(result["resets"], [1, 2, 3, 4, 5])
        self.assertEqual(result["x"][-1], [5, .5])
