import unittest
from fractions import Fraction
import numpy as np
from cutforge import continuous

class Sample:
    frames=3
    fps=Fraction(1)
    def get(self,i):
        a=np.ones((16,16,4),dtype=np.float32)
        a[...,:3]=i
        return a
    active=True
    def input(self,x,_):return x

class Continuous(unittest.TestCase):
    def test_subframe_highlight(self):
        for method in ['flow','linear']:
            v=continuous.instant(Sample(),Fraction(5,4),method)
            self.assertEqual(v.dtype,np.float32)
            np.testing.assert_allclose(v[...,:3],1.25)
    def test_exposure_integrates_ramp(self):
        cfg={'at':'0','span':'2','method':'linear','shutter':{'angle':180,'samples':4}}
        x=continuous.sample(Sample(),dict(exposure=cfg),1,Fraction(1),Sample())
        np.testing.assert_allclose(x[...,:3],1.25)

    def test_interpolates_after_input_transform(self):
        class Squared(Sample):
            def input(self,x,_):
                return x*x
        cfg={'at':'1/2','span':'1','method':'linear','shutter':{'angle':0,'samples':1}}
        result=continuous.sample(Sample(),dict(exposure=cfg),0,Fraction(24),Squared())
        np.testing.assert_allclose(result[...,:3],.5)

    def test_transparent_pixels_do_not_leak_color_into_exposure(self):
        class Transparent(Sample):
            def get(self,i):
                frame=super().get(i)
                frame[...,3]=i
                return frame
        cfg={'at':'1/2','span':'1','method':'linear','shutter':{'angle':0,'samples':1}}
        result=continuous.sample(Transparent(),dict(exposure=cfg),0,Fraction(24),Sample())
        np.testing.assert_allclose(result[...,:3],1.)
        np.testing.assert_allclose(result[...,3],.5)
