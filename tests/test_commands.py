import asyncio
import base64
from fractions import Fraction
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from cutforge.cli import main
from cutforge.commands import execute
from cutforge.source import Source


class TestCommands(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "job"
        self.root.mkdir()
        self.source = self.root / "plate.png"
        Image.new("RGBA", (160, 90), (72, 30, 210, 255)).save(self.source)

    def call(self, cmd, **args):
        return execute(self.root, {"command": cmd, **args})

    def test_real_media_commands_and_fresh_outputs(self):
        self.assertEqual(self.call("list")["files"], ["plate.png"])
        self.assertEqual(self.call("inspect", path="plate.png")["streams"][0]["width"], 160)
        self.call("init", path="plate.png", out="edit.json")
        self.assertEqual(self.call("validate", project="edit.json")["frames"], 72)
        self.call("edit", project="edit.json", operations=[
            {"op": "ripple_delete", "start": 0, "duration": 66},
            {"op": "split", "id": "v1", "at": 3, "right_id": "v2"},
        ], out="revision.json")
        self.assertEqual(self.call("validate", project="edit.json")["frames"], 72)
        original = self.call("frame", project="revision.json", at=4)
        decoded = Image.open(BytesIO(base64.b64decode(original["image"].split(",")[1])))
        self.assertEqual(decoded.getpixel((0, 0)), (72, 30, 210))
        sheet = self.call("review", project="revision.json", at=0, out="checks/sheet.jpg")
        self.assertEqual(sheet["indices"], [0, 1, 2])
        with Image.open(self.root/"checks"/"sheet.jpg") as sheet_file:
            self.assertEqual(sheet_file.format, "JPEG")
        expected = [1, 2, 3, 4, 5]
        self.assertEqual(self.call("review", project="revision.json", at=3)["indices"], expected)
        with self.assertRaises(ValueError):
            self.call("frame", project="revision.json", at=3, out="plate.png")
        with self.assertRaises(ValueError):
            self.call("edit", project="edit.json", operations=[], out="child/other.json")
        render = self.call("render", project="revision.json", out="result.mp4")
        self.assertEqual(render["frames"], 6)
        self.assertEqual(self.call("analyze", path="result.mp4")["frames"], 6)
        self.assertEqual(self.call("stabilize", path="result.mp4")["scale"], 1)
        with self.assertRaises(ValueError):
            self.call("render", project="revision.json", out="result.mp4")

    def test_create_safety_and_validation(self):
        project = {"version": 1, "fps": 24, "width": 64, "height": 32, "frames": 8,
                   "assets": {}, "layers": [{"id": "v1", "solid": "#c0ffee", "duration": 8}]}
        self.call("create", data=project, out="new.json")
        self.assertEqual(json.loads((self.root/"new.json").read_text()), project)
        (self.base/"outside.json").write_text(json.dumps(project))
        (self.root/"escape").symlink_to(self.base, target_is_directory=True)
        self.assertNotIn("escape/outside.json", self.call("list")["files"])
        for bad in ("../outside.json", "escape/outside.json", ".hidden.json", "http://invalid/file.json"):
            with self.assertRaises(ValueError):
                self.call("validate", project=bad)
        with self.assertRaises(ValueError):
            self.call("create", data=project, out="escape/disallowed.json")
        with self.assertRaises(ValueError):
            self.call("create", data=dict(project, frames=0), out="empty.json")
        with self.assertRaises(ValueError):
            self.call("validate", project="new.json", typo=True)
        with self.assertRaises(ValueError):
            self.call("create", data=project, out="new.json")
        self.assertFalse((self.root/"empty.json").exists())
        self.assertFalse((self.base/"disallowed.json").exists())

    def test_sequence_alpha_precision_and_link_rejection(self):
        folder = self.root/"frames"
        folder.mkdir()
        data = np.full((12, 20, 4), (19, 798, 128, 9001), np.uint16)
        cv2.imwrite(str(folder/"000000.png"), data)
        cv2.imwrite(str(folder/"000002.png"), data)
        with self.assertRaises(ValueError):
            Source(folder, Fraction(24))
        middle = folder/"000001.png"
        middle.symlink_to(self.source)
        with self.assertRaises(ValueError):
            Source(folder, Fraction(24))
        middle.unlink()
        cv2.imwrite(str(middle), data)
        src = Source(folder, Fraction(24))
        self.addCleanup(src.close)
        self.assertEqual(src.frames, 3)
        self.assertEqual((src.height, src.width), (12, 20))
        image = src.get(2)
        self.assertEqual(image.dtype, np.float32)
        np.testing.assert_allclose(image[0, 0], np.array([128, 798, 19, 9001])/65535, atol=1e-7)
        image[:] = 0
        self.assertGreater(src.get(2)[0, 0, 3], .1)
        with self.assertRaises(ValueError):
            src.get(3)
        src.close()
        with self.assertRaises(ValueError):
            src.get(0)

    def test_video_nonsequential_frame_read(self):
        path = self.root / "camera.avi"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25., (96, 64))
        self.assertTrue(writer.isOpened())
        try:
            for i in range(45):
                writer.write(np.full((64, 96, 3), i*5, np.uint8))
        finally:
            writer.release()
        src = Source(path, Fraction(24))
        self.addCleanup(src.close)
        self.assertEqual((src.fps, src.frames), (25, 45))
        for i in (43, 1, 0, 3, 3, 40, 44):
            self.assertAlmostEqual(src.get(i)[0, 0, 0]*255, i*5, delta=2)

    def test_cli_stdin_and_error_envelope(self):
        for payload, result in [('{"command":"health"}', 0), ('{"command":"invalid"}', 1)]:
            with patch("sys.stdin", StringIO(payload)), patch("sys.stdout", new_callable=StringIO) as stream:
                self.assertEqual(main(["run", "--root", str(self.root)]), result)
                self.assertEqual(json.loads(stream.getvalue())["ok"], not result)

    def test_mcp_optional_tool(self):
        try:
            import mcp  # noqa: F401
        except ImportError:
            self.skipTest("Optional MCP dependency not installed")
        from cutforge.mcp_server import build
        self.call("init", path="plate.png", out="edit.json")
        server = build(self.root)
        result = asyncio.run(server.call_tool("cutforge", {"data": {"command": "frame", "project": "edit.json"}}))
        content = result[0] if isinstance(result, tuple) else result
        self.assertEqual([p.type for p in content], ["text", "image"])
        self.assertTrue(base64.b64decode(content[1].data).startswith(b"\x89PNG"))
