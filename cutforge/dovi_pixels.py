"""Independent L1 estimates from decoded PQ base-layer pixels.

The estimates describe the rendered, compressed image. They contain no artistic
trim controls and do not claim Dolby's analysis or its verifier ran.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryFile

import cv2
import numpy as np

from . import media, source, trim_review, trust

OP = 'dovi_analyze'
METHOD = 'CutForge open pixel analysis v1'
DEFAULT_THRESHOLD = 0.30
_INPUT = ['-protocol_whitelist', 'file', '-format_whitelist', 'mov,matroska,webm,hevc']
_TAGS = {'codec_name':'hevc', 'color_range':'tv', 'color_space':'bt2020nc',
         'color_primaries':'bt2020', 'color_transfer':'smpte2084'}


def _fail(code, message, **details):
    raise trust.Failure(code, OP, message, **details)


def options(cuts=None, threshold=DEFAULT_THRESHOLD, cm_version='4.0'):
    """Validate analysis controls without opening or decoding media."""
    if cm_version not in ('2.9', '4.0'):
        _fail('CM_VERSION', 'Expected CM version 2.9 or 4.0 as a string')
    if type(threshold) not in (float, int) or not 0 < threshold <= 1:
        _fail('SCENE_THRESHOLD', 'Expected a cut threshold greater than 0 and at most 1')
    if cuts is not None and (not isinstance(cuts, list)
            or any(type(v) is not int or v < 0 for v in cuts)
            or any(b <= a for a,b in zip(cuts, cuts[1:]))):
        _fail('SCENE_RANGE', 'Expected strictly increasing zero-based scene starts')
    return {'cm_version':cm_version, 'threshold':threshold, 'cuts':cuts}


def _probe(path):
    args=[media.ffprobe(), '-v', 'error', *_INPUT, '-select_streams', 'v',
          '-show_entries', 'stream=codec_name,pix_fmt,color_range,color_space,color_primaries,'
          'color_transfer,chroma_location,width,height,avg_frame_rate,r_frame_rate,nb_frames,'
          'field_order:format=format_name',
          '-of','json',str(path)]
    run=subprocess.run(args, capture_output=True, timeout=900)
    if run.returncode:
        _fail('MASTER_PROBE',run.stderr.decode(errors='replace')[-800:])
    probe=json.loads(run.stdout)
    video=probe.get('streams',[])
    if len(video)!=1:
        _fail('MASTER_STREAM','Expected one HEVC base-layer video stream', found=len(video))
    v=video[0]
    mismatch={k:v.get(k) for k,x in _TAGS.items() if v.get(k)!=x}
    if v.get('pix_fmt') not in ('yuv420p10le','yuv422p10le','yuv444p10le'):
        mismatch['pix_fmt']=v.get('pix_fmt')
    if v.get('field_order') not in ('progressive','unknown',None):
        mismatch['field_order']=v['field_order']
    if mismatch:
        _fail('PQ_MASTER_REQUIRED','Analysis requires a progressive, limited-range HEVC '
              '10-bit PQ BT.2020 non-constant luminance master', observed=mismatch)
    if not 1<=v['width']<=8192 or not 1<=v['height']<=8192 or v['width']*v['height']>35_389_440:
        _fail('MASTER_DIMENSIONS','Expected a raster no larger than DCI 8K')
    v['elementary']=probe.get('format',{}).get('format_name')=='hevc'
    return v


def _frames(path,v):
    planes=source._Planes(v)
    args=[media.ffmpeg(),'-nostdin','-v','error','-xerror','-threads','1',*_INPUT,
          '-noautorotate','-i',str(path),'-map','0:v:0','-fps_mode','passthrough',
          '-noautoscale','-pix_fmt',planes.fmt,'-threads','1','-f','rawvideo','pipe:1']
    with TemporaryFile() as log, subprocess.Popen(args,stdout=subprocess.PIPE,stderr=log) as proc:
        try:
            while raw:=proc.stdout.read(planes.size):
                if len(raw)!=planes.size:
                    _fail('MASTER_DECODE','Incomplete 10-bit video frame')
                yield sha256(raw).hexdigest(), planes.unpack(raw)[...,:3]
            if proc.wait():
                log.seek(0)
                _fail('MASTER_DECODE',log.read().decode(errors='replace')[-800:])
        finally:
            if proc.poll() is None:
                proc.kill()


def _stats(image):
    """Signal-domain MaxRGB and absolute linear-light BT.2020 luminance."""
    if image.ndim!=3 or image.shape[-1]!=3 or not image.size or not np.isfinite(image).all():
        _fail('INVALID_PIXEL','Expected a nonempty, finite RGB picture')
    h,w=image.shape[:2]
    below=above=0
    total=light_sum=0.
    low=light_low=math.inf
    high=light_high=-math.inf
    # A single frame at a time. Bound the temporary float64 EOTF arrays.
    for y in range(0,h,64):
        tile=image[y:y+64]
        below+=int(np.count_nonzero(tile<0))
        above+=int(np.count_nonzero(tile>1))
        bounded=np.clip(tile,0,1)
        peak=bounded.max(axis=2)
        low=min(low,float(peak.min()))
        high=max(high,float(peak.max()))
        total+=float(peak.sum(dtype=np.float64))
        nits=trim_review.luma(bounded)
        light_low=min(light_low,float(nits.min()))
        light_high=max(light_high,float(nits.max()))
        light_sum+=float(nits.sum(dtype=np.float64))
    return dict(min_signal=low,mean_signal=total/(h*w),max_signal=high,
                min_nits=light_low,mean_nits=light_sum/(h*w),max_nits=light_high,
                components_below_zero=below,components_above_one=above)


def _signature(image):
    # The image is sampled only for scene detection. L1 uses the full raster.
    h,w=image.shape[:2]
    small=cv2.resize(image,(min(64,w),min(36,h)),interpolation=cv2.INTER_AREA)
    small=np.clip(small,0,1).astype(np.float64)
    bins=np.minimum((small*64).astype(np.int32),63)
    hist=np.stack([np.bincount(plane.ravel(),minlength=64) for plane in bins.transpose(2,0,1)])
    return small,hist/float(small.size)


def _difference(previous,current):
    if previous is None:
        return 0.
    a,ha=previous
    b,hb=current
    spatial=min(1.,float(np.abs(b-a).mean())/max(.05,float(a.mean()),float(b.mean())))
    histogram=float(np.abs(hb-ha).sum())/2
    # Tiny changes crossing a histogram bin edge must not look like a cut.
    return min(1.,.6*spatial+.4*histogram*min(1.,4*spatial))


def _shot(start,rows,version):
    # Aggregate unrounded signal measurements before quantization.
    raw=dict(min_pq=round(min(x['min_signal'] for x in rows)*4095),
             avg_pq=round(math.fsum(x['mean_signal'] for x in rows)/len(rows)*4095),
             max_pq=round(max(x['max_signal'] for x in rows)*4095))
    # Match libdovi ExtMetadataBlockLevel1::clamp_values_cm_version.
    upper=max(2081,raw['max_pq'])
    codes=dict(min_pq=min(raw['min_pq'],12),max_pq=upper,
               avg_pq=min(upper-1,max(819 if version=='2.9' else 1229,raw['avg_pq'])))
    return dict(start=start,duration=len(rows),raw_l1=raw,**codes,
                clamped=[k for k in codes if raw[k]!=codes[k]],
                min_nits=min(x['min_nits'] for x in rows),
                mean_nits=math.fsum(x['mean_nits'] for x in rows)/len(rows),
                max_nits=max(x['max_nits'] for x in rows))


def analyze(path:Path,cuts=None,threshold=DEFAULT_THRESHOLD,cm_version='4.0'):
    """Return auditable, open-source shot statistics and L1 codes in presentation order."""
    config=options(cuts,threshold,cm_version)
    try:
        path=Path(path).resolve(strict=True)
        if not path.is_file():
            _fail('MASTER_REQUIRED','Expected a local video master')
        original=trust.content(path)
        video=_probe(path)
        rows=[]
        previous=None
        detected=[]
        for index,(digest,image) in enumerate(_frames(path,video)):
            signature=_signature(image)
            score=_difference(previous,signature)
            previous=signature
            if index and score>=threshold:
                detected.append(index)
            rows.append(dict(frame=index,sha256=digest,cut_score=score,**_stats(image)))
        count=len(rows)
        if not count or (video.get('nb_frames') and int(video['nb_frames'])!=count):
            _fail('MASTER_DECODE','Decoded frame count differs from the master',
                  decoded=count,expected=video.get('nb_frames'))
        if cuts and cuts[-1]>=count:
            _fail('SCENE_RANGE','Scene start outside the master',start=cuts[-1],frames=count)
        if trust.content(path)!=original:
            _fail('SOURCE_CHANGED','Master changed during analysis')
        actual=detected if cuts is None else [i for i in cuts if i>0]
        boundaries=[0,*actual,count]
        shots=[_shot(a,rows[a:b],cm_version) for a,b in zip(boundaries,boundaries[1:])]
        # Annex B has no container timestamps. FFprobe can report an average of
        # 25 fps even when the HEVC bitstream declares a different nominal rate.
        rate={'r_frame_rate':video['r_frame_rate']} if video['elementary'] else video
        return dict(verifier=METHOD,official_dolby_verification='PENDING',
                    artistic_trims='PENDING LICENSE',source_sha256=original,frames=count,
                    fps=str(source._rate(rate)),width=video['width'],height=video['height'],
                    fps_source='nominal HEVC rate (estimated)' if video['elementary'] else 'container',
                    pixel_format=video['pix_fmt'],chroma_location=video.get('chroma_location','left'),
                    parameters=config,cuts=actual,detected_cuts=detected,shots=shots,per_frame=rows,
                    method='MaxRGB in PQ signal space, scene mean and extrema, libdovi L1 bounds',
                    brightness='ST 2084 EOTF and linear BT.2020 luminance in cd/m²',
                    signal_domain='Nominal 0 to 1 for measurements. Excursion counts retained.',
                    hash_format='Decoded planar 10-bit YCbCr, little-endian',
                    scene_method='64x36 spatial difference and gated 64-bin RGB histogram distance')
    except trust.Failure:
        raise
    except Exception as exc:
        raise trust.fault(exc,OP) from exc
