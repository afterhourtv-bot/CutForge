"""Seed defaults survive JSON round trips, random seeking and repeated delivery."""
import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from cutforge import engine, seeds
from cutforge.color import check_nodes
from cutforge.film import apply_film
from cutforge.scene import render_scene, validate_scene


class SeedTest(unittest.TestCase):
    def test_normalization_preserves_original_and_round_trips(self):
        p = {"effects": [{"op": "grain", "seed": 9}],
             "layers": [{"comp": {"layers": [{"effects": [{"op": "grain", "enabled": False}]}]}}]}
        orig = json.dumps(p)
        plan = seeds.normalize(p)
        self.assertEqual(orig, json.dumps(p))
        self.assertEqual(plan["effects"][0]["seed"], 9)
        self.assertEqual(plan["layers"][0]["comp"]["layers"][0]["effects"][0]["seed"], 0)
        self.assertEqual(plan, seeds.normalize(json.loads(json.dumps(plan))))
        plan["effects"][0]["seed"] = 0
        self.assertEqual(orig, json.dumps(p))
        scene = {"camera": {}, "objects": []}
        self.assertEqual(seeds.normalize(scene)["seed"], 0)
        self.assertNotIn("seed", scene)

    def test_legacy_film_seeds(self):
        image = np.full((64, 64, 3), .18, np.float32)
        for requested in (2.5, 2.6, 3.5):
            plan = seeds.normalize({"effects": [{"op": "grain", "seed": requested}]})
            actual = plan["effects"][0]["seed"]
            self.assertIs(type(actual), int)
            self.assertEqual(actual, round(requested))
            np.testing.assert_array_equal(
                apply_film(image, "grain", {"seed": requested}, 0, 0, True),
                apply_film(image, "grain", {"seed": actual}, 0, 0, True))
        with self.assertRaisesRegex(ValueError, 'scene.seed'):
            seeds.normalize({"camera": {}, "objects": [], "seed": 1.5})

    def test_invalid_seeds(self):
        image = np.zeros((4, 4, 3), np.float32)
        for seed in (False, -1, 2**31, None, -.4, "0", [[0, 2], [12, 1]]):
            node = {"op": "grain", "seed": seed}
            with self.subTest(seed=seed):
                with self.assertRaisesRegex(ValueError, 'grain.seed'):
                    seeds.normalize({"effects": [node]})
                with self.assertRaisesRegex(ValueError, 'grain.seed'):
                    check_nodes([node], {})
                with self.assertRaisesRegex(ValueError, 'grain.seed'):
                    apply_film(image, "grain", {"seed": seed}, 0, 0, True)
                with self.assertRaisesRegex(ValueError, 'scene.seed'):
                    validate_scene(dict(frames=1, width=8, height=8, seed=seed))

    def test_seek_and_real_master(self):
        p = seeds.normalize(dict(version=1, width=256, height=144, frames=6, fps="24000/1001",
                    assets={}, layers=[dict(id="a", duration=6, solid="#808080")],
                    effects=[dict(op="grain", amount=.05)]))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with engine.Timeline(p, root) as timeline:
                reference = timeline.get(4).copy()
                self.assertFalse(np.array_equal(reference, timeline.get(1)))
                np.testing.assert_array_equal(reference, timeline.get(4))
            outputs = []
            for i, seed in enumerate([0, 0, 42]):
                p["effects"][0]["seed"] = seed
                outfile = root / f"{i}.mov"
                engine.render(p, root, outfile)
                outputs.append(outfile.read_bytes())
            self.assertEqual(outputs[0], outputs[1])
            self.assertNotEqual(outputs[0], outputs[2])

    @unittest.skipUnless(shutil.which("c++"), "requires C++17")
    def test_seeded_scene_independent_of_worker_count(self):
        spec = dict(camera={}, objects=[dict(shape="sphere", bump=.1)], fog=.1, dust=3,
                    width=48, height=32, frames=1, format="exr")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            def take(name, **options):
                out = root / name
                report = render_scene({**spec, **options}, root, out)
                self.assertEqual(report["seed"], options.get("seed", 0))
                return (out / "000000.exr").read_bytes()
            original = take("legacy", threads=1)
            self.assertEqual(original, take("repeat", threads=4, seed=0))
            self.assertNotEqual(original, take("changed", seed=42))
