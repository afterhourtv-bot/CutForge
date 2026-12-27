"""Exercise actual RPU generation, injection, MP4 playback and re-extraction."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from cutforge import media
from cutforge.dovi_mux import _level, mux
from cutforge.trust import Failure


BUNDLED = Path(media.__file__).parent/'_native'/'dovi_tool'
TOOL = BUNDLED if BUNDLED.is_file() else shutil.which('dovi_tool')


class MuxTest(unittest.TestCase):
    def test_levels(self):
        for width,height,rate,level in ((1280,720,'24000/1001',1),(1920,1080,'30000/1001',4),
                                        (3840,2160,'24/1',6),(3840,2160,'60000/1001',9)):
            self.assertEqual(_level(dict(width=width,height=height,avg_frame_rate=rate,
                                         r_frame_rate=rate,bit_rate=1000000,nb_frames=24),4000),level)

    def test_refuse_other_profiles_and_overwrites(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)/'output.mp4'
            with self.assertRaises(Failure) as exc:
                mux('missing.mp4','missing.hevc',out,profile=7)
            self.assertEqual(exc.exception.detail['code'],'DOVI_UNSUPPORTED')
            out.write_bytes(b'original')
            with self.assertRaises(Failure) as exc:
                mux('missing.mp4','missing.hevc',out)
            self.assertEqual(exc.exception.detail['code'],'OUTPUT_EXISTS')
            self.assertEqual(out.read_bytes(),b'original')

    @unittest.skipUnless(TOOL,'Requires dovi_tool')
    def test_real_b_frames_audio_timecode_and_extraction(self):
        for compatibility in (1,4):
            with self.subTest(compatibility=compatibility), tempfile.TemporaryDirectory() as folder:
                self.roundtrip(Path(folder),compatibility)

    def roundtrip(self, root, compatibility):
        tool = str(Path(TOOL).resolve())
        def run(*args):
            proc = subprocess.run(args,cwd=root,capture_output=True,text=True)
            self.assertEqual(proc.returncode,0,proc.stderr)
        def annexb(master, name):
            run(media.ffmpeg(),'-v','error','-i',master,'-map','0:v','-c:v','copy','-bsf:v',
                'hevc_mp4toannexb','-f','hevc',name)
        master, out = root/'master.mp4', root/'result.mp4'
        trc = 16 if compatibility==1 else 18
        params = ('pools=none:frame-threads=1:bframes=3:log-level=error:colorprim=9:'
                  f'transfer={trc}:colormatrix=9:range=limited')
        run(media.ffmpeg(),'-v','error','-f','lavfi','-i','testsrc2=size=160x90:rate=24:duration=1',
            '-f','lavfi','-i','sine=sample_rate=48000:duration=1','-pix_fmt','yuv420p10le',
            '-c:v','libx265','-x265-params',params,'-color_primaries','bt2020','-color_trc',str(trc),
            '-colorspace','bt2020nc','-color_range','tv','-tag:v','hvc1','-c:a','aac',
            '-timecode','01:00:00:00',*(['-movflags','+faststart'] if compatibility==1 else []),master)
        # Two shots with distinct L1 values make a presentation/decode-order mixup visible.
        shots = [dict(start=i,duration=12,metadata_blocks=[
                    dict(Level1=dict(min_pq=0,avg_pq=1200+i,max_pq=2200+i))]) for i in (0,12)]
        (root/'config.json').write_text(json.dumps(dict(cm_version='V40',length=24,shots=shots)))
        run(tool,'generate','-j','config.json','-p',f'8.{compatibility}','-o','orig.bin')
        annexb(master,'base.hevc')
        run(tool,'inject-rpu','-i','base.hevc','-r','orig.bin','-o','injected.hevc',
            *(['--no-add-aud'] if compatibility==1 else []))
        report = mux(master,root/'injected.hevc',out,compatibility_id=compatibility)
        self.assertEqual(report['frames'],24)
        self.assertEqual(report['audio_tracks'],[1])
        self.assertEqual(len(report['track_payload_and_timing_sha256']),3)
        self.assertEqual(report['config']['dv_bl_signal_compatibility_id'],compatibility)
        video = media._probe(out,'-select_streams','v','-show_streams')['streams'][0]
        self.assertGreater(video['has_b_frames'],0)
        self.assertEqual(video['tags']['timecode'],'01:00:00:00')
        annexb(out,'back.hevc')
        run(tool,'extract-rpu','-i','back.hevc','-o','recovered.bin')
        self.assertEqual((root/'orig.bin').read_bytes(),(root/'recovered.bin').read_bytes())
        if compatibility==1:
            mux(master,root/'injected.hevc',root/'repeat.mp4')
            self.assertEqual(out.read_bytes(),(root/'repeat.mp4').read_bytes())
            with self.assertRaises(Failure) as exc:
                mux(master,root/'injected.hevc',root/'fail.mp4',compatibility_id=4)
            self.assertEqual(exc.exception.detail['code'],'DOVI_UNSUPPORTED')
            for bad in ('base.hevc','truncated.hevc','mismatched.hevc'):
                if bad=='truncated.hevc':
                    (root/bad).write_bytes((root/'injected.hevc').read_bytes()[:-300])
                if bad=='mismatched.hevc':
                    data = bytearray((root/'injected.hevc').read_bytes())
                    data[data.index(b'\x00\x00\x01\x7c\x01\x19')-25] ^= 1
                    (root/bad).write_bytes(data)
                with self.assertRaises(Failure) as exc:
                    mux(master,root/bad,root/'fail.mp4')
                self.assertEqual(exc.exception.detail['operation'],'dovi_mux')
                self.assertFalse((root/'fail.mp4').exists())
