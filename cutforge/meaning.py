"""Local per-second estimates for retrieval. These never modify source media."""
from pathlib import Path
import subprocess
from tempfile import TemporaryFile

import cv2
import numpy as np

from . import assist, audio, media, trust


def _unit(value):
    return round(float(np.clip(value, 0, 1)), 6)


def _sound(samples):
    if not len(samples):
        return dict(audio_present=False, audio_clarity=0., speech_band_fraction=0., audio_rms=0.)
    x = samples.astype(np.float64)
    rms = float(np.sqrt(np.mean(x*x)))
    spectrum = np.abs(np.fft.rfft(x*np.hanning(len(x))))**2
    freq = np.fft.rfftfreq(len(x), 1/16000)
    band = spectrum[(freq>=250) & (freq<=4000)].sum() / max(spectrum.sum(), 1e-12)
    clipping = np.mean(np.abs(x)>=.999)
    clarity = band * min(1., rms/.01) * max(0., 1.-10*clipping)
    return dict(audio_present=True, audio_clarity=_unit(clarity),
                speech_band_fraction=_unit(band), audio_rms=round(rms, 7))


def _pictures(path, width, height):
    # Subsample by presentation timestamp, retaining a partial last second.
    args = [media.ffmpeg(), '-nostdin', '-v', 'error', '-xerror', '-threads', '1',
            '-protocol_whitelist', 'file', '-format_whitelist', media._FORMATS,
            '-noautorotate', '-i', str(path), '-map', '0:v:0', '-filter_threads', '1',
            '-vf', f'setpts=PTS-STARTPTS,fps=4:round=up,scale={width}:{height}:flags=area',
            '-pix_fmt', 'gray', '-threads', '1', '-f', 'rawvideo', 'pipe:1']
    size = width*height
    with TemporaryFile() as log, subprocess.Popen(args, stdout=subprocess.PIPE, stderr=log) as proc:
        try:
            while raw := proc.stdout.read(size*4):
                if len(raw)%size:
                    raise ValueError('Partial picture in index decoder')
                yield np.frombuffer(raw, np.uint8).reshape(-1, height, width)
            if proc.wait():
                log.seek(0)
                raise ValueError(log.read().decode(errors='replace')[-800:] or 'Index decoder failed')
        finally:
            if proc.poll() is None:
                proc.kill()


def _video(frames, detector):
    _, h, w = frames.shape
    variance = np.mean([cv2.Laplacian(frame, cv2.CV_32F).var() for frame in frames])
    focus = _unit(variance/(variance+120.))
    exposure = _unit(np.mean((frames>5) & (frames<250)))
    middle = len(frames)//2
    boxes = detector.detectMultiScale(frames[middle], scaleFactor=1.12, minNeighbors=5,
                                      minSize=(24,24))
    faces = sorted([round(int(x)/w,6), round(int(y)/h,6), round(int(a)/w,6), round(int(b)/h,6)]
                   for x,y,a,b in boxes)
    shifts = []
    for a,b in zip(frames,frames[1:]):
        if min(a.std(),b.std())<1:
            continue
        (dx,dy), confidence = cv2.phaseCorrelate(a.astype('f'), b.astype('f'))
        if confidence>=.15 and np.isfinite((dx,dy)).all():
            shifts.append([dx/w,dy/h])
    motion, shake = 'unknown', 0.
    if shifts:
        x,y = np.median(shifts, axis=0)
        motion = 'static'
        if max(abs(x),abs(y))>.006:
            motion = ('right' if x>0 else 'left') if abs(x)>abs(y) else ('down' if y>0 else 'up')
        shake = _unit(np.linalg.norm(np.asarray(shifts)-[x,y],axis=1).mean()/.03)
    return dict(samples=len(frames), focus=focus, exposure=exposure, shake=shake,
                motion_pairs=len(shifts), camera_motion=motion, faces=faces,
                face_sample_offset_ms=middle*250, mean_luma=_unit(frames.mean()/255))


def measure(path: Path, speech=False, speakers=1):
    """Return JSON-compatible image, sound and optional speech observations."""
    try:
        if type(speech) is not bool or type(speakers) is not int or not 1<=speakers<=16:
            raise ValueError('Expected boolean speech and 1 to 16 speakers')
        path = Path(path).resolve(strict=True)
        streams = media.probe(path)['streams']
        v = next((s for s in streams if s['codec_type']=='video'), None)
        if not v or path.suffix.lower() not in media.VIDEO:
            raise ValueError('Expected a local video clip')
        has_audio = any(s['codec_type']=='audio' for s in streams)
        if speech and not has_audio:
            raise trust.Failure('NO_AUDIO','measure','Speech recognition requires an audio stream')
        pcm = assist._pcm(path,16000,1)[:,0] if has_audio else np.empty(0)
        delay = round(audio._stream_offset(path)/3) if has_audio else 0
        scale = min(1.,384/max(v['width'],v['height']))
        w,h = [max(2,round(v[k]*scale)) for k in ('width','height')]
        model = Path(cv2.data.haarcascades)/'haarcascade_frontalface_default.xml'
        detector = cv2.CascadeClassifier(str(model))
        if detector.empty():
            raise trust.Failure('MODEL_UNAVAILABLE','measure','OpenCV frontal face cascade unavailable')
        rows = []
        for i,frames in enumerate(_pictures(path,w,h)):
            start = i*16000-delay
            data = _sound(pcm[max(0,start):max(0,start+16000)])
            data.update(_video(frames,detector))
            scores = [data['focus'],data['exposure']]
            if data['motion_pairs']>=2:
                scores.append(1.-data['shake'])
            if data['audio_present']:
                scores.append(data['audio_clarity'])
            rows.append(dict(second=i,quality=_unit(np.mean(scores)),**data))
        if not rows:
            raise ValueError('No pictures decoded')
        transcript = assist._transcribe(path,dict(speakers=speakers)) if speech else {}
        return dict(seconds=rows, words=transcript.pop('words',[]), speech=transcript,
                    method='CutForge local descriptors v1. Four grayscale samples per second on the '
                           'coded raster. Focus uses Laplacian variance. Exposure measures non-extreme '
                           'luma. Camera motion estimates apparent image shift by phase correlation. '
                           'Shake measures variation of that shift. Frontal face candidates use the '
                           'middle sample. Audio clarity estimates 250–4000 Hz energy share penalized '
                           'for low level and clipping. Quality averages focus, exposure, stability '
                           'when two shifts are valid, and audio clarity when available.',
                    face_model_sha256=trust.content(model), opencv=cv2.__version__)
    except Exception as exc:
        raise trust.fault(exc,'measure') from exc
