from pathlib import Path
import unittest
import numpy as np
from cutforge.scopes import measure, COLORS, summary


class Scopes(unittest.TestCase):
    def test_all_10bit_positions(self):
        ramp=np.repeat(np.linspace(0,1,1024,dtype='f4')[None,:,None],3,axis=2)
        d,fc=measure(np.repeat(ramp,5,axis=0))
        np.testing.assert_array_equal(d['waveform'],np.eye(1024,dtype=int)*5)
        np.testing.assert_array_equal(d['histogram'],5)
        self.assertEqual(d['vectorscope'][256,256],5120)
        self.assertEqual(d['vectorscope'].sum(),5120)
        self.assertEqual(sum(d['false_bands']),5120)
        self.assertEqual((d['below'],d['above']),(0,0))

    def test_vectors_and_luma(self):
        rgb=np.eye(3,dtype=np.float32)[None,:,:]
        for matrix,expected in [('bt709',[(197,512,217),(59,23,732),(512,233,74)]),
                                ('bt2020',[(185,512,269),(71,21,694),(512,235,61)])]:
            d,_=measure(rgb,matrix)
            for i,(x,y,l) in enumerate(expected):
                self.assertEqual(d['waveform'][l,i],1)
                self.assertEqual(d['vectorscope'][y,x],1,(matrix,x,y))
            self.assertEqual(d['vectorscope'].sum(),3)
            self.assertNotIn('histogram',summary(d))

    def test_excursions_and_false_boundaries(self):
        patch=np.float32([-.001,0,.05,.18,.4,.55,.75,.95,1,1.001])
        d,f=measure(np.repeat(patch[None,:,None],3,axis=-1))
        np.testing.assert_array_equal(f[0],COLORS[[0,1,2,3,4,5,6,7,7,8]])
        self.assertEqual(d['below'],1)
        self.assertEqual(d['above'],1)
        self.assertEqual(d['rgb_below'],[1]*3)
        self.assertTrue(d['y_min']<0 and d['y_max']>1)
        for bad in (np.zeros((1,1,3),'u1'),np.full((2,2,3),np.nan,'f4')):
            with self.assertRaises(ValueError):
                measure(bad)
