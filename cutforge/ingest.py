"""Inspect decoded presentation clocks, then conform VFR media once per source."""
from array import array
from collections import Counter
from fractions import Fraction
import os
from pathlib import Path
import subprocess
import tempfile

from . import media, trust

_COMMON = [Fraction(fps) for fps in (24,25,30,48,50,60,100,120)] + [
    Fraction(fps * 1000,1001) for fps in (24,30,48,60,120)]


def _rate(value):
    try:
        r = Fraction(str(value))
        if 1 <= r <= 240 and max(r.numerator,r.denominator) <= 2**31-1:
            return r
    except (ValueError, ZeroDivisionError):
        pass
    raise trust.Failure('UNSUPPORTED_RATE','ingest','Expected a rational rate in [1,240]')


def _timestamps(path, index):
    # Avoid keeping per-frame JSON objects (or packet side data) in memory.
    args = [media.ffprobe(),'-v','error','-protocol_whitelist','file','-format_whitelist',media._FORMATS,
            '-select_streams',str(index),'-show_entries','frame=pts,best_effort_timestamp,duration,pkt_duration',
            '-of','compact',str(path)]
    pts = array('q')
    duration = None
    with tempfile.TemporaryFile() as rows:
        proc = subprocess.run(args,stdout=rows,stderr=subprocess.PIPE,timeout=1800)
        if proc.returncode or proc.stderr.strip():
            raise trust.Failure('DECODE_ERROR','ingest',proc.stderr.decode(errors='replace')[-600:])
        rows.seek(0)
        for line in rows:
            if not line.startswith(b'frame|'):
                continue
            fields = dict(v.split(b'=',1) for v in line.strip().split(b'|') if b'=' in v)
            tick = fields.get(b'pts',fields.get(b'best_effort_timestamp'))
            if tick in (None,b'N/A') or (pts and int(tick) <= pts[-1]):
                raise trust.Failure('INVALID_TIMESTAMPS','ingest','Missing or non-increasing PTS',frame=len(pts))
            pts.append(int(tick))
            d = fields.get(b'duration',fields.get(b'pkt_duration'))
            duration = int(d) if d and d.isdigit() else None
    if not pts:
        raise trust.Failure('EMPTY_VIDEO','ingest','No decoded video frames')
    return pts,duration


def _fits(pts, period):
    # Quantization introduces less than one tick of phase spread over the
    # complete clip, even when individual durations alternate (e.g. 33/34 ms).
    low = high = 0
    a,b = period.numerator,period.denominator
    for i,t in enumerate(pts):
        phase = (t-pts[0])*b-i*a
        low,high = min(low,phase),max(high,phase)
        if high-low >= b:
            return False
    return True


def _clock(path, stream):
    pts,duration = _timestamps(path,stream['index'])
    base = Fraction(stream['time_base'])
    intervals = Counter(pts[i]-pts[i-1] for i in range(1,len(pts)))
    rates = []
    for name in ('avg_frame_rate','r_frame_rate'):
        try:
            rates.append(_rate(stream.get(name)))
        except trust.Failure:
            continue
    if not rates and not intervals:
        raise trust.Failure('UNSUPPORTED_RATE','ingest','No usable frame clock')
    if intervals:
        modal = min(intervals,key=lambda v:(-intervals[v],v))
        observed = 1/(modal*base)
        nearest = min(_COMMON,key=lambda fps:abs(observed-fps))
        # Prefer an established clock close to the prevailing frame duration.
        preferred = nearest if abs(1/nearest - modal*base) <= base else observed
        if len(intervals)==1:
            rates.append(observed)
    else:
        preferred = rates[0]
    matched = next((fps for fps in rates+_COMMON if _fits(pts,1/(fps*base))),None)
    details = dict(time_base=str(base),first_pts=pts[0],last_pts=pts[-1],last_duration=duration,
                   source_frames=len(pts),interval_count=len(intervals),
                   common_intervals=[dict(ticks=k,count=v) for k,v in intervals.most_common(10)],
                   avg_frame_rate=stream.get('avg_frame_rate'),r_frame_rate=stream.get('r_frame_rate'))
    return matched,preferred,details


