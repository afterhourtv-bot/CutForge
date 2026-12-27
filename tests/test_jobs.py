from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import json
from cutforge import trust
from cutforge.commands import execute


class Queue(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.p=dict(version=1,width=128,height=72,fps=24,frames=12,assets={},
                    layers=[dict(id='a',duration=12,solid='#330011')])
        self.rows=[dict(name='delivery',profile='youtube',out='a.mp4'),
                   dict(name='master',profile='broadcast',out='b.mov')]
        self.call('create',out='edit.json',data=self.p)

    def call(self,cmd,**kw):
        return execute(self.root,dict(command=cmd,**kw))

    def queue(self):
        return self.call('edit',project='edit.json',operations=[
            dict(op='configure',values={'render_queue':self.rows})],out='q.json')

    def test_profile(self):
        presets=self.call('presets')['profiles']
        self.assertEqual(presets['cinema']['preset'],'dcp')
        self.assertEqual(presets['streaming']['mix'],'streaming')
        self.assertEqual(presets['broadcast']['extension'],'.mov')
        self.assertEqual(presets['imf']['preset'],'imf')

    def test_quote_and_cancel(self):
        with patch('cutforge.engine.render',side_effect=AssertionError):
            self.queue()
            self.assertFalse(self.call('quote',project='edit.json')['rendered'])
            q=self.call('quote',project='q.json')
            self.assertEqual(len(q['jobs']),2)
            self.assertGreater(q['estimated_bytes'],0)
            self.assertGreater(q['estimated_seconds'],0)
            self.call('undo',project='q.json',out='old.json')
            self.assertEqual(self.call('read',project='old.json')['project'],self.p)
        self.assertFalse((self.root/'.cutforge').exists())

    def test_preflight_destination(self):
        self.queue()
        (self.root/'b.mov').write_bytes(b'existing')
        with self.assertRaises(trust.Failure) as err:
            self.call('queue',project='q.json')
        self.assertEqual(err.exception.detail['index'],1)
        self.assertFalse((self.root/'a.mp4').exists())

    def test_phantom(self):
        with patch('cutforge.feedback.inspect_output',return_value={'frames':12,'frame_hashes':['x']*12}):
            with self.assertRaises(trust.Failure) as err:
                self.call('submit',project='edit.json',out='movie.mov')
        self.assertEqual(err.exception.detail['code'],'QC_INCOMPLETE')
        self.assertFalse((self.root/'movie.mov').exists())
        self.assertFalse((self.root/'movie.mov.manifest.json').exists())

    def test_replay_tamper(self):
        self.queue()
        jobs=self.call('queue',project='q.json')
        self.assertEqual(self.call('queue',project='q.json'),jobs)
        first=jobs['jobs'][0]['result']
        path=first['manifest']
        qc=self.call('qc',path=path)
        self.assertEqual(qc['plan_hash'],first['plan_hash'])
        self.assertEqual(qc['output_sha256'],first['sha256'])
        self.assertEqual(qc['decision'],'agent_review_required')
        self.assertIn('photosensitivity',qc)
        self.assertIn('dead_pixels',qc)
        self.assertEqual(qc['trim_status']['status'],'PENDING LICENSE')
        self.assertFalse(qc['trim_status']['applied'])
        self.assertFalse(qc['dolby_vision']['verified'])
        self.assertEqual(qc['dolby_vision']['metafier']['status'],'NOT RUN')
        self.assertEqual(len(qc['frame_hashes']),12)
        obj=json.loads((self.root/path).read_bytes())
        obj['qc']['gamut']={}
        (self.root/path).write_bytes(trust.encode(obj))
        with self.assertRaises(trust.Failure) as err:
            self.call('qc',path=path)
        self.assertEqual(err.exception.detail['code'],'QC_MISMATCH')
        with self.assertRaises(trust.Failure):
            self.call('queue',project='q.json')

    def test_bad_path(self):
        self.rows[0]['out']='../top.mp4'
        with self.assertRaises(trust.Failure) as err:
            self.queue()
        self.assertEqual(err.exception.detail['code'],'INVALID_QUEUE')
