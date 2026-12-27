"""Machine-readable analysis of float frames and independently decoded exports.

All frame and sample intervals are half-open. Movie hashes are over planar Y,
Cb, Cr in 10-bit little-endian samples with the delivered chroma subsampling.
Digital cinema hashes use the actual high-aligned XYZ payload in the TIFF.
"""
from contextlib import contextmanager
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
import wave
from tempfile import TemporaryDirectory, TemporaryFile

import numpy as np

from . import media
from .scopes import MATRICES
from .defects import PersistentPixels


def _summary(a):
    return dict(min=float(a.min()), max=float(a.max()), mean=float(a.mean(dtype=np.float64)))


def _columns(a):
    # Keep the vectors machine readable without a 1024-by-width occupancy map.
    codes = np.rint(64 + a * 876)
    return {**_summary(codes), 'columns': {
        'min': codes.min(axis=0).tolist(), 'max': codes.max(axis=0).tolist(),
        'mean': codes.mean(axis=0, dtype=np.float64).round(6).tolist()}}


def _gamut(y, r, g, b):
    # Test the final 10-bit code, without clipping out-of-gamut samples.
    low, high = y < 64, y > 940
    below, above = -0.5 / 876, 1 + 0.5 / 876
    return dict(y_below=int(np.count_nonzero(low)), y_above=int(np.count_nonzero(high)),
                rgb_outside=int(np.count_nonzero((r < below) | (g < below) | (b < below) |
                                                 (r > above) | (g > above) | (b > above))))


def frame_stats(rgb, matrix='bt709'):
    """Numeric signal-domain waveform and RGB parade in unclamped nominal 10-bit codes."""
    if matrix == 'bt2020nc':
        matrix = 'bt2020'
    if (matrix not in MATRICES or not isinstance(rgb, np.ndarray) or rgb.ndim != 3
            or rgb.shape[2] != 3 or not rgb.size or rgb.dtype.kind != 'f'
            or not np.isfinite(rgb).all()):
        raise ValueError('frame_stats requires finite RGB float data and a supported matrix')
    kr, kb = MATRICES[matrix]
    r, g, b = rgb.astype(np.float64, copy=False).transpose(2, 0, 1)
    y = g + kr * (r-g) + kb * (b-g)
    cb, cr = (b-y)/(2*(1-kb)), (r-y)/(2*(1-kr))
    radius = np.hypot(cb, cr)
    counts = _gamut(np.rint(64 + 876*y), r, g, b)
    return dict(width=rgb.shape[1], height=rgb.shape[0], matrix=matrix,
                waveform=_columns(y), parade={k: _columns(a) for k, a in zip('rgb', (r, g, b))},
                vectorscope={'cb': _summary(cb), 'cr': _summary(cr), 'radius': _summary(radius),
                             'centroid_degrees': math.degrees(math.atan2(float(cr.mean()), float(cb.mean())))},
                gamut={'legal_range': [64, 940], **counts, 'warning': any(counts.values())})


@contextmanager
def _decode(path, args, cwd=None):
    # Keep the producer's diagnostic stream out of the stdout pipe. No shell,
    # network protocols, URL inputs or user-controlled filter expressions.
    cmd = [media.ffmpeg(), '-nostdin', '-v', 'error', '-xerror', '-threads', '1',
           '-protocol_whitelist', 'file', '-format_whitelist', media._FORMATS,
           '-noautorotate', '-i', str(path), *args]
    with TemporaryFile() as log, subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                                  stderr=log, cwd=cwd) as proc:
        try:
            yield proc.stdout
            if proc.wait():
                log.seek(0)
                raise ValueError('feedback decode failed: ' + log.read().decode(errors='replace')[-600:])
        finally:
            if proc.poll() is None:
                proc.kill()


def _last(path, key):
    last = None
    with path.open() as f:
        for line in f:
            if line.startswith(key + '='):
                last = float(line.partition('=')[2])
    if last == -math.inf:
        return None
    if last is None or not math.isfinite(last):
        raise ValueError(f'feedback missing valid {key}')
    return last


