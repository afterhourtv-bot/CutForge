from copy import deepcopy
from fractions import Fraction
import unittest

from cutforge.timecode import format_tc, normalize, parse


class TestTimecode(unittest.TestCase):
    def test_exact_drop_frame_anchors(self):
        for factor in (1, 2):
            rate = Fraction(factor*30000, 1001)
            for ordinal, label in [
                (0, "00:00:00;00"),
                (1800*factor-1, f"00:00:59;{30*factor-1}"),
                (1800*factor, f"00:01:00;0{2*factor}"),
                (3598*factor, f"00:02:00;0{2*factor}"),
                (17982*factor-1, f"00:09:59;{30*factor-1}"),
                (17982*factor, "00:10:00;00"),
                (107892*factor, "01:00:00;00"),
                (2589408*factor-1, f"23:59:59;{30*factor-1}"),
            ]:
                self.assertEqual(format_tc(ordinal, rate, drop=True), label)
                self.assertEqual(parse(label, rate), ordinal)
            self.assertEqual(format_tc(2589408*factor, rate, True), "00:00:00;00")
            self.assertEqual(format_tc(2589408*factor*3 + 7, rate, True), "00:00:00;07")

    def test_every_drop_minute_transition_over_one_day(self):
        for rate, nominal, skipped in [(Fraction(30000, 1001), 30, 2), (Fraction(60000, 1001), 60, 4)]:
            count = 0
            for minute in range(24*60):
                hh, mm = divmod(minute, 60)
                first = skipped if mm % 10 else 0
                for k in range(first):
                    with self.assertRaises(ValueError):
                        parse(f"{hh:02}:{mm:02}:00;{k:02}", rate)
                label = f"{hh:02}:{mm:02}:00;{first:02}"
                self.assertEqual(format_tc(count, rate, True), label)
                self.assertEqual(parse(label, rate), count)
                count += nominal*60 - first
                self.assertEqual(format_tc(count-1, rate, True), f"{hh:02}:{mm:02}:59;{nominal-1:02}")

    def test_non_drop_counts_and_invalid_labels(self):
        for fps, nominal in [(24,24), (Fraction(24000,1001),24), (25,25),
                             (Fraction(30000,1001),30), (50,50), (60,60)]:
            self.assertEqual(parse("01:00:00:00", fps), 3600*nominal)
            self.assertEqual(format_tc(86400*nominal+5, fps), "00:00:00:05")
        for label in ("01:00:00;00", "00:00:00:24", "24:00:00:00", "12:60:00:00", "01:01:60:00",
                      "0:00:00:00", "01:00:00:1", "01:00:00:00\n", "00:00:00.00", 15, None):
            with self.assertRaises(ValueError):
                parse(label, 24)
        for bad_rate in (30, "29.97", 0, -1, True, Fraction(24000,1001)):
            with self.assertRaises(ValueError):
                format_tc(1, bad_rate, True)
        for bad_frame in (True, -1, 2.0):
            with self.assertRaises(ValueError):
                format_tc(bad_frame, 24)

    def test_nested_elapsed_clocks_and_source_rate_resolution(self):
        video = {"source": "shot", "in": "00:00:01:02", "duration": "00:00:01:10", "start": 5}
        audio = {"source": "shot", "in": "00:00:01:02", "duration": "00:00:00;08"}
        comp = {"frames": "00:00:02:00", "layers": [video], "audio": [audio]}
        project = {"fps": "30000/1001", "timecode": "01:00:00;00", "frames": "00:10:00;00",
                   "layers": [{"comp": comp, "duration": "00:00:02:00", "start": "00:01:00;02"},
                              {"comp": [deepcopy(video)], "duration": 45, "start": 0}],
                   "audio": [deepcopy(audio)], "scopes": True, "assets": {"shot": "camera.mov"}}
        original = deepcopy(project)
        n = normalize(project, {"shot": Fraction(24000,1001)})
        self.assertEqual(n, normalize(project, lambda name: Fraction(24000,1001)))
        self.assertEqual(n["frames"], 17982)
        self.assertEqual(n["layers"][0]["start"], 1800)
        nested = n["layers"][0]["comp"]
        self.assertEqual(nested["frames"], 60)
        self.assertEqual(nested["layers"][0]["in"], 26)
        self.assertEqual(nested["layers"][0]["duration"], 40)
        self.assertEqual(nested["audio"][0]["in"], 32)
        self.assertEqual(n["layers"][1]["comp"][0]["in"], 26)
        self.assertEqual(n["timecode"], "01:00:00;00")
        self.assertTrue(n["scopes"])
        self.assertEqual(normalize(n), n)
        n["assets"]["shot"] = "modified"
        self.assertEqual(project, original)

    def test_integer_projects_preserve_unusual_fps_and_metadata(self):
        p = {"fps": 120, "frames": 10, "scopes": True, "layers": [{"start": 0, "duration": 10}]}
        self.assertEqual(normalize(p), p)
        with self.assertRaises(ValueError):
            normalize(dict(p, timecode="00:00:00:00"))


