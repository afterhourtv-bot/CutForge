"""Synthetic calibration signals only. Requires local FFmpeg with loudnorm."""

import json
import subprocess
import tempfile
import unittest
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np

from cutforge.audio import RATE, measure_audio, render_audio, validate_audio
from cutforge.media import ffmpeg


def read_pcm24(path):
    with wave.open(str(path), "rb") as stream:
        assert (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) == (2, 3, RATE)
        raw = np.frombuffer(stream.readframes(stream.getnframes()), dtype="u1").reshape(-1, 3)
    values = raw.astype(np.int32) @ np.array([1, 256, 65536])
    values[values >= 2**23] -= 2**24
    return values.reshape(-1, 2) / 2**23


class AudioTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "master.wav"
        self.assets = {"tone": self.root / "input.wav"}
        t = np.arange(3 * RATE) / RATE
        signal = np.rint(4096 * np.sin(2 * np.pi * 1000 * t)).astype("<i2")
        self.original = signal / 32768
        with wave.open(str(self.assets["tone"]), "wb") as src:
            src.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
            src.writeframes(np.repeat(signal, 2).tobytes())
        self.track = {"id": "a", "source": "tone", "duration": 24}

    def run_mix(self, tracks, frames=24, mix=None, fps=Fraction(24)):
        report = render_audio(tracks, self.assets, fps, frames, mix or {}, self.out)
        json.dumps(report, allow_nan=False)
        data = read_pcm24(self.out)
        self.assertEqual(report["samples"], len(data))
        self.assertEqual(len(data), round(frames * RATE / fps))
        return report, data

    def test_fractional_boundaries_and_seek(self):
        fps = Fraction(30000, 1001)
        a, b = [dict(self.track, id=str(i), start=i, duration=1, **{"in": 3}) for i in (1, 2)]
        report, data = self.run_mix([a, b], frames=4, fps=fps)
        self.assertFalse(report["short_tracks"])
        first, joint, end = [round(i * RATE / fps) for i in (1, 2, 3)]
        self.assertFalse(data[:first].any())
        self.assertFalse(data[end:].any())
        np.testing.assert_array_equal(data[first:joint, 0], self.original[end:end + joint - first])
        np.testing.assert_array_equal(data[joint:end, 0], self.original[end:end + end - joint])

    def test_gain_pan_fades(self):
        track = dict(self.track, fade_in=2, fade_out=2, pan=-1,
                     gain_keys=[[0, 0], [6, 0], [12, -6], [24, -6]])
        _, data = self.run_mix([track])
        self.assertFalse(data[:, 1].any())
        self.assertEqual(data[-1, 0], 0)
        self.assertLess(abs(data[12, 0]), .001)
        self.assertAlmostEqual(data[6012, 0], .125, places=5)
        self.assertAlmostEqual(data[36012, 0], .125 * 10**(-6/20), places=5)

    def test_split_retains_filter_history_source_and_envelope(self):
        fps = Fraction(30000, 1001)
        clip = dict(self.track, start=1, duration=23, **{"in": 3},
                    highpass_hz=65, lowpass_hz=5500, eq=[{"hz": 920, "db": -2, "q": 1.3}],
                    fade_in=11, fade_out=8, gain_keys=[[0, -4], [5, -1], [23, -8]])
        _, original = self.run_mix([clip], fps=fps)
        self.out = self.root / "split.wav"
        pieces = [dict(clip, id=str(i), start=i+1, duration=n, **{"in": 3+i},
                       envelope_offset=i, envelope_duration=23)
                  for i, n in ((0, 4), (4, 15), (19, 4))]
        _, split = self.run_mix(pieces, fps=fps)
        np.testing.assert_array_equal(split, original)

    def test_normalize_eq_and_verify_loudness(self):
        track = dict(self.track, highpass_hz=100, lowpass_hz=15000,
                     eq=[{"hz": 1000, "db": -6, "q": 1}])
        report, _ = self.run_mix([track], mix={"target_lufs": -18})
        self.assertAlmostEqual(report["integrated_lufs"], -18, delta=.2)
        self.assertAlmostEqual(report["applied_gain_db"], 6, delta=.4)
        self.assertFalse(report["peak_limited"])

    def test_overload_protection(self):
        a = dict(self.track, gain_db=20)
        b = dict(a, id="b")
        report, data = self.run_mix([a, b], mix={"target_lufs": -10, "peak_db": -12})
        self.assertTrue(report["peak_limited"])
        self.assertLessEqual(report["true_peak_db"], -12)
        self.assertAlmostEqual(20 * np.log10(abs(data).max()), -12, delta=.2)

    def test_ducking_is_role_specific(self):
        bed = dict(self.track, duration=72, role="bed", pan=-1)
        dialogue = dict(self.track, id="line", start=24, role="dialogue", pan=1)
        fx = dict(self.track, id="fx", start=24, role="fx", pan=1)
        _, data = self.run_mix([bed, dialogue, fx], frames=72, mix={"duck_db": -12, "release_ms": 50})
        self.assertAlmostEqual(data[RATE // 2 + 12, 0], .125, places=5)
        self.assertAlmostEqual(data[RATE + RATE // 2 + 12, 0], .125 * 10**(-12/20), places=5)
        self.assertAlmostEqual(data[RATE + RATE // 2 + 12, 1], .25, places=5)
        self.assertAlmostEqual(data[-12, 0], -.125, places=5)

    def test_silence(self):
        report, data = self.run_mix([], frames=1, mix={"target_lufs": -16})
        self.assertIsNone(report["integrated_lufs"])
        self.assertIsNone(report["true_peak_db"])
        self.assertFalse(data.any())

    def test_padding(self):
        report, data = self.run_mix([dict(self.track, **{"in": 60})])
        self.assertEqual(report["short_tracks"], {"a": RATE // 2})
        self.assertFalse(data[RATE // 2:].any())

    def test_audio_stream_in_mp4(self):
        path = self.root / "clip.mp4"
        subprocess.run([ffmpeg(), "-loglevel", "error", "-nostdin", "-i", str(self.assets["tone"]),
                        "-c:a", "aac", str(path)], check=True)
        self.assets["clip"] = path
        measured = measure_audio(path)
        self.assertAlmostEqual(measured["integrated_lufs"], -18, delta=.4)
        self.assertLess(measured["true_peak_db"], -12)
        report, data = self.run_mix([dict(self.track, source="clip")])
        self.assertIsNotNone(report["integrated_lufs"])
        self.assertGreater(np.max(abs(data)), .05)

    def test_reject_invalid_plans(self):
        for change in ({"in": -1}, {"duration": 25}, {"pan": True}, {"fade_out": 25},
                       {"source": "https://example.com"}, {"role": "bad"}, {"gain_db": float("nan")},
                       {"gain_keys": [[3, 1], [1, 4]]}, {"eq": [{"hz": 100, "db": "garbage"}]},
                       {"eq": [{"hz": 150, "db": 3, "width": 5}]}, {"ffmpeg_args": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_audio([dict(self.track, **change)], self.assets, Fraction(24), 24, {})
        with self.assertRaises(ValueError):
            validate_audio([self.track, self.track], self.assets, Fraction(24), 24, {})
        with self.assertRaises(ValueError):
            validate_audio([self.track], self.assets, Fraction(24), 24, {"duck_db": 1})

    def test_no_data_or_clobber(self):
        with self.assertRaises(ValueError):
            self.run_mix([dict(self.track, **{"in": 96})])
        self.assertFalse(self.out.exists())
        self.out.write_bytes(b"original")
        with self.assertRaises(ValueError):
            self.run_mix([self.track])
        self.assertEqual(self.out.read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
