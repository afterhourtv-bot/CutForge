"""Dry-run tests with real tracks and independent rational handle checks."""
from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cutforge import trust
from cutforge.engine import _time
from cutforge.preflight import handles, preflight


class DryRun(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copyfile(Path(__file__).resolve().parents[1]/'extension/demo.mp4',self.root/'demo.mp4')
        self.p = dict(version=1,width=320,height=180,frames=48,fps='24',
                      assets={'demo':'demo.mp4'},layers=[
                          dict(id='a',source='demo',duration=24,**{'in':216}),
                          dict(id='b',source='demo',start=24,duration=24,**{'in':2})])

    def test_aggregate_errors_do_not_render_or_modify(self):
        ops = [{'op':'trim','id':'a','start':2,'duration':24},
               {'op':'split','id':'b','at':24,'right_id':'second'},
               {'op':'add','track':'layers','clip':dict(id='card',text='Missing',duration=1,font='unknown')},
               {'op':'set','id':'b','values':{'source':'absent'}},
               {'op':'set','id':'a','values':{'in':219}},
               {'op':'set','id':'b','values':{'speed':-135}},
               {'op':'configure','values':{'fps':'0/1'}},
               {'op':'freeze','id':'b','at':45,'duration':5},
               {'op':'transition','left':'a','right':'b','duration':9},
               {'op':'unknown'}]
        before=deepcopy((self.p,ops))
        with patch('cutforge.engine.render',side_effect=AssertionError), \
             patch('cutforge.engine.Timeline.get',side_effect=AssertionError):
            report=preflight(self.p,self.root,ops)
        self.assertEqual((self.p,ops),before)
        self.assertEqual(list(self.root.iterdir()),[self.root/'demo.mp4'])
        self.assertFalse(report['valid'])
        self.assertEqual([x['index'] for x in report['errors']],list(range(len(ops))))
        self.assertEqual([x['operation'] for x in report['errors']],[op['op'] for op in ops])
        self.assertEqual([x['code'] for x in report['errors']],[
            'OUT_OF_RANGE','OUT_OF_RANGE','MISSING_FONT','MISSING_ASSET','SOURCE_RANGE',
            'UNSUPPORTED_RATE','UNSUPPORTED_RATE','OUT_OF_RANGE','INSUFFICIENT_HANDLES',
            'UNKNOWN_OPERATION'])
        tr=report['transitions'][0]
        self.assertEqual((tr['available_left_tail'],tr['required_left_tail']),(0,5))
        self.assertEqual((tr['available_right_head'],tr['required_right_head']),(2,4))
        json.dumps(report,allow_nan=False)

    def test_offline_sources_nested_color_assets_and_fonts(self):
        self.p['assets']={'demo':'offline.mov','font':'font.ttf','lut':'missing.cube'}
        self.p['layers'] += [dict(id='group',duration=20,comp=dict(frames=20,layers=[
            dict(id='title',duration=21,font='font',text='A',
                 effects=[dict(op='lut',asset='lut')])]))]
        issues=preflight(self.p,self.root)['errors']
        self.assertEqual({e['asset'] for e in issues if e['code']=='OFFLINE_MEDIA'},set(self.p['assets']))
        self.assertEqual({e['code'] for e in issues if e.get('clip')=='group/title'},
                         {'MISSING_FONT','MISSING_ASSET','TIMELINE_RANGE'})

    def test_audio_overrun(self):
        self.p['audio']=[dict(id='sound',source='demo',duration=24,**{'in':217})]
        errors=preflight(self.p,self.root)['errors']
        self.assertEqual(len(errors),1)
        self.assertEqual(errors[0]['code'],'SOURCE_RANGE')
        self.assertEqual(errors[0]['end_sample'],482000)
        self.assertGreater(errors[0]['end_sample'],errors[0]['available_samples'])

    def test_successful_edits_update_handles_and_undo_uses_log(self):
        ops=[{'op':'set','id':'a','values':{'in':'00:00:02:00'}},
             {'op':'set','id':'b','values':{'in':9}}]
        transition=dict(op='transition',left='a',right='b',duration='00:00:00:09')
        for alignment in ('start','end','center'):
            result=preflight(self.p,self.root,[*ops,dict(transition,alignment=alignment)])
            self.assertTrue(result['valid'],result['errors'])
            self.assertEqual(result['handles']['a']['tail'],168)
            self.assertEqual(result['handles']['b']['head'],9)
        revised,log=trust.revise(self.p,self.root,ops,[])
        result=preflight(revised,self.root,[dict(op='undo'),transition],log=log)
        self.assertEqual(len(log),2)
        self.assertEqual(result['errors'][0]['code'],'INSUFFICIENT_HANDLES')
        self.assertEqual(result['handles']['b']['head'],2)

    def test_fractional_handles_match_source_sampling(self):
        for fps in (Fraction(24000,1001), Fraction(30000,1001), Fraction(24)):
            for speed in (-2,-1,-.5,0,.5,1,1.25,2):
                clip={'duration':5,'offset':2,'speed':speed,'in':19}
                h=handles(clip,40,24,fps)
                self.assertTrue(h['in_bounds'])
                if speed==0:
                    self.assertIsNone(h['head'])
                    self.assertIsNone(h['tail'])
                    continue
                valid=[t for t in range(-100,101) if 0<=_time(clip,t,24/fps)<40]
                self.assertEqual(h['head'],-min(valid))
                self.assertEqual(h['tail'],max(valid)-4)
