from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import unittest
from unittest.mock import patch

from cutforge import engine, imf, trust


class IMFTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = dict(version=1, width=1920, height=1080, fps='24', frames=2, assets={},
                      layers=[dict(id='plate', duration=2, solid='#D79144')], delivery=dict(preset='imf'))

    def test_reject_other_profiles_before_processing(self):
        engine.validate(self.p, self.root)
        for patch_data in [dict(width=640), dict(fps='30000/1001'),
                           dict(delivery=dict(preset='imf', hdr='asset'))]:
            with self.assertRaises(trust.Failure) as cm:
                engine.validate(dict(self.p, **patch_data), self.root)
            self.assertEqual(cm.exception.detail['code'], 'IMF_PROFILE')
            self.assertEqual(cm.exception.detail['operation'], 'imf')

    def test_missing_tools_leave_no_output(self):
        with patch.dict(os.environ, {'PATH': '', 'CUTFORGE_PHOTON_CLASSPATH': ''}):
            with self.assertRaises(trust.Failure) as cm:
                imf.export(self.p, self.root, self.root/'out')
        self.assertEqual(cm.exception.detail['code'], 'IMF_DEPENDENCY')
        self.assertFalse(list(self.root.iterdir()))

    def test_unsafe_documents_fail_before_external_parser(self):
        for name in ('video.mxf', 'audio.mxf', 'CPL.xml', 'PKL.xml'):
            (self.root/name).write_bytes(b'')
        template = ('<AssetMap xmlns="'+imf._AM+'"><AssetList><Asset>'
                    '<Id>urn:uuid:1221e076-7736-47f9-a61c-ea7f5bd64f18</Id>'
                    '<ChunkList><Chunk><Path>{}</Path></Chunk></ChunkList></Asset></AssetList></AssetMap>')
        with patch('cutforge.imf._photon', side_effect=AssertionError):
            for data in ('<!DOCTYPE x SYSTEM "file:///x"><AssetMap/>',
                         template.format('../outside.mxf'), template.format('https://example.org/a.mxf')):
                (self.root/'ASSETMAP.xml').write_text(data)
                with self.assertRaises(trust.Failure) as cm:
                    imf.verify(self.root)
                self.assertEqual(cm.exception.detail['operation'], 'imf_verify')

    @unittest.skipUnless(os.environ.get('CUTFORGE_PHOTON_CLASSPATH') and shutil.which('opj_compress')
                         and shutil.which('as-02-wrap'), 'Install the optional tools in docs/imf.md')
    def test_independent_package_and_tamper_rejection(self):
        out = self.root/'first'
        report = imf.export(self.p, self.root, out)
        self.assertEqual(report['imf']['matched_frames'], 2)
        self.assertTrue(report['silence_generated'])
        self.assertEqual(report['qc']['audio']['samples'], 4000)
        self.assertTrue(report['imf']['pcm_matches'])
        self.assertEqual(report['imf']['photon']['findings'], [])
        self.assertEqual(len(report['imf']['photon']['checked']), 5)
        self.assertEqual(report['qc']['shot_frame_hashes']['plate'], report['qc']['frame_hashes'])
        with (out/'video.mxf').open('r+b') as f:
            f.seek(17000)
            byte = f.read(1)
            f.seek(17000)
            f.write(bytes([byte[0] ^ 1]))
        with self.assertRaisesRegex(trust.Failure, 'PKL hash mismatch'):
            imf.verify(out)
