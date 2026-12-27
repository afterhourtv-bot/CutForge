import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from fractions import Fraction
from cutforge import ramp,trust,curves,engine
from cutforge.commands import execute

class Tracks(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.p=dict(version=1,fps=24,width=32,height=18,frames=10,assets={},
                    layers=[dict(id='base',solid='#ff0000',duration=10),
                            dict(id='overlay',solid='#00ff00',duration=10,track='V2')],
                    tracks={'V1':dict(kind='video',lock=True,solo=True),'V2':dict(kind='video')},
                    markers=[dict(at=3,note='trim here')])

    def test_lock(self):
        for op in (dict(op='remove',id='base'),dict(op='configure',values={'layers':[]})):
            with self.assertRaises(trust.Failure) as cm:
                trust.revise(self.p,self.root,[op],[])
            self.assertEqual(cm.exception.detail['code'],'TRACK_LOCKED')

    def test_select(self):
        self.assertEqual(list(engine.frame(self.p,self.root,0)[0,0]),[255,0,0])
        self.p['tracks']['V1'].update(solo=False)
        self.assertEqual(list(engine.frame(self.p,self.root,0)[0,0]),[0,255,0])
        self.p['tracks']['V2']['mute']=True
        self.p['layers'].append(dict(id='grade',adjustment=True,duration=10,effects=[dict(op='grade',gain=.5)]))
        self.assertEqual(list(engine.frame(self.p,self.root,0)[0,0]),[128,0,0])

    def test_preview(self):
        execute(self.root,dict(command='create',out='a.json',data=self.p))
        op=dict(op='configure',values={'tracks':{}})
        x=execute(self.root,dict(command='trim_preview',project='a.json',at=5,operations=[op]))
        self.assertEqual(len(x['after']['frames']),3)
        self.assertNotEqual(x['before']['frames'][1]['image'],x['after']['frames'][1]['image'])
        self.assertEqual(len(list(self.root.iterdir())),1)

    def test_ramp(self):
        keys=[[0,.5],[10,1.5]]
        self.assertEqual(ramp.displacement(keys,10),10)
        self.assertEqual(ramp.displacement(keys,6),Fraction(564,125))
        c=dict(speed_ramp=keys,duration=10)
        self.assertEqual(engine._time(c,10,Fraction(2)),20)
        self.assertEqual(ramp.handles(c,10,Fraction(1))['tail'],0)
        self.assertEqual(ramp.handles(c,100,Fraction(1))['tail'],60)
        self.assertEqual(engine._time({**c,'offset':5},5,Fraction(1)),10)

    def test_animation(self):
        keys=[[0,0,[.3,.1,.7,.9]],[10,1,'hold'],[20,0]]
        curves.control(keys,0,1,'opacity')
        self.assertAlmostEqual(curves.sample(keys,5),.5)
        self.assertEqual(curves.sample(keys,13),1)
