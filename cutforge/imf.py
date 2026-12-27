"""Single-segment SMPTE ST 2067-21:2016 Application 2E, SDR picture + stereo PCM.

The external tools are local host dependencies, never command text from a plan.
See docs/imf.md for the pinned, independently tested authoring toolchain.
"""
from base64 import b64encode
from hashlib import sha1, sha256
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory
from uuid import UUID, uuid5, NAMESPACE_URL
import wave
from xml.dom import minidom
from xml.etree import ElementTree as ET

from . import audio, delivery, feedback, media, trust
from .trust import Failure

_APP = 'http://www.smpte-ra.org/schemas/2067-21/2016'
_CPL = 'http://www.smpte-ra.org/schemas/2067-3/2016'
_PKL = 'http://www.smpte-ra.org/schemas/2067-2/2016/PKL'
_AM = 'http://www.smpte-ra.org/schemas/429-9/2007/AM'
_SHA1 = 'http://www.w3.org/2000/09/xmldsig#sha1'
_EPOCH = '2000-01-01T00:00:00Z'
_COLORS = dict(color_space='bt709', color_transfer='bt709', color_primaries='bt709', color_range='tv')
_VIDEO = dict(codec_name='jpeg2000', width=1920, height=1080, pix_fmt='yuv422p10le',
              avg_frame_rate='24/1', **_COLORS)
_AUDIO = dict(codec_name='pcm_s24le', channels=2, sample_rate='48000', bits_per_sample=24)

# Use Photon's generated RegXML descriptions, and run its independent package
# analyzer after canonicalization. IMPAnalyzer.main logs errors but exits zero.
_BRIDGE = """
import java.nio.file.*;
import java.util.*;
import com.netflix.imflibrary.writerTools.IMPAssembler;
import com.netflix.imflibrary.writerTools.IMPAssembler.*;
import com.netflix.imflibrary.st2067_2.Composition;
import com.netflix.imflibrary.app.IMPAnalyzer;

class CutForgeIMF {
    static Track track(Path file, String type) {
        return new Track(List.of(new EssenceTrackEntry(file,null,null,null,null,null)),type);
    }
    public static void main(String[] args) throws Exception {
        Path dir = Path.of(args[1]).toAbsolutePath();
        if (args[0].equals("author")) {
            var video = track(dir.resolve("video.mxf"), "MainImageSequence");
            var audio = track(dir.resolve("audio.mxf"), "MainAudioSequence");
            var tl = new SimpleTimeline(List.of(video,audio),List.of(),new Composition.EditRate(24L,1L));
            var report = new IMPAssembler().assembleIMFFromFiles(tl,dir,false);
            if (!report.getErrors().isEmpty()) throw new Exception(report.getErrors().toString());
        } else {
            var files = IMPAnalyzer.analyzeDelivery(dir);
            if (files.size() < 5) throw new Exception("Incomplete package analysis");
            for (var result: files.entrySet()) {
                if (!result.getValue().isEmpty())
                    throw new Exception(result.getKey() + " " + result.getValue());
                System.out.println("CHECKED " + result.getKey());
            }
        }
        System.out.println("PASSED");
    }
}
"""


def _require(test, message):
    if not test:
        raise Failure('IMF_VERIFICATION', 'imf_verify', message)


def _tool(name):
    exe = shutil.which(name)
    if not exe:
        raise Failure('IMF_DEPENDENCY', 'imf', f'Install {name} as described in docs/imf.md', tool=name)
    return str(Path(exe).resolve())


def _classpath():
    cp = os.environ.get('CUTFORGE_PHOTON_CLASSPATH', '')
    if not cp or not all(Path(p).is_absolute() for p in cp.split(os.pathsep)):
        raise Failure('IMF_DEPENDENCY', 'imf', 'Set CUTFORGE_PHOTON_CLASSPATH to the local Photon 5.0.1 jars')
    return cp


