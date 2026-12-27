"""Acceptance checks for compiling a graph master through the public AUI."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from cutforge.commands import execute
from cutforge.trust import Failure


class StoryGraph(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        demo = Path(__file__).resolve().parents[1] / 'extension' / 'demo.mp4'
        shutil.copyfile(demo, self.root / 'demo.mp4')
        self.master = {
            'film_version': 1,
            'intent': 'test',
            'sources': {'s': 'demo.mp4'},
            'nodes': {
                'sc': {'kind': 'scene'},
                'a': {'kind': 'moment', 'source': 's', 'at': '1', 'span': '1/4'},
                'b': {'kind': 'moment', 'source': 's', 'at': '5', 'span': '1/4'},
                'm': {'kind': 'meaning', 'label': 'Reveal'},
            },
            'edges': [['sc','contains','a'], ['sc','contains','b'], ['b','expresses','m']],
            'rules': {'weights': {'m': 2}},
        }
        self.output = dict(fps=24, width=160, height=90, delivery={'preset': 'h264'})
        self.change = dict(op='film_rules', values={'weights': {'m': -1}}, author='Dani')
        self.base = self.call('create', data=deepcopy(self.master), out='base.json')

    def call(self, command, **kwargs):
        return execute(self.root, dict(command=command, **kwargs))

    def compile(self, project='base.json', **overrides):
        return self.call('compile', project=project, output={**self.output, **overrides})

    def test_master_is_source_and_compile_is_pure(self):
        before = {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(json.loads(before['base.json']), self.master)
        result = self.compile()
        self.assertEqual(result, self.compile())
        plan, trace = result['plan'], result['trace']
        self.assertEqual(trace['master_hash'], self.base['plan_hash'])
        self.assertEqual(trace['order'], ['b','a'])
        self.assertEqual(trace['scores'], {'a': 0, 'b': 2})
        self.assertEqual(trace['meanings']['b'], ['m'])
        self.assertEqual(trace['scenes'], {'a': 'sc', 'b': 'sc'})
        self.assertEqual(trace['duration_seconds'], '1/2')
        self.assertEqual(plan['frames'], 12)
        self.assertEqual([(v['id'], v['start'], v['duration'], v['in']) for v in plan['layers']],
                         [('b',0,6,120), ('a',6,6,24)])
        second = self.compile(fps=48, width=320, height=180)
        self.assertEqual(second['plan']['frames'], 24)
        self.assertEqual(second['trace']['master_hash'], trace['master_hash'])
        self.assertNotEqual(second['plan_hash'], result['plan_hash'])
        self.assertEqual(before, {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_rule_revision_readback_and_undo(self):
        dry = self.call('dry_run', project='base.json', operations=[self.change])
        self.assertTrue(dry['valid'], dry)
        self.assertEqual(dry['trace']['order'], ['a','b'])
        self.call('edit', project='base.json', operations=[self.change], out='new.json')
        read = self.call('read', project='new.json')
        self.assertEqual(read['operations'], [self.change])
        self.assertEqual(read['project']['rules'], self.change['values'])
        self.assertEqual(read['project']['nodes'], self.master['nodes'])
        self.assertEqual(self.compile('new.json')['trace']['order'], ['a','b'])
        self.assertEqual(self.compile()['trace']['order'], ['b','a'])
        restored = self.call('undo', project='new.json', count=1, out='back.json')
        self.assertEqual(restored['plan_hash'], self.base['plan_hash'])
        self.assertEqual(self.call('read', project='back.json')['operations'], [])
        self.assertEqual(self.compile('back.json'), self.compile())

    def test_constraints_before_scores_and_undo_multiple_edits(self):
        edits = [
            dict(op='film_intent', author='Dani', intent='Hold the reveal'),
            dict(op='film_node', author='Dani', id='next', node={'kind':'scene'}),
            dict(op='film_relation', author='Dani', edge=['sc','contains','b'], remove=True),
            dict(op='film_relation', author='Dani', edge=['next','contains','b']),
            dict(op='film_relation', author='Dani', edge=['sc','before','next']),
        ]
        self.call('edit', project='base.json', operations=edits, out='constrained.json')
        trace = self.compile('constrained.json')['trace']
        self.assertEqual(trace['order'], ['a','b'])
        self.assertEqual(trace['intent'], 'Hold the reveal')
        self.assertEqual(trace['scenes']['b'], 'next')
        self.assertEqual(self.call('read', project='constrained.json')['operations'], edits)
        self.call('undo', project='constrained.json', count=len(edits), out='back.json')
        self.assertEqual(self.call('read', project='back.json')['project'], self.master)

    def test_ties_and_selection_are_independent_of_node_insertion_order(self):
        doc = deepcopy(self.master)
        doc['nodes'] = dict(reversed(list(doc['nodes'].items())))
        doc['rules'] = {'weights': {'m': 0}, 'limit': 1}
        self.call('create', data=doc, out='tied.json')
        trace = self.compile('tied.json')['trace']
        self.assertEqual(trace['order'], ['a'])
        self.assertEqual(trace['omitted'], ['b'])

    def test_cycle_and_unsigned_mutation_are_indexed_and_atomic(self):
        edges = [dict(op='film_relation', author='Dani', edge=[a,'before',b])
                 for a,b in [('a','b'),('b','a')]]
        dry = self.call('dry_run', project='base.json', operations=edges)
        self.assertFalse(dry['valid'])
        self.assertEqual(dry['errors'][0]['code'], 'GRAPH_CYCLE')
        for ops, index in [(edges, 1), ([dict(op='film_rules', values={'limit':1})], 0)]:
            with self.assertRaises(Failure) as error:
                self.call('edit', project='base.json', operations=ops, out='invalid.json')
            self.assertEqual(error.exception.detail['operation'], ops[index]['op'])
            self.assertEqual(error.exception.detail['index'], index)
            self.assertFalse((self.root / 'invalid.json').exists())
            self.assertFalse((self.root / 'invalid.json.ops.json').exists())
        self.assertEqual(self.call('read', project='base.json')['project'], self.master)

    def test_offline_unknown_and_out_of_range_sources(self):
        for case in ('offline','unknown','range','dangling'):
            doc = deepcopy(self.master)
            if case == 'offline':
                doc['sources']['s'] = 'missing.mp4'
            elif case == 'unknown':
                doc['nodes']['a']['source'] = 'unknown'
            elif case == 'range':
                doc['nodes']['a']['at'] = '10'
            else:
                doc['edges'].append(['a','expresses','missing'])
            with self.subTest(case=case):
                with self.assertRaises(Failure) as error:
                    self.call('create', data=doc, out='bad.json')
                detail = error.exception.detail
                self.assertTrue(detail['code'] and detail['operation'] and detail['message'])
                if case == 'range':
                    self.assertEqual(detail['code'], 'STORY_RANGE')
                self.assertFalse((self.root / 'bad.json').exists())

    def test_render_qc_replay_and_trace_integrity(self):
        spec = self.compile()
        first = self.call('submit', project='base.json', output=self.output, out='film.mp4')
        repeat = self.call('submit', project='base.json', output=self.output, out='repeat.mp4')
        self.assertEqual(first, repeat)
        self.assertFalse((self.root / 'repeat.mp4').exists())
        qc = self.call('qc', path=first['manifest'])
        self.assertEqual(qc['story'], spec['trace'])
        self.assertEqual(qc['plan_hash'], spec['plan_hash'])
        self.assertEqual(qc['synthetic'], [])
        self.assertEqual(len(qc['frame_hashes']), 12)
        self.assertEqual(qc['output_sha256'], sha256((self.root / 'film.mp4').read_bytes()).hexdigest())
        receipt = self.root / first['manifest']
        record = json.loads(receipt.read_bytes())
        self.assertEqual(record['story']['master'], self.master)
        record['story']['master']['intent'] = 'unrecorded revision'
        receipt.write_text(json.dumps(record))
        with self.assertRaises(Failure) as error:
            self.call('qc', path=first['manifest'])
        self.assertEqual(error.exception.detail['code'], 'QC_MISMATCH')
