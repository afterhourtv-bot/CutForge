"""Native AUI acceptance, including negative controls. No replacement executables."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from cutforge import dovi, dovi_native as n, dovi_plan, trust
from cutforge.commands import execute

DISPLAY=dict(red_x='34000/50000',red_y='16000/50000',green_x='13250/50000',
             green_y='34500/50000',blue_x='7500/50000',blue_y='3000/50000',
             white_point_x='15635/50000',white_point_y='16450/50000',
             max_luminance=1000,min_luminance='50/10000')


@unittest.skipUnless(n.LIB.is_file(),'Build native bridge with tools/build_dovi.py')
class DoviAui(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.project=dict(version=1,width=128,height=72,fps=24,frames=4,assets={},
            layers=[dict(id='a',duration=2,solid='#550011'),dict(id='b',start=2,duration=2,solid='#dddddd')],
            color=dict(mode='aces',version='2.0',output='pq1000',input='Camera Rec.709'),
            delivery=dict(preset='hevc10',hdr=dict(transfer='pq',mastering_display=DISPLAY,max_cll=500,max_fall=250)))
        self.ops=[dict(op='dovi_generate',source='analysis',cuts=[2]),dict(op='dovi_xml'),dict(op='dovi_inject')]

    def call(self,cmd,**kw):
        return execute(self.root,dict(command=cmd,**kw))

    def test_rpu_malformed_crc_and_prefix(self):
        rpu=self.root/'example.bin'
        n.generate(dict(config={'length':1},frames=1),rpu)
        self.assertEqual(self.call('dovi_inspect',path='example.bin')['readback']['frames'],1)
        raw=bytearray(rpu.read_bytes())
        raw[-4]^=1
        for bad in (raw,b'invalid',raw[:8]):
            rpu.write_bytes(bad)
            with self.assertRaises(trust.Failure) as error:
                self.call('dovi_inspect',path='example.bin')
            self.assertEqual(error.exception.detail['operation'],'dovi_inspect')

    def test_native_generation_guardrails(self):
        cfg=dict(length=4)
        for params in [dict(typo=True),dict(length=5),dict(shots=[dict(start=1,duration=4)]),
                       dict(shots=[dict(start=0,duration=4,frame_edits=[dict(edit_offset=4,metadata_blocks=[])])]),
                       dict(cm_version='V29',default_metadata_blocks=[dict(Level9={'source_primary_index':0})]),
                       dict(default_metadata_blocks=[dict(Level8={})])]:
            with self.subTest(params=params),self.assertRaises(trust.Failure) as err:
                dovi_plan.apply(self.project,dict(op='dovi_generate',source='json',config={**cfg,**params}),self.root)
            self.assertEqual(err.exception.detail['operation'],'dovi_generate')

    def test_invalid_edit_or_path(self):
        p=deepcopy(self.project)
        p['dovi']=self.ops[:1]
        for cfg in [dict(active_area={'edits':{'all':1}}),dict(remove=['0-0']),dict(source_rpu='/tmp/rpu.bin'),
                    dict(scene_cuts={'0-2':True,'2-3':False}),dict(scene_cuts={'1-4':True}),dict(max_pq=5000),
                    dict(active_area={'presets':[dict(id=1,left=0,right=0,top=50,bottom=50)],'edits':{'all':1}})]:
            with self.assertRaises(trust.Failure):
                dovi_plan.apply(p,dict(op='dovi_edit',config=cfg),self.root)
        for value in ('../x.xml','/tmp/x.xml','https://foo.bar/x.xml','.secret.xml'):
            with self.assertRaises(trust.Failure):
                dovi_plan.apply(p,dict(op='dovi_generate',source='xml',path=value),self.root)

    def test_import_changes_job_key_and_undo(self):
        src=self.root/'a.bin'
        p=deepcopy(self.project)
        op=dict(op='dovi_import',path='a.bin')
        n.generate(dict(config={'length':4},frames=4),src)
        new,history=trust.revise(p,self.root,[op],[])
        first=trust.assets_of(new,self.root)
        self.assertEqual(trust.restore(new,history[0]),p)
        src.unlink()
        n.generate(dict(config={'length':4,'cm_version':'V29'},frames=4),src)
        self.assertNotEqual(trust.assets_of(new,self.root),first)
        self.assertEqual(dovi_plan.apply(new,{'op':'dovi_clear'},self.root),p)

    def test_editor_overrides_shot_boundary_readback(self):
        cfg=dict(scene_cuts={'all':False,'0-0':True,'2-2':True})
        dovi_plan.editor(cfg,4)
        rpu=self.root/'src.bin'
        n.generate(dict(config={'length':4},frames=4),rpu)
        out=self.root/'new.bin'
        config=self.root/'edit.json'
        config.write_bytes(trust.encode(cfg))
        n.run([n.cli(),'editor','-i',rpu,'-o',out,'-j',config],'dovi_edit')
        self.assertEqual(self.call('dovi_inspect',path='new.bin')['readback']['scene_starts'],[0,2])

    def test_full_plan_and_portable_qc(self):
        try:
            import PyOpenColorIO
        except ImportError:
            self.skipTest('Requires cinema dependencies')
        base=self.call('create',out='base.json',data=self.project)
        pre=self.call('dry_run',project='base.json',operations=self.ops)
        self.assertTrue(pre['valid'],pre)
        self.assertFalse((self.root/'.cutforge').exists())
        self.call('edit',project='base.json',operations=self.ops,out='v.json')
        self.assertEqual(self.call('read',project='v.json')['project']['dovi'],self.ops)
        result=self.call('submit',project='v.json',out='m.mp4')
        self.assertEqual(result,self.call('submit',project='v.json',out='m.mp4'))
        qc=self.call('qc',path=result['manifest'])
        status=qc['dolby_vision']
        self.assertFalse(status['verified'])
        self.assertEqual(status['official_dolby_verification'],'PENDING')
        self.assertEqual(status['artistic_trims'],'PENDING LICENSE')
        self.assertEqual(status['open_source']['status'],dovi.BUILT)
        self.assertTrue(status['open_source']['xml_roundtrip']['bytes_identical'])
        self.assertEqual(self.call('undo',project='v.json',count=3,out='restored.json')['plan_hash'],base['plan_hash'])
        self.call('dovi_artifact',path=result['manifest'],kind='xml',out='export.xml')
        self.assertTrue((self.root/'export.xml').read_text().startswith('<?xml'))
        doc=json.loads((self.root/result['manifest']).read_bytes())
        for mutate in (lambda d:d['dovi_payload'].update(xml='YWJj'),
                       lambda d:d['qc']['dolby_vision'].update(verified=True),
                       lambda d:d['qc']['dolby_vision']['open_source'].pop('readback')):
            copy=deepcopy(doc)
            mutate(copy)
            with self.assertRaises(trust.Failure):
                dovi.validate_receipt(copy)

    def test_comma_directory_uppercase_hevc_and_empty_preflight(self):
        from cutforge import media
        folder=self.root/'scene, take'
        folder.mkdir()
        base=folder/'source.HEVC'
        n.run([media.ffmpeg(),'-v','error','-f','lavfi','-i','testsrc2=s=128x72:r=24',
               '-frames:v','4','-c:v','libx265','-pix_fmt','yuv420p10le','-x265-params',
               'pools=none:frame-threads=1:bframes=0:log-level=error:colorprim=9:transfer=16:colormatrix=9:range=limited',
               '-f','hevc',base],'test')
        (self.root/'base.json').write_bytes(trust.encode(self.project))
        step=dict(op='dovi_extract',path='scene, take/source.HEVC')
        pre=self.call('dry_run',project='base.json',operations=[step])
        self.assertFalse(pre['valid'])
        self.assertEqual(pre['errors'][0]['operation'],'dovi_extract')
        n.generate(dict(config={'length':4},frames=4),folder/'input.bin')
        execute(folder,dict(command='dovi_inject',path='source.HEVC',rpu='input.bin',out='encoded.HEVC'))
        got=execute(folder,dict(command='dovi_inspect',path='encoded.HEVC',start=0,count=1))
        self.assertEqual(got['rpu_sha256'],trust.content(folder/'input.bin'))
        step['path']='scene, take/encoded.HEVC'
        self.assertTrue(self.call('dry_run',project='base.json',operations=[step])['valid'])
