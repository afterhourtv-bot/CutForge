import unittest
import numpy as np
from cutforge import world,trust

class WorldRenderer(unittest.TestCase):
    def test_move_and_relight_float(self):
        a=np.ones((12,16,4),np.float32)
        a[:,:8,0]=2
        v={'parameters':{'moment':'k','first':0,'second':1,'focal_px':16,'move':[0,0,0]},'depth':[[2,4,1],[11,5,2]]}
        np.testing.assert_array_equal(world.render(a,v),a)
        v['parameters']['move'][0]=.08
        self.assertGreater(np.abs(world.render(a,v)-a).max(),.5)
        v['parameters']['light']=[0,0,1]
        self.assertGreater(world.render(a,v)[...,0].max(),2.25)
        v['parameters']['move'][2]=4
        with self.assertRaises(trust.Failure):world.render(a,v)

    def test_rejects_malformed_camera_and_subject_before_render(self):
        camera={'moment':'a','first':0,'second':2,'focal_px':160}
        for change in ({'focal_px':0}, {'first':True}, {'second':0},
                       {'subject':{'box':[0,0,1,1],'offset':[False,0,0]}},
                       {'subject':{'box':[0,0],'offset':[0,0,1]}}):
            with self.assertRaises(trust.Failure) as error:
                world.validate({**camera,**change})
            self.assertEqual(error.exception.detail['operation'],'film_world')
