import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import numpy as np
from cutforge import story,registry,trust

class ModelReference(unittest.TestCase):
    def test_local_evaluator(self):
        try:
            import onnx
        except ImportError:
            self.skipTest("requires the frontier extra")
        import sys
        h=onnx.helper
        def io(key):return h.make_tensor_value_info(key,onnx.TensorProto.FLOAT,[1,3,'h','w'])
        scale=h.make_tensor('scale',onnx.TensorProto.FLOAT,[1,3,1,1],[1.,.9,.75])
        g=h.make_graph([h.make_node('Mul',['rgb','scale'],['warm'])],'Warm',[io('rgb')],[io('warm')],[scale])
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'model.onnx'
            onnx.save(h.make_model(g,opset_imports=[h.make_opsetid('',17)],ir_version=9),p)
            img=np.full((8,10,3),2.,np.float32)
            with patch.dict(sys.modules,{'onnxruntime':None}),patch('socket.socket.connect',side_effect=AssertionError('Offline test')):
                y=registry.process(img,dict(asset='model',sha256=trust.content(p)),{'model':p})
                np.testing.assert_allclose(y[1,1],[2.,1.8,1.5])
                self.assertEqual(y.dtype,np.float32)