def _audio(path, channels, limit):
    """One sample clock for EBU integration, 4x peak measurement and silence."""
    graph = (f'[0:a:0]aresample=48000:osf=dbl,atrim=end_sample={limit},asplit=3[i][p][a];'
             '[i]apad=whole_len=4800,ebur128=metadata=1,ametadata=print:key=lavfi.r128.I:file=i.txt[io];'
             '[p]apad=whole_len=96,aresample=192000:osf=dbl,astats=metadata=1:reset=0:measure_perchannel=none:'
             'measure_overall=Peak_level,ametadata=print:key=lavfi.astats.Overall.Peak_level:file=p.txt[po]')
    args = ['-filter_complex_threads','1','-filter_complex',graph,
            '-map','[a]','-f','f32le','pipe:1','-map','[io]','-map','[po]','-f','null','-']
    silence = []
    start = None
    total = 0
    with TemporaryDirectory() as tmp:
        with _decode(path, args, tmp) as pipe:
            while chunk := pipe.read(48000*4*channels):
                pcm = np.frombuffer(chunk, '<f4').reshape(-1, channels)
                if not np.isfinite(pcm).all():
                    raise ValueError('feedback found non-finite PCM')
                quiet = (np.abs(pcm) <= .001).all(axis=1)
                # Find boundaries inside the sample block and across a block edge.
                edges = np.flatnonzero(np.diff(quiet, prepend=start is not None))
                for index in edges:
                    sample = total + int(index)
                    if start is None:
                        start = sample
                    else:
                        if sample - start >= 4800:
                            silence.append({'start_sample': start, 'end_sample': sample})
                        start = None
                total += len(pcm)
        if not total:
            raise ValueError('feedback decoded no audio samples')
        if start is not None and total - start >= 4800:
            silence.append({'start_sample': start, 'end_sample': total})
        peak = _last(Path(tmp)/'p.txt', 'lavfi.astats.Overall.Peak_level')
        loudness = _last(Path(tmp)/'i.txt', 'lavfi.r128.I') if total >= 19200 else None
    if loudness is not None and loudness <= -70:
        loudness = None
    return dict(present=True, lufs=loudness, true_peak_dbtp=peak, channels=channels,
                sample_rate=48000, samples=total, silence_threshold_dbfs=-60,
                silence_min_samples=4800, peak_oversample=4), silence


def _grid(fmt):
    return 1 if fmt.startswith('yuv444') else 2, 2 if fmt.startswith('yuv420') else 1


class _Signal:
    """Accumulate exact native component statistics before chroma upsampling."""
    def __init__(self, cinema, matrix):
        self.cinema = cinema
        self.planes = {}
        self.gamut = dict(legal_range=[64, 940], matrix=matrix, y_below=0, y_above=0,
                          rgb_outside=0, flagged_frames=[])
        if cinema:
            self.gamut.update(domain='P3 reconstructed from XYZ. Y is equivalent 10-bit luma.',
                              chroma_legal_range=None)
        else:
            self.gamut.update(domain='10-bit nominal YCbCr and reconstructed RGB',
                              chroma_legal_range=[64, 960], cb_below=0, cb_above=0,
                              cr_below=0, cr_above=0)

    def _plane(self, name, a):
        old = self.planes.get(name, (math.inf, -math.inf, 0, 0))
        self.planes[name] = (min(old[0], int(a.min())), max(old[1], int(a.max())),
                             old[2] + int(a.sum(dtype=np.int64)), old[3] + a.size)

    def update(self, i, y, rgb, values):
        counts = _gamut(y, *rgb)
        chroma = None
        if self.cinema:
            for name, component in zip('XYZ', values.reshape(-1, 3).T):
                self._plane(name, component)
            self._plane('equivalent_y10', y)
        else:
            self._plane('Y', y)
            chroma = values[y.size:].reshape(2, -1)
            for name, component in zip(('Cb', 'Cr'), chroma):
                self._plane(name, component)
                counts[name.lower() + '_below'] = int(np.count_nonzero(component < 64))
                counts[name.lower() + '_above'] = int(np.count_nonzero(component > 960))
        for key, value in counts.items():
            self.gamut[key] += value
        if any(counts.values()):
            self.gamut['flagged_frames'].append(i)
        return chroma

    def report(self):
        self.gamut['warning'] = bool(self.gamut['flagged_frames'])
        return dict(encoding='XYZ12' if self.cinema else 'YCbCr10',
                    components={name: dict(min=a, max=b, mean=total/n, samples=n)
                                for name, (a, b, total, n) in self.planes.items()})


