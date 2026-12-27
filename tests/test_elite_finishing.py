"""Measurement checks on rendered 48k masters, including explicit dialogue gates."""
import json
import math
from pathlib import Path
import tempfile
import unittest
import wave

import numpy as np

from cutforge import audio, film, seeds

RATE=audio.RATE


class PrintEffects(unittest.TestCase):
    def test_print_response_and_gate_repeatability(self):
        rgb=np.full((64,128,3),.18,dtype=np.float32)
        rgb[:,32:48]=3.
        rgb[:,48:64]=6.
        printed=film.apply_film(rgb,"print_stock",{},0,0,True)
        self.assertAlmostEqual(float(printed[0,0,0]),.18,places=6)
        self.assertGreater(float(printed[0,55,0]),float(printed[0,35,0]))
        self.assertLess(float(printed[0,55,0]),1.11)
        self.assertEqual(seeds.normalize({"effects":[{"op":"gate_weave"}]})["effects"][0]["seed"],0)
        def frame(t,seed=101):
            return film.apply_film(rgb,"gate_weave",{"seed":seed,"horizontal_px":3.},t,1,True)
        start=frame(8)
        self.assertFalse(np.array_equal(start,frame(20)))
        self.assertFalse(np.array_equal(start,frame(8,102)))
        np.testing.assert_array_equal(start,frame(8))


class Programme(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.assets={"s":self.root/"calibration.wav"}
        t=np.arange(2*RATE)/RATE
        self.data=np.rint(3000*np.sin(2*np.pi*1000*t)).astype("<i2")
        self.source(self.data)
        self.track=dict(id="t",source="s",duration=48)

    def source(self,data):
        with wave.open(str(self.assets["s"]),"wb") as w:
            w.setparams((2,2,RATE,0,"NONE",""))
            w.writeframes(np.repeat(data,2).tobytes())

    def test_targets_with_independent_decode(self):
        for preset,target,tolerance in [("broadcast",-23,1),("atsc",-24,2),
                                        ("streaming",-14,1),("podcasts",-16,1)]:
            with self.subTest(preset=preset):
                path=self.root/(preset+".wav")
                mix=audio.render_audio([self.track],self.assets,24,48,{"preset":preset},path)
                checked=audio.measure_audio(path,mix)
                self.assertEqual(checked["tolerance_lu"],tolerance)
                self.assertEqual(checked["peak_db"],-1.)
                self.assertTrue(checked["target_met"])
                self.assertAlmostEqual(checked["integrated_lufs"],target,delta=.1)
                self.assertLessEqual(checked["true_peak_db"],-1)
                self.assertFalse(audio.measure_audio(path,dict(mix,target_lufs=target+3))["target_met"])
                json.dumps(checked,allow_nan=False)

    def test_dialogue_only_target_with_full_programme_peak(self):
        # Two segments at different levels. Only the quiet first second is dialogue.
        self.data[RATE:]*=3
        self.source(self.data)
        path=self.root/"gated.wav"
        mix=audio.render_audio([self.track],self.assets,24,48,
                               {"preset":"netflix","dialogue_intervals":[[0,RATE]]},path)
        checked=audio.measure_audio(path,mix)
        self.assertTrue(checked["target_met"])
        self.assertEqual(checked["peak_db"],-2.)
        self.assertEqual(checked["tolerance_lu"],2.)
        self.assertFalse(checked["dialogue_gate"]["certified"])
        self.assertAlmostEqual(checked["integrated_lufs"],-27,delta=.1)
        self.assertGreater(checked["programme_integrated_lufs"],-22.)
        self.assertGreater(checked["true_peak_db"],-20.)
        self.assertEqual(checked["dialogue_gate"]["samples"],RATE)
        tracks=[dict(self.track,duration=24,role="dialogue"),
                dict(self.track,id="s2",start=24,duration=24,**{"in":24})]
        role=audio.render_audio(tracks,self.assets,24,48,{"preset":"netflix"},self.root/"role.wav")
        self.assertEqual(role["dialogue_gate"]["intervals"],[[0,RATE]])
        self.assertEqual(role["integrated_lufs"],mix["integrated_lufs"])
        with self.assertRaisesRegex(ValueError,"dialogue"):
            audio.validate_audio([self.track],self.assets,24,48,{"preset":"netflix"})

    def test_oversampled_float_overload_and_short_programme(self):
        src=self.root/"raw.f32"
        np.full((2000,2),1.5,"<f4").tofile(src)
        lufs,peak=audio._measure(src,raw=True)
        self.assertIsNone(lufs)
        self.assertAlmostEqual(peak,20*math.log10(1.5),places=5)
