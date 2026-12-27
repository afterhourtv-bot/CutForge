"""Construct real Structured Storage AAF fixtures, import and render their edits."""
from fractions import Fraction
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from cutforge import aaf, audio, engine, media

try:
    import aaf2
except ImportError:
    aaf2 = None

RATE = "30000/1001"


def fixture(path, *, ambiguous=False, transition=False):
    with aaf2.open(str(path), "w") as f:
        comp = f.create.CompositionMob("Session")
        f.content.mobs.append(comp)
        comp.comments["Editor"] = "offline"
        if ambiguous:
            f.content.mobs.append(f.create.CompositionMob("Ambiguous"))
        source = f.create.SourceMob("Phys")
        f.content.mobs.append(source)
        source_slot = source.create_empty_slot(RATE)
        source_slot.segment.length = 100
        d = f.create.CDCIDescriptor()
        for key, value in dict(ComponentWidth=10, HorizontalSubsampling=2, VerticalSubsampling=1,
                               FrameLayout="FullFrame", VideoLineMap=[0,0], ImageAspectRatio="16/9",
                               StoredWidth=256, StoredHeight=144, SampleRate=RATE, Length=100).items():
            d[key].value = value
        loc = f.create.NetworkLocator()
        loc["URLString"].value = "file:///Old%20Volume/Original%20shot.mov"
        d["Locator"].append(loc)
        source.descriptor = d
        master = f.create.MasterMob("Picture")
        f.content.mobs.append(master)
        picture = master.create_timeline_slot(RATE)
        picture.segment = source.create_source_clip(source_slot.slot_id, start=1, length=90)
        sequence = comp.create_picture_slot(RATE).segment
        sequence.components.append(master.create_source_clip(picture.slot_id,start=2,length=10))
        if transition:
            definition = f.create.OperationDef("0c3bea40-fc05-11d2-8a29-0050040ef7d2","Dissolve")
            definition.media_kind = 'picture'
            definition.number_inputs = 2
            f.dictionary.register_def(definition)
            overlap = f.create.Transition("picture", length=4)
            overlap.cutpoint=1
            overlap["OperationGroup"].value=f.create.OperationGroup(definition, length=4, media_kind="picture")
            sequence.components.append(overlap)
        else:
            sequence.components.append(f.create.Filler("picture",length=2))
        sequence.components.append(master.create_source_clip(picture.slot_id,start=30,length=12))
        sound = master.create_timeline_slot(48000)
        sound.segment = f.create.Filler("sound",length=96000)
        seq = comp.create_sound_slot(48000).segment
        seq.components.append(f.create.Filler("sound",length=27))
        seq.components.append(master.create_source_clip(sound.slot_id,start=91,length=22100))
        tc = comp.create_timeline_slot(RATE)
        tc.segment = f.create.Timecode(30,drop=True,length=24)
        tc.segment.start=1800


@unittest.skipUnless(aaf2, "pyaaf2 required")
class AAF(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.path=self.root / "source.aaf"

    def test_binary_import_relink_and_render(self):
        fixture(self.path)
        original=self.path.read_bytes()
        dest=self.root / "plate.mov"
        subprocess.run([media.ffmpeg(),"-nostdin","-v","error","-f","lavfi","-i",
                        f"testsrc2=s=256x144:r={RATE}:d=2","-f","lavfi","-i",
                        "sine=frequency=711:sample_rate=48000:duration=2","-c:a","pcm_s24le",
                        "-c:v","prores_ks","-profile:v","3","-threads","1",str(dest)],check=True)
        p,losses = aaf.load(self.path,relink={"Picture":dest.name})
        self.assertEqual(original,self.path.read_bytes())
        json.dumps([p,losses],allow_nan=False)
        self.assertEqual(p["timecode"],"00:01:00;02")
        self.assertEqual((p["fps"],p["frames"],p["width"],p["height"]),(RATE,24,256,144))
        self.assertEqual([*p["assets"].values()],["plate.mov"])
        self.assertEqual([(t["start"],t["duration"],t["in"]) for t in p["layers"]],
                         [(0,10,3),(12,12,31)])
        self.assertEqual(audio.sample_span(p["audio"][0],Fraction(RATE)),(27,22127,91))
        self.assertTrue(all({"location","feature","reason"} <= item.keys() for item in losses))
        self.assertIn("comment",[item["feature"] for item in losses])
        self.assertIn("locator",[item["feature"] for item in losses])
        with engine.Timeline(p,self.root) as timeline:
            self.assertGreater(timeline.get(2).max(),.5)
            self.assertEqual(timeline.get(10).max(),0)
        report=engine.render(p,self.root,self.root/"out.mov")
        self.assertEqual(report["frames"],24)
        self.assertEqual(report["mix"]["track_meters"]["a1"]["samples"],22100)

    def test_transition_loss_at_cutpoint(self):
        fixture(self.path,transition=True)
        p,losses=aaf.load(self.path,relink={"Original shot.mov":"relink.mov"})
        self.assertEqual([(t["start"],t["duration"],t["in"]) for t in p["layers"]],
                         [(0,7,3),(7,11,32)])
        self.assertEqual(p["assets"]["aaf1"],"relink.mov")
        issue=next(item for item in losses if item["feature"]=="transition")
        self.assertEqual((issue["duration"],issue["cutpoint"],issue["name"]),(4,1,"Dissolve"))
        self.assertEqual(p["frames"],18)

    def test_ambiguous_unsafe_and_invalid(self):
        fixture(self.path,ambiguous=True)
        with self.assertRaisesRegex(ValueError,"ambiguous"):
            aaf.load(self.path)
        with self.assertRaisesRegex(ValueError,"project-relative"):
            aaf.load(self.path,relink={"Picture":"../outside.mov"})
        self.path.write_bytes(b'{"pretending":"AAF"}')
        with self.assertRaisesRegex(ValueError,"binary AAF"):
            aaf.load(self.path)
