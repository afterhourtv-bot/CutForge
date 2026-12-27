"""Verify media checksums, clock preservation and operation-log proxy toggles."""
import copy
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from PIL import Image

from cutforge import engine, media, proxies
from cutforge.commands import execute
from cutforge.trust import Failure


class TestProxies(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)/'movie'
        self.root.mkdir()
        self.pic = self.root/'plate.png'
        Image.new('RGBA',(97, 63),(250,100,50,128)).save(self.pic)
        self.p = {'version':1,'fps':'24000/1001','width':160,'height':96,'frames':3,
                  'assets':{'pic':'plate.png'},'layers':[
                      dict(id='picture',source='pic',duration=3,fit='native')]}

    def test_still_all_ratios_readback_render_undo(self):
        for d in (2,4,8,16):
            row = proxies.create(self.p,self.root,d)['pic']
            proxy = self.root/row['path']
            self.assertFalse(Path(row['path']).is_absolute())
            self.assertEqual(row['divisor'],d)
            with Image.open(proxy) as img:
                self.assertEqual(img.size,(round(97/d),round(63/d)) if d != 2 else (49,32))
            active = dict(self.p, proxies={'pic':row},proxy_mode=True)
            expected = engine.frame(self.p,self.root,0)
            pixels = engine.frame(active,self.root,0)
            np.testing.assert_allclose(pixels,expected,rtol=0,atol=1)
        def call(command, **kwargs):
            return execute(self.root,{'command':command,**kwargs})
        call('create',data=self.p,out='v1.json')
        command = call('proxies',project='v1.json',divisor=8)
        call('edit',project='v1.json',operations=command['operations'],out='v2.json')
        loaded=call('read',project='v2.json')['project']
        self.assertTrue(loaded['proxy_mode'])
        self.assertEqual(loaded['proxies'],command['proxies'])
        rendered = call('render',project='v2.json',out='small.mp4')
        self.assertTrue(rendered['media_usage'][0]['proxy'])
        manifest = json.loads((self.root/rendered['manifest']).read_text())
        self.assertEqual(manifest['export']['media_usage'],rendered['media_usage'])
        call('undo',project='v2.json',out='v3.json')
        self.assertEqual(call('read',project='v3.json')['project'],self.p)
        self.assertFalse(call('render',project='v3.json',out='full.mp4')['media_usage'][0]['proxy'])

    def test_nested_clock_original_audio_portability(self):
        src = self.root/'camera.mp4'
        subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i',
                        'testsrc2=s=160x96:r=30000/1001:d=0.5','-f','lavfi','-i',
                        'sine=frequency=997:sample_rate=48000:duration=0.5','-c:v','libx264',
                        '-colorspace','bt709','-c:a','aac',str(src)],check=True)
        data = dict(self.p, fps='30000/1001',frames=15,assets={'camera':src.name},layers=[
            dict(id='seq',duration=15,comp=dict(frames=15,
                layers=[dict(id='shot',source='camera',duration=15)],
                audio=[dict(id='sound',source='camera',duration=15)]))])
        mapping = proxies.create(data,self.root,4)
        self.assertEqual(proxies.create(data,self.root,4),mapping)
        active = dict(data, proxies=mapping,proxy_mode=True)
        before = copy.deepcopy(active)
        moved = self.root.parent/'relocated'
        shutil.copytree(self.root,moved)
        project, usage = proxies.resolve(active,moved)
        self.assertEqual(active,before)
        self.assertEqual([(u['id'],u['proxy']) for u in usage],[('seq/shot',True),('seq/sound',False)])
        self.assertEqual(project['assets'][usage[1]['resolved_source']],src.name)
        video = moved/project['assets'][usage[0]['resolved_source']]
        streams = media.probe(video,count=True)['streams']
        self.assertEqual(len(streams),1)
        self.assertEqual(streams[0]['codec_name'],'ffv1')
        self.assertEqual((streams[0]['width'],streams[0]['height']),(40,24))
        self.assertEqual(Fraction(streams[0]['avg_frame_rate']),Fraction(30000,1001))
        self.assertEqual(int(streams[0]['nb_read_frames']),15)
        rendered = engine.render(active,moved,moved/'proxy-edit.mov')
        self.assertEqual(rendered['media_usage'],usage)
        self.assertEqual(rendered['frames'],15)
        self.assertFalse(rendered['audio_check']['silent'])

    def test_reject_corrupt_stale_and_unsafe(self):
        for divisor in ('2',True,0,1,3,32):
            with self.assertRaises(Failure):
                proxies.create(self.p,self.root,divisor)
        with self.assertRaises(Failure):
            proxies.resolve(dict(self.p, proxy_mode=True),self.root)
        rows = proxies.create(self.p,self.root,4)
        active = dict(self.p, proxies=rows, proxy_mode=True)
        original = self.pic.read_bytes()
        self.pic.write_bytes(original+b'changed')
        with self.assertRaises(Failure) as err:
            proxies.resolve(active,self.root)
        self.assertEqual(err.exception.detail['code'],'PROXY_STALE')
        self.pic.write_bytes(original)
        (self.root/rows['pic']['path']).write_bytes(b'bad bytes')
        with self.assertRaises(Failure) as err:
            proxies.resolve(active,self.root)
        self.assertEqual(err.exception.detail['code'],'PROXY_CORRUPT')
        self.assertEqual(proxies.resolve(dict(active,proxy_mode=False),self.root)[0],self.p)
        rows['pic']['path']='../escape.png'
        with self.assertRaises(ValueError):
            proxies.resolve(active,self.root)

    def test_numbered_png(self):
        folder = self.root/'sequence'
        folder.mkdir()
        for frame in range(3):
            Image.new('RGBA',(160,96),(frame*60,0,0,255)).save(folder/f'{frame:06d}.png')
        p = dict(self.p,assets={'pic':'sequence'})
        active = dict(p,proxies=proxies.create(p,self.root,16),proxy_mode=True)
        for i in range(3):
            np.testing.assert_allclose(engine.frame(active,self.root,i),
                                       engine.frame(p,self.root,i),rtol=0,atol=1)
