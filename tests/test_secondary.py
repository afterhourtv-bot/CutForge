import unittest
import numpy as np
from cutforge.color import check_nodes,effects
from cutforge.edit import apply
from cutforge.secondary import matte


class Secondary(unittest.TestCase):
    def test_curve_negative_hdr_and_neutral(self):
        a=np.arange(-2048,4096,dtype=np.float32).reshape(32,64,3)/2048
        n={'op':'curves','master':[[0,0],[.25,.25],[.5,.5],[1,1]]}
        check_nodes([n],{})
        np.testing.assert_allclose(effects(a,[n],0,{}),a,atol=1e-7)
        s={'op':'curves','red':[[0,0],[.25,.15],[.5,.5],[.75,.85],[1,1]]}
        y=effects(a,[s],0,{})
        self.assertTrue((np.diff(y[...,0].ravel())>=0).all())
        np.testing.assert_array_equal(y[...,1:],a[...,1:])
        for p in [[],[[0,0],[0,1]],[[0,0],[.5,1],[.1,1]]]:
            with self.assertRaises(ValueError):
                check_nodes([{'op':'curves','master':p}],{})

    def test_hue_wrap_and_saturation(self):
        a=np.float32([[[1,0,0],[1,0,.05],[1,.05,0],[0,1,0],[.5,.5,.5]]])
        q={'hue':0,'width':10,'feather':2,'saturation':[.3,1]}
        np.testing.assert_array_equal(matte(a,q,False).ravel(),[1,1,1,0,0])
        nodes=[{'op':'grade','saturation':0,'qualifier':q}]
        check_nodes(nodes,{})
        b=effects(a,nodes,0,{})
        np.testing.assert_array_equal(b[0,3:],a[0,3:])
        np.testing.assert_allclose(b[0,0],.2126,atol=1e-6)
        with self.assertRaises(ValueError):
            check_nodes([{'op':'grade','qualifier':{'saturation':[1,0]}}],{})

    def test_node_copy_order_disable(self):
        a=np.full((8,12,3),.25,np.float32)
        nodes=[{'op':'grade','gain':2,'name':'gain'},{'op':'grade','lift':.1,'name':'offset'}]
        p={'frames':1,'layers':[{'id':'a','duration':1,'effects':nodes},{'id':'b','duration':1}]}
        def copy(patch):
            cmd={'op':'set','id':'b','values':{'effects':dict({'copy_from':'a'},**patch)}}
            n=apply(p,[cmd])['layers'][1]['effects']
            check_nodes(n,{})
            return effects(a,n,0,{})
        np.testing.assert_allclose(copy({}),.6,atol=1e-6)
        np.testing.assert_allclose(copy({'order':['offset','gain']}),.7,atol=1e-6)
        np.testing.assert_allclose(copy({'disable':['gain']}),.35,atol=1e-6)
        with self.assertRaises(ValueError):
            copy({'order':['gain']})
        self.assertNotIn('enabled',nodes[0])
