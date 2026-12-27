"""Graph editorial regressions with local media and no external services."""
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
import wave

import numpy as np

from cutforge.commands import execute
from cutforge import continuity, reactions, story, synthesis, trust


class GraphEditorial(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copyfile(Path(__file__).resolve().parents[1]/'extension'/'demo.mp4', self.root/'demo.mp4')
        self.doc = dict(film_version=1, intent='Two reveals', sources={'u':'demo.mp4'},
                        nodes={'a':dict(kind='moment', source='u', at=1, span='1/2'),
                               'b':dict(kind='moment', source='u', at=5, span='1/2'),
                               'm':dict(kind='meaning', label='Reveal')},
                        edges=[['b','expresses','m']], rules={'weights':{'m':2}})
        self.out = dict(fps=24, width=160, height=90, delivery={'preset':'h264'})

    def compile(self, **settings):
        return story.compile_film(dict(self.doc, settings=settings), self.root, self.out)

    def test_performance_cannot_claim_words_in_silent_padding(self):
        with wave.open(str(self.root/'cue.wav'), 'wb') as f:
            f.setparams((1, 2, 48000, 0, 'NONE', 'NONE'))
            f.writeframes(bytes(12000*2))
        self.doc['sources']['take'] = 'cue.wav'
        cue = dict(speaker='Ann', language='en', emotion='neutral', priority=1,
                   take='take', synthetic=True, words=[dict(at=0,end='1/4',text='Stop')])
        perf = dict(beats={'a':cue})
        result = self.compile(film_performance=perf)
        report = result['trace']['choices']['film_performance']['a']
        self.assertEqual((report['cues'][0]['start_sample'], report['cues'][0]['end_sample']), (24000,36000))
        self.assertEqual(result['trace']['synthetic'][0]['region'], 'audio')
        cue['in'] = '1/48000'
        with self.assertRaises(trust.Failure) as error:
            self.compile(film_performance=perf)
        self.assertEqual(error.exception.detail['code'], 'PERFORMANCE_RANGE')

    def test_continuity_uses_the_last_visible_frame(self):
        # Eleven black frames then a white one. 0.49 s delivers 12 frames.
        raw = bytes(11*64*48) + bytes([255])*(64*48)
        subprocess.run(['ffmpeg','-loglevel','error','-f','rawvideo','-pix_fmt','gray','-s','64x48',
                        '-framerate','24','-i','pipe:0','-c:v','ffv1','-threads','1',
                        str(self.root/'edge.mkv')], input=raw, check=True)
        self.doc['sources']['u'] = 'edge.mkv'
        s = dict(source='u', source_rate='24', at=0, span='49/100', id='a', start=0, duration=12)
        image, _ = continuity.edge(s, True, self.doc, self.root, Fraction(24))
        self.assertGreater(float(image.mean()), .8)
        first, _ = continuity.edge(s, False, self.doc, self.root, Fraction(24))
        self.assertLess(float(first.mean()), .1)

    def test_extension_has_no_gap_or_overlap_at_half_frame(self):
        for span, end in [('5/48',3), ('7/48',5)]:
            self.doc['nodes']['b']['span'] = span
            result = self.compile(film_synthesis=dict(moments={'b':dict(extend='1/24')}))
            plan = result['plan']
            ext, following = plan['layers'][1:3]
            self.assertEqual(ext['start']+ext['duration'], end)
            self.assertEqual(following['start'], end)
            self.assertEqual(plan['frames'], end+12)
        with self.assertRaises(trust.Failure):
            synthesis.render(np.ones((4,4,3), np.float32), [dict(kind='remove', box=[.1,.1,.9,.9])])

    def restricted(self):
        self.doc['nodes']['c'] = dict(self.doc['nodes']['a'], weight=1.5)
        self.doc['edges'].append(['a','expresses','m'])
        self.doc['rules']['limit'] = 2

    def test_simulation_scores_only_selected_moments(self):
        self.restricted()
        v = dict(seed=4,population=4,generations=3,fitness={'emotion':1},arc=[1,0],
                 moments={'a':dict(drop=0,emotion=0), 'b':dict(drop=0,emotion=1)})
        trace = self.compile(film_evolve=v)['trace']
        self.assertEqual(trace['order'], ['b','a'])
        self.assertEqual(trace, self.compile(film_evolve=v)['trace'])
        self.assertEqual(trace['choices']['film_evolve']['choice']['order'], trace['order'])

    def test_viewer_cap_and_consent_survive_readback(self):
        self.doc['settings'] = {}
        execute(self.root, dict(command='create',data=self.doc,out='base.json'))
        read = execute(self.root, dict(command='read',project='base.json'))
        viewer = dict(consent=True,master_hash=read['plan_hash'],attention_seconds='.16',
                      knowledge=.1,maximum_intensity=.5,moments={'a':dict(intensity=.2),'b':dict(intensity=.9)})
        operation = dict(op='film_viewer',author='Dani',values=viewer)
        args = dict(command='dry_run',project='base.json',operations=[operation],output=self.out)
        result = execute(self.root, args)
        self.assertTrue(result['valid'], result)
        self.assertEqual(result['trace']['order'], ['a'])
        self.assertEqual(result['trace']['shots'][0]['duration'], 3)
        viewer['consent'] = False
        self.assertEqual(execute(self.root, args)['errors'][0]['code'], 'CONSENT_REQUIRED')
        goals = dict(minimum_seconds='1/4')
        viewer.update(consent=True,master_hash=trust.digest(dict(self.doc,settings={'film_goals':goals})))
        with self.assertRaises(trust.Failure) as caught:
            self.compile(film_viewer=viewer, film_goals=goals)
        self.assertEqual(caught.exception.detail['code'], 'VIEWER_DURATION')

    def test_rewind_is_bound_to_the_displayed_moment(self):
        ev = dict(kind='rewind',moment='b',offset='1/2',lag='1/4',target='1/8')
        doc = {'settings':{'film_reactions':dict(consent=True,events=[ev])}}
        t = dict(choices={},shots=[dict(id='b',start=1800,duration=12,at=5,span='2/5')])
        p = dict(fps='30000/1001')
        reactions.notes(doc, self.root, p, t, False)
        note = t['choices']['film_reactions']['notes'][0]
        self.assertEqual((note['frame'],note['target_frame'],note['timecode']),(1807,1803,'00:01:00;09'))
        ev['target'] = '9/20'
        with self.assertRaises(trust.Failure):
            reactions.notes(doc, self.root, p, t, False)

    def test_approved_taste_respects_selection_and_minimum_duration(self):
        self.restricted()
        profile = dict(taste_version=1,median_seconds='1/8',meanings={})
        approval = dict(profile=profile,sha256=trust.digest(profile),approve=False)
        trace = self.compile(film_taste=approval)['trace']
        self.assertEqual(trace['shots'][0]['duration'],12)
        self.assertEqual(trace['choices']['film_taste']['proposal']['a']['matching_labels'],[])
        approval['approve'] = True
        trace = self.compile(film_taste=approval, film_goals={'minimum_seconds':'1/4'})['trace']
        self.assertEqual([(s['id'],s['duration']) for s in trace['shots']], [('a',6),('b',6)])
        changed = deepcopy(approval)
        changed['profile']['median_seconds'] = '1/3'
        with self.assertRaises(trust.Failure):
            self.compile(film_taste=changed)
