"""Visible points and degenerate inputs from actual encoded projective views."""
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from cutforge.reconstruct import solve
from cutforge.trust import Failure
from tools.world_fixture import make


class Reconstruction(unittest.TestCase):
    def test_measured_parallax(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'cards.mkv'
            scene=make(path)
            result=solve(path,scene['first'],scene['second'],scene['focal_px'])
            json.dumps(result,allow_nan=False)
            self.assertEqual(result,solve(path,0,23,540.))
            self.assertGreater(result['point_count'],100)
            self.assertLess(result['rms_pixels'],.2)
            self.assertGreater(result['median_parallax_degrees'],1.)
            np.testing.assert_allclose(result['rotation'],np.eye(3),atol=.005)
            np.testing.assert_allclose(result['translation'],scene['translation'],atol=.02)
            points=np.asarray(result['points'])
            self.assertTrue(np.all(points[:,2]>0))
            measured=points[:,2]*scene['baseline']
            proximity=np.abs(measured[:,None]-np.asarray(scene['depths']))
            self.assertLess(np.median(proximity.min(axis=1)),.05)
            self.assertTrue((np.sum(proximity<.1,axis=0)>15).all())
            for view in ('1','2'):
                err=np.asarray(result['uv'+view])-np.asarray(result['projected'+view])
                self.assertLess(np.max(np.linalg.norm(err,axis=1)),1.5)
            self.assertIn('metric scale',result['unknown'])
            with self.assertRaises(Failure) as error:
                solve(path,0,24,540)
            self.assertEqual(error.exception.detail['code'],'FRAME_RANGE')

    def test_plane_and_invalid_calibration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'flat.mkv'
            make(path,planar=True)
            for a,b,focal,code in [(0,23,540,'DEGENERATE_GEOMETRY'),
                                   (0,0,540,'FRAME_RANGE'),(0,23,0,'INVALID_CALIBRATION')]:
                with self.assertRaises(Failure) as error:
                    solve(path,a,b,focal)
                self.assertEqual(error.exception.detail['operation'],'reconstruct')
                self.assertEqual(error.exception.detail['code'],code)