def _run(op, args, timeout=900):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Failure('IMF_TOOL_FAILURE', op, exc) from exc
    if result.returncode:
        message = (result.stderr or result.stdout).decode(errors='replace')[-1800:]
        missing = any(k in message for k in ('NoClassDefFoundError', 'does not exist', 'cannot find symbol'))
        raise Failure('IMF_DEPENDENCY' if missing else 'IMF_TOOL_FAILURE', op, message,
                      tool=Path(args[0]).name, exit_code=result.returncode)
    return result.stdout.decode(errors='replace')


def _photon(folder, mode):
    with TemporaryDirectory() as tmp:
        src = Path(tmp)/'CutForgeIMF.java'
        src.write_text(_BRIDGE, encoding='utf-8')
        out = _run('imf_'+mode, [_tool('java'), '-Dorg.slf4j.simpleLogger.defaultLogLevel=error',
                                  '-Djavax.xml.accessExternalDTD=', '-cp', _classpath(),
                                  str(src), mode, str(folder.resolve())], timeout=3600)
    _require(out.rstrip().endswith('PASSED'), 'No positive Photon result')
    return sorted(x[8:] for x in out.splitlines() if x.startswith('CHECKED '))


def validate(tl):
    spec = tl.p.get('delivery', {})
    if (spec != {'preset': 'imf'} or (tl.w, tl.h, tl.fps) != (1920, 1080, 24)
            or (tl.management.active and tl.management.view != 'rec709')):
        raise Failure('IMF_PROFILE', 'imf', 'Use 1920x1080 at 24/1, Rec.709 SDR, delivery.preset=imf')
    try:
        delivery._reject_unmanaged(tl, spec)
    except ValueError as exc:
        raise Failure('IMF_PROFILE', 'imf', exc) from exc


def _klv_sets(file):
    """Bounded local metadata sets only. Skip all essence and filler KLVs."""
    length = os.fstat(file.fileno()).st_size
    pos = 0
    while pos < length:
        file.seek(pos)
        header = file.read(17)
        _require(len(header) == 17 and header.startswith(bytes.fromhex('060e2b34')), 'Malformed MXF KLV')
        size = header[-1]
        if size >= 128:
            octets = size-128
            _require(1 <= octets <= 8, 'Unsupported MXF BER size')
            size = int.from_bytes(file.read(octets), 'big')
        start = file.tell()
        pos = start+size
        _require(pos <= length, 'Truncated MXF KLV')
        if header[4:6] == b'\x02\x53':
            _require(size <= 16*1024*1024, 'MXF local set exceeds profile bound')
            yield start, header[14], file.read(size)


def _tags(data):
    i = 0
    while i < len(data):
        _require(i+4 <= len(data), 'Truncated MXF metadata field')
        tag, length = struct.unpack_from('>HH', data, i)
        i += 4
        _require(i+length <= len(data), 'Truncated MXF metadata value')
        yield tag, i, data[i:i+length]
        i += length


def _canonical_mxf(path, track_id):
    """Replace AS-02 wrapper session UUIDs and timestamps, keeping all references.

    No picture or audio samples are edited. AS-02 wraps one material and one
    source package. Its content-storage reference array is unordered.
    """
    ids = {}
    with path.open('r+b') as f:
        for pos, kind, data in _klv_sets(f):
            for tag, i, raw in _tags(data):
                if tag == 0x4401 and kind == 0x36:
                    raw = raw[-16:]  # Material package UMID material number
                elif not (tag in (0x3c0a, 0x3c09) or (kind in (0x6b, 0x6c) and tag == 0xfffd)):
                    continue
                _require(len(raw) == 16, 'Unexpected UUID width in AS-02 package')
                if raw not in ids:
                    ids[raw] = uuid5(track_id, f'metadata/{len(ids)}').bytes
        for pos, kind, data in _klv_sets(f):
            block = bytearray(data)
            for tag, i, raw in _tags(data):
                if tag in (0x3b02, 0x3c06, 0x4404, 0x4405) and len(raw) == 8:
                    raw = bytes.fromhex('07d0010100000000')
                elif len(raw) == 16:
                    raw = ids.get(raw, raw)
                elif tag == 0x4401 and kind == 0x36:
                    raw = raw[:16]+ids[raw[16:]]
                elif tag in (0x1901, 0x1902, 0x3b06, 0x4403, 0x1001, 0xffff) and len(raw) >= 24:
                    _require(int.from_bytes(raw[4:8], 'big') == 16 and len(raw)%16 == 8,
                             'Unexpected AS-02 reference array')
                    refs = [ids[raw[j:j+16]] for j in range(8, len(raw), 16)]
                    raw = raw[:8]+b''.join(sorted(refs) if tag == 0x1901 else refs)
                block[i:i+len(raw)] = raw
            f.seek(pos)
            f.write(block)


