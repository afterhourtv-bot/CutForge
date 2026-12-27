"""CMX3600 fixtures test both label arithmetic and actual source pictures."""
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cutforge import cmx,engine,media,trust


class Cmx(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.edl=self.root/'cuts.edl'
        self.demo=Path(__file__).resolve().parents[1]/'extension/demo.mp4'

    def test_mixed_tracks_and_reel_relink(self):
        shutil.copyfile(self.demo,self.root/'demo.mp4')
        self.edl.write_text('''FCM: NON-DROP FRAME
001 AX V C 00:00:01:00 00:00:02:00 01:00:00:00 01:00:01:00
* FROM CLIP NAME: demo.mp4
002 AX AA C 00:00:02:00 00:00:03:00 01:00:00:00 01:00:01:00
003 BL V C 00:00:00:00 00:00:00:06 01:00:01:00 01:00:01:06
''')
        plan,loss=cmx.load(self.edl,rate='24',relink={'AX':'demo.mp4'})
        self.assertEqual(loss,[])
        self.assertEqual(plan['frames'],30)
        self.assertEqual(plan['timecode'],'01:00:00:00')
        self.assertEqual(plan['audio'][0]['in'],48)
        self.assertEqual(len(plan['assets']),1)
        self.assertEqual(plan['layers'][0]['xmp']['xmpDM:shotName'],'demo.mp4')
        original=engine.init_project(self.root/'demo.mp4',self.root)
        np.testing.assert_array_equal(engine.frame(plan,self.root,0),engine.frame(original,self.root,24))
        np.testing.assert_array_equal(engine.frame(plan,self.root,24),0)

    def test_drop_frame_source_timecode_and_midnight_rollover(self):
        subprocess.run([media.ffmpeg(),'-nostdin','-v','error','-f','lavfi','-i',
                        'testsrc2=s=160x90:r=30000/1001:d=1','-c:v','libx264','-timecode','00:00:59;20',
                        str(self.root/'drop.mov')],check=True)
        self.edl.write_text('''FCM: DROP FRAME
001 AX V C 00:00:59:25 00:01:00:07 23:59:59:25 00:00:00:05
002 BX V C 00:01:00;07 00:01:00;10 00:00:00;05 00:00:00;08
* FROM FILE: DROP.MOV
''')
        plan,loss=cmx.load(self.edl,rate='30000/1001',relink={'AX':'drop.mov','DROP.MOV':'drop.mov'})
        self.assertEqual(loss,[])
        self.assertEqual(plan['timecode'],'23:59:59;25')
        self.assertEqual(plan['frames'],13)
        self.assertEqual([c['in'] for c in plan['layers']],[5,15])
        self.assertEqual(engine.validate(plan,self.root)['out_exclusive'],'00:00:00;08')

    def test_individual_loss_records(self):
        shutil.copyfile(self.demo,self.root/'demo.mp4')
        self.edl.write_text('''TITLE: Example
FCM: NON-DROP FRAME
001 AX V C 00:00:09:00 00:00:10:00 00:00:00:00 00:00:01:00
002 AX V C 00:00:10:00 00:00:10:00 00:00:01:00 00:00:01:00
002 BX V D 012 00:00:00:00 00:00:02:00 00:00:01:00 00:00:03:00
* FROM CLIP NAME: demo.mp4
* TO CLIP NAME: missing.mov
* LOC: 00:00:01:00 GREEN pending
M2 BX 48.0 00:00:00:00
003 AX V W001 024 00:00:00:00 00:00:01:00 00:00:03:00 00:00:05:00
004 AX V C 00:00:00:00 00:00:00:45 00:00:05:00 00:00:06:00
005 malformed
''')
        plan,loss=cmx.load(self.edl,rate='24',relink={'AX':'demo.mp4'})
        self.assertEqual(plan['frames'],120)
        self.assertEqual(plan['assets']['BX'],'missing.mov')
        self.assertTrue(all({'location','feature','reason'}<=set(x) for x in loss))
        self.assertEqual({x['feature'] for x in loss},{'title','zero_duration','transition','offline_media',
                                                       'motion','comment','source_duration','timecode','event'})
        transitions=[x for x in loss if x['feature']=='transition']
        self.assertEqual([x['location'] for x in transitions],['line 5','line 10'])
        self.assertEqual((transitions[0]['required_left_tail'],transitions[0]['available_left_tail']),(12,0))
        json.dumps([plan,loss],allow_nan=False)

    def test_malformed_drop_timecode_and_unsafe_paths(self):
        self.edl.write_text('''FCM: DROP FRAME
001 AX V C 00:01:00;00 00:01:01;03 01:00:00;00 01:00:01;00
''')
        with self.assertRaises(trust.Failure) as err:
            cmx.load(self.edl)
        self.assertEqual(err.exception.detail['code'],'NO_USABLE_EVENTS')
        self.assertIn('timecode',{row['feature'] for row in err.exception.detail['losses']})
        for value in ('../outside.mp4','https://example.org/remote.mp4'):
            with self.assertRaises((ValueError,trust.Failure)):
                cmx.load(self.edl,relink={'AX':value})
