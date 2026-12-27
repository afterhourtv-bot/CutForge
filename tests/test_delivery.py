"""Probe the encoded bitstreams, then decode actual samples, including HDR10."""
from pathlib import Path
import tempfile
import subprocess
import unittest
import json

import numpy as np

from cutforge.engine import render,validate
from cutforge.commands import execute
from cutforge import delivery,media


def hdr_example(path):
    params=('pools=2:frame-threads=2:log-level=error:hdr10=1:repeat-headers=1:'
            'colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:chromaloc=0:'
            'master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50):'
            'max-cll=1000,400')
    subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i','color=c=gray:s=320x180:r=24',
                    '-frames:v','4','-c:v','libx265','-pix_fmt','yuv420p10le','-x265-params',params,
                    '-tag:v','hvc1',str(path)],check=True)


class Deliver(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.p={'version':1,'width':640,'height':360,'fps':24,'frames':4,
                'timecode':'01:02:03:04','assets':{},'layers':[
                    {'id':f'plate{i}','solid':code,'start':i,'duration':1}
                    for i,code in enumerate(('#000000','#ffffff','#ff0000','#808080'))]}

    def test_signal_range_and_chroma(self):
        ramp=np.arange(877,dtype=np.float32)/876
        rgb=np.repeat(np.tile(np.r_[ramp,1.],(8,1))[...,None],3,axis=2)
        for fmt in ('yuv422p10le','yuv420p10le'):
            y,u,v=delivery.pack(rgb,fmt,'bt709')
            np.testing.assert_array_equal(y[0,:877],np.arange(64,941))
            for plane in (u,v):
                np.testing.assert_array_equal(plane,512)
        line=np.tile(np.arange(16,dtype=np.float32),(4,1))
        for site,expected in (('left',2.),('center',2.5)):
            self.assertEqual(delivery._downsample(line,True,site)[0,1],expected)

    def test_all_profiles_and_samples(self):
        for name,ext,profile in (('prores_422_hq','.mov','HQ'),('dnxhr_hqx','.mov','DNXHR HQX'),
                                  ('hevc10','.mp4','Main 10')):
            with self.subTest(preset=name):
                out=self.root/(name+ext)
                p=dict(self.p,delivery={'preset':name})
                (self.root/'job.json').write_text(json.dumps(p))
                r=execute(self.root,dict(command='render',project='job.json',out=out.name))
                self.assertEqual(r['profile'],profile)
                self.assertEqual(r['color_tags'],['bt709']*3)
                self.assertEqual(r['last_frame'],'01:02:03:07')
                fmt='yuv420p10le' if ext=='.mp4' else 'yuv422p10le'
                self.assertEqual(r['pixel_format'],fmt)
                raw=subprocess.check_output([media.ffmpeg(),'-v','error','-i',str(out),'-map','0:v:0',
                                             '-f','rawvideo','-pix_fmt',fmt,'-'])
                frames=np.frombuffer(raw,'<u2').reshape(4,-1)
                size=640*360
                chroma=(frames.shape[1]-size)//2
                for code,start,n in (([64,940,250,504],0,size),([512,512,409,512],size,chroma),
                                     ([512,512,960,512],size+chroma,chroma)):
                    np.testing.assert_allclose(np.median(frames[:,start:start+n],axis=1),code,atol=3,rtol=0)

    def test_hdr10_splice(self):
        hdr_example(self.root/'hdr.mp4')
        p=dict(self.p,width=320,height=180,assets={'pq':'hdr.mp4'},frames=3,
               layers=[{'id':'v','source':'pq','in':1,'duration':3}],
               delivery={'preset':'hevc10','hdr':'pq'})
        r=render(p,self.root,self.root/'pass.mp4')
        self.assertEqual(r['hdr']['max_cll'],1000)
        self.assertEqual(r['hdr']['max_fall'],400)
        self.assertEqual(r['color_tags'],['bt2020','smpte2084','bt2020nc'])
        with self.assertRaises(ValueError):
            render(dict(p,delivery={'preset':'hevc10'}),self.root,self.root/'wrong.mp4')
        with self.assertRaises(ValueError):
            validate(dict(p,effects=[{'op':'grade','gain':1.1}]),self.root)
        with self.assertRaises(ValueError):
            validate(dict(p,width=640),self.root)

    def test_invalid_and_failed_verification(self):
        for spec in ({'preset':'h265-8'},{'preset':'hevc10','typo':1},{'preset':'h264','hdr':'x'}):
            with self.assertRaises(ValueError):
                validate(dict(self.p,delivery=spec),self.root)
        with self.assertRaises(ValueError):
            render(dict(self.p,delivery={'preset':'prores_422_hq'}),self.root,self.root/'wrong.mp4')
        self.assertFalse((self.root/'wrong.mp4').exists())
