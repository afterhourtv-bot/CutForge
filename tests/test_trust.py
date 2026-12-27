import unittest
import tempfile
from pathlib import Path
import json
from cutforge.commands import execute
from cutforge.trust import Failure

class Trust(unittest.TestCase):
    def test_replay_and_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            def call(cmd,**kw):
                return execute(root,dict(command=cmd,**kw))
            p=dict(version=1,width=128,height=72,fps=24,frames=12,assets={},
                   layers=[dict(id='a',duration=12,solid='#330011')])
            base=call('create',data=p,out='a.json')
            ops=[dict(op='split',id='a',right_id='b',at=4),dict(op='set',id='b',values=dict(effects=[dict(op='grain')]))]
            call('edit',operations=ops,project='a.json',out='b.json')
            self.assertEqual(call('read',project='b.json')['project']['layers'][1]['effects'][0]['seed'],0)
            self.assertTrue(call('dry_run',project='b.json',operations=[dict(op='undo',count=2)])['valid'])
            self.assertEqual(call('undo',project='b.json',count=2,out='u.json')['plan_hash'],base['plan_hash'])
            one=call('submit',project='b.json',out='v.mov')
            self.assertEqual(call('submit',project='b.json',out='alt.mov'),one)
            self.assertFalse((root/'alt.mov').exists())
            (root/'v.mov').write_bytes(b'corrupted')
            with self.assertRaises(Failure) as err:
                call('submit',project='b.json',out='alt.mov')
            self.assertEqual(err.exception.detail['code'],'JOB_CORRUPT')
            (root/'b.json').write_text(json.dumps(p))
            with self.assertRaises(Failure) as err:
                call('undo',project='b.json',out='invalid.json')
            self.assertEqual(err.exception.detail['code'],'STALE_HISTORY')
            with self.assertRaises(Failure) as err:
                call('edit',operations=[dict(op='remove',id='unknown')],project='a.json',out='bad.json')
            self.assertEqual(err.exception.detail['operation'],'remove')
