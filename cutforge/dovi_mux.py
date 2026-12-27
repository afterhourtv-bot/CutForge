"""Wrap dovi_tool's Annex B injection without rebuilding the master's clock.

The injected stream is in *decode* order. Match each coded picture to the MP4
sample, append only its RPU, and retain every existing NAL (including HDR SEI),
edit list, timecode and audio packet. No re-encode or frame-rate inference.
"""
from array import array
from bisect import bisect_left
from fractions import Fraction
from hashlib import sha256
import mmap
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from . import media
from .hdrplus import _boxes, _copy, _increment, _one, _rows
from .trust import Failure


def _check(ok, message, code='DOVI_MUX_ERROR', **context):
    if not ok:
        raise Failure(code, 'dovi_mux', message, **context)


# Dolby Vision profiles and levels, HEVC high-tier limits. The signal carries
# the level, not a separate tier flag.
_LEVELS = (
    (1280*720*24,1280,50), (1280*720*30,1280,50),
    (1920*1080*24,1920,70), (1920*1080*30,2560,70), (1920*1080*60,3840,70),
    (3840*2160*24,3840,130), (3840*2160*30,3840,130),
    (3840*2160*48,3840,130), (3840*2160*60,3840,130),
    (3840*2160*120,3840,240), (3840*2160*120,7680,240),
    (7680*4320*60,7680,450), (7680*4320*120,7680,800),
)


def _level(video, extra_bytes):
    fps = Fraction(video['avg_frame_rate'])
    _check(fps > 0 and fps == Fraction(video['r_frame_rate']), 'Expected constant frame rate HEVC')
    pps = video['width'] * video['height'] * fps
    bitrate = int(video['bit_rate']) + extra_bytes * 8 * fps / int(video['nb_frames'])
    for level, (limit, width, high) in enumerate(_LEVELS, 1):
        if pps <= limit and video['width'] <= width and bitrate <= high*1_000_000:
            return level
    raise Failure('DOVI_UNSUPPORTED', 'dovi_mux', 'Master exceeds supported profile 8 levels')


def _access_units(data):
    """Split the injector output at its final RPU NAL per picture, AUD optional."""
    marker = b'\0\0\1'
    start = data.find(marker)
    _check(0 <= start <= 4 and not data[:start].strip(b'\0'), 'Expected HEVC Annex B')
    slices = []
    while start >= 0:
        begin = start+3
        start = data.find(marker,begin)
        nal = data[begin:start if start>=0 else len(data)].rstrip(b'\0')
        _check(len(nal) >= 3 and nal[0] < 128, 'Malformed injected HEVC NAL')
        kind = nal[0] >> 1
        _check(kind != 63, 'Enhancement layers are unsupported', 'DOVI_UNSUPPORTED')
        if kind <= 31:
            _check(bool(nal[2] & 128) == (not slices), 'Missing RPU or invalid first slice')
            slices.append(nal)
        if kind == 62:
            _check(slices and nal.startswith(b'\x7c\x01\x19'), 'Missing picture or invalid RPU')
            yield slices, nal
            slices = []
    _check(not slices, 'Missing RPU for the last picture')


def _nals(packet):
    pos = 0
    while pos < len(packet):
        length = struct.unpack_from('>I',packet,pos)[0]
        pos += 4
        _check(2 <= length <= len(packet)-pos, 'Invalid length-prefixed HEVC packet')
        yield packet[pos:pos+length]
        pos += length


