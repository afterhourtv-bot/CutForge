"""Local semantic measurements against analytically known clip features."""
import importlib.util
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from cutforge import meaning, media, trust


class Meaning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.path = Path(tmp.name)/'motion.mov'
        cls.no_audio = cls.path.with_name('silent.mov')
        texture = np.random.default_rng(127).integers(20,230,(96,128),dtype=np.uint8)
        frames = [np.roll(texture,4*i,axis=1) for i in range(4)]
        frames += [np.zeros_like(texture)]*4+[texture]
        subprocess.run([media.ffmpeg(),'-v','error','-f','rawvideo','-pixel_format','gray',
                        '-video_size','128x96','-framerate','4','-i','pipe:0','-f','lavfi','-i',
                        'sine=frequency=1000:sample_rate=16000:duration=2.25',
                        '-c:a','pcm_s16le','-c:v','ffv1','-threads','1',str(cls.path)],
                       input=np.stack(frames).tobytes(),check=True)
        subprocess.run([media.ffmpeg(),'-v','error','-i',str(cls.path),'-an','-c:v','copy',
                        str(cls.no_audio)],check=True)

    def test_measured_translation_exposure_clarity_and_partial_second(self):
        report = meaning.measure(self.path)
        json.dumps(report,allow_nan=False)
        self.assertEqual(report,meaning.measure(self.path))
        self.assertEqual(report['words'],[])
        rows = report['seconds']
        self.assertEqual([r['second'] for r in rows],[0,1,2])
        self.assertEqual([r['samples'] for r in rows],[4,4,1])
        moving,black,last = rows
        self.assertEqual(moving['camera_motion'],'right')
        self.assertLess(moving['shake'],.001)
        self.assertGreater(moving['audio_clarity'],.99)
        self.assertGreater(moving['quality'],black['quality'])
        self.assertEqual((black['exposure'],black['focus'],black['faces']),(0.,0.,[]))
        self.assertEqual(last['camera_motion'],'unknown')
        for row in rows:
            for key in ('focus','exposure','shake','quality','audio_clarity'):
                self.assertTrue(0<=row[key]<=1,key)

    def test_missing_audio_and_invalid_request(self):
        row = meaning.measure(self.no_audio)['seconds'][0]
        self.assertFalse(row['audio_present'])
        self.assertEqual(row['audio_clarity'],0.)
        with self.assertRaises(trust.Failure) as error:
            meaning.measure(self.no_audio,speech=True)
        self.assertEqual(error.exception.detail['code'],'NO_AUDIO')
        with self.assertRaises(trust.Failure):
            meaning.measure(self.path,speakers=0)

    @unittest.skipUnless(importlib.util.find_spec('pocketsphinx'),'PocketSphinx unavailable')
    def test_speech_word_timing(self):
        if ' flite ' not in subprocess.check_output([media.ffmpeg(),'-filters'],text=True,stderr=subprocess.DEVNULL):
            self.skipTest('FFmpeg flite unavailable')
        path = self.path.with_name('voice.mov')
        subprocess.run([media.ffmpeg(),'-v','error','-i',str(self.no_audio),'-f','lavfi','-i',
                        'flite=text=go forward ten meters:voice=slt','-c:v','copy','-c:a','pcm_s16le',
                        '-af','apad','-t','2.25',str(path)],check=True)
        result = meaning.measure(path,speech=True)
        self.assertTrue(result['words'])
        self.assertEqual(result['speech']['model'],'pocketsphinx')
        for word in result['words']:
            self.assertTrue(0<=word['start_ms']<word['end_ms']<=2250)
            self.assertEqual(word['speaker'],'S1')

    def test_index_filters_video_assets_and_bounds_final_annotation(self):
        from cutforge import semantic
        doc={'sources':{'v':self.path.name,'dialogue':'extra.wav'}}
        label={'source':'v','begin':'2','end':'9/4','object':'chart'}
        index=semantic.index({'annotations':[label]},doc,self.path.parent)
        self.assertEqual(list(index['index']),['v'])
        doc['settings']={'film_index':index}
        result=semantic.query(None,{'where':{'object':'chart'}},self.path,doc,[])
        self.assertEqual([m['measurement']['second'] for m in result['matches']],[2])
        with self.assertRaises(trust.Failure):
            semantic.index({'annotations':[{**label,'end':'5/2'}]},doc,self.path.parent)
        for bad in ({'has_face':'no'},{'min_quality':1.01},{'camera_motion':'typo'}):
            with self.assertRaises(trust.Failure):
                semantic.query(None,{'where':bad},self.path,doc,[])
