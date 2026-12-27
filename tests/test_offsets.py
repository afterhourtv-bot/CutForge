"""Embedded audio timestamps and sample-accurate trims on the video clock."""
from fractions import Fraction
from pathlib import Path
import subprocess
import tempfile
import unittest

import numpy as np

from cutforge import audio, edit, media


class EmbeddedAudioOffset(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.ff = [media.ffmpeg(), "-v", "error", "-nostdin", "-xerror"]
        cls.assets = {}

        def source(name, video_start, audio_start, codec="pcm_s16le", ext=".mov"):
            path = cls.root / (name + ext)
            # All fixtures are temporary, unchanging blank video plus a calibration signal.
            subprocess.run(cls.ff + [
                "-itsoffset", str(video_start), "-f", "lavfi", "-i", "color=s=64x48:r=24:d=1",
                "-itsoffset", str(audio_start), "-f", "lavfi", "-i",
                "sine=frequency=997:sample_rate=48000:duration=1",
                "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "ultrafast",
                "-c:a", codec, str(path),
            ], check=True)
            cls.assets[name] = path

        source("late", 0, .5)
        source("early", .25, 0)
        source("delayed_aac", 0, .5, "aac", ".mp4")
        standalone = cls.root / "standalone.m4a"
        subprocess.run(cls.ff + ["-f", "lavfi", "-i", "sine=frequency=997:sample_rate=48000:duration=1",
                                 "-c:a", "aac", str(standalone)], check=True)
        cls.assets["standalone"] = standalone

    def pcm(self, path):
        raw = subprocess.check_output(self.ff + [
            "-i", str(path), "-map", "0:a:0", "-ar", "48000", "-ac", "2", "-f", "f32le", "pipe:1",
        ])
        return np.frombuffer(raw, dtype="<f4").reshape(-1, 2)

    def mix(self, tracks, fps=Fraction(24), frames=24):
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            dest = Path(folder) / "mix.wav"
            report = audio.render_audio(tracks, self.assets, fps, frames, {}, dest)
            return self.pcm(dest), report

    def test_leading_gap_and_trimmed_partial_gap(self):
        original = self.pcm(self.assets["late"])
        track = {"source": "late", "id": "a", "duration": 24}
        result, report = self.mix([track])
        self.assertEqual(len(result), 48000)
        self.assertFalse(result[:24000].any())
        np.testing.assert_allclose(result[24000:], original[:24000], atol=2**-23)
        meter = report["track_meters"]["a"]
        self.assertEqual(meter["source_offset_samples"], 24000)
        self.assertEqual(meter["leading_silence_samples"], 24000)
        self.assertEqual(meter["samples"], 24000)
        self.assertFalse(meter["short"])
        partial, report = self.mix([dict(track, **{"in": 6})])
        self.assertEqual(report["track_meters"]["a"]["leading_silence_samples"], 12000)
        self.assertFalse(partial[:12000].any())
        np.testing.assert_allclose(partial[12000:], original[:36000], atol=2**-23)

    def test_cut_entirely_before_and_after_audio_start(self):
        tracks = [
            {"source": "late", "id": "silent", "duration": 8},
            {"source": "late", "id": "active", "duration": 12, "start": 12, "in": 18},
        ]
        result, report = self.mix(tracks)
        self.assertFalse(result[:24000].any())
        original = self.pcm(self.assets["late"])
        np.testing.assert_allclose(result[24000:], original[12000:36000], atol=2**-23)
        silent = report["track_meters"]["silent"]
        self.assertTrue(silent["silent"])
        self.assertFalse(silent["short"])
        self.assertEqual((silent["samples"], silent["leading_silence_samples"]), (0, 16000))

    def test_early_audio_is_trimmed_not_shifted_right(self):
        result, report = self.mix([{"id": "a", "source": "early", "duration": 24}])
        np.testing.assert_allclose(result[:36000], self.pcm(self.assets["early"])[12000:], atol=2**-23)
        self.assertFalse(result[36000:].any())
        self.assertEqual(report["track_meters"]["a"]["source_offset_samples"], -12000)
        self.assertEqual(report["short_tracks"], {"a": 12000})

    def test_fractional_split_preserves_real_sample_history(self):
        fps = Fraction(30000, 1001)
        clip = {"id": "a", "source": "late", "duration": 30, "lowpass_hz": 4500,
                "fade_in": 19, "fade_out": 7, "gain_keys": [[0, -6], [22, -2], [30, -9]]}
        original, _ = self.mix([clip], fps, 30)
        project = {"frames": 30, "audio": [clip], "layers": []}
        edited = edit.apply(project, [
            {"op": "split", "id": "a", "at": 9, "right_id": "b"},
            {"op": "split", "id": "b", "at": 21, "right_id": "c"},
        ])
        split, report = self.mix(edited["audio"], fps, 30)
        self.assertEqual(len(split), 48048)
        np.testing.assert_array_equal(split, original)
        self.assertFalse(report["short_tracks"])

    def test_embedded_aac_uses_first_decoded_timestamp(self):
        track = {"id": "a", "source": "delayed_aac", "duration": 24}
        result, report = self.mix([track])
        source = self.assets["delayed_aac"]
        first = media._probe(source, "-select_streams", "a:0", "-read_intervals", "%+#3",
                             "-show_entries", "frame=pts:stream=time_base")
        start = round(int(first["frames"][0]["pts"]) * Fraction(first["streams"][0]["time_base"]) * 48000)
        self.assertEqual(report["track_meters"]["a"]["source_offset_samples"], start)
        self.assertFalse(result[:start].any())
        np.testing.assert_allclose(result[start:], self.pcm(source)[:48000-start], atol=2**-23)
        # Coded priming and container timebase can shift the tone onset by a few milliseconds.
        audible = np.argmax(np.abs(result[:, 0]) > .04)
        self.assertLess(abs(audible - 24000), 96)

    def test_standalone_m4a_retains_its_local_origin(self):
        track = {"source": "standalone", "id": "a", "duration": 24}
        result, report = self.mix([track])
        self.assertEqual(report["track_meters"]["a"]["source_offset_samples"], 0)
        np.testing.assert_allclose(result, self.pcm(self.assets["standalone"])[:48000], atol=2**-23)


if __name__ == "__main__":
    unittest.main()
