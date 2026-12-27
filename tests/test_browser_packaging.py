"""Exercise local build products. No user browser or network access required."""
from base64 import b64decode
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import pwa, standalone


class BrowserPackaging(unittest.TestCase):
    def test_packaging(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            local = standalone.build(root / "editor.html")
            app = pwa.build(root / "web")
            html = local.read_text(encoding="utf-8")
            self.assertNotIn('id="bridgeLink"', html)
            self.assertNotIn('src="native.js"', html)
            self.assertNotIn('href="native.css"', html)
            files = json.loads(re.search(r"globalThis.CF_EMBED=(.*?);</script>", html)[1])
            self.assertEqual(set(files), {"demo.mp4", "core.wasm"})
            for name, data in files.items():
                self.assertEqual(b64decode(data), (app / name).read_bytes())
            self.assertNotIn('id="bridgeLink"', (app / 'index.html').read_text())
            for n in (180, 192, 512):
                raw = (app / f"icon-{n}.png").read_bytes()
                self.assertEqual(raw[16:24], n.to_bytes(4, 'big') * 2)
            with self.assertRaises(FileExistsError):
                standalone.build(local)
            with self.assertRaises(ValueError):
                pwa.build(app)
            node = shutil.which("node")
            if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 20:
                self.skipTest("Bundle structure passed. Runtime fixture requires Node 20+.")
            fixture = Path(__file__).with_name("browser-runtime.cjs")
            subprocess.run([node, str(fixture), str(local), str(app)], check=True, timeout=90)

    def test_web_without_optional_demo(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            site = root / "extension"
            site.mkdir()
            for name in pwa.REQUIRED:
                shutil.copyfile(pwa.SITE / name, site / name)
            with patch.object(pwa, "SITE", site):
                web = pwa.build(root / "web")
            self.assertIn('id="demo" hidden', (web / "index.html").read_text())
            self.assertNotIn('"demo.mp4"', (web / "sw.js").read_text())