def _layout(src):
    length = os.fstat(src.fileno()).st_size
    boxes = {}
    while src.tell() < length:
        start = src.tell()
        size, tag = struct.unpack('>I4s',src.read(8))
        wide = size == 1
        if wide:
            size = struct.unpack('>Q',src.read(8))[0]
        _check(src.tell()-start <= size <= length-start, 'Truncated MP4 atom')
        _check(tag in (b'ftyp',b'moov',b'mdat',b'free',b'wide',b'skip',b'uuid'),
               f'Unsupported MP4 atom {tag!r}', 'DOVI_UNSUPPORTED')
        if tag in (b'ftyp',b'moov',b'mdat'):
            _check(tag not in boxes and (tag == b'mdat' or not wide),
                   'Expected unfragmented MP4 with one mdat', 'DOVI_UNSUPPORTED')
            boxes[tag] = start, size, wide
        src.seek(start+size)
    _check(len(boxes) == 3, 'Missing MP4 media data, index or file type')
    moov, length, _ = boxes[b'moov']
    start, size, _ = boxes[b'ftyp']
    _check(start == 0 and 16 <= size <= 65536 and size%4 == 0 and length <= 512*1024*1024,
           'Unsupported MP4 header size or layout', 'DOVI_UNSUPPORTED')
    src.seek(0)
    brands = bytearray(src.read(size))
    _check(brands[8:12] != b'qt  ', 'Expected MP4, got QuickTime', 'DOVI_UNSUPPORTED')
    if all(brands[i:i+4] != b'dby1' for i in range(16,size,4)):
        brands += b'dby1'
        _increment(brands,0,4)
    src.seek(moov)
    index = bytearray(src.read(length))
    return size, brands, moov, index, boxes[b'mdat']


def _tables(index):
    offsets, video = [], None
    for track in _boxes(index,8,len(index)):
        if track[0] != b'trak':
            continue
        mdia = _one(index,track,b'mdia')
        handler = _one(index,mdia,b'hdlr')[1]+16
        minf = _one(index,mdia,b'minf')
        table = _one(index,minf,b'stbl')
        tables = [b for b in _boxes(index,table[1]+8,table[2]) if b[0] in (b'stco',b'co64')]
        _check(len(tables)==1, 'Expected one chunk table per track')
        offsets += tables
        if index[handler:handler+4] == b'vide':
            _check(video is None, 'Multiple video tracks', 'DOVI_UNSUPPORTED')
            video = [(b'moov',0,len(index)),track,mdia,minf,table]
    _check(video, 'MP4 lacks a video track')
    sizes = _one(index,video[-1],b'stsz')
    fixed, count = struct.unpack_from('>II',index,sizes[1]+12)
    _check(not fixed and count and sizes[2]-sizes[1] == 20+4*count,
           'Expected variable-size HEVC samples', 'DOVI_UNSUPPORTED')
    desc = _one(index,video[-1],b'stsd')
    entries = list(_boxes(index,desc[1]+16,desc[2]))
    _check(len(entries)==1 and entries[0][0] in (b'hvc1',b'hev1'), 'Expected one HEVC sample entry')
    entry = entries[0]
    hvcc = _one(index,entry,b'hvcC',78)
    _check(hvcc[2]-hvcc[1] >= 31 and index[hvcc[1]+29] & 3 == 3, 'Expected 4-byte NAL lengths')
    _check(not any(t in (b'dvcC',b'dvvC',b'dvwC') for t,_,_ in _boxes(index,entry[1]+86,entry[2])),
           'Master already has a Dolby Vision configuration', 'DOVI_UNSUPPORTED')
    return offsets, video+[desc,entry], sizes[1]+20, count, hvcc[2]


