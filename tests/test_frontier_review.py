"""Regressions from the review of graph operations 13–16."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from cutforge.commands import execute
from cutforge import story, trust


class FrontierReview(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        Image.new('RGB',(48,32),'red').save(self.root/'frame.png')
        moment=dict(kind='moment',source='card',at=0,span='1/4')
        self.doc=dict(film_version=1,intent='Input',sources={'card':'frame.png'},
                      nodes={'a':moment,'b':dict(moment)},edges=[])
        self.output=dict(width=48,height=32,fps=24,delivery={'preset':'h264'})
        self.write('input.json',self.doc)

    def write(self,name,data):
        (self.root/name).write_bytes(trust.encode(data))

    def call(self,cmd,**options):
        return execute(self.root,dict(command=cmd,**options))

    def test_owner_cannot_leave_a_lock_on_a_deleted_moment(self):
        locked=story.change(self.doc,dict(op='film_lock',moment='a',author='Ada'),self.root)
        try:
            result=story.change(locked,dict(op='film_node',id='a',node=None,author='Ada'),self.root)
        except trust.Failure:
            # Explicit rejection is also safe if the owner can release first.
            result=story.change(locked,dict(op='film_lock',moment='a',author='Ada',release=True),self.root)
            result=story.change(result,dict(op='film_node',id='a',node=None,author='Ada'),self.root)
        self.assertNotIn('a',result['nodes'])
        self.assertNotIn('a',result.get('settings',{}).get('film_lock',{}))

    def test_declared_view_size_must_be_renderable_before_selection(self):
        view=dict(op='film_variants',author='Ada',values={'phone':dict(width=101,height=99)})
        report=self.call('dry_run',project='input.json',operations=[view],output=self.output)
        self.assertFalse(report['valid'])
        self.assertEqual(report['errors'][0]['operation'],'film_variants')

    def test_first_edit_of_external_json_archives_original(self):
        self.call('edit',project='input.json',out='child.json',
                  operations=[dict(op='film_intent',author='Ada',intent='Child')])
        states=self.call('film_history',project='child.json')['states']
        refs={s['master_hash']:s['state'] for s in states}
        key=trust.digest(self.doc)
        self.assertIn(key,refs)
        restored=self.call('film_restore',project='child.json',state=refs[key],out='Recovery')
        self.assertEqual(self.call('read',project=restored['project'])['project'],self.doc)

    def test_invalid_frame_plan_model_reference_fails_validation(self):
        compiled=self.call('compile',project='input.json',output=self.output)
        self.write('bad.json',dict(compiled['plan'],model_pass=dict(asset='missing',sha256='bad')))
        with self.assertRaises(trust.Failure):
            self.call('validate',project='bad.json')

    def test_quote_and_compile_apply_identical_implicit_seed(self):
        try:
            import onnx
        except ImportError:
            self.skipTest('Requires ONNX')
        h=onnx.helper
        def rgb(label):
            return h.make_tensor_value_info(label,onnx.TensorProto.FLOAT,[1,3,'height','width'])
        graph=h.make_graph([h.make_node('Identity',['rgb'],['result'])],'Identity',
                           [rgb('rgb')],[rgb('result')])
        onnx.save(h.make_model(graph,opset_imports=[h.make_opsetid('',17)],ir_version=9),
                  self.root/'Identity.onnx')
        self.doc['sources']['model']='Identity.onnx'
        self.write('input.json',self.doc)
        descriptor=dict(id='Identity',model='model',input='RGB float32 NCHW',output='RGB float32 NCHW',
                        version='1',ms_per_frame=1,usd_per_frame=0)
        options=dict(self.output,effects=[dict(op='grain')])
        quote=self.call('tool_quote',project='input.json',output=options,tool=descriptor)
        setting=dict(registry=[descriptor],run='Identity',token=quote['token'])
        op=dict(op='film_tools',author='Ada',values=setting)
        result=self.call('dry_run',project='input.json',operations=[op],output=options)
        self.assertTrue(result['valid'],result.get('errors'))
        self.assertEqual(result['trace']['choices']['film_tools']['quotes']['Identity'],quote)
