import tempfile
from pathlib import Path
import unittest
from tools.verify_cinema import verify


class CinemaReference(unittest.TestCase):
    def test_known_clip_and_negative_controls(self):
        with tempfile.TemporaryDirectory() as scratch:
            result=verify(Path(scratch)/'reference')
            self.assertEqual(result['status'],'pass')
            self.assertTrue(result['one_code_rejected'] and result['one_count_rejected'])
            self.assertEqual(result['frames'][0]['legal_steps'],877)
            self.assertEqual(result['frames'][0]['above'],83*64)
            self.assertEqual(result['frames'][0]['below'],64*64)

    def test_graphic_color_and_scene_linear_weights(self):
        import numpy as np
        from cutforge.color import effects
        from cutforge.engine import Timeline
        ink=[.251782,.171102,.49821]
        p=dict(version=1,width=400,height=200,fps=24,frames=1,assets={},
               layers=[dict(id='title',text='Aperture',color=ink,size=58,duration=1)])
        with tempfile.TemporaryDirectory() as root, Timeline(p,root) as tl:
            image=tl.get(0)
            np.testing.assert_array_equal(image.max(axis=(0,1)),np.float32(ink))
            self.assertTrue(np.any(np.abs(image[:,:,0]*255/ink[0]-np.rint(image[:,:,0]*255/ink[0]))>.1))
        r=effects(np.float32([[[1,0,0]]]),[dict(op='grade',saturation=0)],0,{},linear=True)
        np.testing.assert_allclose(r,.2722287168,atol=1e-7)
        wide=np.float32([[[-.1,.5,1.25]]])
        np.testing.assert_allclose(effects(wide,[dict(op='grade',gamma=1)],0,{}),wide,atol=1e-7)