def _conform(src, dst, rate, before, details):
    # Set video time zero at its first presentation. Apply the identical
    # offset to every audio stream, preserving any intentional late start.
    origin = details['first_pts'] * Fraction(details['time_base'])
    args = [media.ffmpeg(),'-nostdin','-v','error','-xerror','-n','-copyts',
            '-protocol_whitelist','file','-format_whitelist',media._FORMATS,
            '-noautorotate','-i',str(src),'-map','0:v:0','-map','0:a?',
            '-vf',f'setpts=PTS-STARTPTS,fps=fps={rate}:round=near','-fps_mode:v','passthrough',
            '-c:v','ffv1','-level:v','3','-threads:v','1','-slicecrc','1',
            '-pix_fmt:v','+'+before['pix_fmt'],'-fflags','+bitexact','-flags:v','+bitexact',
            '-af',f'asetpts=PTS-({origin})/TB','-c:a','pcm_f32le','-ar','48000',
            '-video_track_timescale',str(rate.numerator),'-movie_timescale','48000',
            '-movflags','+write_colr',str(dst)]
    proc = subprocess.run(args,capture_output=True,timeout=7200)
    if proc.returncode:
        raise trust.Failure('CONFORM_FAILED','ingest',proc.stderr.decode(errors='replace')[-800:])


def _verify(dst, rate, before, audio, details):
    streams = media.probe(dst)['streams']
    after = next(s for s in streams if s['codec_type']=='video')
    actual,_,clock = _clock(dst,after)
    if (actual != rate or Fraction(after['avg_frame_rate'])!=rate or clock['first_pts']!=0
            or clock['interval_count']>1 or
            (clock['source_frames']>1 and clock['common_intervals'][0]['ticks']*
             Fraction(clock['time_base'])*rate != 1)):
        raise trust.Failure('CONFORM_TIMING','ingest','Output presentation timestamps are not the requested CFR')
    if details['last_duration']:
        span = (details['last_pts']-details['first_pts']+details['last_duration'])*Fraction(details['time_base'])
        if abs(span*rate-clock['source_frames']) > 1:
            raise trust.Failure('CONFORM_TIMING','ingest','Conform changed video duration by more than one frame')
    for key in ('width','height','pix_fmt','color_primaries','color_transfer','color_space'):
        if key in before and before[key]!=after.get(key):
            raise trust.Failure('CONFORM_SIGNAL','ingest',f'Conform changed {key}')
    if before.get('color_range')=='pc' and after.get('color_range')!='pc':
        raise trust.Failure('CONFORM_SIGNAL','ingest','Cannot preserve full-range signaling')
    for side in before.get('side_data_list',[]):
        kind=side['side_data_type']
        if kind in media._STATIC_HDR and side not in after.get('side_data_list',[]):
            raise trust.Failure('CONFORM_SIGNAL','ingest',f'Conform lost {kind}')
        if kind=='Display Matrix' and not any(t.get('rotation')==side.get('rotation')
                                                for t in after.get('side_data_list',[])):
            raise trust.Failure('CONFORM_SIGNAL','ingest','Conform lost display rotation')
    sound = [s for s in streams if s['codec_type']=='audio']
    if len(audio)!=len(sound) or any(s.get('sample_rate')!='48000' or s['codec_name']!='pcm_f32le' or
                                      s['channels']!=a['channels'] for a,s in zip(audio,sound)):
        raise trust.Failure('CONFORM_AUDIO','ingest','Conformed audio streams do not match')
    return clock


