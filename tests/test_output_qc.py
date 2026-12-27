"""Decode real lossless output with known spatial, temporal and code-range defects."""
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave

import numpy as np

from cutforge import dcp, media
from cutforge.defects import PersistentPixels
from cutforge.feedback import inspect_output


class OutputQC(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def fixture(self, fmt, sx, sy):
        # Fixed dead and hot pixels with minor compression-like drift, an isolated
        # mid-code defect, a moving point, an edge and one persistent chroma error.
        w, h = 96, 48
        frames = []
        for i in range(14):
            y = np.full((h, w), 470 + 5*i, '<u2')
            y[:, :6] = 256
            y[2, 35] = 64 + i % 5
            if 2 <= i < 11:
                y[12, 15] = 940 - i % 4
            if 7 <= i:
                y[23, 53] = 740
            y[17, 10+i] = 64
            y[4, 24] = 190 if i % 2 else 120
            cb = np.full((h//sy, w//sx), 512, '<u2')
            cr = cb.copy()
            cr[3, 16] = 992
            if i == 2:
                cb[2, 2:6] = [63, 64, 960, 961]
                cr[7, 7:9] = [63, 64]
            frames.append(y.tobytes() + cb.tobytes() + cr.tobytes())
        movie = self.root / (fmt + '.mkv')
        subprocess.run([media.ffmpeg(), '-nostdin', '-v', 'error', '-f', 'rawvideo',
                        '-pixel_format', fmt, '-s', f'{w}x{h}', '-framerate', '24',
                        '-colorspace', 'bt709', '-color_range', 'tv', '-i', 'pipe:0',
                        '-c:v', 'ffv1', '-colorspace', 'bt709', '-color_range', 'tv',
                        '-color_trc', 'bt709', '-color_primaries', 'bt709', str(movie)],
                       input=b''.join(frames), check=True, timeout=20)
        return movie, frames

    def test_known_faults_and_chroma_boundaries(self):
        for fmt, sx, sy in (('yuv420p10le', 2, 2), ('yuv422p10le', 2, 1), ('yuv444p10le', 1, 1)):
            with self.subTest(fmt=fmt):
                movie, frames = self.fixture(fmt, sx, sy)
                report = inspect_output(movie)
                json.dumps(report, allow_nan=False)
                self.assertEqual(report['frame_hashes'], [sha256(data).hexdigest() for data in frames])
                self.assertEqual(report['photosensitivity']['frames'], 14)
                self.assertFalse(report['photosensitivity']['flags'])
                gamut = report['gamut']
                self.assertEqual(gamut['chroma_legal_range'], [64, 960])
                self.assertEqual((gamut['cb_below'], gamut['cb_above']), (1, 1))
                self.assertEqual((gamut['cr_below'], gamut['cr_above']), (1, 14))
                self.assertEqual((gamut['y_below'], gamut['y_above']), (0, 0))
                data = report['signal']['components']
                self.assertEqual(data['Y']['samples'], 96*48*14)
                self.assertEqual(data['Cb']['samples'], 96*48*14//sx//sy)
                self.assertEqual((data['Cb']['min'], data['Cb']['max']), (63, 961))
                self.assertEqual(data['Cb']['mean'], 512)
                issues = report['dead_pixels']
                self.assertEqual(issues['status'], 'candidates')
                self.assertEqual(issues['count'], 4)
                found = {(c['kind'], c['x'], c['y'], c['start'], c['end'])
                         for c in issues['candidates']}
                self.assertEqual(found, {('dead', 35, 2, 0, 14), ('hot', 15, 12, 2, 11),
                                         ('stuck', 53, 23, 7, 14), ('stuck_chroma', 16*sx, 3*sy, 0, 14)})
                color = next(c for c in issues['candidates'] if c['kind'] == 'stuck_chroma')
                self.assertEqual((color['width'], color['height']), (sx, sy))

    def test_clean_edges_transients_and_rational_minimum(self):
        screen = PersistentPixels(Fraction(30000, 1001))
        y = np.full((30, 30), 500, np.uint16)
        y[:, :12] = 64
        y[::2, ::2] = 940
        y[1::2, 1::2] = 940
        for _ in range(9):
            screen.update(y)
        result = screen.report()
        self.assertEqual(result['status'], 'none_detected')
        self.assertEqual(result['thresholds']['minimum_run_frames'], 8)
        limited = PersistentPixels(24)
        limited.update(y)
        self.assertEqual(limited.report()['status'], 'insufficient_frames')
        full = PersistentPixels(24)
        many = np.full((200, 200), 400, np.uint16)
        many[::3, ::3] = 64
        full.update(many)
        report = full.report()
        self.assertEqual(report['status'], 'incomplete')
        self.assertGreater(report['skipped_sample_observations'], 0)

    def test_dcp_native_xyz_and_verified_sound(self):
        w, h, count = 32, 16, 8
        images = []
        for i in range(count):
            rgb = np.full((h, w, 3), .5, np.float32)
            rgb[5, 8] = 0
            payload = dcp._codes(rgb, dcp._matrix('p3-d65')).tobytes()
            packet = dcp._header(w, h) + payload
            name = f'{i}.tif'
            (self.root / name).write_bytes(packet)
            images.append(dict(file=name, sha256=sha256(packet).hexdigest()))
        audio = self.root / 'audio.wav'
        with wave.open(str(audio), 'wb') as f:
            f.setparams((2, 3, 48000, 0, 'NONE', ''))
            f.writeframes(bytes(2000 * count * 6))
        checksum = sha256(audio.read_bytes()).hexdigest()
        header = dict(preset='dcp', source_view='p3-d65', width=w, height=h, frames=count,
                      fps='24', images=images, audio=dict(file=audio.name, sha256=checksum))
        (self.root/'manifest.json').write_text(json.dumps(header))
        report = inspect_output(self.root)
        self.assertEqual(report['signal']['encoding'], 'XYZ12')
        for i, key in enumerate('XYZ'):
            stats = report['signal']['components'][key]
            native = np.frombuffer(payload, '>u2')[i::3] >> 4
            self.assertEqual(stats['max'], native.max())
            self.assertEqual(stats['mean'], native.mean())
            self.assertEqual(stats['samples'], count*w*h)
        self.assertEqual(report['photosensitivity']['transfer'], 'cinema')
        self.assertIsNone(report['gamut']['chroma_legal_range'])
        self.assertEqual(report['dead_pixels']['count'], 1)
        self.assertEqual(report['dead_pixels']['candidates'][0]['kind'], 'dead')
        self.assertEqual(report['audio']['sha256'], checksum)
        self.assertEqual(report['audio']['samples'], 2000*count)
        with audio.open('r+b') as f:
            f.seek(-1, 2)
            f.write(b'\x01')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            inspect_output(self.root)


if __name__ == '__main__':
    unittest.main()
