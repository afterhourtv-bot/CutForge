"""Pinned analytical/OCIO Studio references for the float compositing path."""
from pathlib import Path
import tempfile
import unittest
import importlib.util
import os
import numpy as np
import cv2
from cutforge.ocio_engine import Management
from cutforge.engine import Timeline, frame

AVAILABLE = bool(os.getenv('CUTFORGE_OCIO_PYTHON') or importlib.util.find_spec('PyOpenColorIO'))


@unittest.skipUnless(AVAILABLE,'OpenColorIO 2.4 required')
class ACES(unittest.TestCase):
    def test_AP0_AP1_and_ACEScct(self):
        m = Management({'mode':'aces'})
        self.addCleanup(m.close)
        np.testing.assert_allclose(m.input([1,0,0],'ACES2065-1'),
                                   [1.4514393161,-.0765537734,.0083161484],atol=3e-6)
        encoded = (np.log2(.18)+9.72)/17.52
        np.testing.assert_allclose(m.input([encoded]*3,'ACEScct'),.18,atol=2e-6)
        for name in ['ARRI LogC4','Apple Log','S-Log3 S-Gamut3.Cine','V-Log V-Gamut']:
            self.assertTrue(np.all(np.isfinite(m.input([.4,.32,.22],name))))
        for invalid in ['Raw','BTguess',None]:
            with self.assertRaises(ValueError):
                m.input([0,0,0],invalid)

    def test_rendered_views(self):
        # Direct CPUProcessor.applyRGB reference, not obtained via CutForge.
        refs = {'rec709':[.389528275,.389528513,.389528453],
                'p3-dci':[.425583363,.398340523,.414983094],
                'pq1000':[.332589418,.332589477,.332589418],
                'srgb':[.355952293,.35595256,.3559525]}
        for view,expected in refs.items():
            m=Management({'mode':'aces','output':view})
            try:
                np.testing.assert_allclose(m.output(np.full((1,3),.18))[0],expected,atol=1e-5)
            finally:
                m.close()

    def test_whole_stack_over_white(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            ramp=np.tile(np.arange(1024,dtype=np.uint16)*64,(4,1))
            cv2.imwrite(str(root/'ramp.png'),ramp)
            p={'version':1,'width':1024,'height':4,'fps':24,'frames':1,'assets':{'a':'ramp.png'},
               'color':{'mode':'aces','output':'rec709'},
               'layers':[{'source':'a','id':'plate','duration':1,'input_space':'ACEScg',
                          'effects':[{'op':'grade','exposure':1},
                                     {'op':'cdl','style':'no_clamp','slope':[1,1,1],
                                      'offset':[-.1,0,0],'power':[1,1,1],'saturation':1}]}]}
            with Timeline(p,root) as tl:
                scene=tl.working(0)
                self.assertEqual(scene.dtype,np.float32)
                self.assertEqual(len(np.unique(scene[0,:,0])),1024)
                np.testing.assert_allclose(scene[:,:,0],ramp/65535*2-.1,atol=6e-7)
                self.assertGreater(scene.max(),1.99)
                self.assertLess(scene.min(),-.09)
                display=tl.get(0)
                self.assertEqual(display.dtype,np.float32)
                self.assertTrue(np.isfinite(display).all())
            p['layers'][0].pop('input_space')
            with self.assertRaises(ValueError):
                frame(p,root,0)