def _write(master, hevc, dst, video, compatibility_id):
    with master.open('rb') as src, hevc.open('rb') as raw, mmap.mmap(raw.fileno(),0,access=mmap.ACCESS_READ) as data:
        fsize, brands, moov, index, (mdat,length,wide) = _layout(src)
        tables, ancestors, sizes, count, insert = _tables(index)
        _check(count == int(video['nb_frames']), 'Video sample count mismatch')
        # Reserve the extra 32-byte dvvC box before moving fast-start payloads.
        delta = len(brands)-fsize + (32 if moov < mdat else 0)
        dst.write(brands)
        src.seek(fsize)
        if moov < mdat:
            _copy(src,dst,moov-fsize)
            dst.seek(len(index)+32,1)
            src.seek(moov+len(index))
        _copy(src,dst,mdat+(16 if wide else 8)-src.tell())
        positions, shifts = array('Q'), array('Q',[0])
        units = _access_units(data)
        digest = sha256()
        for n,row in enumerate(_rows(master,'packet','packet=pos,size')):
            offset, size = (int(row[k][0]) for k in ('pos','size'))
            _check(n < count and src.tell() <= offset and offset+size <= mdat+length and
                   struct.unpack_from('>I',index,sizes+n*4)[0] == size,
                   'Invalid sample position or size', sample=n)
            _copy(src,dst,offset-src.tell())
            packet = src.read(size)
            nals = list(_nals(packet))
            _check(all(nal[0]>>1 < 62 for nal in nals), 'Master already contains RPU or EL', sample=n)
            vcl = [nal.rstrip(b'\0') for nal in nals if nal[0]>>1 <= 31]
            slices, rpu = next(units, (None,None))
            _check(vcl and vcl == slices, 'Injected stream does not match master picture', sample=n)
            addition = struct.pack('>I',len(rpu)) + rpu
            dst.write(packet)
            dst.write(addition)
            digest.update(addition)
            positions.append(offset)
            shifts.append(shifts[-1]+len(addition))
            _increment(index,sizes+n*4,len(addition))
        _check(len(positions)==count and next(units,None) is None, 'Picture or RPU count mismatch')
        if moov > mdat:
            _copy(src,dst,moov-src.tell())
            src.seek(moov+len(index))
            dst.seek(len(index)+32,1)
        _copy(src,dst,os.fstat(src.fileno()).st_size-src.tell())
        _check(wide or length+shifts[-1] < 1<<32, 'Output needs a 64-bit mdat header', 'DOVI_UNSUPPORTED')
        dst.seek(mdat+delta+(8 if wide else 0))
        dst.write(struct.pack('>Q' if wide else '>I',length+shifts[-1]))
        for kind, at, end in tables:
            fmt, step = ('>I',4) if kind == b'stco' else ('>Q',8)
            for p in range(at+16,end,step):
                offset = struct.unpack_from(fmt,index,p)[0]
                _check(mdat < offset < mdat+length, 'External media offset unsupported')
                _increment(index,p,delta+shifts[bisect_left(positions,offset)],fmt)
        level = _level(video,shifts[-1])
        # DV 1.0 record. Single-layer profile 8, RPU and BL present, EL absent.
        config = struct.pack('>I4sBBHB19x',32,b'dvvC',1,0,(8<<9)|(level<<3)|5,compatibility_id<<4)
        for _, at, _ in ancestors:
            _increment(index,at,len(config))
        index[insert:insert] = config
        dst.seek(moov+len(brands)-fsize+(shifts[-1] if moov>mdat else 0))
        dst.write(index)
        return level, digest.hexdigest()


def _fingerprint(path, video_index):
    """Compare all track clocks and bytes, excluding only the injected NALs."""
    cmd = [media.ffprobe(),'-v','error','-protocol_whitelist','file','-format_whitelist',media._FORMATS,
           '-show_entries','packet=stream_index,pts,dts,duration,size,pos','-of','compact',str(path)]
    tracks, rpus = {}, sha256()
    with path.open('rb') as src, tempfile.TemporaryFile() as log, \
            subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=log) as proc:
        try:
            for line in proc.stdout:
                if not line.startswith(b'packet|'):
                    continue
                fields = dict(f.split(b'=',1) for f in line.rstrip().split(b'|') if b'=' in f)
                number = int(fields[b'stream_index'])
                src.seek(int(fields[b'pos']))
                size = int(fields[b'size'])
                payload = src.read(size)
                _check(len(payload)==size, 'Truncated packet')
                if number == video_index:
                    nals = list(_nals(payload))
                    if nals and nals[-1][0]>>1 == 62:
                        cut = len(payload)-len(nals[-1])-4
                        rpus.update(payload[cut:])
                        payload = payload[:cut]
                h = tracks.setdefault(number,sha256())
                h.update(b'|'.join(fields[k] for k in (b'pts',b'dts',b'duration')))
                h.update(struct.pack('>I',len(payload)))
                h.update(payload)
            _check(not proc.wait() and not log.tell(), 'Unable to verify MP4 packets')
        finally:
            if proc.poll() is None:
                proc.kill()
    return {str(i):h.hexdigest() for i,h in tracks.items()}, rpus.hexdigest()


