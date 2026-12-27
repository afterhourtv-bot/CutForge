"""Tests for the CPU scene backend. Run with unittest discovery."""
import json
from pathlib import Path
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

from cutforge.commands import execute
from cutforge.engine import Timeline
from cutforge.media import ffmpeg, probe
from cutforge.scene import render_scene, validate_scene
from cutforge.source import Source, _scene_exr


def sample():
    return {
        "width": 96, "height": 64, "frames": 4,
        "camera": {"position": [0, 0, 6], "lens": 36},
        "objects": [{
            "shape": "sphere", "color": [1, 0, 0], "emission": 2,
            "position": {"ease": "linear", "keys": [
                [0, [-1.5, 0, 0]], [2, [1.5, 0, 0]], [3, [-1.5, 0, 0]]
            ]}
        }]
    }


class SceneTest(unittest.TestCase):
    def test_examples(self):
        for shot in ["detail", "tide", "wide"]:
            path = Path(__file__).resolve().parents[1] / "examples" / f"scene-{shot}.json"
            with self.subTest(shot=shot):
                validate_scene(json.loads(path.read_text()))

    def test_reject_invalid_input(self):
        for bad in [
            {"format": "jpg"}, {"format": None}, {"format": "../exr"},
            {"threads": 0}, {"camera": {"position": [0, 3, 0]}},
            {"camera": {"lens": float("nan")}}, {"frames": 0},
            {"objects": [{"shape": "ring", "size": [2, 3, 1]}]},
            {"objects": [{"shape": "box", "texture": "http://example.org/a"}]},
            {"objects": [{"shape": "../bad"}]}, {"shell": "no"},
            {"width": True}, {"lights": [{"power": -1}]},
            {"ambient": {"keys": [[0, 0], [0, 1]]}},
            {"fog": {"keys": [[0, 0], [4, 1]]}},
            {"camera": {"position": {"keys": [[0, [0, 1, 1]], [2, [0, 1, -1]]]}}},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_scene({**sample(), **bad})

    def test_failure_leaves_no_partial_files(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(ValueError):
                render_scene({**sample(), "samples": 0}, root, root / "bad")
            self.assertFalse(any(root.iterdir()))

    @unittest.skipUnless(shutil.which("c++") or shutil.which("clang++") or shutil.which("g++"),
                         "Install a C++17 compiler for scene rendering")
    def test_render_keyframes(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / "frames"
            report = render_scene(sample(), root, out)
            self.assertEqual(report["frames"], 4)
            self.assertEqual(report["pattern"], "%06d.png")
            images = sorted(out.glob("*.png"))
            self.assertEqual([p.name for p in images], [f"{i:06d}.png" for i in range(4)])
            for source, center in zip(images, (24, 48, 72, 24)):
                frame = cv2.imread(str(source), cv2.IMREAD_UNCHANGED)
                self.assertEqual(frame.dtype, np.uint8)
                self.assertEqual(frame.shape, (64, 96, 3))
                y, x = np.where(frame[:, :, 2] > 220)
                self.assertGreater(len(x), 100)
                self.assertAlmostEqual(float(x.mean()), center, delta=1.5)
                self.assertAlmostEqual(float(y.mean()), 32, delta=1.5)
            self.assertEqual(images[0].read_bytes(), images[-1].read_bytes())
            with self.assertRaises(ValueError):
                render_scene(sample(), root, out)
            self.assertEqual(len(list(out.iterdir())), 4)

    @unittest.skipUnless(shutil.which("c++") or shutil.which("clang++") or shutil.which("g++"),
                         "Install a C++17 compiler for scene rendering")
    def test_float_exr_through_scene_command_and_timeline(self):
        spec = sample()
        rgb = [1.125123, .5001234, .10394492]
        sky = [.0050001, .0100001, .0000001]
        spec["objects"][0]["color"] = rgb
        spec.update(format="exr", sky=sky, exposure=2,
                    fog={"keys": [[0, 0], [1, .08], [2, 0]]})
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "shot.json").write_text(json.dumps(spec))
            report = execute(root, {"command": "scene", "path": "shot.json", "out": "take"})
            self.assertEqual(report["pattern"], "%06d.exr")
            out = root / "take"
            paths = sorted(out.iterdir())
            self.assertEqual([p.name for p in paths], [f"{i:06d}.exr" for i in range(4)])
            self.assertEqual(paths[0].read_bytes(), paths[3].read_bytes())
            # Check the wire layout independently of both our encoder and reader.
            raw = paths[1].read_bytes()
            self.assertEqual(struct.unpack_from("<II", raw), (20000630, 2))
            self.assertIn(b"compression\0compression\0" + struct.pack("<IB", 1, 0), raw)
            for name in (b"B", b"G", b"R"):
                self.assertIn(name + b"\0" + struct.pack("<4I", 2, 0, 1, 1), raw)
            self.assertEqual(probe(paths[1])["streams"][0]["pix_fmt"], "gbrpf32le")
            external = subprocess.check_output([
                ffmpeg(), "-nostdin", "-v", "error", "-apply_trc", "linear", "-i",
                str(paths[1]), "-pix_fmt", "gbrpf32le", "-f", "rawvideo", "pipe:1"])
            reference = np.frombuffer(external, "<f4").reshape(3, 64, 96)[[2, 0, 1]].transpose(1, 2, 0)
            source = Source(out, 24)
            self.addCleanup(source.close)
            self.assertEqual(source.frames, 4)
            fog = source.get(1)
            self.assertEqual(fog.dtype, np.float32)
            np.testing.assert_array_equal(fog[..., :3], reference)
            np.testing.assert_array_equal(fog[..., 3], 1)
            for channel in reference.transpose(2, 0, 1):
                self.assertGreater(np.unique(channel).size, 4096)
            # Emission 2 × exposure 2. Neither FP16 nor a film curve can match this.
            for i, x in ((3, 24), (2, 72), (0, 24)):
                frame = source.get(i)
                np.testing.assert_array_equal(frame[32, x, :3], np.float32(rgb)*4)
                np.testing.assert_array_equal(frame[0, 0, :3], np.float32(sky)*2)
            project = {"version": 1, "width": 96, "height": 64, "frames": 4, "fps": 24,
                       "assets": {"shot": "take"},
                       "layers": [{"id": "v1", "source": "shot", "duration": 4}]}
            with Timeline(project, root) as tl:
                np.testing.assert_array_equal(tl.working(1), reference)
            # An external tool rewriting the header may retain our private tag.
            # Change pixel aspect only, keeping the prefix and all RGB bytes intact.
            aspect = b"pixelAspectRatio\0float\0" + struct.pack("<I", 4)
            pos = raw.index(aspect) + len(aspect)
            paths[1].write_bytes(raw[:pos] + struct.pack("<f", 1.25) + raw[pos+4:])
            self.assertIsNone(_scene_exr(paths[1]))
            np.testing.assert_array_equal(source.get(1)[..., :3], reference)
            source.get(0)
            # Corruption must fail before compositing, including NaNs and short rows.
            for broken in (raw[:-1], raw[:-4] + struct.pack("<f", float("nan"))):
                paths[1].write_bytes(broken)
                with self.assertRaises(ValueError):
                    source.get(1)


if __name__ == "__main__":
    unittest.main()
