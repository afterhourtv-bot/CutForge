"""Exercise real presentation timestamps, 10-bit samples and synchronized audio."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cutforge import media, trust
from cutforge.ingest import ingest


class Ingest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def movie(self, name, fps, vfr=False):
        # Drop a different set of pictures in each half. Preserve the 1 s endpoint.
        args = [media.ffmpeg(),'-nostdin','-v','error','-f','lavfi','-i',f'testsrc2=s=96x64:r={fps}:d=1',
                '-f','lavfi','-i','sine=frequency=1000:sample_rate=48000:duration=1','-filter_threads','1']
        if vfr:
            args += ['-vf',"select='if(lt(n,12),1,mod(n,2))'"]
        if name.endswith('.mov'):
            args += ['-movflags','+write_colr']
        args += ['-fps_mode','passthrough','-c:v','ffv1','-pix_fmt','yuv420p10le','-level:v','3',
                 '-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709',
                 '-c:a','pcm_s24le',str(self.root/name)]
        subprocess.run(args,check=True,timeout=60)

    def test_cfr_timestamps_are_untouched(self):
        for name, rate in [('clock.mov','24000/1001'),('milliseconds.mkv','30000/1001')]:
            self.movie(name,rate)
            before=trust.content(self.root/name)
            reply=ingest(self.root,name)
            self.assertEqual((reply['vfr'],reply['path'],reply['fps']),(False,name,rate))
            self.assertEqual(reply['warnings'],[])
            if name.endswith('.mkv'):
                self.assertEqual(reply['details']['interval_count'],2)
            self.assertEqual(trust.content(self.root/name),before)
        self.assertFalse((self.root/'CutForge-Conform').exists())

    def test_conform_fractional_and_verify_intermediate(self):
        self.movie('source.mov',24,True)
        original=self.root/'source.mov'
        initial=trust.content(original)
        result=ingest(self.root,'source.mov','30000/1001')
        self.assertEqual(result['warnings'][0]['code'],'VFR_CONFORMED')
        self.assertEqual((result['vfr'],result['frames'],result['fps']),(True,30,'30000/1001'))
        output=self.root/result['path']
        self.assertEqual(trust.content(original),initial)
        v,a=media.probe(output)['streams'][:2]
        self.assertEqual((v['codec_name'],v['pix_fmt'],v['color_space'],v['time_base']),
                         ('ffv1','yuv420p10le','bt709','1/30000'))
        self.assertEqual((a['codec_name'],a['sample_rate']),('pcm_f32le','48000'))
        pts=media._probe(output,'-select_streams','v:0','-show_entries','frame=pts')['frames']
        self.assertEqual([f['pts'] for f in pts],[i*1001 for i in range(30)])
        def raw(path,*args):
            return subprocess.check_output([media.ffmpeg(),'-nostdin','-v','error','-threads','1',
                '-i',str(path),*args,'pipe:1'],timeout=60)
        pcm=['-map','0:a:0','-f','f32le']
        self.assertEqual(raw(original,*pcm),raw(output,*pcm))
        frm=['-map','0:v:0','-f','rawvideo','-pix_fmt','yuv420p10le','-fps_mode','passthrough']
        self.assertEqual(raw(original,'-vf','fps=30000/1001',*frm),raw(output,*frm))
        with patch('cutforge.ingest._conform',side_effect=AssertionError):
            self.assertEqual(result,ingest(self.root,'source.mov','30000/1001'))
        json.dumps(result,allow_nan=False)
        with output.open('ab') as f:
            f.write(b'tamper')
        with self.assertRaises(trust.Failure) as caught:
            ingest(self.root,'source.mov','30000/1001')
        self.assertEqual(caught.exception.detail['code'],'CONFORM_CORRUPT')

    def test_vfr_default_and_path_guardrails(self):
        self.movie('clip.mov',24,True)
        for src,rate in [('clip.mov','0/0'),('../outside.mov',24),('https://example.test/clip.mov',24)]:
            with self.assertRaises(trust.Failure) as caught:
                ingest(self.root,src,rate)
            self.assertEqual(caught.exception.detail['operation'],'ingest')
        report=ingest(self.root,'clip.mov')
        self.assertEqual((report['fps'],report['frames']),('24',24))
        self.assertEqual(report['details']['source_frames'],18)
        self.assertEqual(report['details']['verified_clock']['interval_count'],1)