def _verify(master, path, video, level, compatibility_id, expected_rpu):
    probe = media._probe(path,'-show_entries','stream=index,codec_type:stream_side_data:format_tags=compatible_brands')
    config = dict(dv_version_major=1,dv_version_minor=0,dv_profile=8,dv_level=level,
                  rpu_present_flag=1,el_present_flag=0,bl_present_flag=1,
                  dv_bl_signal_compatibility_id=compatibility_id)
    records = [entry for stream in probe['streams'] if stream['index']==video['index']
               for entry in stream.get('side_data_list',[]) if entry.get('side_data_type')=='DOVI configuration record']
    _check(len(records)==1 and all(records[0].get(k)==v for k,v in config.items()) and
           'dby1' in probe['format']['tags']['compatible_brands'], 'Missing or incorrect MP4 profile signaling')
    before,_ = _fingerprint(master,video['index'])
    after,rpu = _fingerprint(path,video['index'])
    _check(before==after and rpu==expected_rpu, 'Packet bytes, timing or RPU verification failed')
    frames = 0
    fields = 'frame=pts:frame_side_data=side_data_type,vdr_rpu_profile,bl_video_full_range_flag,disable_residual_flag'
    for row in _rows(path,'frame',fields):
        types = row['side_data_type']
        _check(types.count('Dolby Vision RPU Data')==1 and types.count('Dolby Vision Metadata')==1,
               'Expected one decoded RPU and parsed metadata per picture', frame=frames)
        _check(row['vdr_rpu_profile']==['1'] and row['bl_video_full_range_flag']==['0'] and
               row['disable_residual_flag']==['1'], 'RPU incompatible with profile 8', frame=frames)
        frames += 1
    _check(frames == int(video['nb_frames']), 'Decoded frame count mismatch')
    return dict(verifier='ffprobe (open source) + CutForge packet comparison', box='dvvC',
                config=config, frames=frames, verified=True, rpu_length_prefixed_sha256=rpu,
                track_payload_and_timing_sha256=after,
                audio_tracks=[s['index'] for s in probe['streams'] if s['codec_type']=='audio'])


def mux(master: Path, hevc: Path, out: Path, profile=8, compatibility_id=1) -> dict:
    """Publish a verified profile 8.1 / 8.4 MP4 from an unmodified master and dovi_tool injection."""
    try:
        master, hevc, out = map(Path,(master,hevc,out))
        _check(not os.path.lexists(out), 'Output already exists', 'OUTPUT_EXISTS')
        _check(type(profile) is int and profile==8 and type(compatibility_id) is int and compatibility_id in (1,4),
               'Only single-layer profile 8.1 and 8.4 are supported', 'DOVI_UNSUPPORTED')
        videos = media._probe(master,'-select_streams','v','-show_streams')['streams']
        _check(len(videos)==1, 'Expected one video track', 'DOVI_UNSUPPORTED')
        video = videos[0]
        transfer = 'smpte2084' if compatibility_id==1 else 'arib-std-b67'
        expected = dict(codec_name='hevc',pix_fmt='yuv420p10le',color_range='tv',color_space='bt2020nc',
                        color_transfer=transfer,color_primaries='bt2020')
        _check(all(video.get(k)==v for k,v in expected.items()),
               f'Expected limited BT.2020 Main 10 HEVC with {transfer}', 'DOVI_UNSUPPORTED')
        with tempfile.TemporaryDirectory(dir=out.parent) as folder:
            path = Path(folder)/'output.mp4'
            with path.open('wb') as dst:
                level,digest = _write(master,hevc,dst,video,compatibility_id)
            report = _verify(master,path,video,level,compatibility_id,digest)
            os.link(path,out)
            return report
    except Failure as exc:
        if exc.detail['operation']=='dovi_mux':
            raise
        raise Failure('DOVI_MUX_ERROR','dovi_mux',str(exc)) from exc
    except (OSError, ValueError, KeyError, IndexError, TypeError, struct.error, ArithmeticError,
            StopIteration, subprocess.SubprocessError) as exc:
        raise Failure('DOVI_MUX_ERROR','dovi_mux',str(exc) or type(exc).__name__) from exc
