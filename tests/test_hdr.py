"""Static HDR10 verification, including a real decoded-raw-reencoded x265 fixture."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from cutforge import hdr, media


DISPLAY = {
    "side_data_type": "Mastering display metadata",
    "red_x": "34000/50000", "red_y": "16000/50000",
    "green_x": "13250/50000", "green_y": "34500/50000",
    "blue_x": "7500/50000", "blue_y": "3000/50000",
    "white_point_x": "15635/50000", "white_point_y": "16450/50000",
    "min_luminance": "50/10000", "max_luminance": "10001234/10000",
}
LIGHT = {"side_data_type": "Content light level metadata", "max_content": 1177, "max_average": 457}
META = ("master-display=G(13250,34500)B(7500,3000)R(34000,16000)"
        "WP(15635,16450)L(10001234,50):max-cll=1177,457")
BASE = {
    "codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le",
    "color_transfer": "smpte2084", "color_primaries": "bt2020", "color_space": "bt2020nc",
    "color_range": "tv", "chroma_location": "topleft", "side_data_list": [DISPLAY, LIGHT],
}


class HDR10(unittest.TestCase):
    def test_exact_units_and_equivalent_rationals(self):
        stream = copy.deepcopy(BASE)
        stream["side_data_list"][0].update(red_x="17/25", min_luminance="1/200")
        stream["side_data_list"][1].update(max_content="2354/2", max_average="457")
        stream["side_data_list"] += [DISPLAY, LIGHT]
        values = hdr.params(stream)
        self.assertTrue(values.endswith(META))
        self.assertIn("chromaloc=2", values)
        self.assertNotIn("::", values)
        self.assertFalse(values.startswith(":"))
        report = hdr.verify(BASE, stream)
        json.dumps(report, allow_nan=False)
        self.assertEqual(report["max_cll"], 1177)
        self.assertEqual(report["mastering_display"]["red_x"], "34000/50000")
        self.assertTrue(report["verified"])

    def test_missing_and_conflicting_metadata(self):
        for entries in (None, [], [DISPLAY], [LIGHT], [DISPLAY, LIGHT, dict(LIGHT, max_average=477)],
                        [DISPLAY, LIGHT, dict(DISPLAY, red_x="34100/50000")], ["invalid"]):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                hdr.params(dict(BASE, side_data_list=entries))

    def test_incompatible_tags_or_dynamic_hdr(self):
        for key, value in (("color_primaries", "bt709"), ("color_transfer", "arib-std-b67"),
                           ("color_transfer", None), ("color_space", "bt2020c"),
                           ("color_range", "pc"), ("pix_fmt", "yuv420p"),
                           ("chroma_location", "bogus"), ("codec_type", "audio")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                hdr.params(dict(BASE, **{key: value}))
        for kind in ("DOVI configuration record", "Dolby Vision RPU Data",
                     "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)", "HDR Vivid metadata"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                hdr.params(dict(BASE, side_data_list=[DISPLAY, LIGHT, {"side_data_type": kind}]))

    def test_no_rounding_or_implicit_fallback(self):
        for key, value in (("red_x", None), ("white_point_y", "NaN"),
                           ("min_luminance", "-1/10000"), ("min_luminance", "1/30000"),
                           ("green_x", "3/0"), ("max_luminance", "10001/1"),
                           ("blue_x", .12), ("red_y", "15000/50000:foo=1"),
                           ("blue_y", "49999/50000"), ("white_point_x", "1/50000"),
                           ("max_luminance", "1/200")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                hdr.params(dict(BASE, side_data_list=[dict(DISPLAY, **{key: value}), LIGHT]))
        for key, value in (("max_content", True), ("max_average", 0), ("max_content", "5/2"),
                           ("max_average", 1178), ("max_content", 10001)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                hdr.params(dict(BASE, side_data_list=[DISPLAY, dict(LIGHT, **{key: value})]))

    def test_verification_detects_changed_payload_and_codec(self):
        for dest in (dict(BASE, side_data_list=[DISPLAY, dict(LIGHT, max_average=456)]),
                     dict(BASE, side_data_list=[dict(DISPLAY, min_luminance="51/10000"), LIGHT]),
                     dict(BASE, chroma_location="left"), dict(BASE, codec_name="h264")):
            with self.subTest(dest=dest), self.assertRaises(ValueError):
                hdr.verify(BASE, dest)

    def test_real_x265_static_round_trip(self):
        ff = [media.ffmpeg(), "-nostdin", "-v", "error", "-xerror"]
        if b"libx265" not in subprocess.check_output(ff + ["-encoders"]):
            self.skipTest("FFmpeg lacks libx265")
        options = ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                   "-tag:v", "hvc1", "-x265-params"]
        limits = "pools=1:frame-threads=1:log-level=error:"
        fixture = ("hdr10=1:repeat-headers=1:colorprim=bt2020:transfer=smpte2084:"
                   "colormatrix=bt2020nc:range=limited:chromaloc=2:" + META)
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "source.mp4"
            dst = Path(folder) / "trim.mp4"
            subprocess.run(ff + ["-f", "lavfi", "-i", "testsrc2=size=192x108:rate=24:duration=1",
                                 *options, limits + fixture, str(src)], check=True)
            before = media.probe(src, count=True)["streams"][0]
            self.assertEqual(int(before["nb_read_frames"]), 24)
            self.assertEqual(hdr.params(before), fixture)
            # A raw YUV pipe cannot carry metadata. The destination can only
            # obtain the side data from the newly generated encoder parameters.
            pixels = subprocess.check_output(ff + [
                "-i", str(src), "-vf", "trim=start_frame=4:end_frame=20",
                "-pix_fmt", "yuv420p10le", "-f", "rawvideo", "pipe:1",
            ])
            self.assertEqual(len(pixels), 192 * 108 * 3 * 16)
            subprocess.run(ff + ["-f", "rawvideo", "-pix_fmt", "yuv420p10le", "-s", "192x108",
                                 "-framerate", "24", "-i", "pipe:0", *options,
                                 limits + hdr.params(before), str(dst)], input=pixels, check=True)
            after = media.probe(dst, count=True)["streams"][0]
            self.assertEqual(int(after["nb_read_frames"]), 16)
            report = hdr.verify(before, after)
            self.assertEqual(report["mastering_display"]["max_luminance"], "10001234/10000")
            self.assertEqual(report["mastering_display"]["min_luminance"], "50/10000")
            self.assertEqual((report["max_cll"], report["max_fall"]), (1177, 457))
            self.assertEqual(report["chroma_location"], "topleft")
            self.assertEqual(report["pix_fmt"], "yuv420p10le")

            # Exercise the editor's color, packing and verification path as well.
            from cutforge import engine
            project = {
                "version": 1, "width": 192, "height": 108, "fps": 24, "frames": 16,
                "assets": {"original": src.name},
                "layers": [{"id": "trim", "source": "original", "in": 4, "duration": 16}],
                "delivery": {"preset": "hevc10", "hdr": "original"},
            }
            delivered = Path(folder) / "editor.mp4"
            final = engine.render(project, folder, delivered)
            self.assertEqual(final["hdr"], report)
            self.assertEqual(final["frames"], 16)
            self.assertEqual(final["profile"], "Main 10")
            with self.assertRaises(ValueError):
                engine.validate(dict(project, effects=[{"op": "grade", "exposure": .1}]), folder)
            with self.assertRaises(ValueError):
                engine.validate(dict(project, delivery={"preset": "h264", "hdr": "original"}), folder)


if __name__ == "__main__":
    unittest.main()
