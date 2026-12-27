from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cutforge import engine, transitions, trust
from cutforge.preflight import preflight
from cutforge.source import Source


class Transitions(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan = dict(version=1, width=64, height=48, fps='24', frames=12, assets={},
                         layers=[dict(id='a', duration=6, solid='#ff0000'),
                                 dict(id='b', start=6, duration=6, solid='#0000ff')])
        self.cut = dict(op='transition', left='a', right='b', duration=3)

    def test_alignment_readback_and_undo(self):
        for edge, start in [('start', 6), ('center', 5), ('end', 3)]:
            op = dict(self.cut, duration='00:00:00:03', alignment=edge)
            p, log = trust.revise(self.plan, self.root, [op], [])
            self.assertEqual(p['transitions'][0]['type'], 'cross_dissolve')
            self.assertEqual(p['transitions'][0]['duration'], 3)
            with engine.Timeline(p, self.root) as tl:
                self.assertEqual(tl.transition_handles[0]['start'], start)
                for i in range(5):
                    np.testing.assert_allclose(tl.get(start-1+i)[0, 0], [1-i/4, 0, i/4])
            undo, _ = trust.revise(p, self.root, [dict(op='undo')], log)
            self.assertEqual(undo, self.plan)

    def test_fades_dips_and_spatial_wipes(self):
        for kind, pivot in [('dip_black', 0), ('dip_white', 1)]:
            p = transitions.apply(self.plan, dict(self.cut, type=kind))
            with engine.Timeline(p, self.root) as tl:
                np.testing.assert_allclose(tl.get(6), pivot)
                np.testing.assert_allclose(tl.get(5)[0, 0], np.array([.5, 0, 0]) + pivot/2)
                np.testing.assert_allclose(tl.get(7)[0, 0], np.array([0, 0, .5]) + pivot/2)
        ops = [dict(op='transition', id='a', type='fade_in', duration=2),
               dict(op='transition', id='b', type='fade_out', duration=2),
               dict(self.cut, type='wipe', direction='up')]
        p, _ = trust.revise(self.plan, self.root, ops, [])
        with engine.Timeline(p, self.root) as tl:
            for t, level in [(0, 0), (1, .5), (2, 1), (9, 1), (10, .5), (11, 0)]:
                self.assertEqual(tl.get(t).max(), level)
            np.testing.assert_allclose(tl.get(6)[:24, :, 0], 1)
            np.testing.assert_allclose(tl.get(6)[24:, :, 2], 1)

    def test_simultaneous_tracks_are_premultiplied(self):
        a, b = self.plan['layers']
        a['opacity'], b['opacity'] = .5, .25
        self.plan['layers'] += [dict(id='title', solid='#ffffff', height=8, duration=12, track='V2')]
        self.plan['background'] = '#00ff00'
        ops = [self.cut, dict(op='transition', id='title', type='fade_in', duration=12)]
        p, _ = trust.revise(self.plan, self.root, ops, [])
        with engine.Timeline(p, self.root) as tl:
            mixed = np.array([.25, .625, .125])
            frame = tl.get(6)
            np.testing.assert_allclose(frame[0, 0], mixed)
            np.testing.assert_allclose(frame[24, 0], .5 + .5*mixed)

    def test_morph_moves_edges_instead_of_double_exposing(self):
        for i, c in enumerate(self.plan['layers']):
            c.update(solid='#ffffff', x=(25+6*i)/64, y=22/48, width=14, height=14)
        p = transitions.apply(self.plan, dict(self.cut, type='smooth_cut'))
        with engine.Timeline(p, self.root) as tl:
            mid = tl.get(6)
            self.assertLess(mid[21, 19, 0], .1)
            self.assertGreater(mid[21, 22, 0], .9)
            self.assertGreater(mid[21, 33, 0], .9)
            self.assertLess(mid[21, 36, 0], .1)
            tl.get(4)
            np.testing.assert_array_equal(mid, tl.get(6))

    def test_real_media_handles_and_dip_without_extra_handles(self):
        source = Path(__file__).resolve().parents[1]/'extension'
        p = dict(self.plan, assets={'demo': 'demo.mp4'}, layers=[
            {'id': 'a', 'duration': 6, 'source': 'demo', 'in': 234},
            {'id': 'b', 'start': 6, 'duration': 6, 'source': 'demo'}])
        result = preflight(p, source, [self.cut])
        self.assertEqual(result['errors'][0]['code'], 'INSUFFICIENT_HANDLES')
        cut = result['transitions'][0]
        self.assertEqual((cut['required_left_tail'], cut['required_right_head']), (2, 1))
        self.assertEqual((cut['available_left_tail'], cut['available_right_head']), (0, 0))
        dip = transitions.apply(p, dict(self.cut, type='dip_white'), source)
        with engine.Timeline(dip, source) as tl:
            self.assertEqual(tl.transition_handles[0]['required_left_tail'], 0)
            for i in (5, 6, 7):
                self.assertTrue(np.isfinite(tl.get(i)).all())

    def test_invalid_operations_and_overlap(self):
        with_transition = transitions.apply(self.plan, self.cut)
        for op in (self.cut, dict(self.cut, type='unknown'), dict(self.cut, direction='down'),
                   dict(self.cut, alignment='wrong'), dict(self.cut, duration=True),
                   dict(self.cut, right='a'), dict(self.cut, left='missing')):
            with self.assertRaises(trust.Failure) as cm:
                transitions.apply(with_transition, op)
            self.assertEqual(cm.exception.detail['operation'], 'transition')
        p = deepcopy(self.plan)
        p['layers'][1]['track'] = 'V2'
        self.assertFalse(preflight(p, self.root, [self.cut])['valid'])
        self.assertNotIn('transitions', self.plan)

    def test_exported_pixels_match_float_working_result(self):
        p = transitions.apply(self.plan, self.cut)
        p['delivery'] = {'preset': 'prores_422_hq'}
        path = self.root/'transition.mov'
        result = engine.render(p, self.root, path)
        self.assertEqual(result['codec'], 'prores')
        self.assertEqual(result['transitions'][0]['cut'], 6)
        reader = Source(path, Fraction(24))
        self.addCleanup(reader.close)
        self.assertEqual(reader.frames, 12)
        np.testing.assert_allclose(reader.get(6)[20, 30, :3], [.5, 0, .5], atol=.01)
