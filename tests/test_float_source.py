"""Numerical checks against real lossless frames, not screenshot comparisons."""
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import subprocess
import unittest

import numpy as np

from cutforge.media import ffmpeg, probe
from cutforge.source import Source


class TestFloatSource(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def encode(self, name, fmt, frames, *options):
        path = self.root / name
        h, w = frames.shape[-2:]
        # Describe the source explicitly as well as the output. Otherwise FFmpeg can
        # insert a matrix conversion *while building the lossless test fixture*.
        tags = []
        for flag in ("-color_range", "-colorspace", "-color_trc", "-color_primaries"):
            if flag in options:
                tags.extend((flag, options[options.index(flag)+1]))
        command = [ffmpeg(), "-nostdin", "-v", "error", "-f", "rawvideo",
                   "-pix_fmt", fmt, "-video_size", f"{w}x{h}", "-framerate", "24",
                   *tags, "-i", "pipe:0", "-threads", "1", *options, str(path)]
        subprocess.run(command, input=frames.tobytes(), check=True)
        return path

    def read(self, path):
        source = Source(path, Fraction(24))
        self.addCleanup(source.close)
        return source

    def test_exact_ffv1_rgba10_and_seeks(self):
        x = np.tile(np.arange(1024, dtype=np.uint16), (16, 1))
        # All 1,024 code values in every independent plane, 39 distinct frames.
        frames = np.stack([np.stack([(x+i)%1024, (7*x+i)%1024, (3*x+i)%1024, 1023-x])
                           for i in range(39)]).astype("<u2")
        path = self.encode("ramp.mkv", "gbrap10le", frames, "-c:v", "ffv1", "-level", "3",
                           "-color_range", "pc", "-colorspace", "rgb")
        src = self.read(path)
        self.assertEqual(src.frames, 39)
        self.assertEqual(src.stream["pix_fmt"], "gbrap10le")
        for i in (0, 1, 38, 14, 13, 14, 0):
            rgba = src.get(i)
            reference = frames[i, [2, 0, 1, 3]].transpose(1, 2, 0).astype(np.float32) / 1023
            self.assertEqual(rgba.dtype, np.float32)
            np.testing.assert_array_equal(rgba, reference)
            self.assertEqual([len(np.unique(c)) for c in rgba[0].T], [1024]*4)
            rgba[:] = 0  # Mutating a returned frame must not poison the decoder cache.

    def test_limited_709_yuv10_including_headroom(self):
        x = np.tile(np.arange(1024, dtype=np.uint16), (16, 1))
        neutral = np.full_like(x, 512)
        planes = np.stack([np.stack([x, neutral, neutral]), np.stack([x, 1023-x, x])])
        path = self.encode("tv.mkv", "yuv444p10le", planes.astype("<u2"),
                           "-c:v", "ffv1", "-color_range", "tv", "-colorspace", "bt709")
        src = self.read(path)
        self.assertEqual(src.stream["color_range"], "tv")
        self.assertEqual(src.stream["color_space"], "bt709")
        y = (x.astype(np.float64)-64)/876
        f = src.get(0)
        self.assertEqual(np.unique(f[0, :, 0]).size, 1024)
        np.testing.assert_array_equal(f[..., 0], y.astype(np.float32))
        np.testing.assert_array_equal(f[0, [64, 940], 0], [0., 1.])
        self.assertLess(f[0, 0, 0], 0)
        self.assertGreater(f[0, -1, 0], 1)
        cb = (1023.-x-512.)/896.
        cr = (x.astype(float)-512.)/896.
        expected = np.stack([y+1.5748*cr, y-.1873242729306488*cb-.4681242729306488*cr,
                             y+1.8556*cb], axis=-1)
        np.testing.assert_allclose(src.get(1)[..., :3], expected, atol=3e-7, rtol=0)

    def test_full_range_2020_yuv12(self):
        x = np.tile(np.arange(4096, dtype=np.uint16), (8, 1))
        planes = np.stack([x, x, 4095-x])
        path = self.encode("full.mkv", "yuv444p12le", planes.astype("<u2"),
                           "-c:v", "ffv1", "-color_range", "pc", "-colorspace", "bt2020nc")
        source = self.read(path)
        self.assertEqual(source.stream["color_space"], "bt2020nc")
        y = x.astype(float)/4095.
        cb, cr = (x.astype(float)-2048.)/4095., (4095.-x-2048.)/4095.
        expected = np.stack([y+1.4746*cr, y-.1645531268436578*cb-.5713531268436578*cr,
                             y+1.8814*cb], axis=-1)
        actual = source.get(0)
        np.testing.assert_allclose(actual[..., :3], expected, atol=3e-7, rtol=0)
        self.assertEqual([len(np.unique(c)) for c in actual[0, :, :3].T], [4096]*3)

    def test_exr_exact_floats_alpha_and_sequence(self):
        x = np.tile(np.arange(1024, dtype=np.float32), (8, 1))
        planes = np.stack([x/1024, x/512, x/256-.125, 1-x/1024]).astype("<f4")
        reference = planes[[2, 0, 1, 3]].transpose(1, 2, 0)
        path = self.encode("scene.exr", "gbrapf32le", planes, "-c:v", "exr",
                           "-format", "float", "-frames:v", "1", "-update", "1")
        source = self.read(path)
        self.assertIsNone(source.frames)
        self.assertEqual(source.stream["pix_fmt"], "gbrapf32le")
        np.testing.assert_array_equal(source.get(0), reference)
        folder = self.root / "seq"
        folder.mkdir()
        for n in range(2):
            shutil.copyfile(path, folder/f"{n:06d}.exr")
        sequence = self.read(folder)
        self.assertEqual(sequence.frames, 2)
        np.testing.assert_array_equal(sequence.get(1), reference)

    def test_hevc_mastering_light_timecode_rotation(self):
        encoders = subprocess.check_output([ffmpeg(), "-hide_banner", "-encoders"], text=True)
        if "libx265" not in encoders:
            self.skipTest("This optional fixture requires libx265")
        x = np.tile(np.arange(256, dtype=np.uint16), (64, 1))
        planes = np.stack([x*3+64, x*0+512, x*0+512]).astype("<u2")
        options = ("pools=1:frame-threads=1:log-level=error:repeat-headers=1:"
                   "colorprim=9:transfer=16:colormatrix=9:hdr10=1:"
                   "master-display=G(13250,34500)B(7500,3000)R(34000,16000)"
                   "WP(15635,16450)L(10000000,1):max-cll=1000,400")
        path = self.encode("tags.mov", "yuv444p10le", np.stack([planes, planes]),
                           "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", options,
                           "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace",
                           "bt2020nc", "-color_range", "tv", "-timecode", "01:02:03:04")
        stream = probe(path)["streams"][0]
        self.assertEqual((stream["color_primaries"], stream["color_transfer"], stream["color_space"]),
                         ("bt2020", "smpte2084", "bt2020nc"))
        self.assertEqual(stream["tags"]["timecode"], "01:02:03:04")
        side = {s["side_data_type"]: s for s in stream["side_data_list"]}
        self.assertEqual(Fraction(side["Mastering display metadata"]["max_luminance"]), 1000)
        self.assertEqual(side["Content light level metadata"]["max_content"], 1000)
        self.assertEqual(side["Content light level metadata"]["max_average"], 400)
        out = self.root / "rotate.mov"
        options = subprocess.check_output([ffmpeg(), "-hide_banner", "-h", "full"], text=True)
        rotate = (["-display_rotation:v:0", "90", "-i", str(path)] if "-display_rotation" in options
                  else ["-i", str(path), "-metadata:s:v:0", "rotate=90"])
        subprocess.run([ffmpeg(), "-v", "error", *rotate, "-c", "copy", str(out)], check=True)
        oriented = self.read(out)
        self.assertEqual((oriented.width, oriented.height), (64, 256))
        np.testing.assert_array_equal(oriented.get(0), np.rot90(self.read(path).get(0)))
