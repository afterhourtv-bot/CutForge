"""Regression fixture with real codecs. Node runs the container logic without a browser."""
import base64
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cutforge.media import ffmpeg, ffprobe


def call(*args):
    return subprocess.check_output([str(x) for x in args])


def packets(path):
    return json.loads(call(ffprobe(), "-v", "error", "-show_packets", "-show_entries",
                           "packet=pts_time,size,pos,flags", "-of", "json", path))["packets"]


def ogg_packets(path):
    data = path.read_bytes()
    i, acc, result = 0, b"", []
    while i < len(data):
        assert data[i:i+4] == b"OggS"
        n = data[i+26]
        sizes = data[i+27:i+27+n]
        i += 27 + n
        for size in sizes:
            acc += data[i:i+size]
            i += size
            if size < 255:
                result.append(acc)
                acc = b""
    return result[2:]  # OpusHead and OpusTags


@unittest.skipUnless(shutil.which("node"), "Node unavailable")
class NativeContainers(unittest.TestCase):
    def test_sample_order_and_webm_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mp4, ivf, ogg, webm = (root / n for n in ("in.mp4", "v.ivf", "a.ogg", "out.webm"))
            call(ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x96:r=24:d=2",
                 "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=2",
                 "-c:v", "libx264", "-g", "24", "-bf", "3", "-c:a", "aac", mp4)
            call(ffmpeg(), "-v", "error", "-i", mp4, "-an", "-c:v", "libvpx",
                 "-deadline", "realtime", "-g", "24", ivf)
            call(ffmpeg(), "-v", "error", "-i", mp4, "-t", "2", "-vn",
                 "-ac", "2", "-c:a", "libopus", ogg)
            raw = ivf.read_bytes()
            chunks = []
            for i, packet in enumerate(packets(ivf)):
                pos, size = int(packet["pos"]), int(packet["size"])
                data = raw[pos+12:pos+12+size]
                chunks.append(dict(track=1, ms=round(1000*i/24), key="K" in packet["flags"],
                                   data=base64.b64encode(data).decode()))
            for i, payload in enumerate(ogg_packets(ogg)):
                chunks.append(dict(track=2, ms=20*i, key=True, data=base64.b64encode(payload).decode()))
            chunks[-1]["padding"] = 13500000
            (root / "packets.json").write_text(json.dumps(chunks))
            module = Path(__file__).resolve().parents[1] / "extension" / "native-codec.js"
            script = """
import fs from 'fs';
import {Blob} from 'buffer';
import assert from 'assert';
globalThis.Blob = Blob;
let source = fs.readFileSync(process.argv[1], 'utf8');
source += '\\nexport {cfReadMp4,cfWebm};';
const {cfReadMp4, cfWebm, openClip, joinClips} = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const buf = fs.readFileSync('in.mp4');
const file = new Blob([buf]);
const info = cfReadMp4(await file.arrayBuffer());
assert.strictEqual(info.config.codec.slice(0, 5), 'avc1.');
assert.deepStrictEqual([info.width, info.height, info.fps, info.order.length, info.hasAudio], [160,96,24,48,true]);
assert.throws(() => cfReadMp4(new Uint8Array(16).buffer));
globalThis.VideoDecoder = {isConfigSupported: async () => ({supported:true})};
const a = await openClip(file);
const b = joinClips([a, a]);
assert.strictEqual(b.frames, 96);
await assert.rejects(b.frame(96));
b.close(); a.close();
await assert.rejects(a.frame(0));
const packets = JSON.parse(fs.readFileSync('packets.json'));
packets.forEach(p => p.data = Buffer.from(p.data,'base64'));
const blob = cfWebm(packets, 160, 96, 24, 2000, 96000);
fs.writeFileSync('out.webm', Buffer.from(await blob.arrayBuffer()));
console.log(JSON.stringify(info.samples.map(s=>[s.offset, s.size, s.us, s.key])));
"""
            actual = json.loads(subprocess.check_output(
                ["node", "--input-type=module", "-e", script, str(module)], cwd=root))
            reference = json.loads(call(ffprobe(), "-v", "error", "-select_streams", "v",
                                        "-show_packets", "-show_entries",
                                        "packet=pts_time,size,pos,flags", "-of", "json", mp4))["packets"]
            expected = [[int(p["pos"]), int(p["size"]), round(float(p["pts_time"])*1e6),
                         "K" in p["flags"]] for p in reference]
            self.assertEqual(actual, expected)
            def decode(path, stream):
                fmt = "rawvideo" if stream == "v" else "s16le"
                return call(ffmpeg(), "-v", "error", "-i", path, "-map", "0:" + stream, "-f", fmt, "-")
            self.assertEqual(decode(ivf, "v"), decode(webm, "v"))
            self.assertEqual(len(decode(webm, "a")), 96000 * 4)
            self.assertEqual(decode(ogg, "a"), decode(webm, "a"))

    def test_hevc_rotation_and_mesh_projection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            if "libx265" not in call(ffmpeg(), "-v", "error", "-encoders").decode():
                self.skipTest("HEVC test encoder unavailable")
            clip = root / "in.mov"
            call(ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x96:r=24:d=0.3",
                 "-c:v", "libx265", "-x265-params", "pools=1:frame-threads=1:log-level=error",
                 "-tag:v", "hvc1", clip)
            call(ffmpeg(), "-v", "error", "-display_rotation:v:0", "90", "-i", clip,
                 "-c", "copy", root / "rotated.mov")
            modules = Path(__file__).resolve().parents[1] / "extension"
            script = """
import fs from 'fs';
import assert from 'assert';
import {Blob} from 'buffer';
const load = (name, extra='') => import('data:text/javascript;base64,' +
  Buffer.from(fs.readFileSync(process.argv[1]+'/'+name, 'utf8') + extra).toString('base64'));
const {cfReadMp4} = await load('native-codec.js','\\nexport {cfReadMp4}');
const info = cfReadMp4(await new Blob([fs.readFileSync('rotated.mov')]).arrayBuffer());
assert.match(info.config.codec, /^hvc1[.]1[.]6[.]L/);
assert.strictEqual(info.angle % 2, 1);
const {draw3d, cfMesh} = await load('native-space.js','\\nexport {cfMesh}');
assert.deepStrictEqual(['orb','ring','prism'].map(shape=>cfMesh(shape).length), [320,576,42]);
function capture(shape,progress,wire=false) {
  const points = [];
  let fills=0, strokes=0, depth=0;
  const ctx = {
    canvas:{width:480,height:270},save(){depth++},restore(){depth--},
    beginPath(){},closePath(){},stroke(){strokes++},fill(){fills++},
    moveTo(x,y){points.push(x,y)},lineTo(x,y){points.push(x,y)}
  };
  draw3d(ctx,{shape,wire},progress);
  assert.strictEqual(depth,0); assert(points.every(Number.isFinite)); assert(strokes>3);
  assert.strictEqual(fills,wire ? 0 : strokes);
  return points;
}
for (const shape of ['prism','orb','ring']) {
  assert.notDeepStrictEqual(capture(shape,0), capture(shape,.16));
  assert.deepStrictEqual(capture(shape,.29), capture(shape,.29,true));
}
"""
            call("node", "--input-type=module", "-e", "process.chdir(process.argv[2]);" + script,
                 modules, root)
