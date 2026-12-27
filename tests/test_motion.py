import unittest
import cv2
import numpy as np
from cutforge.motion import interpolate,track_window,_clean

class Motion(unittest.TestCase):
    def test_translation_and_noise(self):
        rng=np.random.default_rng(10)
        a=np.zeros((96,128,3),np.float32)
        a[30:56,25:53]=rng.random((26,28,3),dtype=np.float32)*1.5
        b=np.roll(a,6,axis=1)
        mid=interpolate(a,b,.5)
        expected=np.roll(a,3,axis=1)
        self.assertLess(np.mean((mid-expected)**2),np.mean(((a+b)/2-expected)**2)*.2)
        self.assertGreater(float(mid.max()),1.)
        class Reader:
            frames=3
            def get(self,index):
                return self.data[index]
        r=Reader()
        r.data=[np.full((48,64,4),.5,np.float32)+rng.normal(0,.02,(48,64,4)).astype('f4') for _ in range(3)]
        cleaned=_clean(r,1,{'threshold':.1,'strength':1})
        self.assertLess(cleaned[...,:3].std(),r.data[1][...,:3].std())
        self.assertTrue(np.array_equal(cleaned[...,3],r.data[1][...,3]))

    def test_3d_reprojection(self):
        op=tracked()
        mask,observed=track_window(op)
        self.assertAlmostEqual(mask['x'][0][1],.5,places=6)
        self.assertGreater(mask['x'][1][1],.5)
        self.assertLess(max(i['rms_pixels'] for i in observed),1e-5)
        op['observations'][0][1][1][1]+=40
        with self.assertRaisesRegex(ValueError,'Reprojection'):
            track_window(op)

def tracked():
    p=np.array([[x,y,z] for x in [-1.,1.] for y in [-1.,1.] for z in [-1.,1.]])
    k=np.array([[300.,0.,160.],[0.,300.,90.],[0.,0.,1.]])
    obs=[]
    for f in (0,11):
        r=np.array([0.,.012*f,.005*f])
        t=np.array([f*.1,0.,9.])
        xy=cv2.projectPoints(p,r,t,k,None)[0].reshape(-1,2)
        obs.append([f,xy.tolist()])
    return dict(op='track_window',id='A',node='subject',width=320,height=180,
                camera=k.tolist(),xyz=p.tolist(),observations=obs,axes=[[0,0,0],[1,0,0],[0,1,0]])