def _cinema_audio(path, header):
    if 'audio' not in header:
        return None
    declared = header['audio']
    if declared.get('file') != 'audio.wav':
        raise ValueError('feedback expected DCP stereo audio.wav')
    pcm = media.local(path, 'audio.wav')
    digest = sha256()
    with pcm.open('rb') as stream:
        while data := stream.read(1024*1024):
            digest.update(data)
    if digest.hexdigest() != declared['sha256']:
        raise ValueError('feedback DCP audio checksum mismatch')
    with wave.open(str(pcm), 'rb') as stream:
        expected = round(header['frames']*48000/Fraction(header['fps']))
        if stream.getparams()[:4] != (2, 3, 48000, expected):
            raise ValueError('feedback DCP audio layout or duration mismatch')
    return pcm


def _movie(path, v, fmt, matrix):
    w, h = v['width'], v['height']
    width_sub, height_sub = _grid(fmt)
    cw, ch = (w+width_sub-1)//width_sub, (h+height_sub-1)//height_sub
    n = w*h
    size = (n + 2*cw*ch)*2
    kr, kb = MATRICES[matrix]
    with _decode(path, ['-map','0:v:0','-fps_mode','passthrough','-pix_fmt',fmt,
                        '-threads','1','-f','rawvideo','pipe:1']) as pipe:
        while block := pipe.read(size):
            if len(block) != size:
                raise ValueError('feedback partial frame')
            values = np.frombuffer(block, '<u2')
            y = values[:n].reshape(h, w)
            chroma = values[n:].reshape(2, ch, cw)
            cb, cr = ((chroma.astype(np.float32) - 512) / 896).repeat(height_sub, 1).repeat(width_sub, 2)
            signal = (y.astype(np.float32) - 64) / 876
            r, b = signal + 2*(1-kr)*cr[:h, :w], signal + 2*(1-kb)*cb[:h, :w]
            g = (signal - kr*r - kb*b)/(1-kr-kb)
            yield sha256(block).hexdigest(), y, (r, g, b), values


def _cinema(path, header, matrix):
    from . import dcp
    w, h = header['width'], header['height']
    inverse = np.linalg.inv(dcp._matrix(header['source_view']))
    if len(header['images']) != header['frames']:
        raise ValueError('feedback DCP frame count mismatch')
    kr, kb = MATRICES[matrix]
    for frame in header['images']:
        p = media.local(path, frame['file'])
        raw = p.read_bytes()
        if (sha256(raw).hexdigest() != frame['sha256'] or len(raw) != dcp._OFFSET + w*h*6 or
                raw[:dcp._OFFSET] != dcp._header(w, h)):
            raise ValueError(f'feedback rejected DCP frame {p.name}')
        payload = memoryview(raw)[dcp._OFFSET:]
        codes = np.frombuffer(payload, '>u2')
        if (codes & 15).any():
            raise ValueError(f'feedback DCP invalid alignment for {p.name}')
        xyz = ((codes.reshape(h, w, 3) >> 4)/4095)**2.6 * (52.37/48)
        linear = xyz @ inverse.T
        r, g, b = (np.sign(linear)*np.abs(linear)**(1/2.6)).transpose(2, 0, 1)
        y = np.rint(64 + 876*(g + kr*(r-g) + kb*(b-g)))
        yield sha256(payload).hexdigest(), y, (r, g, b), codes >> 4


def _span(spans, start, end, adjacent=True):
    if spans and spans[-1]['end'] >= start + int(not adjacent):
        spans[-1]['end'] = end
    else:
        spans.append({'start': start, 'end': end})


