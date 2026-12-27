import unittest
import numpy as np
from cutforge.goals import compress

class Gamut(unittest.TestCase):
    def test_protected_midtone_and_envelope(self):
        image=np.zeros((18,18,3),np.float32)
        image[:]=[.65,.37,.25]
        image[1,1]=[1.5,-.2,.3]
        image[1,4]=[1,1,1]
        legal=compress(image)
        self.assertTrue(np.all((legal>=.0449)&(legal<=.9551)))
        np.testing.assert_array_equal(legal[10:,10:],image[10:,10:])

    def test_fractional_minimum_on_absolute_delivery_boundaries(self):
        from cutforge import goals,story
        from fractions import Fraction
        doc=dict(film_version=1,intent='test',sources={'demo':'demo.mp4'},edges=[],
                 nodes={k:dict(kind='moment',source='demo',at='0',span='1/20') for k in 'abcd'},
                 settings={'film_goals':dict(minimum_seconds='1/10')})
        doc['nodes']['a']['span']='7/48'
        doc['rules']={'exclude':['d']}
        trace={'choices':{}}
        goals.solve(doc,None,{'fps':24},trace)
        pos=Fraction()
        for k in story.arrange(doc)['order']:
            end=pos+Fraction(doc['nodes'][k]['span'])
            self.assertGreaterEqual(round(end*24)-round(pos*24),3)
            pos=end
        self.assertEqual(doc['nodes']['d']['span'],'1/20')

    def test_goal_override_and_anchor_report(self):
        from cutforge import goals,trust
        doc=dict(nodes={},settings={'film_goals':dict(lufs=-23,overrides={'lufs':-16})})
        out={'fps':24}
        trace={'choices':{}}
        goals.solve(doc,None,out,trace)
        resolved=trace['choices']['film_goals']['resolved']
        self.assertEqual(resolved,dict(lufs=-16))
        self.assertEqual(out['mix']['target_lufs'],-16)
        doc['settings']['film_goals']['framing']={'unknown':dict(subject=[.3,.4],target=[.5,.5])}
        with self.assertRaises(trust.Failure) as error:
            goals.solve(doc,None,out,trace)
        self.assertEqual(error.exception.detail['operation'],'film_goals')
