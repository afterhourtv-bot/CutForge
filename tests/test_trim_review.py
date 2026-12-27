import unittest
import numpy as np
from cutforge.trim_review import validate,luma,parse_metadata
from cutforge.trust import Failure

class TestReview(unittest.TestCase):
    def test_absolute(self):
        np.testing.assert_allclose(luma(np.ones((3,3))*np.array([[0],[.5080784215],[1]])),[0,100,10000],atol=1e-5)
    def test_validation(self):
        validate([{'target_nits':100,'saturation':.4}])
        for t in [[dict(target_nits=100,lift=2)], [dict(target_nits=0,gain=1)],
                  [dict(target_nits=100)], [dict(target_nits=100,gamma=0)]*2]:
            with self.assertRaises(ValueError):
                validate(t)
    def test_xml(self):
        data=parse_metadata('<m xmlns="urn:test"><Level1><Range>0 .3 .7</Range></Level1><Level8><Trim>1 2 3</Trim></Level8></m>','a')
        self.assertEqual(data[1]['values'][0]['text'],'1 2 3')
        for x in ('<doc/>','<Level1/>','<!DOCTYPE a><a/>','<err'):
            with self.assertRaises(Failure):
                parse_metadata(x,'a')

class HostBoundary(unittest.TestCase):
    def test_never_approve_absent_or_mismatched_trims(self):
        from cutforge.trim_review import verify_response
        from cutforge.trust import digest
        q=dict(clip='clip1',trims=[dict(target_nits=100,gain=.3)])
        response=dict(request_sha256=digest(q),validated=True,readback=q['trims'],
                      xml='<m><Level1><Range>0 .4 .8</Range></Level1></m>',validator='test')
        with self.assertRaises(Failure):
            verify_response(q,response)
        with self.assertRaises(Failure):
            verify_response(q,{**response,'readback':[]})
    def test_missing_host(self):
        from unittest.mock import patch
        from cutforge.finishing import analyze_dolby
        with patch.dict('os.environ',{'CUTFORGE_DOLBY_TRIM_HOST':''}):
            with self.assertRaises(Failure) as err:
                analyze_dolby(dict(layers=[dict(id='a',dolby_trims=[dict(target_nits=100,lift=.2)])]),'.',True)
        self.assertEqual(err.exception.detail['code'],'DOLBY_TRIM_HOST_UNAVAILABLE')
