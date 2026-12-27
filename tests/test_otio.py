import json
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from cutforge.commands import execute
try:
    import opentimelineio as ot
except ImportError:
    ot=None

@unittest.skipUnless(ot, 'OTIO required')
class Interchange(unittest.TestCase):
    def test_standard_and_private(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            def call(command,**params):
                return execute(root,dict(command=command,**params))
            p=dict(version=1,fps='30000/1001',frames=10,width=96,height=48,assets={},
                   timecode='00:01:00;02',layers=[dict(id='c',duration=10,solid='#123456')])
            call('create',data=p,out='source.json')
            out=call('export_otio',project='source.json',out='test.otio')
            self.assertIn('generated_or_nested_picture',[x['feature'] for x in out['losses']])
            inp=call('import',path='test.otio',out='back.json')
            self.assertEqual(out['plan_hash'],inp['plan_hash'])
            self.assertEqual(json.loads((root/'back.json').read_text()),p)
            doc=ot.adapters.read_from_file(str(root/'test.otio'))
            doc.tracks[0][0].media_reference=ot.schema.ExternalReference(target_url='file:///outside/scene.mov')
            ot.adapters.write_to_file(doc,str(root/'changed.otio'))
            changed=call('import',path='changed.otio',out='changed.json')
            self.assertNotEqual(inp['plan_hash'],changed['plan_hash'])
            self.assertIn('offline',[i['feature'] for i in changed['losses']])
            self.assertIn('CutForge extension',[i['feature'] for i in changed['losses']])
            self.assertEqual(json.loads((root/'changed.json').read_text())['assets'],{'src_0_0':'scene.mov'})