def _digest(path):
    # ST 2067-2:2016 PKL and the CPL use XMLDSig SHA-1. Keep a separate
    # SHA-256 digest for CutForge's render receipts and reproducibility checks.
    a, b = sha1(usedforsecurity=False), sha256()
    with path.open('rb') as f:
        while data := f.read(1024*1024):
            a.update(data)
            b.update(data)
    return b64encode(a.digest()).decode(), b.hexdigest()


def _author_xml(folder, seed):
    _photon(folder, 'author')
    old_cpl, = folder.glob('CPL-*.xml')
    old_pkl, = folder.glob('PKL-*.xml')
    # Retain RegXML namespace bindings and order. These are trusted local
    # compiler outputs. External documents go through _read_xml instead.
    doc = minidom.parse(str(old_cpl))
    def put(node, value):
        node.firstChild.data = value
    def uid(name):
        return uuid5(seed, name).urn
    for key, text in (('Issuer', 'CutForge'), ('ContentTitle', 'CutForge'), ('IssueDate', _EPOCH)):
        put(doc.getElementsByTagName(key)[0], text)
    descriptors = doc.getElementsByTagName('EssenceDescriptorList')[0]
    sorted_nodes = sorted(doc.getElementsByTagName('EssenceDescriptor'),
                          key=lambda el: el.getElementsByTagNameNS('*', 'InstanceID')[0].firstChild.data)
    for node in sorted_nodes:
        descriptors.appendChild(node)
    mapping = {}
    for key in ('Id', 'TrackId'):
        for i, node in enumerate(doc.getElementsByTagName(key)):
            mapping[node.firstChild.data] = uid(f'cpl/{key}/{i}')
            put(node, uid(f'cpl/{key}/{i}'))
    for node in doc.getElementsByTagName('SourceEncoding'):
        put(node, mapping[node.firstChild.data])
    cpl_id = uid('cpl/Id/0')
    pkl_id = uid('pkl')
    cpl = folder/('CPL-'+str(UUID(cpl_id))+'.xml')
    pkl = folder/('PKL-'+str(UUID(pkl_id))+'.xml')
    old_cpl.unlink()
    old_pkl.unlink()
    cpl.write_bytes(doc.toxml(encoding='UTF-8'))
    assets = {cpl_id: cpl}
    for node in doc.getElementsByTagName('TrackFileId'):
        media_id = node.firstChild.data
        sequence = node.parentNode.parentNode.parentNode.localName
        assets[media_id] = folder/('video.mxf' if sequence == 'MainImageSequence' else 'audio.mxf')
    def add(parent, key, text):
        ET.SubElement(parent, key).text = str(text)
    def write(path, tree):
        ET.indent(tree)
        ET.ElementTree(tree).write(path, encoding='UTF-8', xml_declaration=True)
    pk = ET.Element('PackingList', xmlns=_PKL)
    for k, v in [('Id', pkl_id), ('IssueDate', _EPOCH), ('Issuer', 'CutForge'), ('Creator', 'CutForge')]:
        add(pk, k, v)
    entries = ET.SubElement(pk, 'AssetList')
    for key, asset in assets.items():
        el = ET.SubElement(entries, 'Asset')
        add(el, 'Id', key)
        add(el, 'Hash', _digest(asset)[0])
        add(el, 'Size', asset.stat().st_size)
        add(el, 'Type', 'text/xml' if asset == cpl else 'application/mxf')
        add(el, 'OriginalFileName', asset.name)
        ET.SubElement(el, 'HashAlgorithm', Algorithm=_SHA1)
    write(pkl, pk)
    assets[pkl_id] = pkl
    am = ET.Element('AssetMap', xmlns=_AM)
    for k, v in [('Id', uid('assetmap')), ('Creator', 'CutForge'), ('VolumeCount', '1'),
                 ('IssueDate', _EPOCH), ('Issuer', 'CutForge')]:
        add(am, k, v)
    entries = ET.SubElement(am, 'AssetList')
    for key, asset in assets.items():
        el = ET.SubElement(entries, 'Asset')
        add(el, 'Id', key)
        add(el, 'PackingList', 'true' if asset == pkl else 'false')
        chunk = ET.SubElement(ET.SubElement(el, 'ChunkList'), 'Chunk')
        for k, v in [('Path', asset.name), ('VolumeIndex', 1), ('Offset', 0), ('Length', asset.stat().st_size)]:
            add(chunk, k, v)
    write(folder/'ASSETMAP.xml', am)