class TestLocalSourceClocks(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "project"
        self.root.mkdir()

    def make_movie(self, name, rate):
        import subprocess
        from cutforge.media import ffmpeg
        frames = b"".join(bytes([i])*(80*48) for i in range(80))
        subprocess.run([
            ffmpeg(), "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
            "-video_size", "80x48", "-framerate", rate, "-i", "pipe:0", "-c:v", "ffv1",
            "-threads", "1", str(self.root / name),
        ], input=frames, check=True)

    def test_real_mixed_rates_with_nested_video_and_audio(self):
        from unittest.mock import patch
        from cutforge.source import Source
        from cutforge.timecode import source_rate
        self.make_movie("cine.mkv", "24000/1001")
        self.make_movie("fast.avi", "60000/1001")
        self.make_movie("pal.mkv", "25")
        assets = {"a": "cine.mkv", "b": "fast.avi", "c": "pal.mkv"}
        video = {"source": "a", "in": "00:00:01:02", "duration": "00:00:00;05"}
        other = {"source": "b", "in": "00:00:01;02", "duration": "00:00:00;05"}
        pal = dict(video, source="c")
        project = {
            "fps": "30000/1001", "timecode": "01:00:00;00", "frames": "00:01:00;02",
            "assets": assets, "layers": [video, {"comp": [pal, deepcopy(video)]},
                {"comp": {"frames": 8, "layers": [other], "audio": [deepcopy(other)]}}],
            "audio": [deepcopy(video)],
        }
        with patch("cutforge.timecode.source_rate", wraps=source_rate) as resolver:
            result = normalize(project, root=self.root)
            self.assertEqual(resolver.call_count, 3)
        self.assertEqual(result["frames"], 1800)
        layers = result["layers"]
        self.assertEqual(layers[0]["in"], 26)
        self.assertEqual(layers[1]["comp"][0]["in"], 27)
        nested = layers[2]["comp"]
        self.assertEqual(nested["layers"][0]["in"], 62)
        self.assertEqual(nested["audio"][0]["in"], 32)
        self.assertEqual(result["audio"][0]["in"], 32)
        for key, expected in (("a",26), ("b",62), ("c",27)):
            src = Source(self.root/assets[key], Fraction(30000, 1001))
            try:
                self.assertEqual(round(255*float(src.get(expected)[0, 0, 0])), expected)
            finally:
                src.close()
        # The timeline accepts frame 24 in a second. The cinema source does not.
        project["layers"][0]["in"] = "00:00:00:24"
        with self.assertRaisesRegex(ValueError, "Invalid label"):
            normalize(project, root=self.root)

    def test_local_boundary_and_lazy_lookup(self):
        from unittest.mock import patch
        outside = self.base / "outside.mov"
        outside.touch()
        (self.root/"linked.mov").symlink_to(outside)
        p = {"fps": 24, "layers": [{"source": "cam", "in": "00:00:01:00"}]}
        with patch("cutforge.source._stream") as read:
            for name in ["linked.mov", "../outside.mov", str(outside), "https://example.invalid/a.mov"]:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    normalize(dict(p, assets={"cam": name}), root=self.root)
            read.assert_not_called()
            (self.root/"seq").mkdir()
            sequence = normalize(dict(p, assets={"cam": "seq"}), root=self.root)
            self.assertEqual(sequence["layers"][0]["in"], 24)
            read.assert_not_called()
            p["layers"][0]["in"] = 23
            self.assertEqual(normalize(p, root=self.root), p)
            read.assert_not_called()
