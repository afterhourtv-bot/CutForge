from copy import deepcopy
from fractions import Fraction
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave

import numpy as np

from cutforge.audio import RATE, render_audio
from cutforge.edit import apply


def project():
    return {
        "version": 1, "frames": 40, "width": 320, "height": 180, "fps": 24,
        "assets": {"film": "film.mov", "still": "frame.png", "mix": "bed.wav"},
        "layers": [
            {"id": "v1", "source": "film", "start": 4, "duration": 24, "in": 13,
             "speed": .75, "offset": 2, "x": [[0, .1], [25, .9]]},
            {"id": "v1_part2", "text": "Slate", "start": 10, "duration": 8},
        ],
        "audio": [{"id": "a1", "source": "mix", "start": 2, "duration": 33, "in": 8,
                   "fade_in": 6, "fade_out": 4, "gain_keys": [[0, -4], [20, 0], [33, -8]]}],
    }


def clocks(p):
    """Independent oracle tracking sampled source frames and animation clocks."""
    timeline = [[] for _ in range(p["frames"])]
    for layer in p["layers"]:
        for j in range(layer["duration"]):
            f = layer.get("hold", j + layer.get("offset", 0))
            sample = math.floor(layer.get("in", 0) + f * layer.get("speed", 1) * 30 / p["fps"])
            timeline[layer["start"]+j].append((layer.get("source", "text"), f, sample))
    for track in p["audio"]:
        for j in range(track["duration"]):
            timeline[track["start"]+j].append(("audio", track["in"]+j,
                                               track.get("envelope_offset", 0)+j))
    return timeline


class TestEdit(unittest.TestCase):
    def test_real_audio_split_in_partial_fades_at_fractional_fps(self):
        p = project()
        fps = Fraction(30000, 1001)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            data = np.random.default_rng(14).integers(-1024, 1024, (RATE*2, 2), dtype="<i2")
            with wave.open(str(root / "source.wav"), "wb") as stream:
                stream.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
                stream.writeframes(data.tobytes())
            split = apply(p, [
                {"op": "split", "id": "a1", "at": 5, "right_id": "a2"},
                {"op": "split", "id": "a2", "at": 33, "right_id": "a3"},
            ])
            for name, timeline in (("pre.wav", p), ("post.wav", split)):
                render_audio(timeline["audio"], {"mix": root / "source.wav"}, fps,
                             p["frames"], {}, root / name)
            self.assertTrue((root / "pre.wav").read_bytes() == (root / "post.wav").read_bytes())

    def test_split_preserves_all_clocks_and_independent_copies(self):
        original = project()
        out = apply(original, [
            {"op": "split", "id": "v1", "at": 14, "right_id": "r"},
            {"op": "split", "id": "r", "at": 17, "right_id": "rr"},
            {"op": "split", "id": "a1", "at": 4, "right_id": "ar"},
            {"op": "split", "id": "ar", "at": 32, "right_id": "arr"},
        ])
        self.assertEqual(clocks(out), clocks(original))
        self.assertEqual(out["layers"][2]["offset"], 15)
        self.assertEqual(out["audio"][2]["envelope_duration"], 33)
        self.assertEqual(out["audio"][2]["envelope_offset"], 30)
        out["layers"][0]["x"][0][1] = -4
        out["audio"][0]["gain_keys"][0][1] = -80
        self.assertEqual(out["layers"][1]["x"][0][1], .1)
        self.assertEqual(out["audio"][1]["gain_keys"][0][1], -4)
        self.assertEqual(original, project())

    def test_every_ripple_range_matches_cutting_a_frame_list(self):
        p = project()
        flat = clocks(p)
        for a in range(40):
            for b in range(a+1, 41):
                if b-a == 40:
                    continue
                out = apply(p, [{"op": "ripple_delete", "start": a, "duration": b-a}])
                self.assertEqual(clocks(out), flat[:a]+flat[b:], (a, b))
        for cut in range(41):
            out = apply(p, [{"op": "insert_gap", "start": cut, "duration": 3}])
            self.assertEqual(clocks(out), flat[:cut]+[[], [], []]+flat[cut:])

    def test_freeze_holds_original_local_time_only_inside_requested_range(self):
        p = project()
        for at, duration in [(4, 24), (8, 5), (25, 3), (4, 1)]:
            desired = clocks(p)
            for frame in range(at, at+duration):
                desired[frame][0] = desired[at][0]
            frozen = apply(p, [{"op": "freeze", "id": "v1", "at": at, "duration": duration}])
            self.assertEqual(clocks(frozen), desired)
            edited = apply(frozen, [{"op": "ripple_delete", "start": 10, "duration": 2}])
            self.assertEqual(clocks(edited), desired[:10]+desired[12:])

    def test_atomic_batch_with_overlay_and_trim(self):
        p = project()
        added = {"id": "new", "text": "Title", "start": 10, "duration": 5}
        edits = [
            {"op": "trim", "id": "v1", "start": 6, "duration": 10},
            {"op": "move", "id": "v1", "start": 8},
            {"op": "duplicate", "id": "v1", "new_id": "dup", "start": 22},
            {"op": "set", "id": "dup", "values": {"in": 39, "speed": -1, "offset": 0}},
            {"op": "remove", "id": "v1_part2"},
            {"op": "add", "track": "layers", "clip": added, "index": 0},
            {"op": "replace_frame", "source": "still", "at": 39},
        ]
        snapshot = deepcopy(edits)
        out = apply(p, edits)
        self.assertEqual([c["id"] for c in out["layers"]], ["new", "v1", "dup", "replacement_39"])
        self.assertEqual(out["layers"][1]["offset"], 4)
        self.assertEqual(out["layers"][2]["speed"], -1)
        self.assertEqual(out["layers"][-1]["duration"], 1)
        out["layers"][0]["text"] = "Independent"
        self.assertEqual(edits, snapshot)
        self.assertEqual(p, project())

    def test_invalid_operation_rolls_back_the_batch(self):
        p = project()
        bad = [
            {"op": "split", "id": "v1", "at": 4, "right_id": "r"},
            {"op": "split", "id": "v1", "at": 9, "right_id": "a1"},
            {"op": "set", "id": "v1", "values": {"id": "rename"}},
            {"op": "replace_frame", "source": "still", "at": 40},
            {"op": "trim", "id": "v1", "start": 3, "duration": 1},
            {"op": "freeze", "id": "a1", "at": 10, "duration": 3},
            {"op": "freeze", "id": "v1", "at": 20, "duration": 13},
            {"op": "move", "id": "v1", "start": True},
            {"op": "move", "id": "unknown", "start": 5},
            {"op": "ripple_delete", "start": 0, "duration": 40},
            {"op": "insert_gap", "start": 41, "duration": 5},
            {"op": "remove", "id": "v1", "typo": 1},
            {"op": "split"},
            {"op": "unknown"},
        ]
        for cmd in bad:
            with self.subTest(cmd=cmd), self.assertRaisesRegex(ValueError, r"operations\[1\]"):
                apply(p, [{"op": "move", "id": "a1", "start": 3}, cmd])
            self.assertEqual(p, project())
