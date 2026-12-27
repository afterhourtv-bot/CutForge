"""Read handoff bytes independently of the TIFF writer and verify actual cinema exports."""
from fractions import Fraction
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import wave

import cv2
import numpy as np

from cutforge import dcp


def _read_picture(path):
    """Parse the IFD from bytes so channel tests never depend on a BGR convention."""
    raw = path.read_bytes()
    marker, version, offset = struct.unpack_from(">2sHI", raw)
    if (marker, version) != (b"MM", 42):
        raise ValueError("Invalid big-endian TIFF header")
    count = struct.unpack_from(">H", raw, offset)[0]
    tags = {}
    for i in range(count):
        pos = offset+2+12*i
        tag, kind, length = struct.unpack_from(">HHI", raw, pos)
        if kind in (3, 4):
            fmt = "H" if kind == 3 else "I"
            start = pos+8
            if struct.calcsize(">"+fmt)*length > 4:
                start = struct.unpack_from(">I", raw, start)[0]
            values = struct.unpack_from(">"+str(length)+fmt, raw, start)
            tags[tag] = values if length > 1 else values[0]
    if struct.unpack_from(">I", raw, offset+2+12*count)[0] != 0:
        raise ValueError("Expected a single image directory")
    return tags, np.frombuffer(raw, dtype=">u2", offset=tags[273]).reshape(tags[257], tags[256], 3)


# Independent expected 12-bit values for red, green, blue, projector white,
# black, half-code neutral and a mixed RGB patch. Derived from P3 xy primaries.
_SAMPLES = np.array([[1,0,0], [0,1,0], [0,0,1], [1,1,1],
                     [0,0,0], [.5,.5,.5], [.1,.5,.8]], np.float32)
_REFERENCE = {
    "p3-dci": [[2901,2171,0], [2417,3493,1222], [2013,1415,3815], [3794,3960,3890],
               [0,0,0], [1897,1980,1945], [1876,1948,3070]],
    "p3-d65": [[3002,2246,0], [2378,3437,1203], [2125,1494,4026], [3883,3960,4092],
               [0,0,0], [1942,1980,2046], [1938,1953,3237]],
}


def _fixture(view, w=1998, h=1080, n=1):
    def get(index):
        image = np.zeros((h, w, 3), np.float32)
        image[0, :len(_SAMPLES)] = _SAMPLES
        image[-1, -1] = [1.1, -.1, 0] if index == 0 else [0, 1, 0]
        return image
    return SimpleNamespace(w=w, h=h, frames=n, fps=Fraction(24), assets={}, p={},
                           management=SimpleNamespace(active=True, view=view), get=get)