def _read_xml(path, expected):
    _require(path.stat().st_size < 4*1024*1024, 'Unexpected manifest size')
    data = path.read_bytes()
    _require(b'<!' not in data and b'\0' not in data, 'Unsupported external XML declaration')
    tree = ET.fromstring(data.decode('utf-8'))
    _require(tree.tag == expected, f'Unexpected root of {path.name}')
    return tree


def _verify(folder):
    """Strict verifier for the single-volume profile we author."""
    _require(folder.is_dir() and not folder.is_symlink(), 'Expected local IMF directory')
    files = list(folder.iterdir())
    _require(len(files) == 5 and all(f.is_file() and not f.is_symlink() for f in files),
             'Expected five regular package files')
    amap = folder/'ASSETMAP.xml'
    am = _read_xml(amap, '{'+_AM+'}AssetMap')
    assets, pkl_ids = {}, []
    for item in am.findall('{*}AssetList/{*}Asset'):
        key = UUID(item.findtext('{*}Id')).urn
        chunk, = item.findall('{*}ChunkList/{*}Chunk')
        name = chunk.findtext('{*}Path')
        _require(re.fullmatch(r'[A-Za-z0-9][\w.-]{0,140}\.(?:mxf|xml)', name, flags=re.ASCII)
                 and folder/name in files and key not in assets, 'Invalid or duplicate AssetMap entry')
        asset = assets[key] = folder/name
        _require(chunk.findtext('{*}VolumeIndex') == '1' and chunk.findtext('{*}Offset') == '0'
                 and int(chunk.findtext('{*}Length')) == asset.stat().st_size,
                 'AssetMap byte range mismatch')
        if item.findtext('{*}PackingList') == 'true':
            pkl_ids.append(key)
    _require(len(assets) == 4 and set(assets.values()) == set(files)-{amap}, 'Incomplete AssetMap')
    pkl_id, = pkl_ids
    pkl = assets.pop(pkl_id)
    pk = _read_xml(pkl, '{'+_PKL+'}PackingList')
    _require(pk.findtext('{*}Id') == pkl_id, 'Incorrect PKL identity')
    checks, hashes = {}, {}
    for asset in pk.findall('{*}AssetList/{*}Asset'):
        key = asset.findtext('{*}Id')
        path = assets[key]
        _require(key not in hashes and asset.findtext('{*}OriginalFileName') == path.name
                 and int(asset.findtext('{*}Size')) == path.stat().st_size, 'Incorrect PKL asset')
        hashes[key], checks[path.name] = _digest(path)
        _require(asset.find('{*}HashAlgorithm').get('Algorithm') == _SHA1
                 and hashes[key] == asset.findtext('{*}Hash'), 'PKL hash mismatch for '+path.name)
    _require(hashes.keys() == assets.keys(), 'Incomplete packing list')
    (cpl_id, cpl), = [(k, f) for k, f in assets.items() if f.suffix == '.xml']
    root = _read_xml(cpl, '{'+_CPL+'}CompositionPlaylist')
    _require(root.findtext('{*}Id') == cpl_id and root.findtext('{*}EditRate') == '24 1' and
             root.findtext('{*}ExtensionProperties/{*}ApplicationIdentification') == _APP,
             'Unexpected application, identity or edit rate')
    segment, = root.findall('{*}SegmentList/{*}Segment')
    sequences = segment.find('{*}SequenceList')
    _require(len(sequences) == 2, 'Only one image and one sound sequence are supported')
    durations, paths = [], []
    for name, rate, expected in [('MainImageSequence', '24 1', _VIDEO), ('MainAudioSequence', '48000 1', _AUDIO)]:
        resource, = sequences.findall('{*}'+name+'/{*}ResourceList/{*}Resource')
        key = resource.findtext('{*}TrackFileId')
        path = assets[key]
        _require(path.suffix == '.mxf' and path not in paths, 'Invalid track file reference')
        paths.append(path)
        count = int(resource.findtext('{*}IntrinsicDuration'))
        _require(count > 0 and int(resource.findtext('{*}SourceDuration')) == count
                 and resource.findtext('{*}EntryPoint') == '0' and resource.findtext('{*}RepeatCount') == '1'
                 and resource.findtext('{*}EditRate') == rate
                 and resource.find('{*}HashAlgorithm').get('Algorithm') == _SHA1
                 and resource.findtext('{*}Hash') == hashes[key], 'CPL resource mismatch')
        durations.append(count)
        stream, = media._probe(path, '-show_streams')['streams']
        _require(all(stream.get(k) == v for k, v in expected.items())
                 and stream['duration_ts'] == count and stream['time_base'] == '1/'+rate.split()[0],
                 f'Unexpected MXF essence in {path.name}')
    _require(durations[1] == durations[0]*2000, 'Audio/video duration mismatch')
    checked = _photon(folder, 'verify')
    _require(set(checked) == {f.name for f in files}, 'Incomplete Photon analysis')
    return dict(application=_APP, cpl=cpl.name, packing_list=pkl.name, asset_map=amap.name,
                frames=durations[0], samples=durations[1], video=paths[0].name, audio=paths[1].name,
                pkl_verified=True, asset_sha256=checks, photon=dict(checked=checked, findings=[]))