def inspect_output(path, shots=None):
    """Scan all delivered samples; shot hashes cover final composites, including overlaps."""
    from .flash import FlashScreen
    path = Path(path).resolve(strict=True)
    cinema = path.is_dir()
    if cinema:
        header = json.loads(media.local(path, 'manifest.json').read_text())
        if header.get('preset') != 'dcp':
            raise ValueError('feedback expected a CutForge DCP handoff')
        video = {k:header[k] for k in ('width','height','fps','frames','source_view')}
        fps = Fraction(header['fps'])
        expected = header['frames']
        matrix = {'p3-dci':'p3dci','p3-d65':'p3d65'}[header['source_view']]
        frames = _cinema(path, header, matrix)
        fmt = 'XYZ12 MSB big-endian 16-bit interleaved'
        sound = _cinema_audio(path, header)
        channels = 2 if sound else 0
    else:
        streams = media.probe(path)['streams']
        video = next((s for s in streams if s['codec_type'] == 'video'), None)
        if not video:
            raise ValueError('feedback expected a video stream')
        if video.get('color_range') == 'pc':
            raise ValueError('feedback requires a limited-range export')
        matrix = video.get('color_space') or 'bt709'
        if matrix == 'bt2020nc':
            matrix = 'bt2020'
        if matrix not in MATRICES:
            raise ValueError(f'feedback unsupported matrix {matrix}')
        source_fmt = video['pix_fmt']
        if source_fmt not in ('yuv420p','yuv422p','yuv444p','yuv420p10le','yuv422p10le','yuv444p10le'):
            raise ValueError(f'feedback unsupported output {source_fmt}')
        fmt = source_fmt if source_fmt.endswith('10le') else source_fmt + '10le'
        fps = Fraction(video['avg_frame_rate'])
        expected = int(video.get('nb_frames', 0))
        frames = _movie(path, video, fmt, matrix)
        channels = next((s['channels'] for s in streams if s['codec_type']=='audio'), 0)
        sound = path

    hashes, black, freeze = [], [], []
    signal = _Signal(cinema, matrix)
    pixels = PersistentPixels(fps)
    screen = FlashScreen(fps, matrix, video.get('color_transfer'), video.get('color_primaries'))
    step = _grid(fmt) if not cinema else (1, 1)
    previous = None
    scopes = None
    for i, (digest, y, rgb, values) in enumerate(frames):
        if i == 0:
            scopes = frame_stats(np.stack(rgb, axis=-1), matrix)
        chroma = signal.update(i, y, rgb, values)
        if chroma is not None:
            chroma = chroma.reshape(2, (y.shape[0]+step[1]-1)//step[1], -1)
        pixels.update(y, chroma, step)
        screen.update(rgb)
        if np.count_nonzero(y <= 73) >= .99*y.size:
            _span(black, i, i+1)
        if previous is not None:
            # Tolerate small inter-frame codec drift but not a moving small patch.
            delta = np.abs(np.subtract(values, previous, dtype=np.int16))
            scale = 4 if cinema else 1
            if delta.max() <= 4*scale and delta.mean() <= scale:
                _span(freeze, i-1, i+1, adjacent=False)
        previous = values
        hashes.append(digest)
    count = len(hashes)
    if not count or expected and count != expected:
        raise ValueError(f'feedback decoded {count} frames, expected {expected}')
    stats = signal.report()
    if cinema and 'clipped_pixels' in header:
        stats['pre_quantization_clipped_pixels'] = header['clipped_pixels']
    by_shot = {}
    for shot in shots or []:
        start, duration, name = shot.get('start', 0), shot['duration'], shot['id']
        if (not isinstance(name, str) or not name or name in by_shot or type(start) is not int
                or type(duration) is not int or not 0 <= start < start+duration <= count):
            raise ValueError(f'feedback invalid shot {name}')
        by_shot[name] = hashes[start:start+duration]
    audio, silence = (_audio(sound, channels, round(count*48000/fps)) if channels else
                      ({'present':False, 'lufs':None, 'true_peak_dbtp':None}, []))
    if cinema and channels:
        if audio['samples'] != round(count*48000/fps):
            raise ValueError('feedback DCP decoded audio is shorter than picture')
        audio['sha256'] = header['audio']['sha256']
    from . import trim_review
    return dict(trim_status=trim_review.status(),frames=count, fps=str(fps), duration_seconds=float(count/fps),
                width=video['width'], height=video['height'], video=video, audio=audio,
                frame_hashes=hashes, shot_frame_hashes=by_shot, hash_algorithm='sha256',
                hash_format=fmt, scopes=scopes, scopes_frame=0, gamut=signal.gamut,
                signal=stats, dead_pixels=pixels.report(), photosensitivity=screen.report(),
                black_frames=black,
                freeze_frames=freeze, silence=silence, ranges='[start,end)',
                thresholds={'black_max_y':73, 'black_min_fraction':.99,
                            'freeze_mean_delta':1, 'freeze_max_delta':4})
