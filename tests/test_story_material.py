import unittest
import numpy as np
from cutforge import story,trust,synthesis,performance,continuity

class Material(unittest.TestCase):
    def test_only_mask_changed(self):
        x=np.random.default_rng(0).random((32,32,4),dtype=np.float32)
        y=synthesis.render(x,[dict(kind='remove',box=[.25,.25,.75,.75])])
        self.assertTrue(np.array_equal(x[:8],y[:8]))
        self.assertTrue(np.array_equal(x[...,3],y[...,3]))
        self.assertFalse(np.array_equal(x,y))
    def test_bad_performance_time(self):
        bad=dict(priority=.9,language='en',speaker='n',emotion='happy',words=[dict(at=0,end=1,text='Hi')])
        with self.assertRaises(trust.Failure) as exc:
            performance.post(dict(settings=dict(film_performance=dict(beats=dict(a=bad)))),None,dict(fps=24),
                             dict(shots=[dict(id='a',start=0,duration=12)]),False)
        self.assertEqual(exc.exception.detail['operation'],'film_performance')
    def test_stale_accept(self):
        with self.assertRaises(trust.Failure) as exc:
            continuity.post(dict(settings=dict(film_continuity=dict(accept={'a/b/prop':'expected'}))),None,{},
                            dict(shots=[],scores={}),False)
        self.assertEqual(exc.exception.detail['code'],'STALE_EXCEPTION')
