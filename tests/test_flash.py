"""Numerical, in-memory stimuli only. Never write or display a flash sequence."""
from fractions import Fraction
import json
import unittest

import numpy as np

from cutforge.flash import FlashScreen, _contrast
from cutforge.trust import Failure


def channels(value):
    return tuple(np.full((8,8),c,np.float32) for c in (value if isinstance(value,tuple) else (value,)*3))


def series(values,*,fps=24,pixels=64):
    s=FlashScreen(fps,'bt709','bt709','bt709')
    for value in values:
        rgb=channels(value)
        for plane in rgb:
            plane.ravel()[pixels:]=0
        s.update(rgb)
    report=s.report()
    json.dumps(report,allow_nan=False)
    return report


class FlashTests(unittest.TestCase):
    def test_itu_annex2_table1(self):
        # Neutral 10-bit limited-range signal levels and published cd/m².
        for code,values in [(64,(0,0,0)),(400,(20.06,27.05,26.83)),(520,(41.74,113.17,56.04)),
                            (940,(200,10000,1000))]:
            for transfer,expected in zip(('bt709','smpte2084','arib-std-b67'),values):
                primaries='bt709' if transfer=='bt709' else 'bt2020'
                s=FlashScreen(24,primaries,transfer,primaries)
                s.update(channels((code-64)/876))
                self.assertAlmostEqual(s.report()['display_range_nits'][1],expected,delta=.01)

    def test_relative_highlights(self):
        a=np.array([0,30,159,160,160,320,320])
        b=np.array([20,49,179,180,181,360,361])
        self.assertEqual(_contrast(a,b,True).tolist(),[True,False,True,False,True,False,True])
        for expected,high in [(False,530),(True,600)]:
            s=FlashScreen(24,'bt2020','smpte2084','bt2020')
            for nits in [500]+[high,500]*4:
                t=(nits/10000)**(2610/16384)
                s.update(channels(((3424/4096+2413/128*t)/(1+2392/128*t))**(2523/32)))
            self.assertEqual(s.report()['warning'],expected)

    def test_concurrent_area_strictly_over_quarter(self):
        signals=[0]+[1,0]*4
        self.assertFalse(series(signals,pixels=16)['warning'])
        report=series(signals,pixels=17)
        self.assertTrue(report['warning'])
        self.assertEqual(report['luminance']['max_flashes_1s'],4)
        self.assertEqual(report['luminance']['max_flash_fraction'],17/64)
        self.assertIn(dict(start=2,end=9,reason='flash_rate',kind='luminance'),report['flags'])
        self.assertEqual(report['red']['flashes'],0)
        self.assertFalse(series([0]+[1,0]*3)['warning'])

    def test_same_mean_opposed_pixels(self):
        s=FlashScreen(24,'bt709','bt709','bt709')
        grid=np.indices((8,8))[0]%2
        for i in range(9):
            s.update((((grid+i)%2).astype(np.float32),)*3)
        self.assertEqual(s.report()['luminance']['max_flashes_1s'],4)

    def test_red_independent_of_luminance(self):
        neutral=.212639**(1/2.4)
        report=series([neutral]+[(1.,0.,0.),neutral]*4)
        self.assertEqual(report['luminance']['transitions'],0)
        self.assertEqual(report['red']['flashes'],4)
        self.assertTrue(report['warning'])
        self.assertFalse(series([(1.,0.,0.)]*20)['warning'])

    def test_gradual_reversals_and_long_runs(self):
        # Four 24-nit cycles, composed of 12-nit increments.
        values=[0]+[12,24,12,0]*4
        report=series([(n/200)**(1/2.4) for n in values])
        self.assertEqual(report['luminance']['flashes'],4)
        self.assertFalse(series([i/100 for i in range(101)])['warning'])
        prolonged=series(([0]*6+[1]*6)*13)
        self.assertIn('prolonged_activity',{f['reason'] for f in prolonged['flags']})

    def test_exact_fractional_window(self):
        # Three pairs per 30 frames are below the limit at 29.97 fps.
        sequence=([0]*5+[1]*5)*5
        slow=series(sequence,fps=Fraction(30000,1001))
        self.assertEqual(slow['luminance']['max_flashes_1s'],3)
        self.assertFalse(slow['warning'])
        self.assertFalse(series(sequence,fps=30)['warning'])
        self.assertEqual(series(sequence,fps=Fraction(30001,1000))['luminance']['max_flashes_1s'],4)

    def test_limited_or_invalid(self):
        for matrix,peak in [('p3dci',48),('p3d65',48),('bt709',200)]:
            screen=FlashScreen(24,matrix)
            screen.update(channels(1.))
            r=screen.report()
            self.assertAlmostEqual(r['display_range_nits'][1],peak,delta=.001)
            self.assertEqual(r['status'],'limited')
            self.assertFalse(r['certified'])
        with self.assertRaises(Failure) as exc:
            screen.update(channels(float('nan')))
        self.assertEqual(exc.exception.detail['operation'],'photosensitivity')
        with self.assertRaises(Failure):
            FlashScreen(24,'bt709').report()
