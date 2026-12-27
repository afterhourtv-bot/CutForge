"""Reference profiles and deliberate mismatches with the pinned, real CLI."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cutforge import dovi_native as n, media, trust
from cutforge.dovi_mapping import validate_joined, validate_mapping


PQ = dict(color_transfer='smpte2084')
HLG = dict(color_transfer='arib-std-b67')


@unittest.skipUnless(n.LIB.is_file(),'Requires tools/build_dovi.py')
class MappingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make(self, profile, cm='V40', length=3):
        path = self.root/f'{profile}-{cm}-{length}.bin'
        spec = dict(config=dict(profile=profile,cm_version=cm,length=length),frames=length)
        n.generate(spec,path)
        return path,n.verify(path,self.root,'dovi_generate',length)

    def reject(self, frames, hdr, index):
        with self.assertRaises(trust.Failure) as ctx:
            validate_mapping(frames,hdr)
        error = ctx.exception.detail
        self.assertEqual(error['operation'],'dovi_inject')
        self.assertEqual(error['code'],'DOVI_PROFILE')
        self.assertEqual(error['frame'],index)

    def test_pinned_cli_templates_both_content_mappings(self):
        for cm in ('V29','V40'):
            for profile, hdr, compatibility in [('8.1',PQ,1),('8.4',HLG,4)]:
                with self.subTest(profile=profile,cm=cm):
                    _,frames = self.make(profile,cm)
                    self.assertEqual(validate_mapping(frames,hdr),compatibility)
                    self.reject(frames,HLG if hdr==PQ else PQ,0)

    def test_custom_curves_residuals_full_range_and_unrelated_profile(self):
        _,pq = self.make('8.1')
        _,hlg = self.make('8.4')
        _,p5 = self.make('5')
        self.reject(p5,PQ,0)
        self.reject([pq[0],hlg[1]],PQ,1)
        custom = deepcopy(pq)
        custom[1]['rpu_data_mapping']['curves'][1]['poly_coef'][0][0] += 1
        self.reject(custom,PQ,1)
        self.reject([custom[1]],HLG,0)
        custom = deepcopy(hlg)
        custom[2]['rpu_data_mapping']['curves'][2]['mmr_coef'][0][0][0] += 1
        self.reject(custom,HLG,2)
        for key,value in [('disable_residual_flag',False),('bl_video_full_range_flag',True),
                          ('coefficient_log2_denom',22),('use_prev_vdr_rpu_flag',True)]:
            custom = deepcopy(pq)
            custom[1]['header'][key] = value
            self.reject(custom,PQ,1)
        custom = deepcopy(pq)
        custom[2]['vdr_dm_data']['ycc_to_rgb_coef0'] = 0
        self.reject(custom,PQ,2)

    def test_raw_hevc_warning_and_count_checks(self):
        base, out = self.root/'base.hevc', self.root/'joined.hevc'
        n.run([media.ffmpeg(),'-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=24',
               '-frames:v','3','-pix_fmt','yuv420p10le','-c:v','libx265','-x265-params',
               'pools=none:frame-threads=1:log-level=error:colorprim=9:transfer=16:colormatrix=9:range=limited',
               '-f','hevc',base],'dovi_inject')
        rpu,frames = self.make('8.1')
        n.inject(base,rpu,out,self.root,3)
        self.assertEqual(validate_joined(out,frames)['compatibility_id'],1)
        with self.assertRaises(trust.Failure) as ctx:
            validate_joined(base,frames)
        self.assertEqual(ctx.exception.detail['code'],'DOVI_VERIFY')
        with self.assertRaises(trust.Failure) as ctx:
            validate_joined(out,frames[:-1])
        self.assertEqual(ctx.exception.detail['code'],'DOVI_FRAME_COUNT')
        # Bypass the engine's count preflight to exercise upstream's exit-zero
        # warning. Both implicit padding and silent truncation must be blocked.
        for count in (2,4):
            wrong,_ = self.make('8.1',length=count)
            with self.assertRaises(trust.Failure) as ctx:
                n.run([n.cli(),'inject-rpu','--no-add-aud','-i',base,'-r',wrong,
                       '-o',self.root/f'wrong-{count}.hevc'],'dovi_inject')
            self.assertEqual(ctx.exception.detail['code'],'DOVI_TOOL_WARNING')
            self.assertIn('mismatched lengths',ctx.exception.detail['message'])
