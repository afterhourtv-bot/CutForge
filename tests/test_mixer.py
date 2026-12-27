"""Waveform and meter checks on file-backed stereo channels, submixes and wet returns."""
import json
from pathlib import Path
import tempfile
import unittest
import wave

import numpy as np

from cutforge import audio, curves, mixer
from cutforge.commands import execute

RATE = audio.RATE


class Mixer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.assets = {"sig": self.root / "signal.wav"}
        self.clip = dict(id="clip", source="sig", duration=24, track="DX")
        self.write(np.rint(4096 * np.sin(np.arange(RATE * 2) * (2*np.pi*1000/RATE))))
        self.index = 0

    def write(self, samples):
        with wave.open(str(self.assets["sig"]), "wb") as out:
            out.setparams((2, 2, RATE, 0, "NONE", ""))
            out.writeframes(np.repeat(samples.astype("<i2"), 2).tobytes())

    def render(self, clips, mix, frames=24):
        self.index += 1
        output = self.root / f"master{self.index}.wav"
        report = audio.render_audio(clips, self.assets, 24, frames, mix, output)
        json.dumps(report, allow_nan=False)
        with wave.open(str(output), "rb") as f:
            data = np.frombuffer(f.readframes(f.getnframes()), "u1").reshape(-1, 3)
        words = data.astype(np.int32) @ np.array([1, 256, 65536])
        words[words >= 2**23] -= 2**24
        return report, words.reshape(-1, 2) / 2**23

    def test_bus_sums_channels_after_eq_and_before_master(self):
        clips = [dict(self.clip, id=k, track=k) for k in ("L", "R")]
        mix = {"channels": {"L": {"bus": "voices", "pan": -1, "eq": [{"hz": 1000, "db": -6}]},
                            "R": {"bus": "voices", "pan": 1},
                            "muted": {"bus": "voices", "sends": {"reverb": 0}}},
               "buses": {"voices": {"gain_db": -6}, "unused": {}}}
        report, data = self.render(clips, mix)
        self.assertEqual(report["bus_meters"]["voices"]["channels"], ["L", "R"])
        self.assertFalse(report["channel_meters"]["muted"]["active"])
        self.assertFalse(report["bus_meters"]["unused"]["active"])
        self.assertFalse(report["return_meters"])
        for i, gain in enumerate((-12, -6)):
            self.assertAlmostEqual(data[24012, i], .125*10**(gain/20), delta=.00005)
        self.assertAlmostEqual(report["bus_meters"]["voices"]["integrated_lufs"],
                               report["integrated_lufs"], places=3)
        self.assertEqual(len(report["track_meters"]), 2)

    def test_linked_dynamics_after_summing_cuts(self):
        # Two halves must have continuous compression, including release history.
        comp = {"threshold_db": -30, "ratio": 4, "attack_ms": 1, "release_ms": 200}
        a = dict(self.clip, duration=12)
        b = dict(a, id="second", start=12, **{"in": 12})
        mix = {"channels": {"DX": {"dynamics": comp}}}
        report, cut = self.render([a, b], mix)
        _, uncut = self.render([self.clip], mix)
        np.testing.assert_array_equal(cut, uncut)
        self.assertEqual(report["channel_meters"]["DX"]["clips"], ["clip", "second"])
        self.assertAlmostEqual(20*np.log10(cut[24012, 0]), -30 + (30-18.062)/4, delta=.2)
        _, inserted = self.render([dict(self.clip, dynamics=comp)], {})
        np.testing.assert_array_equal(inserted, uncut)

    def test_dialogue_sidechain_precedes_routing(self):
        # Put the bed first by id, input order, channel name and bus order.
        music = dict(self.clip, track="A", id="a", pan=-1, role="bed", duration=48)
        line = dict(self.clip, track="Z", id="z", pan=1, role="dialogue", start=12)
        mix = {"channels": {"A": {"bus": "ambient"}}, "buses": {"ambient": {}},
               "duck_db": -12, "attack_ms": 5, "release_ms": 20}
        _, data = self.render([music, line], mix, frames=48)
        self.assertAlmostEqual(data[12012, 0], .125)
        self.assertAlmostEqual(data[48012, 0], .125 * 10**(-12/20))
        self.assertAlmostEqual(data[48012, 1], .125)
        self.assertAlmostEqual(data[-12, 0], -.125)

    def test_post_fader_delay_feedback_exactly_on_samples(self):
        impulse = np.zeros(2*RATE)
        impulse[3] = 4096
        self.write(impulse)
        mix = {"channels": {"DX": {"gain_db": -6, "bus": "sub", "sends": {"delay": -6}}},
               "buses": {"sub": {"gain_db": -3}}, "delay": {"time_ms": 375, "feedback": .5}}
        report, data = self.render([dict(self.clip, duration=1)], mix, frames=48)
        expected = np.zeros(2*RATE)
        expected[3] = .125*10**(-9/20)
        expected[18003::18000] = .125*10**(-12/20) * .5**np.arange(5)
        np.testing.assert_allclose(data[:, 0], expected, atol=1/2**24)
        self.assertFalse(report["return_meters"]["delay"]["silent"])

    def test_reverb_has_dense_stereo_tail_and_seekless_repeatability(self):
        x = np.zeros(RATE)
        x[0] = 8192
        self.write(x)
        mix = {"channels": {"DX": {"sends": {"reverb": -3}}},
               "reverb": {"predelay_ms": 20, "decay_ms": 500}}
        clip = dict(self.clip, duration=1, pan=-1)
        report, a = self.render([clip], mix)
        _, b = self.render([clip], mix)
        np.testing.assert_array_equal(a, b)
        self.assertFalse(report["return_meters"]["reverb"]["silent"])
        self.assertFalse(a[1:960+1213].any())
        self.assertNotEqual(a[960+1213, 0], 0)
        for side in (0, 1):
            self.assertGreater(np.count_nonzero(a[5000:20000, side]), 12000)
        self.assertGreater(np.linalg.norm(a[5000:12000]), 100 * np.linalg.norm(a[-7000:]))

    def test_wet_returns_do_not_depend_on_buffer_boundaries(self):
        audio_in = np.zeros((16000, 2))
        audio_in[0] = [1., .125]
        for name in ("reverb", "delay"):
            whole = mixer._effect(name, {})(audio_in)
            fx = mixer._effect(name, {})
            split = np.concatenate([fx(b) for b in np.array_split(audio_in, 53)])
            np.testing.assert_array_equal(whole, split)

    def test_eased_gain_matches_frame_curves_and_survives_split(self):
        self.write(np.full(2*RATE, 4096))
        keys = [[0, -20, "hold"], [4, -8, "smooth"], [10, -3, [.6, .2, .7, 1]],
                [32, -16, "linear"], [40, -1]]
        clip = dict(self.clip, duration=48, gain_keys=keys)
        _, data = self.render([clip], {}, 48)
        for sample in (0, 5001, 7999, 8000, 16000, 18000, 24001, 47000, 48001, 60100, 67589, 91000):
            expected = .125*10**(curves.sample(keys, sample/2000)/20)
            self.assertAlmostEqual(data[sample, 0], expected, delta=1/2**23)
        pieces = [dict(clip, id=str(start), start=start, duration=n, envelope_duration=48,
                       envelope_offset=start, **{"in": start}) for start,n in ((0, 17), (17, 31))]
        _, cut = self.render(pieces, {}, 48)
        np.testing.assert_array_equal(cut, data)
        with self.assertRaises(ValueError):
            audio.validate_audio([dict(self.clip, gain_keys=[[0, 0, [1, 2, 3, 4]]])],
                                 self.assets, 24, 24, {})

    def test_rejects_invalid_routes_and_processors(self):
        for mix in ({"channels": {"DX": {"bus": "unknown"}}},
                    {"channels": {"DX": {"sends": {"delay": True}}}},
                    {"channels": {"DX": {"dynamics": {"ratio": .5}}}},
                    {"buses": {"master": {}}}, {"buses": {"sub": {"bus": "sub"}}},
                    {"delay": {"feedback": 1}}, {"reverb": {"decay_ms": "infinite"}},
                    {"channels": {"": {}}}, {"channels": {"DX": {"ffmpeg_args": "no"}}}):
            with self.subTest(mix=mix), self.assertRaises(ValueError):
                audio.validate_audio([self.clip], self.assets, 24, 24, mix)
        with self.assertRaises(ValueError):
            audio.validate_audio([dict(self.clip, track=1)], self.assets, 24, 24, {})

    def test_aui_read_and_undo(self):
        def call(command, **kw):
            return execute(self.root, dict(command=command, **kw))
        base = dict(version=1, fps="24", frames=24, width=64, height=64,
                    layers=[dict(id="plate", solid="#252525", duration=24)],
                    audio=[self.clip, dict(self.clip, id="muted", track="AMB")],
                    assets={"sig": "signal.wav"}, delivery={"preset": "prores_422_hq"},
                    tracks={"DX": {"kind": "audio", "solo": True},
                            "AMB": {"kind": "audio", "mute": True}})
        channels = {"DX": {"dynamics": {"ratio": 3}, "sends": {"delay": -18}},
                    "AMB": {"sends": {"reverb": -12}}}
        op = dict(op="configure", values={"mix": {"channels": channels}})
        original = call("create", data=base, out="a.json")
        check = call("dry_run", project="a.json", operations=[op])
        self.assertTrue(check["valid"], check)
        call("edit", project="a.json", operations=[op], out="b.json")
        self.assertEqual(call("read", project="b.json")["project"]["mix"], op["values"]["mix"])
        result = call("submit", project="b.json", out="test.mov")
        mix = result["mix"]
        self.assertEqual(result["suppressed_clips"], ["muted"])
        self.assertTrue(mix["channel_meters"]["DX"]["active"])
        self.assertFalse(mix["channel_meters"]["AMB"]["active"])
        self.assertEqual(set(mix["return_meters"]), {"delay"})
        self.assertEqual(mix["integrated_lufs"], result["audio_check"]["integrated_lufs"])
        reverted = call("undo", project="b.json", out="c.json")
        self.assertEqual(reverted["plan_hash"], original["plan_hash"])


if __name__ == "__main__":
    unittest.main()
