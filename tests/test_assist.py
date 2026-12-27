"""Check the local assistance requests through the same AUI that agents use."""
import importlib.util
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

from cutforge import media,trust
from cutforge.assist import _pcm
from cutforge.commands import execute
from cutforge.source import Source


class Assist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp=TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root=Path(tmp.name)
        formats=subprocess.check_output([media.ffmpeg(),'-hide_banner','-filters'],text=True)
        cls.has_voice=' flite ' in formats
        source='flite=text=go forward ten meters:voice=slt' if cls.has_voice else 'sine=frequency=440'
        subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i',
            'testsrc2=s=96x64:r=12:d=1','-f','lavfi','-i','color=white:s=96x64:r=12:d=1',
            '-f','lavfi','-i',source,'-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0[v]',
            '-map','[v]','-map','2:a:0','-c:v','ffv1','-threads','1','-af','apad',
            '-c:a','pcm_s24le','-ar','48000','-t','2',str(cls.root/'sample.mov')],check=True)
        cls.base=execute(cls.root,dict(command='init',path='sample.mov',out='base.json'))

    def call(self,cmd,**kw):
        return execute(self.root,dict(command=cmd,**kw))

    def apply_and_undo(self,stem,result):
        edited=stem+'.json'
        ops=result['operations']
        self.call('edit',project='base.json',out=edited,operations=ops)
        record=self.call('read',project=edited)
        self.assertEqual(record['operations'],ops)
        if 'settings' in result:
            self.assertEqual(record['project']['assist'][result['settings_key']],result['settings'])
        undo=self.call('undo',project=edited,count=len(ops),out=stem+'-undo.json')
        self.assertEqual(undo['plan_hash'],self.base['plan_hash'])
        return record['project']

    def test_scene_detection(self):
        report=self.base['ingest']
        self.assertIn(12,report['cuts'])
        self.assertEqual(sum(s['duration'] for s in report['shots']),24)
        self.assertEqual([c.get('start',0) for c in self.apply_and_undo('split',report)['layers']],
                         [0]+report['cuts'])

    def test_reviewable_subtitles(self):
        words=[dict(word='Hola',start_ms=0,end_ms=500,speaker='S1'),
               dict(word='Sí',start_ms=580,end_ms=876,speaker='S2')]
        line=self.call('transcribe',path='sample.mov',words=words)
        reply=self.call('subtitles',project='base.json',words=line['words'],out='line.srt')
        self.assertEqual(reply['srt'],(self.root/'line.srt').read_text())
        self.assertIn('00:00:00,580 --> 00:00:00,876\nS2: Sí',reply['srt'])
        p=self.apply_and_undo('captions',reply)
        self.assertEqual(p['layers'][1]['duration'],6)
        self.assertEqual(p['layers'][2]['start'],6)
        self.call('frame',project='captions.json',at=7,out='after.png')
        self.call('frame',project='base.json',at=7,out='before.png')
        self.assertNotEqual(trust.content(self.root/'before.png'),trust.content(self.root/'after.png'))
        with self.assertRaises(trust.Failure) as exc:
            self.call('subtitles',project='base.json',words=words[::-1],out='bad.srt')
        self.assertEqual(exc.exception.detail['operation'],'subtitles')
        self.assertFalse((self.root/'bad.srt').exists())

    def test_reframe(self):
        reply=self.call('reframe',project='base.json',id='v1',width=48,height=64,smoothing=0)
        self.assertEqual(len(reply['centers']),24)
        self.assertAlmostEqual(reply['centers'][-1][0],.5)
        p=self.apply_and_undo('vertical',reply)
        self.assertEqual((p['width'],p['height']),(48,64))
        self.assertEqual(p['layers'][0]['fit'],'cover')
        self.assertGreater(np.ptp([x[1] for x in p['layers'][0]['x']]),.001)
        p['assist'][reply['settings_key']]['smoothing']=99
        with self.assertRaisesRegex(trust.Failure,'provenance hash mismatch'):
            self.call('create',data=p,out='tampered.json')

    def test_unavailable_model(self):
        for name,uid,out in [('isolate','a1','bad.wav'),('upscale','v1','bad')]:
            with self.assertRaises(trust.Failure) as exc:
                self.call(name,project='base.json',id=uid,out=out,model='unsupported')
            detail=exc.exception.detail
            self.assertEqual((detail['operation'],detail['code']),(name,'MODEL_UNAVAILABLE'))
            self.assertFalse((self.root/out).exists())

    @unittest.skipUnless(importlib.util.find_spec('pocketsphinx'),'requires assist extra')
    def test_offline_transcription(self):
        if not self.has_voice:
            self.skipTest('FFmpeg lacks the flite fixture')
        result=self.call('transcribe',path='sample.mov',model='pocketsphinx')
        words=result['words']
        self.assertTrue(words)
        self.assertTrue(all(w['speaker']=='S1' and 0<=w['start_ms']<w['end_ms']<=2000 for w in words))
        self.assertEqual(len(result['model_sha256']),64)
        again=self.call('transcribe',path='sample.mov',model='pocketsphinx',speakers=2)
        self.assertEqual({w['speaker'] for w in again['words']},{'S1','S2'})
        self.assertEqual([w['word'] for w in words],[w['word'] for w in again['words']])

    @unittest.skipUnless(importlib.util.find_spec('pyrnnoise'),'requires assist extra')
    def test_float_rnnoise(self):
        a=self.call('isolate',project='base.json',id='a1',out='clean.wav',model='rnnoise')
        b=self.call('isolate',project='base.json',id='a1',out='other.wav',model='rnnoise')
        self.assertEqual(a['sha256'],b['sha256'])
        src=_pcm(self.root/'sample.mov',48000,2)
        dst=_pcm(self.root/'clean.wav',48000,2)
        self.assertEqual(src.shape,dst.shape)
        self.assertFalse(np.array_equal(src,dst))
        if self.has_voice:
            corr=np.fft.irfft(np.fft.rfft(dst[:,0])*np.fft.rfft(src[:,0]).conj())
            lag=np.argmax(corr)
            self.assertLessEqual(min(lag,len(corr)-lag),3)
            self.assertGreater(a['mean_speech_probability'],0)
        p=self.apply_and_undo('noise',a)
        self.assertEqual(p['assets'][p['audio'][0]['source']],'clean.wav')

    @unittest.skipUnless(importlib.util.find_spec('OpenEXR'),'requires cinema extra')
    def test_superresolution_with_undo(self):
        def scale(out):
            return self.call('upscale',project='base.json',id='v1',out=out,model='internal-2x',seed=19)
        a,b=scale('twice'),scale('again')
        self.assertEqual(a['sha256'],b['sha256'])
        self.assertEqual(a['model_sha256'],b['model_sha256'])
        self.assertLess(a['training_mse'],a['baseline_mse'])
        reader=Source(self.root/'twice',12)
        original=Source(self.root/'sample.mov',12)
        try:
            baseline=cv2.resize(original.get(0),None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
            self.assertEqual((reader.width,reader.height,reader.frames),(192,128,24))
            self.assertGreater(float(np.max(abs(reader.get(0)-baseline))),1e-5)
        finally:
            reader.close()
            original.close()
        p=self.apply_and_undo('enhanced',a)
        self.assertEqual(p['assets'][p['layers'][0]['source']],'twice')
