"""Grade graph compositing, OCIO 2.0 output processors and declared grading domains."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from cutforge.ocio_engine import Management, CONFIG_2
from cutforge import engine
from cutforge.color import check_nodes, effects
from cutforge.floatgrade import validate_cdl,validate_lut
from cutforge.secondary import matte


class Graph(unittest.TestCase):
    def test_serial_parallel_layer_outside(self):
        a=np.full((2,2,3),.2,np.float32)
        g={'op':'grade','gain':2}
        k={'op':'grade','lift':.2}
        for kind,want in [('parallel',.4),('layer',.4)]:
            n=dict(op=kind,branches=[dict(nodes=[g]),dict(nodes=[k])])
            check_nodes([n],{})
            np.testing.assert_allclose(effects(a,[n],0,{}),want,atol=1e-6)
        n=dict(op='layer',branches=[dict(nodes=[g]),dict(nodes=[{'op':'grade','gain':3}],mix=.25)])
        np.testing.assert_allclose(effects(a,[n],0,{}),.45,atol=1e-6)
        n['op']='parallel'
        np.testing.assert_allclose(effects(a,[n],0,{}),.44,atol=1e-6)
        node=dict(op='serial',nodes=[g,k])
        np.testing.assert_allclose(effects(a,[node],0,{}),.6,atol=1e-6)
        node.update(op='outside',mask={'shape':'rect','width':.5,'height':1,'x':.25,'feather':0})
        check_nodes([node],{})
        np.testing.assert_allclose(effects(a,[node],0,{})[0,:,0],[.2,.6],atol=1e-6)
        with self.assertRaises(ValueError):
            check_nodes([dict(op='outside',nodes=[k])],{})

    def test_group_order_gallery_cycle(self):
        with tempfile.TemporaryDirectory() as root:
            cv2.imwrite(str(Path(root)/'preview.png'),np.zeros((8,8,3),np.uint8))
            p=dict(version=1,frames=1,width=8,height=8,fps=24,assets={'preview':'preview.png'},
                   groups={'A':dict(pre=[dict(op='grade',lift=.1)],post=[dict(op='grade',gain=3)])},
                   gallery={'name':dict(still='preview',effects=[dict(op='grade',gain=2)])},
                   layers=[dict(id='x',duration=1,solid='#000000',group='A',
                                effects=[dict(op='gallery',grade='name')])],
                   effects=[dict(op='grade',lift=.125)])
            with engine.Timeline(p,root) as tl:
                np.testing.assert_allclose(tl.get(0),.725,atol=1e-6)
            self.assertEqual(p['layers'][0]['effects'][0]['op'],'gallery')
            p['gallery']['name']['effects']=[dict(op='gallery',grade='name')]
            with self.assertRaisesRegex(ValueError,'recursive'):
                engine.validate(p,root)

    def test_hdr_zones_and_hsl_controls(self):
        plate=np.array([[[1,0,0],[.3,.3,.3],[0,2,0]]],np.float32)
        np.testing.assert_allclose(matte(plate,dict(model='hsl',lightness=[.49,.51],saturation=[.9,1]),True).ravel(),
                                   [1,0,0],atol=1e-5)
        for n in [dict(op='curves',hue_vs_hue=[[0,120],[120,0]],hue_vs_sat=[[0,.5],[120,1]]),
                  dict(op='warper',points=[dict(hue=0,saturation=1,radius=.5,delta_hue=120,delta_sat=-.5)])]:
            check_nodes([n],{})
            np.testing.assert_allclose(effects(plate,[n],0,{}),[[[.5,1,.5],[.3,.3,.3],[0,2,0]]],atol=1e-5)
        g=np.repeat(np.array([[[.18/256],[.18],[.18*256]]],np.float32),3,axis=2)
        node=dict(op='hdr_wheels',specular={'master':-1},black={'master':1})
        check_nodes([node],{})
        np.testing.assert_allclose(effects(g,[node],0,{},linear=True)[0,:,0],[.18/128,.18,.18*128],rtol=1e-6)

    def test_cdl_ten_and_declared_lut(self):
        linear=[1,1,1,0,0,0,1,1,1,1]
        for invalid in (linear[1:],linear+[1]):
            with self.assertRaises(ValueError):
                validate_cdl(dict(op='cdl',values=invalid,style='v1.2'),{})
        with self.assertRaises(ValueError):
            validate_cdl(dict(op='cdl',values=linear),{})
        a=np.array([[[-1,.25,3]]],np.float32)
        for style in ('v1.2','no_clamp'):
            n=dict(op='cdl',values=linear,style=style)
            check_nodes([n],{})
            np.testing.assert_array_equal(effects(a,[n],0,{}),a if style=='no_clamp' else np.clip(a,0,1))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'id.cube'
            for size in (33,65):
                with path.open('w') as f:
                    f.write(f'LUT_3D_SIZE {size}\n')
                    u=[str(x/(size-1)) for x in range(size)]
                    for b in u:
                        for g in u:
                            f.writelines(f'{r} {g} {b}\n' for r in u)
                n=dict(op='lut',asset='id',space='working',size=size,interpolation='tetrahedral')
                check_nodes([n],{'id':path})
                np.testing.assert_allclose(effects(a,[n],0,{'id':path}),np.clip(a,0,1),atol=1e-7)
                with self.assertRaises(ValueError):
                    validate_lut(dict(n,size=98-size),{'id':path})


@unittest.skipUnless(importlib.util.find_spec('PyOpenColorIO'),'OCIO required')
class ACES2(unittest.TestCase):
    def test_output_views_and_grade_space(self):
        import PyOpenColorIO as ocio
        if not any(name==CONFIG_2 for name,*_ in ocio.BuiltinConfigRegistry().getBuiltinConfigs()):
            self.skipTest('OCIO 2.5+ required')
        ref=ocio.Config.CreateFromBuiltinConfig('studio-config-v4.0.0_aces-v2.0_ocio-v2.5')
        spec=dict(mode='aces',version='2.0',config=CONFIG_2,grading='ACEScct')
        a=np.array([[[.18,.18,.18],[.25,.012,.0001],[4,1.25,-.01]]],np.float32)
        for view,display,label in [
                ('rec709','Rec.1886 Rec.709 - Display','ACES 2.0 - SDR 100 nits (Rec.709)'),
                ('pq1000','Rec.2100-PQ - Display','ACES 2.0 - HDR 1000 nits (Rec.2020)'),
                ('hlg1000','Rec.2100-HLG - Display','ACES 2.0 - HDR 1000 nits (P3 D65)')]:
            m=Management(dict(spec,output=view))
            self.addCleanup(m.close)
            expected=a.copy()
            ref.getProcessor('ACEScg',display,label,ocio.TRANSFORM_DIR_FORWARD).getDefaultCPUProcessor().applyRGB(expected)
            np.testing.assert_allclose(m.output(a),expected,atol=1e-6)
        expected=a.copy()
        ref.getProcessor('ACEScg','ACES2065-1').getDefaultCPUProcessor().applyRGB(expected)
        np.testing.assert_allclose(m.archive(a),expected,atol=1e-6)
        node=dict(op='cdl',style='no_clamp',values=[1,1,1,.05,0,0,1,1,1,1])
        expected=a.copy()
        ref.getProcessor('ACEScg','ACEScct').getDefaultCPUProcessor().applyRGB(expected)
        expected[...,0]+=.05
        ref.getProcessor('ACEScct','ACEScg').getDefaultCPUProcessor().applyRGB(expected)
        np.testing.assert_allclose(effects(a,[node],0,{},linear=True,management=m),expected,atol=1e-6)
        # A contracting affine table gives different answers in AP1 and
        # logarithmic coordinates. Compare both interpolation methods against
        # independent transforms on a plate entirely inside the LUT domain.
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'contrast.cube'
            with path.open('w') as f:
                f.write('LUT_3D_SIZE 33\n')
                u=[str(.1+.8*x/32) for x in range(33)]
                for b in u:
                    for g in u:
                        f.writelines(f'{r} {g} {b}\n' for r in u)
            src=a[:,:2].copy()
            expected=src.copy()
            ref.getProcessor('ACEScg','ACEScct').getDefaultCPUProcessor().applyRGB(expected)
            expected=.1+.8*expected
            ref.getProcessor('ACEScct','ACEScg').getDefaultCPUProcessor().applyRGB(expected)
            for method in ('tetrahedral','trilinear'):
                n=dict(op='lut',asset='table',space='ACEScct',size=33,interpolation=method)
                actual=effects(src,[n],0,{'table':path},linear=True,management=m)
                np.testing.assert_allclose(actual,expected,atol=2e-6)
        with self.assertRaises(ValueError):
            Management(dict(spec,config='unversioned'))
