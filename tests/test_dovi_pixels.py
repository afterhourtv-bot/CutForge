"""Decode lossless 10-bit masters and compare measurements with known PQ targets."""
from hashlib import sha256
from pathlib import Path
import subprocess
import tempfile
import unittest

import numpy as np

from cutforge import dovi_pixels as pixels, media, trust


def _encode(path, frames, transfer):
    subprocess.run([
        media.ffmpeg(), '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'yuv420p10le',
        '-video_size', '64x64', '-framerate', '24', '-i', 'pipe:0', '-c:v', 'libx265',
        '-pix_fmt', 'yuv420p10le', '-x265-params',
        'lossless=1:pools=none:frame-threads=1:log-level=error:colorprim=9:colormatrix=9:'
        + ('transfer=16' if transfer=='smpte2084' else 'transfer=18'),
        '-color_range', 'tv', '-color_primaries', 'bt2020', '-color_trc', transfer,
        '-colorspace', 'bt2020nc', '-tag:v', 'hvc1', str(path)],
        input=b''.join(frames), check=True)


class PixelAnalysis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.path = Path(tmp.name) / 'master.mp4'
        cls.annex = cls.path.with_suffix('.hevc')
        cls.hlg = cls.path.with_name('hlg.mp4')
        uv = np.full(2048, 512, dtype='<u2').tobytes()
        cls.raw = [np.full(4096, y, dtype='<u2').tobytes()+uv for y in [64]*4+[723]*4]
        _encode(cls.path, cls.raw, 'smpte2084')
        _encode(cls.hlg, cls.raw, 'arib-std-b67')
        subprocess.run([media.ffmpeg(), '-v', 'error', '-i', str(cls.path), '-c:v', 'copy',
                        '-bsf:v', 'hevc_mp4toannexb', str(cls.annex)], check=True)
        cls.result = pixels.analyze(cls.path)

    def test_pq_master_and_l1(self):
        report = self.result
        self.assertEqual(report['source_sha256'], sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual([row['sha256'] for row in report['per_frame']],
                         [sha256(frame).hexdigest() for frame in self.raw])
        self.assertEqual((report['frames'], report['fps'], report['cuts']), (8, '24', [4]))
        self.assertEqual(report['official_dolby_verification'], 'PENDING')
        self.assertEqual(report['artistic_trims'], 'PENDING LICENSE')
        self.assertIn('open pixel analysis', report['verifier'])
        black, bright = report['shots']
        self.assertEqual([(s['start'], s['duration']) for s in report['shots']], [(0,4), (4,4)])
        self.assertEqual(black['raw_l1'], dict(min_pq=0, avg_pq=0, max_pq=0))
        self.assertEqual((black['min_pq'], black['avg_pq'], black['max_pq']), (0,1229,2081))
        self.assertEqual(set(black['clamped']), {'max_pq', 'avg_pq'})
        self.assertEqual(black['max_nits'], 0.)
        self.assertEqual(bright['raw_l1'], dict(min_pq=3081, avg_pq=3081, max_pq=3081))
        self.assertEqual((bright['min_pq'], bright['avg_pq'], bright['max_pq']), (12,3080,3081))
        self.assertEqual(set(bright['clamped']), {'min_pq', 'avg_pq'})
        # Limited-range 10-bit neutral Y' = 723, EOTF((723-64)/876).
        for key in ('min_nits','mean_nits','max_nits'):
            self.assertAlmostEqual(bright[key], 1004.19190398, delta=.001)

    def test_elementary_stream_same_pixels_and_shots(self):
        annex = pixels.analyze(self.annex)
        for key in ('fps','per_frame','shots','cuts'):
            self.assertEqual(annex[key], self.result[key], key)
        self.assertIn('estimated', annex['fps_source'])

    def test_manual_cut_override_and_version_bounds(self):
        manual = pixels.analyze(self.path, cuts=[0,2,4], cm_version='2.9')
        self.assertEqual(manual['cuts'], [2,4])
        self.assertEqual(manual['detected_cuts'], [4])
        self.assertEqual(manual['shots'][0]['avg_pq'], 819)
        whole = pixels.analyze(self.path, cuts=[])
        self.assertEqual(whole['cuts'], [])
        self.assertEqual(whole['detected_cuts'], [4])
        self.assertEqual(whole['shots'][0]['raw_l1'],
                         dict(min_pq=0, avg_pq=round(4095*659/876/2), max_pq=3081))

    def test_eotf_and_linear_rgb_weighting(self):
        for signal, nits in [(0,0), (.508078421517399,100), (.751827096247041,1000), (1,10000)]:
            row = pixels._stats(np.array([[[signal,0.,0.]]]))
            self.assertAlmostEqual(row['mean_signal'], signal)
            self.assertAlmostEqual(row['mean_nits'], .2627*nits)
        excursions = pixels._stats(np.array([[[-.005,0.,1.1]]]))
        self.assertEqual((excursions['components_below_zero'], excursions['components_above_one']), (1,1))
        self.assertEqual(excursions['max_signal'], 1.)

    def test_small_change_across_histogram_boundary(self):
        a, b = [pixels._signature(np.full((64,64,3), level)) for level in (.4999,.5001)]
        self.assertLess(pixels._difference(a,b), .001)

    def test_rejects_incompatible_inputs_and_invalid_controls(self):
        for code,path,kwargs in [
                ('PQ_MASTER_REQUIRED', self.hlg, {}),
                ('SCENE_RANGE', self.path, {'cuts':[8]}),
                ('SCENE_RANGE', self.path, {'cuts':[2,2]}),
                ('SCENE_RANGE', self.path, {'cuts':[True]}),
                ('SCENE_THRESHOLD', self.path, {'threshold':float('nan')}),
                ('SCENE_THRESHOLD', self.path, {'threshold':0}),
                ('CM_VERSION', self.path, {'cm_version':'4'})]:
            with self.subTest(code=code,kwargs=kwargs), self.assertRaises(trust.Failure) as caught:
                pixels.analyze(path, **kwargs)
            self.assertEqual(caught.exception.detail['code'], code)
            self.assertEqual(caught.exception.detail['operation'], pixels.OP)