class TestCinemaHandoff(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_actual_2k_4k_raw_channel_order_and_alignment(self):
        for view, w, h in (("p3-dci", 1998, 1080), ("p3-d65", 4096, 1716)):
            with self.subTest(view=view):
                out = self.root/view
                out.mkdir()
                result = dcp.export(_fixture(view, w, h), out)
                self.assertFalse(result["packaged_dcp"])
                self.assertEqual(result["clipped_pixels"], 1)
                manifest = json.loads((out/result["manifest"]).read_text())
                row = manifest["images"][0]
                image = out/row["file"]
                tags, codes = _read_picture(image)
                self.assertEqual((tags[256], tags[257], tags[258], tags[259], tags[262]),
                                 (w, h, (16,16,16), 1, 2))
                self.assertEqual((tags[274], tags[277], tags[278], tags[279], tags[284]),
                                 (1, 3, h, w*h*6, 1))
                self.assertNotIn(34675, tags)
                self.assertEqual(int(np.bitwise_or.reduce(codes.reshape(-1))) & 15, 0)
                np.testing.assert_array_equal(codes[0, :7] >> 4, _REFERENCE[view])
                np.testing.assert_array_equal(codes[-1, -1] >> 4, _REFERENCE[view][0])
                self.assertEqual(sha256(image.read_bytes()).hexdigest(), row["sha256"])
                # Confirm that a separate TIFF implementation decodes a top-left RGB strip.
                decoded = cv2.imread(str(image), cv2.IMREAD_UNCHANGED)
                self.assertEqual(decoded.dtype, np.uint16)
                np.testing.assert_array_equal(decoded[0, :7, ::-1], codes[0, :7])
                del decoded, codes

    def test_sequential_frames_and_stereo_sample_sync(self):
        tl = _fixture("p3-dci", 2048, 858, 2)
        with wave.open(str(self.root/"signal.wav"), "wb") as src:
            src.setparams((2, 2, 48000, 0, "NONE", "uncompressed"))
            src.writeframes(np.random.default_rng(8).integers(-2048,2048,(4800,2),dtype="<i2").tobytes())
        tl.assets["signal"] = self.root/"signal.wav"
        tl.p["audio"] = [{"id":"a1","source":"signal","duration":2}]
        tl.p["timecode"] = "01:00:00:00"
        out = self.root/"delivery"
        out.mkdir()
        result = dcp.export(tl, out)
        manifest = json.loads((out/result["manifest"]).read_text())
        self.assertEqual(manifest["timecode"], tl.p["timecode"])
        self.assertEqual([r["file"] for r in manifest["images"]], [result["sequence"]%i for i in range(2)])
        self.assertNotEqual(manifest["images"][0]["sha256"], manifest["images"][1]["sha256"])
        sound = out/manifest["audio"]["file"]
        with wave.open(str(sound), "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getsampwidth(), wav.getnchannels(), wav.getnframes()),
                             (48000, 3, 2, 4000))
        self.assertEqual(sha256(sound.read_bytes()).hexdigest(), manifest["audio"]["sha256"])

    def test_bad_configuration_and_no_partial_exports(self):
        for w, h in ((1998,1080), (3996,2160), (2048,858), (4096,1716)):
            dcp.validate(_fixture("p3-dci", w, h))
        for tl in (_fixture("rec709"), _fixture("p3-d65",1920,1080), _fixture("pq1000")):
            with self.assertRaises(ValueError):
                dcp.validate(tl)
        tl = _fixture("p3-dci")
        tl.fps = Fraction(24000,1001)
        with self.assertRaises(ValueError):
            dcp.validate(tl)
        tl.fps = Fraction(24)
        tl.management.active = False
        with self.assertRaises(ValueError):
            dcp.validate(tl)
        tl.management.active = True
        tl.get = lambda t: np.full((1080,1998,3), np.nan, np.float32)
        with self.assertRaises(ValueError):
            dcp.export(tl, self.root)
        self.assertFalse(list(self.root.iterdir()))
        (self.root/"existing").write_bytes(b"safe")
        with self.assertRaises(ValueError):
            dcp.export(tl, self.root)
        self.assertEqual((self.root/"existing").read_bytes(), b"safe")

    @unittest.skipUnless(os.getenv("CUTFORGE_OCIO_PYTHON") or importlib.util.find_spec("PyOpenColorIO"),
                         "Requires PyOpenColorIO")
    def test_real_aces_timeline_via_render_command(self):
        from cutforge.commands import execute
        project = {"version":1, "width":2048, "height":858, "frames":1, "fps":24,
                   "assets":{}, "layers":[{"id":"swatch","solid":"#cc9966","duration":1}],
                   "color":{"mode":"aces","output":"p3-dci"}, "delivery":{"preset":"dcp"}}
        (self.root/"edit.json").write_text(json.dumps(project))
        request = {"command":"render", "project":"edit.json", "out":"master"}
        result = execute(self.root, request)
        self.assertEqual(result["format"], "2K Scope")
        tags, pixels = _read_picture(self.root/"master"/(result["sequence"]%0))
        self.assertEqual(tags[256], 2048)
        self.assertGreater(int(pixels[0,0,0]), 0)
        self.assertFalse((pixels & 15).any())
        with self.assertRaises(ValueError):
            execute(self.root, request)
