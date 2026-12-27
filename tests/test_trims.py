from copy import deepcopy
from fractions import Fraction
from pathlib import Path
import unittest

import numpy as np

from cutforge import audio, engine, trims, trust
from cutforge.preflight import preflight


class TrimTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]/'extension'
        self.p = dict(version=1, fps='24', width=64, height=48, frames=30, assets={'src': 'demo.mp4'},
                      layers=[{'id': name, 'source': 'src', 'start': 10*i, 'duration': 10, 'in': 10+40*i}
                              for i, name in enumerate('abc')])

    def edit(self, op, plan=None):
        p = self.p if plan is None else plan
        before = deepcopy(p)
        result, log = trust.revise(p, self.root, [op], [])
        undo, _ = trust.revise(result, self.root, [dict(op='undo')], log)
        self.assertEqual(p, before)
        self.assertEqual(undo, before)
        return result

    def test_roll_preserves_retimed_source_phase_and_xmp(self):
        b = self.p['layers'][1]
        b.update(speed=.75, xmp={'xmpDM:markers': [{'xmpDM:startTime': 3, 'xmpDM:comment': 'reference'}]})
        p = self.edit(dict(op='roll', left='a', right='b', delta=-3))
        first, second, _ = p['layers']
        self.assertEqual((first['duration'], second['start'], second['duration']), (7, 7, 13))
        self.assertEqual(second['xmp']['xmpDM:markers'][0]['xmpDM:startTime'], 6)
        self.assertEqual(second['offset'], -3)
        with engine.Timeline(p, self.root) as new, engine.Timeline(self.p, self.root) as old:
            for t in (10, 11, 19):
                np.testing.assert_array_equal(old.get(t), new.get(t))

    def test_slide_edits_neighbors_without_moving_source(self):
        p = self.edit(dict(op='slide', id='b', delta=3))
        self.assertEqual([(c['start'], c['duration']) for c in p['layers']], [(0, 13), (13, 10), (23, 7)])
        self.assertEqual(p['frames'], 30)
        self.assertEqual(p['layers'][1]['in'], 50)
        self.assertEqual(p['layers'][2]['offset'], 3)

    def test_slip_moves_only_source(self):
        self.p['layers'][1].update(speed=-.5, opacity=[[0, 0], [9, 1]])
        p = self.edit(dict(op='slip', id='b', delta=5))
        self.assertEqual(p['layers'][1], {**self.p['layers'][1], 'in': 55})
        self.assertEqual(p['frames'], 30)

    def test_slip_rebases_a_split_without_phase_loss(self):
        b = self.p['layers'][1]
        b.update({'in': 0, 'offset': 20, 'speed': 1.5})
        op = dict(op='slip', id='b', delta=-2)
        after = self.edit(op)['layers'][1]
        for t in range(10):
            self.assertEqual(engine._time(after, t, Fraction(1)), engine._time(b, t, Fraction(1))-2)
        b['opacity'] = [[0, 0], [23, 1]]
        with self.assertRaises(trust.Failure) as cm:
            self.edit(op)
        self.assertEqual(cm.exception.detail['code'], 'UNREPRESENTABLE_SLIP')

    def test_ripple_scoped_to_one_track(self):
        p = self.edit(dict(op='ripple', id='b', edge='in', delta=2))
        self.assertEqual(p['frames'], 28)
        self.assertEqual(p['layers'][1]['offset'], 2)
        self.assertEqual(p['layers'][2]['start'], 18)
        self.p['layers'].append(dict(track='V2', id='other', start=23, duration=7, solid='#123456'))
        p = self.edit(dict(op='ripple', id='a', edge='out', delta=-2))
        self.assertEqual([x['start'] for x in p['layers']], [0, 8, 18, 23])
        self.assertEqual(p['frames'], 30)
        p = self.edit(dict(op='ripple', id='a', edge='out', delta=2))
        self.assertEqual([x['start'] for x in p['layers']], [0, 12, 22, 23])
        self.assertEqual(p['frames'], 32)

    def test_extend_uses_exclusive_timecode_and_rejects_collision(self):
        p = self.edit(dict(op='extend_to_playhead', id='c', edge='out', at='00:00:01:10'))
        self.assertEqual(p['layers'][2]['duration'], 14)
        self.assertEqual(p['frames'], 34)
        with self.assertRaises(trust.Failure) as cm:
            trims.apply(self.p, dict(op='extend_to_playhead', id='b', edge='out', at=21))
        self.assertEqual(cm.exception.detail['code'], 'TRIM_COLLISION')

    def test_audio_roll_uses_exact_sample_at_fractional_rate(self):
        fps = Fraction(30000, 1001)
        p = dict(self.p, layers=[], audio=deepcopy(self.p['layers']), fps=str(fps))
        p['audio'][1]['in_samples'] = 7
        start, stop, first = audio.sample_span(p['audio'][1], fps)
        q = self.edit(dict(op='roll', left='a', right='b', delta=1), p)
        left, right = q['audio'][:2]
        pos, end, source = audio.sample_span(right, fps)
        self.assertEqual(audio.sample_span(left, fps)[1], pos)
        self.assertEqual((end, source), (stop, first+pos-start))
        self.assertEqual(pos, round(11*48000/fps))

    def test_invalid_operations_fail_without_side_effects(self):
        before = deepcopy(self.p)
        ops = [dict(op='roll', left='a', right='c', delta=1),
               dict(op='slide', id='a', delta=1),
               dict(op='slip', id='a', delta=-11),
               dict(op='ripple', id='b', edge='in', delta=10),
               dict(op='ripple', id='a', edge='in', delta=True),
               dict(op='extend_to_playhead', id='c', edge='out', at=200)]
        result = preflight(self.p, self.root, ops)
        self.assertEqual([x['operation'] for x in result['errors']], [x['op'] for x in ops])
        self.assertEqual([x['code'] for x in result['errors']], [
            'NOT_ADJACENT', 'NOT_ADJACENT', 'INSUFFICIENT_HANDLES',
            'OUT_OF_RANGE', 'INVALID_OPERATION', 'INSUFFICIENT_HANDLES'])
        self.assertEqual(self.p, before)

    def test_trim_rechecks_transition_handles(self):
        p = self.edit(dict(op='transition', left='a', right='b', duration=6))
        with self.assertRaises(trust.Failure) as cm:
            self.edit(dict(op='slip', id='b', delta=-49), p)
        self.assertEqual(cm.exception.detail['code'], 'INSUFFICIENT_HANDLES')
        self.assertEqual(cm.exception.detail['operation'], 'slip')
        self.assertEqual(cm.exception.detail['cause']['required_right_head'], 3)
