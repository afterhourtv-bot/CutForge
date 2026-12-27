"""Audio finishing fixtures. Calibration tones and silence are created in a scratch directory."""
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave

import numpy as np

from cutforge.audio import RATE, measure_audio, render_audio, validate_audio
from cutforge.media import ffmpeg


class FinishingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.assets = {}
        self.fps = Fraction(24)
        self.track = {"id": "line", "source": "reference", "duration": 48, "role": "dialogue"}
        self.tone = np.rint(8192 * np.sin(2 * np.pi * 1000 * np.arange(2 * RATE) / RATE))
        self.source("reference", self.tone)
        self.source("silence", np.zeros_like(self.tone))
        self.wav = self.root / "output.wav"

    def source(self, name, values):
        path = self.root / f"{name}.wav"
        with wave.open(str(path), "wb") as stream:
            stream.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
            stream.writeframes(np.repeat(values.astype("<i2"), 2).tobytes())
        self.assets[name] = path

    def render(self, mix, tracks=None):
        report = render_audio(tracks if tracks is not None else [self.track], self.assets, self.fps,
                              48, mix, self.wav)
        json.dumps(report, allow_nan=False)
        self.assertEqual(report["samples"], 96000)
        return report

    def encode_and_check(self):
        # Decode the actual final AAC stream. The presence of a track alone is insufficient.
        movie = self.root / "review.mp4"
        subprocess.run([ffmpeg(), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "color=black:s=64x48:r=24:d=2", "-i", str(self.wav), "-c:v", "libx264",
                        "-c:a", "aac", "-b:a", "224k", str(movie)], check=True)
        raw = subprocess.check_output([ffmpeg(), "-nostdin", "-v", "error", "-i", str(movie),
                                       "-map", "0:a:0", "-f", "f32le", "pipe:1"])
        samples = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
        self.assertGreaterEqual(len(samples), 96000)
        return measure_audio(movie), samples

    def test_broadcast_and_aac_presence(self):
        mix = {"preset": "broadcast"}
        result = self.render(mix)
        self.assertEqual(mix, {"preset": "broadcast"})
        self.assertEqual(result["preset_scope"], "broadcast_reference")
        self.assertEqual((result["target_lufs"], result["peak_db"]), (-23, -1))
        self.assertTrue(result["target_met"])
        self.assertEqual(result["target_status"], "met")
        self.assertLessEqual(abs(result["loudness_error_lu"]), .2)
        self.assertLessEqual(result["true_peak_db"], -1)
        self.assertEqual(result["integrated_lufs"], measure_audio(self.wav)["integrated_lufs"])
        audio, samples = self.encode_and_check()
        self.assertFalse(audio["silent"])
        self.assertAlmostEqual(audio["integrated_lufs"], -23, delta=.2)
        self.assertGreater(np.sqrt(np.mean(samples**2)), .025)

    def test_theatrical_is_configurable_house_preview(self):
        report = self.render({"preset": "theatrical"})
        self.assertEqual(report["preset_scope"], "house_preview")
        self.assertEqual((report["target_lufs"], report["peak_db"]), (-27, -2))
        self.assertTrue(report["target_met"])
        self.assertAlmostEqual(report["integrated_lufs"], -27, delta=.2)
        self.assertLessEqual(report["true_peak_db"], -2)
        self.wav = self.root / "override.wav"
        custom = self.render({"preset": "theatrical", "target_lufs": -25, "peak_db": -4})
        self.assertEqual(custom["preset_scope"], "house_preview")
        self.assertEqual(custom["peak_db"], -4)
        self.assertAlmostEqual(custom["integrated_lufs"], -25, delta=.2)

    def test_silence_and_silent_encoded_stream_are_distinguished_from_missing_audio(self):
        result = self.render({"preset": "broadcast"}, [dict(self.track, source="silence")])
        self.assertFalse(result["target_met"])
        self.assertEqual(result["target_status"], "silent")
        self.assertTrue(result["silent"])
        self.assertIsNone(result["integrated_lufs"])
        self.assertIsNone(result["true_peak_db"])
        self.assertIsNone(result["loudness_error_lu"])
        self.assertEqual(result["track_meters"]["line"]["peak_status"], "silent")
        audio, samples = self.encode_and_check()
        self.assertTrue(audio["silent"])
        self.assertFalse(np.any(samples))

    def test_meters_are_post_duck_post_pan_and_pre_master(self):
        voice = dict(self.track, pan=1)
        bed = dict(self.track, id="space", role="bed", pan=-1, gain_db=-4)
        silence = dict(self.track, id="muted", role="fx", source="silence")
        result = self.render({"preset": "broadcast", "duck_db": -8, "attack_ms": 1},
                             [bed, silence, voice])
        meters = result["track_meters"]
        self.assertEqual(set(meters), {"line", "space", "muted"})
        self.assertAlmostEqual(meters["line"]["sample_peak_db"], -12.041, places=3)
        self.assertAlmostEqual(meters["line"]["true_peak_db"], -12.04, delta=.1)
        self.assertAlmostEqual(meters["line"]["integrated_lufs"], -15.05, delta=.2)
        self.assertAlmostEqual(meters["space"]["integrated_lufs"], -27.05, delta=.2)
        self.assertTrue(meters["muted"]["silent"])
        self.assertFalse(result["silent"])
        self.assertTrue(result["target_met"])

    def test_peak_ceiling_priority_and_short_clip(self):
        # A short, loud transient prevents a uniform gain increase to broadcast level.
        quiet = self.tone * .002
        quiet[47999] = 32767
        self.source("transient", quiet)
        result = self.render({"preset": "broadcast"}, [dict(self.track, source="transient", gain_db=3)])
        self.assertTrue(result["peak_limited"])
        self.assertEqual(result["target_status"], "peak_limited")
        self.assertFalse(result["target_met"])
        self.assertLessEqual(result["true_peak_db"], -1)
        self.assertLess(result["loudness_error_lu"], -.2)
        self.assertEqual(result["track_meters"]["line"]["peak_status"], "above_zero")
        self.wav = self.root / "short.wav"
        short = self.render({"preset": "broadcast"}, [dict(self.track, **{"in": 12})])
        self.assertEqual(short["short_tracks"], {"line": 24000})
        meter = short["track_meters"]["line"]
        self.assertTrue(meter["short"])
        self.assertEqual((meter["samples"], meter["padded_samples"]), (72000, 24000))

    def test_manual_and_invalid_profiles(self):
        for preset in ("unknown", None, False, ["broadcast"]):
            with self.subTest(preset=preset), self.assertRaises(ValueError):
                validate_audio([self.track], self.assets, self.fps, 48, {"preset": preset})
        result = self.render({})
        self.assertIsNone(result["preset"])
        self.assertIsNone(result["target_met"])
        self.assertEqual(result["target_status"], "unrequested")
        self.assertEqual(result["applied_gain_db"], 0)

    def test_below_gate_is_not_misreported_as_digital_silence(self):
        report = self.render({"preset": "broadcast"}, [dict(self.track, gain_db=-65)])
        self.assertFalse(report["silent"])
        self.assertFalse(report["target_met"])
        self.assertEqual(report["target_status"], "unmeasurable")
        self.assertIsNotNone(report["sample_peak_db"])


if __name__ == "__main__":
    unittest.main()
