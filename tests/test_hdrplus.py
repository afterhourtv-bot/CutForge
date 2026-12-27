"""ST 2094-40 prefix SEI, MOV mastering atoms and explicit PQ/HLG metadata."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import numpy as np

from cutforge import delivery, engine, hdrplus, media
from cutforge.ocio_engine import CONFIG_2

DISPLAY = dict(red_x='34000/50000',red_y='16000/50000',green_x='13250/50000',
               green_y='34500/50000',blue_x='7500/50000',blue_y='3000/50000',
               white_point_x='15635/50000',white_point_y='16450/50000',
               max_luminance=1000,min_luminance='50/10000')
SCENES = [dict(start=i*3,duration=3,maxscl=[9000,8800,8400],average_maxrgb=1300+i*500,
               percentiles=[50,0,255,200,500,1200,2000,4800,8700]) for i in range(2)]


def project(transfer,preset):
    profile=dict(transfer=transfer,mastering_display=DISPLAY,max_cll=1000,max_fall=400)
    return dict(version=1,width=320,height=180,fps=24,frames=6,timecode='01:00:00:00',
                assets={},layers=[dict(id='a',solid='#dddddd',duration=3),
                                  dict(id='b',solid='#ffffff',start=3,duration=3)],
                color=dict(mode='aces',version='2.0',output=transfer+'1000'),
                delivery=dict(preset=preset,hdr=profile))


class TestHDRPlus(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def aces2(self):
        try:
            import PyOpenColorIO as ocio
            ocio.Config.CreateFromBuiltinConfig(CONFIG_2)
        except (ImportError, RuntimeError):
            self.skipTest('Needs OCIO built-in ACES 2.0 studio configuration')

    def test_encoded_fields_and_audio(self):
        self.aces2()
        p=project('pq','hevc10')
        p['delivery']['hdr10plus']=SCENES
        p['assets']['tone']='tone.wav'
        p['audio']=[dict(id='mix',source='tone',duration=6)]
        subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i',
                        'sine=frequency=880:duration=0.25:sample_rate=48000',
                        str(self.root/'tone.wav')],check=True)
        dst=self.root/'plus.mp4'
        report=engine.render(p,self.root,dst)
        self.assertEqual(report['hdr10plus']['frames'],6)
        self.assertTrue(report['hdr10plus']['verified'])
        self.assertFalse(report['audio_check']['silent'])
        # An independent ffprobe read. The standard json renderer repeats
        # percentiles, so compare the unique, scene-specific average here.
        data=json.loads(subprocess.check_output([media.ffprobe(),'-v','error','-select_streams','v:0',
            '-show_frames','-show_entries','frame=pts:frame_side_data','-of','json',str(dst)]))
        values=[m['average_maxrgb'] for f in data['frames'] for m in f['side_data_list']
                if '2094-40' in m['side_data_type']]
        self.assertEqual(values,['1300/100000']*3+['1800/100000']*3)
        altered=deepcopy(SCENES)
        altered[1]['maxscl'][2]-=1
        with self.assertRaisesRegex(ValueError,'frame 3'):
            hdrplus.verify(dst,altered)
        altered=deepcopy(SCENES)
        altered[0]['percentiles'][0]+=1
        with self.assertRaisesRegex(ValueError,'frame 0'):
            hdrplus.verify(dst,altered)

    def test_aces_pq_and_hlg_all_encodings(self):
        self.aces2()
        for trc in ('pq','hlg'):
            for preset,ext in [('hevc10','.mp4'),('prores_422_hq','.mov'),('dnxhr_hqx','.mov')]:
                with self.subTest(transfer=trc, preset=preset):
                    dst=self.root/(trc+preset+ext)
                    r=engine.render(project(trc,preset),self.root,dst)
                    self.assertEqual(r['hdr']['mastering_display']['max_luminance'],'10000000/10000')
                    self.assertTrue(r['hdr']['verified'])
                    s=media.probe(dst)['streams'][0]
                    self.assertEqual(s['color_transfer'],'smpte2084' if trc=='pq' else 'arib-std-b67')
                    self.assertEqual((s['color_primaries'],s['color_space']),('bt2020','bt2020nc'))
                    self.assertEqual(next(e['max_average'] for e in s['side_data_list']
                                          if e['side_data_type']=='Content light level metadata'),400)

    def test_tags_only_hlg_readback(self):
        src=self.root/'src.mp4'
        dst=self.root/'dst.mp4'
        subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i','testsrc2=s=96x64:r=24',
                        '-frames:v','6','-c:v','libx265','-pix_fmt','yuv420p10le',
                        '-x265-params','pools=none:frame-threads=1:log-level=error:cll=0:'
                        'colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc',
                        '-tag:v','hvc1',str(src)],check=True)
        p=engine.init_project(src,self.root)
        p['delivery']=dict(preset='hevc10',hdr='src')
        result=engine.render(p,self.root,dst)
        self.assertEqual(result['hdr']['format'],'HLG')
        self.assertIsNone(result['hdr']['mastering_display'])
        self.assertIsNone(result['hdr']['max_cll'])
        self.assertEqual(media.probe(dst)['streams'][0]['color_transfer'],'arib-std-b67')

    def test_invalid_metadata_and_headroom(self):
        for field,value in [('start',1),('duration',2),('maxscl',[1,2,3]),
                            ('percentiles',[1,2,3,4,5,6,7,8,9]),('average_maxrgb',10001)]:
            bad=deepcopy(SCENES)
            bad[0][field]=value
            with self.assertRaises(ValueError):
                hdrplus.validate(bad,6)
        codes=np.array([0,4,64,128,939,940,1000,1019,1020,1023],np.float32)
        frame=np.repeat(np.tile((codes-64)/876,(2,1))[...,None],3,axis=2)
        y,u,v=delivery.pack(frame,'yuv420p10le','bt2020')
        np.testing.assert_array_equal(y[0],codes.clip(4,1019))
        np.testing.assert_array_equal(u,512)
        np.testing.assert_array_equal(v,512)