def verify(path):
    try:
        return _verify(Path(path))
    except Failure:
        raise
    except Exception as exc:
        raise Failure('IMF_VERIFICATION', 'imf_verify', exc) from exc


def _encode(tl, tmp):
    sequence = tmp/'j2c'
    sequence.mkdir()
    raw = tmp/'frame.rawl'
    hashes = []
    encoder = _tool('opj_compress')
    for i in range(tl.frames):
        target = sequence/f'{i:08d}.j2c'
        digest = sha256()
        with raw.open('wb') as f:
            for plane in delivery.pack(tl.get(i), 'yuv422p10le', 'bt709'):
                data = plane.tobytes()
                f.write(data)
                digest.update(data)
        hashes.append(digest.hexdigest())
        _run('imf_encode', [encoder, '-i', str(raw), '-F', '1920,1080,3,10,u@1x1:2x1:2x1',
                            '-o', str(target), '-IMF', '2K_R,mainlevel=4,sublevel=0,framerate=24',
                            '-mct', '0'])
        with target.open('rb') as f:
            _require(f.read(8) == bytes.fromhex('ff4fff51002f0704'), 'OpenJPEG discarded IMF profile')
    raw.unlink()
    return hashes


def _pcm_hash(wav):
    digest = sha256()
    with wave.open(str(wav), 'rb') as f:
        while block := f.readframes(48000):
            digest.update(block)
    return digest.hexdigest()


