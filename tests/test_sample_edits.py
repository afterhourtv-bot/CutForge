"""Rendered PCM tests for 48 kHz edits on a 30000/1001 frame clock."""
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave

import numpy as np

from cutforge import audio, edit, trust

FPS = Fraction(30000, 1001)


def at(frame):
    return round(frame * audio.RATE / FPS)


def read24(path):
    with wave.open(str(path), "rb") as file:
        assert file.getsampwidth() == 3 and file.getframerate() == audio.RATE
        pcm = np.frombuffer(file.readframes(file.getnframes()), np.uint8).reshape(-1, 3)
    code = pcm.astype(np.int32) @ np.array([1, 256, 65536])
    code[code >= 2**23] -= 2**24
    return code.reshape(-1, 2) / 2**23


class SampleEdits(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.assets = {}
        self.track = dict(id="a", duration=5, source="test")
        self.plan = dict(fps=str(FPS), frames=12, layers=[],
                         assets={"test": "tone.wav"}, audio=[
                             dict(self.track, pan=-1),
                             dict(self.track, id="b", pan=1, start=5, duration=7, **{"in": 1})])
        self.write(np.full(audio.RATE, 4096, dtype="<i2"))

    def write(self, data):
        path = self.root / "tone.wav"
        with wave.open(str(path), "wb") as f:
            f.setparams((2, 2, audio.RATE, 0, "NONE", ""))
            f.writeframes(np.repeat(data, 2).tobytes())
        self.assets["test"] = path

    def render(self, plan, name="output.wav"):
        out = self.root / name
        report = audio.render_audio(plan["audio"], self.assets, FPS, 12, {}, out)
        self.assertEqual(report["samples"], at(12))
        return read24(out), report["track_meters"]

    def test_microtrim_and_split(self):
        signal = (np.arange(audio.RATE) % 4096).astype("<i2")
        self.write(signal)
        p = dict(self.plan, audio=[dict(self.track, start=1, start_samples=-3, end_samples=8,
                                   in_samples=23, **{"in": 3})])
        first, last = at(1)-3, at(6)+8
        data, meter = self.render(p)
        self.assertEqual(meter["a"]["start_sample"], first)
        self.assertEqual(meter["a"]["end_sample_exclusive"], last)
        self.assertEqual(meter["a"]["in_sample"], at(3)+23)
        self.assertFalse(data[:first].any() or data[last:].any())
        np.testing.assert_array_equal(data[first:last,0], signal[at(3)+23:at(3)+23+last-first]/32768)
        split = edit.apply(p, [{"op":"split", "id":"a", "right_id":"b", "at":3}])
        second, _ = self.render(split, "split.wav")
        np.testing.assert_array_equal(data, second)

    def test_auto_center_and_undo(self):
        p = deepcopy(self.plan)
        n = 481
        cut = at(5)
        op = dict(op="crossfade", left="a", right="b", samples=n)
        result, log = trust.revise(p, self.root, [op], [])
        self.assertEqual(p, self.plan)
        restored, _ = trust.revise(result, self.root, [dict(op="undo")], log)
        self.assertEqual(restored, p)
        data, tracks = self.render(result)
        left, right = cut-n//2, cut-n//2+n
        self.assertEqual(tracks["a"]["end_sample_exclusive"], right)
        self.assertEqual(tracks["b"]["start_sample"], left)
        self.assertEqual(tracks["b"]["in_sample"], at(1)-n//2)
        self.assertFalse(data[:left,1].any() or data[right:,0].any())
        np.testing.assert_allclose(data[left:right,0], np.cos(np.linspace(0,np.pi/2,n))*.125,atol=1e-7)
        np.testing.assert_allclose(data[left:right,1], np.sin(np.linspace(0,np.pi/2,n))*.125,atol=1e-7)
        np.testing.assert_allclose((data**2).sum(axis=1), .125**2, atol=4e-8)

    def test_auto_shifts_and_rejects_inadequate_handles(self):
        p = deepcopy(self.plan)
        p["audio"][1]["in"] = 0
        op = dict(op="crossfade", left="a", right="b", samples=480)
        q = audio.crossfade(p, op, self.root)
        _, tracks = self.render(q)
        self.assertEqual(tracks["b"]["start_sample"], at(5))
        self.assertEqual(tracks["a"]["end_sample_exclusive"], at(5)+480)
        with self.assertRaises(trust.Failure) as ctx:
            audio.crossfade(p, dict(op, alignment="center"), self.root)
        self.assertEqual(ctx.exception.detail["code"], "INSUFFICIENT_HANDLES")
        p["audio"][0]["in_samples"] = audio.RATE-at(5)
        with self.assertRaises(trust.Failure):
            audio.crossfade(p, op, self.root)

    def test_multiple_cuts_and_split_inside_fade(self):
        p = deepcopy(self.plan)
        p["audio"][1]["duration"] = 3
        p["audio"].append(dict(self.track, id="c", start=8, duration=4, pan=-1, **{"in": 2}))
        q, _ = trust.revise(p, self.root,
            [dict(op="crossfade",left="a",right="b",samples=3900,alignment="start"),
             dict(op="crossfade",left="b",right="c",samples=400,alignment="center")], [])
        data, _ = self.render(q)
        np.testing.assert_allclose((data**2).sum(axis=1), .125**2, atol=4e-8)
        pieces = edit.apply(q,[dict(op="split",id="b",right_id="bb",at=6)])
        sliced, _ = self.render(pieces, "second.wav")
        np.testing.assert_array_equal(sliced, data)

    def test_invalid_samples(self):
        for change in ({"start_samples":-1},{"end_samples":-at(5)},{"in_samples":-1},
                       {"in_samples":True},{"start_samples":0.2},{"fade_in_samples":1},
                       {"fade_in_samples":at(5)+1},{"fade_out_samples":100,"fade_out":1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                audio.validate_audio([{**self.track,**change}], self.assets,FPS,12,{})
