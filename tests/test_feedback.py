"""Independent measurements with generated test signals, including negative cases."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cutforge import dcp, media
from cutforge.feedback import inspect_output, frame_stats


class Feedback(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_scope_columns_vectors_and_out_of_range(self):
        gray = np.repeat(np.array([[-1., 0., 1., 2.], [0., 1., 0., 1.]])[..., None], 3, axis=2)
        s = frame_stats(gray)
        json.dumps(s, allow_nan=False)
        self.assertEqual(s['waveform']['columns']['min'], [-812, 64, 64, 940])
        self.assertEqual(s['waveform']['columns']['max'], [64, 940, 940, 1816])
        self.assertEqual(s['waveform']['columns']['mean'], [-374, 502, 502, 1378])
        for c in 'rgb':
            self.assertEqual(s['waveform'], s['parade'][c])
        self.assertEqual(s['vectorscope']['radius']['max'], 0)
        self.assertEqual(s['gamut'], dict(legal_range=[64, 940], y_below=1, y_above=1,
                                          rgb_outside=2, warning=True))
        primary = np.eye(3, dtype=np.float32)[None, :, :]
        for space, expected in [('bt709', [250, 691, 127]), ('bt2020', [294, 658, 116])]:
            s = frame_stats(primary, space)
            self.assertFalse(s['gamut']['warning'])
            self.assertEqual(s['waveform']['columns']['min'], expected)
            self.assertEqual(s['vectorscope']['cr']['max'], .5)
            self.assertEqual(s['vectorscope']['cb']['max'], .5)
        for invalid in (np.zeros((1,1,3), dtype='u1'), np.array([[[0., 1., np.inf]]])):
            with self.assertRaises(ValueError):
                frame_stats(invalid)

    def _movie(self, tone=True):
        # Two black frames, two held gray frames and unrelated values after that.
        # Lossless coding means independent byte-for-byte expected frame hashes.
        v = [64, 64, 502, 502, 940, 960, 102, 204, 300, 400, 500, 600]
        data = [np.r_[np.full(64*32, y), np.full(32*32, 512)].astype('<u2').tobytes() for y in v]
        out = self.root/'feedback.mkv'
        sound = np.zeros((96000, 2), '<f4')
        if tone:
            t = np.arange(48000)
            sound[24000:72000] = (.25*np.sin(2*np.pi*1000*t/48000 + .1))[:, None]
        pcm = self.root/'reference.raw'
        pcm.write_bytes(sound.tobytes())
        subprocess.run([media.ffmpeg(), '-v', 'error', '-f', 'rawvideo', '-pixel_format','yuv420p10le',
                        '-s','64x32','-framerate','6','-colorspace','bt709','-color_range','tv','-i','pipe:0','-f','f32le','-ar','48000',
                        '-ac','2','-i',str(pcm),'-c:v','ffv1','-colorspace','bt709','-color_range','tv',
                        '-c:a','pcm_f32le',str(out)], input=b''.join(data), check=True, timeout=20)
        return out, [sha256(frame).hexdigest() for frame in data]

    def test_decoded_picture_audio_and_shot_hashes(self):
        out, hashes = self._movie()
        shots = [dict(id='first', duration=6), dict(id='over', start=5, duration=7)]
        info = inspect_output(out, shots)
        json.dumps(info, allow_nan=False)
        self.assertEqual(info['frame_hashes'], hashes)
        self.assertEqual(info['shot_frame_hashes'], dict(first=hashes[:6], over=hashes[5:]))
        self.assertEqual(info['freeze_frames'], [dict(start=0,end=2),dict(start=2,end=4)])
        self.assertEqual(info['black_frames'], [dict(start=0,end=2)])
        self.assertEqual(info['silence'], [dict(start_sample=0,end_sample=24000),
                                            dict(start_sample=72000,end_sample=96000)])
        self.assertEqual(info['gamut']['y_above'], 64*32)
        self.assertEqual(info['gamut']['flagged_frames'], [5])
        self.assertEqual(info['audio']['samples'], 96000)
        self.assertAlmostEqual(info['audio']['true_peak_dbtp'], -12.04, delta=.1)
        self.assertAlmostEqual(info['audio']['lufs'], -13.24, delta=.15)
        self.assertEqual(info, inspect_output(out, shots))
        with self.assertRaisesRegex(ValueError, 'invalid shot'):
            inspect_output(out, [dict(id='bad', duration=13)])

    def test_silence(self):
        out, _ = self._movie(tone=False)
        info = inspect_output(out)
        self.assertIsNone(info['audio']['lufs'])
        self.assertIsNone(info['audio']['true_peak_dbtp'])
        self.assertEqual(info['silence'], [dict(start_sample=0,end_sample=96000)])

    def test_dcp_xyz_and_integrity(self):
        payload = dcp._header(8,4) + bytes(8*4*6)
        pic = self.root/'image.tif'
        pic.write_bytes(payload)
        header = dict(preset='dcp', width=8, height=4, source_view='p3-dci', frames=1,
                      fps='24', images=[dict(file=pic.name, sha256=sha256(payload).hexdigest())])
        (self.root/'manifest.json').write_text(json.dumps(header))
        record = inspect_output(self.root)
        self.assertEqual(record['frame_hashes'], [sha256(payload[512:]).hexdigest()])
        self.assertEqual(record['scopes']['matrix'], 'p3dci')
        self.assertFalse(record['audio']['present'])
        pic.write_bytes(payload[:-1])
        with self.assertRaisesRegex(ValueError, 'rejected DCP'):
            inspect_output(self.root)