def _build(tl, tmp, folder):
    wrapper = _tool('as-02-wrap')
    _tool('java')
    _classpath()
    wav = tmp/'master.wav'
    tracks = tl.p.get('audio', [])
    mix = audio.render_audio(tracks, tl.assets, tl.fps, tl.frames, tl.p.get('mix', {}), wav)
    expected_pcm = _pcm_hash(wav)
    expected_frames = _encode(tl, tmp)
    # IDs derive from the actual encoded source content and composition.
    seed = uuid5(NAMESPACE_URL, trust.digest([tl.p, expected_frames, expected_pcm]))
    video, sound = folder/'video.mxf', folder/'audio.mxf'
    folder.mkdir()
    for path, args in [
        (video, ['-c', '3', '-Y', '-D', '10', '-x', '2', '-X', '1', '-A', '16/9', '-l', '42,0',
                 '-J', '-b', '16777216', '-p', '060e2b340401010d0401020203010508', str(tmp/'j2c')]),
        (sound, ['-m', 'ST(L,R)', '-g', 'und', '--mca-audio-content-kind', 'PRM',
                 '--mca-audio-element-kind', 'FCMP', '--mca-title', 'CutForge',
                 '--mca-title-version', '1', str(wav)])]:
        track = uuid5(seed, path.name)
        _run('imf_wrap', [wrapper, '-a', track.hex, '-r', '24/1', *args, str(path)], timeout=3600)
        _canonical_mxf(path, track)
    _author_xml(folder, seed)
    result = verify(folder)
    _require(result['frames'] == tl.frames, 'Composition does not match the timeline')
    shots = [dict(id=c['id'], start=c.get('start', 0), duration=c['duration']) for c in tl.p['layers']]
    qc = feedback.inspect_output(video, shots)
    _require(qc['frame_hashes'] == expected_frames, 'Lossless IMF picture comparison failed')
    actual = _run('imf_pcm', [media.ffmpeg(), '-nostdin', '-v', 'error', '-xerror', '-protocol_whitelist',
                             'file', '-i', str(sound), '-c:a', 'pcm_s24le', '-f', 'hash', '-hash',
                             'sha256', 'pipe:1']).strip()
    _require(actual == 'SHA256='+expected_pcm, 'Lossless IMF PCM comparison failed')
    qc['audio'], qc['silence'] = feedback._audio(sound, 2, result['samples'])
    _require(qc['audio']['samples'] == result['samples'], 'Truncated IMF PCM')
    result.update(pcm_sha256=expected_pcm, matched_frames=len(expected_frames), pcm_matches=True)
    return dict(preset='imf', codec='jpeg2000', pixel_format='yuv422p10le', color_tags=_COLORS,
                frames=tl.frames, fps=str(tl.fps), width=tl.w, height=tl.h, media_usage=tl.media_usage,
                transitions=tl.transition_handles, suppressed_clips=tl.skipped, imf=result,
                mix=mix, audio_check=audio.measure_audio(sound, mix), silence_generated=not tracks,
                bytes=sum(p.stat().st_size for p in folder.iterdir()), qc=qc)


def export(project, root, out):
    """Publish a package directory only after independent validation and decode."""
    from .engine import Timeline
    out = Path(out)
    try:
        if out.exists() or out.is_symlink():
            raise Failure('OUTPUT_EXISTS', 'imf', 'Expected a new IMF directory')
        with Timeline(project, root) as tl, TemporaryDirectory(dir=out.parent) as tmp:
            validate(tl)
            folder = Path(tmp)/'IMP'
            result = _build(tl, Path(tmp), folder)
            folder.rename(out)
            return result
    except Failure:
        raise
    except Exception as exc:
        raise Failure('IMF_EXPORT', 'imf', exc) from exc
