"""FCPXML edits, timing loss accounting and offline relinks."""
from fractions import Fraction
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from cutforge import audio, engine, fcpxml, media


class FinalCutXML(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/'edit.fcpxml'

    def write(self,story, *, duration='1s', frame='1/24s', origin='0s', fmt='NDF'):
        self.path.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.11">
 <resources>
  <format id="r1" width="160" height="96" frameDuration="{frame}"/>
  <asset id="r2" format="r1" name="Shot" hasVideo="1" hasAudio="1" start="10s" duration="2s">
   <media-rep kind="original-media" src="file:///Volumes/Original/Movie%20A.mov"/>
  </asset>
 </resources>
 <library><event><project><sequence format="r1" duration="{duration}" tcStart="{origin}" tcFormat="{fmt}">
  <spine>{story}</spine>
 </sequence></project></event></library>
</fcpxml>''')

    def test_real_export_marker_origin_and_trim(self):
        src=self.root/'Movie A.mov'
        subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i','testsrc2=s=160x96:r=24:d=2',
                        '-f','lavfi','-i','sine=sample_rate=48000:duration=2',
                        '-c:v','libx264','-c:a','pcm_s16le',str(src)],check=True)
        self.write('''<gap offset="3600s" duration="1/4s"/>
          <asset-clip ref="r2" offset="14401/4s" start="21/2s" duration="3/4s">
            <marker start="11s" value="Cue" note="Watch" duration="1/24s"/>
            <adjust-conform type="fill"/>
            <filter-video ref="fx"><param name="opacity" value="0.5"/></filter-video>
          </asset-clip>''',origin='3600s')
        p,loss=fcpxml.load(self.path)
        self.assertEqual(p['timecode'],'01:00:00:00')
        self.assertEqual(p['assets'],{'r2':'Movie A.mov'})
        clip=p['layers'][0]
        self.assertEqual((clip['start'],clip['duration'],clip['in'],clip['fit']),(6,18,12,'cover'))
        marker=clip['xmp']['xmpDM:markers'][0]
        self.assertEqual((marker['xmpDM:startTime'],marker['xmpDM:comment']),(12,'Watch'))
        self.assertEqual([i['feature'] for i in loss],['src','filter-video','param'])
        for item in loss:
            self.assertTrue(item['location'].startswith('/fcpxml/'))
            self.assertTrue(item['reason'])
        self.assertEqual(audio.sample_span(p['audio'][0],Fraction(24)),(12000,48000,24000))
        out=self.root/'cut.mov'
        r=engine.render(p,self.root,out)
        self.assertFalse(r['audio_check']['silent'])
        self.assertEqual(r['frames'],24)
        self.assertEqual(int(media.probe(out,count=True)['streams'][0]['nb_read_frames']),24)
        self.assertEqual(engine.frame(p,self.root,0).max(),0)
        self.assertGreater(engine.frame(p,self.root,6).max(),100)

    def test_fractional_drop_clock_split_audio_and_relink(self):
        self.write('''<asset-clip ref="r2" offset="3003/50s" start="10s" duration="1001/1000s"
            srcEnable="video"><audio ref="r2" offset="480001/48000s" lane="-1"
            start="480002/48000s" duration="1/2s"/></asset-clip>''',
            origin='3003/50s',duration='1001/1000s',frame='1001/30000s',fmt='DF')
        p,loss=fcpxml.load(self.path,relink={'r2':'local/camera.mp4'})
        self.assertEqual(p['assets']['r2'],'local/camera.mp4')
        self.assertEqual(p['timecode'],'00:01:00;02')
        self.assertEqual(p['fps'],'30000/1001')
        self.assertEqual(p['frames'],30)
        self.assertEqual(audio.sample_span(p['audio'][0],Fraction(p['fps'])),(1,24001,2))
        self.assertTrue(any(x['feature']=='lane' for x in loss))
        self.assertEqual(fcpxml.load(self.path,relink={'Movie A.mov':'local/camera.mp4'}),(p,loss))

    def test_unsupported_offline_and_bad_document(self):
        self.write('''<asset-clip ref="r2" start="10s" duration="1/2s">
           <timeMap><timept time="0s" value="1s"/></timeMap>
        </asset-clip><transition duration="1/4s"/><title duration="1/2s"/>''')
        p,loss=fcpxml.load(self.path,rate='30')
        self.assertEqual(p['frames'],30)
        self.assertTrue({'timeMap','timept','transition','title','frameDuration'} <= {e['feature'] for e in loss})
        for bad in ('../escape.mov','https://example.com/not-local','/private/input.mov','C:\\source.mov'):
            with self.assertRaises(ValueError):
                fcpxml.load(self.path,relink={'r2':bad})
        for doc in ('<bad/>','<fcpxml>','<!DOCTYPE fcpxml SYSTEM "file:///test"><fcpxml/>',
                    '<!DOCTYPE fcpxml [<!ENTITY e "value">]><fcpxml>&e;</fcpxml>'):
            self.path.write_text(doc)
            with self.assertRaises(ValueError):
                fcpxml.load(self.path)
