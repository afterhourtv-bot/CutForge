import json
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from cutforge import media
from cutforge.engine import Timeline, render, init_project
from cutforge.commands import execute


class Sync(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        with wave.open(str(self.root/'s.wav'),'wb') as w:
            w.setparams((1,2,48000,0,'NONE',''))
            w.writeframes((1500*np.sin(2*np.pi*400*np.arange(48000)/48000)).astype('<i2').tobytes())
        self.p={'version':1,'fps':24,'width':160,'height':90,'frames':24,
                'timecode':'01:00:00:00','assets':{'s':'s.wav'},
                'layers':[{'id':'nest','start':2,'duration':18,'offset':2,
                           'comp':{'frames':24,'audio':[{'id':'fx','source':'s','start':3,'duration':15}],
                                   'layers':[{'solid':'#ffffff','id':'v','start':5,'duration':10}]}}]}

    def test_j_l_nested_and_embedded(self):
        p=self.p
        with Timeline(p,self.root) as tl:
            self.assertEqual([int(tl.get(i)[0,0,0]) for i in range(24)],[0]*5+[1]*10+[0]*9)
            self.assertEqual(tl.p['audio'][0]['id'],'nest/fx')
        out=self.root/'movie.mov'
        r=render(p,self.root,out)
        self.assertEqual(r['out_exclusive'],'01:00:01:00')
        self.assertEqual(init_project(out,self.root)['timecode'],p['timecode'])
        raw=subprocess.check_output([media.ffmpeg(),'-v','error','-i',str(out),'-map','0:a','-f','f32le','-'])
        blocks=np.frombuffer(raw,'<f4').reshape(24,2000,2)
        active=np.max(np.abs(blocks),axis=(1,2))>.001
        np.testing.assert_array_equal(np.where(active)[0],np.arange(3,18))

    def test_nested_edit_trim_and_drop(self):
        p=self.p
        p.update(fps='30000/1001',timecode='00:00:59;29')
        execute(self.root,dict(command='create',data=p,out='a.json'))
        r=execute(self.root,dict(command='edit',project='a.json',operations=[
            dict(op='trim',id='nest',start='00:00:00;06',duration='00:00:00;10'),
            dict(op='set',id='nest',values={'duration':'00:00:00;09'}),
            dict(op='add',track='layers',clip=dict(solid='#222222',id='z',duration='00:00:00;02'))],out='b.json'))
        self.assertEqual(r['audio'],[{'id':'nest/fx','start':6,'duration':9}])
        with Timeline(json.loads((self.root/'b.json').read_text()),self.root) as tl:
            self.assertEqual(tl.p['audio'][0]['in'],3)
        self.assertEqual(execute(self.root,dict(command='frame',at=1,project='b.json'))['timecode'],'00:01:00;02')
        r=execute(self.root,dict(command='render',project='b.json',out='df.mp4'))
        self.assertEqual(r['last_frame'],'00:01:00;24')

    def test_explicit_nested_source_bounds_and_silent_duration(self):
        from cutforge.engine import validate
        self.p['layers'][0].update(offset=8,duration=18)
        with self.assertRaises(ValueError):
            validate(self.p,self.root)
        p=dict(self.p,layers=[],frames=400000)
        self.assertEqual(validate(p,self.root)['frames'],400000)
