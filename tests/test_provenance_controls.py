"""Deliberately failing declarations fail closed before issuing an export."""
from unittest import TestCase
from pathlib import Path
from tempfile import TemporaryDirectory
from cutforge import story,trust,clearance,notary,migrate_film,learning

class Governance(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/'take.mp4').write_bytes(b'fixture bytes')
        self.p={'assets':{'u':'take.mp4'}}
    def test_block_changed_media_expiry_scope(self):
        row=dict(reviewed=True,sha256='0'*64,entries=[
            dict(kind='asset',id='test',license='cleared',evidence='fixture',uses=['internal'],expires='2025-01-01')])
        data=dict(policy='block',use='commercial',as_of='2026-12-27',inventory={'u':row})
        with self.assertRaises(trust.Failure) as exc:
            clearance.inspect(dict(settings={'film_rights':data}),self.root,self.p,{'choices':{}},True)
        self.assertEqual(exc.exception.detail['code'],'RIGHTS_BLOCKED')
        self.assertEqual({e['reason'] for e in exc.exception.detail['issues']},{'HASH_CHANGED','EXPIRED','SCOPE'})
    def test_unsupported_formats_fail_closed(self):
        doc=dict(settings={'film_notary':dict(certificate_sha256='0'*64)})
        for delivery in ['imf','dcp','prores','dnxhr','h265']:
            with self.assertRaises(trust.Failure) as exc:
                notary.post(doc,self.root,dict(delivery=dict(preset=delivery)),{'choices':{}},True)
            self.assertEqual(exc.exception.detail['code'],'SIGN_FORMAT')
    def test_migration_does_not_drop_tracks(self):
        with self.assertRaises(trust.Failure) as exc:
            migrate_film.exact(dict(version=1,tracks=[{}]),'version')
        self.assertEqual(exc.exception.detail['fields'],['tracks'])
    def test_proposals_require_intact_evidence(self):
        learning.record(self.root,dict(kind='requested',section='audio'))
        f,=(self.root/'.film-history').glob('*.event')
        f.write_text('{"kind":"requested","section":"gamut"}')
        with self.assertRaises(trust.Failure) as exc:
            learning.propose(self.root,{},self.root/'film.json',{},[])
        self.assertEqual(exc.exception.detail['code'],'HISTORY_TAMPERED')
