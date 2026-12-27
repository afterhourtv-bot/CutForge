"""Synthetic tests of actual composition, pixel values and encoded streams."""
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave

import numpy as np
from PIL import Image

from cutforge import engine
from cutforge.edit import apply
from cutforge.media import probe


class TestEngine(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.p = {
            "version": 1, "width": 160, "height": 90, "fps": "30000/1001", "frames": 18,
            "assets": {}, "layers": [{"id": "plate", "solid": "#804020", "duration": 18}],
        }

    def test_render_both_codecs_with_actual_audio(self):
        samples = np.random.default_rng(67).integers(-900, 900, (48000, 2), dtype="<i2")
        with wave.open(str(self.root/"bed.wav"), "wb") as stream:
            stream.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(samples.tobytes())
        self.p["assets"]["bed"] = "bed.wav"
        self.p["audio"] = [{"id": "a1", "source": "bed", "duration": 18, "fade_out": 2}]
        for ext, vc, ac, fmt in (("mp4", "h264", "aac", "yuv420p"),
                                  ("mov", "prores", "pcm_s24le", "yuv422p10le")):
            with self.subTest(ext=ext):
                path = self.root / ("out." + ext)
                report = engine.render(self.p, self.root, path)
                self.assertEqual(report["mix"]["samples"], round(18*48000*1001/30000))
                self.assertIsNotNone(report["audio_check"]["true_peak_db"])
                streams = probe(path, count=True)["streams"]
                picture, audio = streams
                self.assertEqual((picture["codec_name"], audio["codec_name"]), (vc, ac))
                self.assertEqual(picture["pix_fmt"], fmt)
                self.assertEqual(Fraction(picture["avg_frame_rate"]), Fraction(30000, 1001))
                self.assertEqual(int(picture["nb_read_frames"]), 18)
                self.assertEqual(int(audio["sample_rate"]), 48000)
                self.assertAlmostEqual(float(audio["duration"]), .6006, delta=.025)
                with self.assertRaises(ValueError):
                    engine.render(self.p, self.root, path)

    def test_animation_mask_nodes_and_lut(self):
        p = self.p
        p["layers"][0]["mask"] = {"shape": "rect", "width": .4, "height": .5,
                                  "x": [[0, .2], [10, .8]], "feather": .1}
        p["effects"] = [{"op": "grade", "saturation": 0, "mix": [[0, 0], [10, 1]]}]
        initial = engine.frame(p, self.root, 0)
        middle = engine.frame(p, self.root, 5)
        end = engine.frame(p, self.root, 10)
        np.testing.assert_array_equal(initial[45, 32], [128, 64, 32])
        np.testing.assert_array_equal(initial[45, 80], 0)
        self.assertGreater(middle[45, 80, 0], middle[45, 80, 1])
        self.assertGreater(end[45, 128, 0], 0)
        self.assertEqual(len(set(end[45, 128])), 1)
        p["assets"]["swap"] = "test.cube"
        rows = [f"{b} {g} {r}" for b in range(2) for g in range(2) for r in range(2)]
        (self.root/"test.cube").write_text("LUT_3D_SIZE 2\n"+"\n".join(rows))
        p["effects"] = [{"op": "lut", "asset": "swap"}]
        np.testing.assert_array_equal(engine.frame(p, self.root, 0)[45, 32], [32, 64, 128])

    def test_hold_and_split_nested_timeline(self):
        p = self.p
        p["layers"][0]["opacity"] = [[0, .1], [17, 1]]
        p["layers"] = [{"id": "group", "duration": 18, "comp": p["layers"],
                        "effects": [{"op": "grain", "amount": .01}],
                        "mask": {"x": [[0, .2], [17, .8]], "feather": .2}}]
        split = apply(p, [{"op": "split", "id": "group", "at": 6, "right_id": "right"}])
        held = apply(split, [{"op": "freeze", "id": "right", "at": 9, "duration": 5}])
        with engine.Timeline(p, self.root) as base, engine.Timeline(held, self.root) as after:
            for i in range(18):
                np.testing.assert_array_equal(after.get(i), base.get(9 if 9 <= i < 14 else i))

    def test_text_cache_scoped_per_comp_and_duplicate_rejection(self):
        child = {"id": "label", "text": "CUT", "duration": 1, "size": 24, "color": "#ff0000"}
        other = dict(child, color="#0000ff")
        self.p["layers"] = [{"id": "a", "comp": [child], "duration": 1},
                            {"id": "b", "comp": [other], "duration": 1, "start": 1}]
        with engine.Timeline(self.p, self.root) as tl:
            for t, channel in ((0, 0), (1, 2)):
                image = tl.get(t)
                self.assertGreater(image[..., channel].max(), .8)
                self.assertEqual(image[..., 2-channel].max(), 0)
        self.p["layers"][0]["comp"].append(other)
        with self.assertRaises(ValueError):
            engine.validate(self.p, self.root)

    def test_source_bounds_and_reverse(self):
        folder = self.root/"shots"
        folder.mkdir()
        for i in range(4):
            Image.new("RGB", (160, 90), (40*i, 0, 0)).save(folder/f"{i:06d}.png")
        self.p["assets"]["take"] = "shots"
        self.p["layers"] = [{"id": "v1", "source": "take", "in": 3, "duration": 4, "speed": -1}]
        with engine.Timeline(self.p, self.root) as tl:
            self.assertEqual([round(float(tl.get(i)[0, 0, 0])*255) for i in range(4)], [120, 80, 40, 0])
        for values in ({"duration": 5}, {"in": 4}, {"hold": 5}, {"offset": 1}, {"speed": 1}):
            invalid = deepcopy(self.p)
            invalid["layers"][0].update(values)
            with self.assertRaises(ValueError):
                engine.validate(invalid, self.root)