def _ingest(root, source, rate):
    root = Path(root).resolve(strict=True)
    path = media.local(root,source)
    if not path.is_file() or any(p.startswith('.') for p in Path(source).parts) or '\\' in source:
        raise trust.Failure('INVALID_ASSET','ingest','Expected a visible relative media file')
    requested = _rate(rate) if rate is not None else None
    original = path.relative_to(root).as_posix()
    if path.suffix.lower() in media.IMAGE:
        return dict(path=original,vfr=False,conformed=False,fps='24',frames=None,warnings=[],details={'still':True})
    if path.suffix.lower() not in media.VIDEO:
        raise trust.Failure('INVALID_ASSET','ingest','Expected video or a still picture')
    source_hash = trust.content(path)
    streams = media.probe(path)['streams']
    before = next((s for s in streams if s['codec_type']=='video'),None)
    if not before:
        raise trust.Failure('MISSING_VIDEO','ingest','No video track')
    audio = [s for s in streams if s['codec_type']=='audio']
    exact, preferred, details = _clock(path,before)
    details.update(original=original,source_sha256=source_hash,audio_streams=len(audio))
    warnings = []
    if exact is not None:
        if requested is not None and requested!=exact:
            warnings.append(dict(code='CFR_UNCHANGED',operation='ingest',message='Rate applies only to VFR footage'))
        return dict(path=original,vfr=False,conformed=False,fps=str(_rate(exact)),frames=details['source_frames'],
                    warnings=warnings,details=details)
    target = _rate(requested or preferred)
    for side in before.get('side_data_list',[]):
        if any(k in side.get('side_data_type','').lower() for k in ('dolby','dovi','hdr10+','2094')):
            raise trust.Failure('CONFORM_SIGNAL','ingest','Dynamic HDR data cannot be copied through a retime')
    folder = path.parent / 'CutForge-Conform'
    if folder.is_symlink():
        raise trust.Failure('UNSAFE_PATH','ingest','Conform folder is a symlink')
    folder.mkdir(exist_ok=True)
    key = trust.digest(dict(source=source_hash,rate=str(target),recipe='ffv1-mov-v1'))
    dst,receipt = folder/(key+'.mov'),folder/('.'+key+'.json')
    with trust.locked(folder/('.'+key+'.lock')):
        if dst.is_symlink() or receipt.is_symlink():
            raise trust.Failure('UNSAFE_PATH','ingest','Linked conform artifact')
        if dst.exists() or receipt.exists():
            if not dst.is_file() or not receipt.is_file() or trust.content(dst)!=receipt.read_text().strip():
                raise trust.Failure('CONFORM_CORRUPT','ingest','Cached intermediate failed verification')
            clock = _verify(dst,target,before,audio,details)
        else:
            with tempfile.TemporaryDirectory(dir=folder,prefix='.stage-') as stage:
                tmp = Path(stage)/'clock.mov'
                _conform(path,tmp,target,before,details)
                clock = _verify(tmp,target,before,audio,details)
                if trust.content(path)!=source_hash:
                    raise trust.Failure('SOURCE_CHANGED','ingest','Source changed during conform')
                side = Path(stage)/'digest'
                side.write_text(trust.content(tmp)+'\n')
                os.link(side,receipt)
                try:
                    os.link(tmp,dst)
                except BaseException:
                    receipt.unlink()
                    raise
        details.update(verified_clock=clock,sha256=receipt.read_text().strip())
    warnings.append(dict(code='VFR_CONFORMED',operation='ingest',
                         message=f'Variable timestamps conformed to {target} fps by repeating or dropping frames'))
    if sum(s['codec_type']=='video' for s in streams)>1:
        warnings.append(dict(code='FIRST_VIDEO_ONLY',operation='ingest',message='Only the first video track was used'))
    return dict(path=dst.relative_to(root).as_posix(),vfr=True,conformed=True,fps=str(target),
                frames=clock['source_frames'],warnings=warnings,details=details)


def ingest(root,source,rate=None):
    """Return the original path for CFR or a verified, local FFV1 intermediate."""
    try:
        return _ingest(root,source,rate)
    except trust.Failure:
        raise
    except Exception as exc:
        raise trust.fault(exc,'ingest') from exc
