"""Offline stereo mix bus. The edit clock is rational and the mix clock is 48 kHz."""

from __future__ import annotations

import math
import os
import subprocess
import tempfile
import wave
from bisect import bisect_right
from fractions import Fraction
from copy import deepcopy
from pathlib import Path
from typing import BinaryIO

import numpy as np

from .curves import control
from .media import AUDIO, VIDEO, ffmpeg, _probe

RATE = 48_000
_BLOCK = RATE
_STRIDE = 8  # 2 little-endian 32-bit floats per sample frame
_WINDOW = RATE // 200  # 5 ms detector windows
_FORMATS = "wav,flac,aiff,mp3,aac,ogg,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mxf,avi"
_AUDIO_EXT = AUDIO | VIDEO
_PRESETS = {
    "broadcast": {"target_lufs": -23., "peak_db": -1., "tolerance_lu": 1.},
    "atsc": {"target_lufs": -24., "peak_db": -1., "tolerance_lu": 2.},
    "netflix": {"target_lufs": -27., "peak_db": -2., "tolerance_lu": 2.},
    "streaming": {"target_lufs": -14., "peak_db": -1., "tolerance_lu": 1.},
    "podcasts": {"target_lufs": -16., "peak_db": -1., "tolerance_lu": 1.},
    # An editable stereo audition target only. Cinema delivery is venue-specific.
    "theatrical": {"target_lufs": -27., "peak_db": -2.},
}
_PRESETS.update(ebu_r128=_PRESETS["broadcast"], atsc_a85=_PRESETS["atsc"],
                online=_PRESETS["podcasts"], podcast=_PRESETS["podcasts"])
_TOLERANCE = .2
_MIX = {
    "target_lufs": (-60, -5), "peak_db": (-30, 0), "tolerance_lu": (0, 10),
    "duck_db": (-60, 0), "duck_threshold_db": (-90, 0),
    "attack_ms": (1, 1000), "release_ms": (1, 10000),
}
_TRACK = {
    "id", "source", "start", "in", "duration", "gain_db", "fade_in", "fade_out",
    "pan", "gain_keys", "highpass_hz", "lowpass_hz", "eq", "role", "track", "dynamics",
    "envelope_offset", "envelope_duration", "envelope_start_samples",
    "start_samples", "end_samples", "in_samples",
    "fade_in_samples", "fade_out_samples", "fade_in_anchor", "fade_out_anchor",
}


def _at(frame: int, fps: Fraction) -> int:
    """Round absolute boundaries once. Adjacent clips share a boundary at fractional fps."""
    return (frame * RATE * fps.denominator + fps.numerator // 2) // fps.numerator


def sample_span(t, fps):
    """Absolute [start, end) and source in, in samples on the 48 kHz clock.

    Sample offsets are signed additions to the *absolute* rounded frame edges.
    A frame split retains the original source clock with envelope_start_samples.
    """
    start = t.get("start", 0)
    delta = t.get("start_samples", 0)
    offset = t.get("envelope_offset", 0)
    pos = _at(start, fps) + delta
    stop = _at(start + t["duration"], fps) + t.get("end_samples", 0)
    origin = _at(start - offset, fps) + t.get("envelope_start_samples", delta)
    first = _at(t.get("in", 0) - offset, fps) + t.get("in_samples", 0)
    return pos, stop, first + pos - origin


def _fade_edges(t, fps):
    """Preserve phase when a legacy frame split falls inside a sample fade."""
    pos, stop, _ = sample_span(t, fps)
    origin = t.get("start", 0) - t.get("envelope_offset", 0)
    def edge(key, default):
        if key not in t:
            return default
        frame, shift = t[key]
        return _at(origin + frame, fps) + shift
    return edge("fade_in_anchor", pos), edge("fade_out_anchor", stop)


def _available(path):
    stream = _probe(path, "-select_streams", "a:0", "-show_entries",
                    "stream=duration_ts,time_base,duration").get("streams", [])
    if not stream:
        raise ValueError(f"Missing audio stream in {path.name}")
    track = stream[0]
    if "duration_ts" in track and "time_base" in track:
        length = int(track["duration_ts"]) * Fraction(track["time_base"])
    elif "duration" in track:
        length = Fraction(track["duration"])
    else:
        raise ValueError(f"Cannot verify audio handles in {path.name}")
    start = _stream_offset(path)
    return start, start + int(length * RATE)


def crossfade(project, op, root):
    """Create a sine/cosine overlap using real source handles, never pad.

    Auto mode stays as close to the cut center as media and visible spans allow.
    Explicit alignment requires its exact allocation. No change to project length.
    """
    from .media import local
    from .trust import Failure
    _object(op, {"op","left","right","samples","alignment"}, "crossfade")
    alignment = op.get("alignment", "auto")
    if op.get("op") != "crossfade" or alignment not in ("auto","center","start","end"):
        raise ValueError("crossfade alignment must be auto, center, start or end")
    n = _number(op.get("samples"), "crossfade.samples", 2, 2**31-1, integer=True)
    plan = deepcopy(project)
    fps = Fraction(str(plan["fps"]))
    tracks = plan.get("audio", [])
    assets = {key: local(root, value) for key, value in plan["assets"].items()}
    validate_audio(tracks, assets, fps, plan["frames"], plan.get("mix", {}))
    by_id = {t["id"]: t for t in tracks}
    a, b = by_id.get(op.get("left")), by_id.get(op.get("right"))
    if a is None or b is None or a is b:
        raise ValueError("crossfade requires distinct left and right audio clip IDs")
    first, cut, a_in = sample_span(a, fps)
    second, last, b_in = sample_span(b, fps)
    if cut != second:
        raise ValueError(f"crossfade edges differ by {second-cut} samples")
    if any(a.get("fade_out"+suffix) or b.get("fade_in"+suffix) for suffix in ("", "_samples")):
        raise ValueError("crossfade cannot replace an existing fade at this cut")
    a_start, a_limit = _available(assets[a["source"]])
    b_start, b_limit = _available(assets[b["source"]])
    a_end = a_in + cut-first
    # Missing source samples near the cut cannot be replaced with silence.
    head, tail = b_in-max(0,b_start), a_limit-a_end
    # A previous or following transition also consumes visible handles.
    left_limit = max(first, _fade_edges(a, fps)[0] + a.get("fade_in_samples", 0))
    right_limit = min(last, _fade_edges(b, fps)[1] - b.get("fade_out_samples", 0))
    if a.get("fade_in"):
        left_limit = max(left_limit, _at(a.get("start", 0) - a.get("envelope_offset", 0)
                                         + a["fade_in"], fps))
    if b.get("fade_out"):
        right_limit = min(right_limit, _at(b.get("start", 0) - b.get("envelope_offset", 0)
                                         + b.get("envelope_duration", b["duration"])
                                         - b["fade_out"], fps))
    before_max = min(head, cut-left_limit, a_end-a_start)
    after_max = min(tail, right_limit-cut, b_limit-b_in)
    before = {"start":0, "center":n//2, "end":n, "auto":n//2}[alignment]
    if alignment == "auto":
        before = min(before_max, max(before, n-after_max))
    after = n-before
    if not (0 <= before <= before_max and 0 <= after <= after_max):
        raise Failure("INSUFFICIENT_HANDLES", "crossfade", "Audio handles cannot cover the overlap",
                      left=a["id"], right=b["id"], samples=n, cut_sample=cut,
                      available_left_tail=tail, available_right_head=head, alignment=alignment)
    a["end_samples"] = a.get("end_samples", 0) + after
    b["start_samples"] = b.get("start_samples", 0) - before
    if "envelope_start_samples" not in b:
        b["in_samples"] = b.get("in_samples", 0) - before
    a["fade_out_samples"] = b["fade_in_samples"] = n
    validate_audio(tracks, assets, fps, plan["frames"], plan.get("mix", {}))
    return plan


def _number(x, name: str, low, high, *, integer=False):
    if (type(x) not in ((int,) if integer else (int, float))
            or not low <= x <= high or not math.isfinite(x)):
        raise ValueError(f"{name} must be {'an integer' if integer else 'a number'} in [{low}, {high}]")
    return x


def _object(obj, fields, name):
    if not isinstance(obj, dict):
        raise ValueError(f"{name} must be an object")
    unknown = set(obj) - fields
    if unknown:
        raise ValueError(f"Unsupported {name} fields: {sorted(map(str, unknown))}")


def validate_audio(tracks: list, assets: dict[str, Path], fps: Fraction, frames: int, mix: dict) -> None:
    """Validate the plan without opening a decoder. Decodability is checked at render time."""
    if type(fps) not in (int, Fraction) or not 0 < fps <= 1000:
        raise ValueError("fps must be a positive Fraction or integer up to 1000")
    if type(frames) is not int or frames < 1 or _at(frames, fps) * 6 > 2**32 - 44:
        raise ValueError("Audio duration must fit one nonempty 24-bit stereo RIFF/WAV")
    if not isinstance(tracks, list) or not isinstance(assets, dict):
        raise ValueError("Expected a list of audio clips and an asset map")
    from . import mixer
    _object(mix, set(_MIX) | {"preset", "dialogue_intervals"} | mixer.FIELDS, "mix")
    mixer.validate(mix)
    for key, value in mix.items():
        if key in mixer.FIELDS:
            continue
        if key == "preset":
            if not isinstance(value, str) or value not in _PRESETS:
                raise ValueError(f"Unsupported mix.preset, choose one of {sorted(_PRESETS)}")
        elif key == "dialogue_intervals":
            if mix.get("preset") != "netflix" or not isinstance(value, list) or not value:
                raise ValueError("Netflix dialogue_intervals needs [start_sample,end_sample] ranges")
            previous = 0
            for pair in value:
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError("Each dialogue interval must contain two 48 kHz sample boundaries")
                _number(pair[0], "dialogue start", previous, _at(frames, fps)-1, integer=True)
                previous = _number(pair[1], "dialogue end", pair[0]+1, _at(frames, fps), integer=True)
        else:
            _number(value, f"mix.{key}", *_MIX[key])
    ids = set()
    for i, t in enumerate(tracks):
        name = f"audio[{i}]"
        _object(t, _TRACK, name)
        uid, source = t.get("id"), t.get("source")
        if not isinstance(uid, str) or not uid.strip() or uid in ids:
            raise ValueError(f"{name}.id must be a unique nonempty string")
        ids.add(uid)
        if "track" in t:
            mixer.identifier(t["track"], name + ".track")
        if "dynamics" in t:
            mixer.check_dynamics(t["dynamics"], name + ".dynamics")
        if not isinstance(source, str) or source not in assets:
            raise ValueError(f"{name}.source must identify a project asset")
        path = Path(assets[source])
        if path.suffix.lower() not in _AUDIO_EXT or not path.is_file():
            raise ValueError(f"{name}.source must be a supported local audio or video file")
        if t.get("role", "fx") not in ("dialogue", "bed", "fx"):
            raise ValueError(f"{name}.role must be dialogue, bed or fx")
        start = _number(t.get("start", 0), name + ".start", 0, frames - 1, integer=True)
        length = _number(t.get("duration"), name + ".duration", 1, frames - start, integer=True)
        source_in = _number(t.get("in", 0), name + ".in", 0, 2**31 - 1, integer=True)
        offset = _number(t.get("envelope_offset", 0), name + ".envelope_offset",
                         0, source_in, integer=True)
        env_length = _number(t.get("envelope_duration", length), name + ".envelope_duration",
                             offset + length, 2**31 - 1, integer=True)
        for key in ("start_samples", "end_samples", "in_samples", "envelope_start_samples"):
            _number(t.get(key, 0), name + "." + key, -(2**31), 2**31-1, integer=True)
        pos, stop, audio_in = sample_span(t, fps)
        if not 0 <= pos < stop <= _at(frames, fps) or audio_in < 0:
            raise ValueError(f"{name} sample range exceeds the timeline or starts before source")
        for side in ("fade_in", "fade_out"):
            if side+"_samples" in t:
                _number(t[side+"_samples"], name+"."+side+"_samples", 2, 2**31-1, integer=True)
                if t.get(side):
                    raise ValueError(f"{name} cannot combine sample and frame {side}")
            if side+"_anchor" in t:
                point = t[side+"_anchor"]
                if side+"_samples" not in t or not isinstance(point, list) or len(point) != 2:
                    raise ValueError(f"{name} bad sample fade anchor")
                _number(point[0], name+".anchor.frame", 0, env_length, integer=True)
                _number(point[1], name+".anchor.sample", -(2**31), 2**31-1, integer=True)
        fi, fo = _fade_edges(t, fps)
        left = fi + t.get("fade_in_samples", 0)
        right = fo - t.get("fade_out_samples", 0)
        # Trims may retain a fade lying partly or wholly outside the visible piece.
        if max(pos, right) < min(stop, left) or fi > pos or fo < stop:
            raise ValueError(f"{name} sample fades overlap or exceed the clip")
        if ("fade_in_anchor" not in t and left > stop) or ("fade_out_anchor" not in t and right < pos):
            raise ValueError(f"{name} sample fade exceeds clip duration")
        for key in ("fade_in", "fade_out"):
            _number(t.get(key, 0), name + "." + key, 0, env_length, integer=True)
        if t.get("fade_in", 0) + t.get("fade_out", 0) > env_length:
            raise ValueError(f"{name} fades overlap")
        _number(t.get("gain_db", 0), name + ".gain_db", -120, 36)
        _number(t.get("pan", 0), name + ".pan", -1, 1)
        keys = t.get("gain_keys", [])
        if not isinstance(keys, list):
            raise ValueError(f"{name}.gain_keys must be a list")
        if keys:
            control(keys, -120, 36, name + ".gain_keys")
            if keys[-1][0] > env_length:
                raise ValueError(f"{name}.gain_keys exceed the envelope duration")
        _validate_eq(t, name)

    if mix.get("preset") == "netflix" and not mix.get("dialogue_intervals") and not any(
        t.get("role") == "dialogue" for t in tracks
    ):
        raise ValueError("Netflix dialogue gate needs role=dialogue clips or dialogue_intervals")


def _validate_eq(t, name):
    for key in ("highpass_hz", "lowpass_hz"):
        if key in t:
            _number(t[key], name + "." + key, 10, 22000)
    if t.get("highpass_hz", 0) >= t.get("lowpass_hz", RATE / 2):
        raise ValueError(f"{name} highpass must be below lowpass")
    if not isinstance(t.get("eq", []), list) or len(t.get("eq", [])) > 16:
        raise ValueError(f"{name}.eq must be a list of at most 16 bands")
    for band in t.get("eq", []):
        _object(band, {"hz", "db", "q"}, name + ".eq")
        _number(band.get("hz"), name + ".eq.hz", 10, 22000)
        _number(band.get("db"), name + ".eq.db", -24, 24)
        _number(band.get("q", 1), name + ".eq.q", 0.1, 50)


def _stream_offset(path):
    """Signed audio start relative to the first video picture, in output samples."""
    path = Path(path).resolve()
    if path.suffix.lower() not in VIDEO:
        return 0
    metadata = _probe(path, "-show_entries",
                      "stream=index,codec_type,start_pts,time_base,start_time:stream_disposition=attached_pic")
    streams = metadata.get("streams", [])
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if not audio or not video:
        return 0

    def start(stream, pts=None):
        if pts is None:
            pts = stream.get("start_pts")
        if pts is not None and stream.get("time_base"):
            return int(pts) * Fraction(stream["time_base"])
        if "start_time" in stream:
            return Fraction(stream["start_time"])
        return None

    # A codec's first packet may include discarded preroll (notably Opus).
    # The PTS of decoded PCM is the origin expected by the sample-based atrim.
    audio_frames = _probe(path, "-select_streams", str(audio["index"]),
                          "-read_intervals", "%+#3", "-show_entries",
                          "frame=best_effort_timestamp,pts").get("frames", [])
    first = audio_frames[0] if audio_frames else {}
    audio_start = start(audio, first.get("best_effort_timestamp", first.get("pts")))
    video_start = start(video)
    if audio_start is None or video_start is None:
        return 0
    delay = (audio_start - video_start) * RATE
    return (2 * delay.numerator + delay.denominator) // (2 * delay.denominator)


def _insert_filters(t):
    filters = []
    for kind in ("highpass", "lowpass"):
        if kind + "_hz" in t:
            filters.append(f"{kind}=f={t[kind + '_hz']}")
    for band in t.get("eq", []):
        filters.append(f"equalizer=f={band['hz']}:t=q:w={band.get('q', 1)}:g={band['db']}")
    if "dynamics" in t:
        from .mixer import compressor
        filters.append(compressor(t["dynamics"]))
    return filters


def _decoder(t, path, first, count, elapsed):
    filters = [
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
        f"atrim=start_sample={first}:end_sample={first + elapsed + count}", "asetpts=PTS-STARTPTS",
    ]
    filters.extend(_insert_filters(t))
    if elapsed:
        # Feed the original preroll through inserts so a split preserves filter state.
        filters.extend((f"atrim=start_sample={elapsed}", "asetpts=PTS-STARTPTS"))
    return [
        ffmpeg(), "-nostdin", "-loglevel", "error", "-xerror", "-threads", "1",
        "-filter_threads", "1", "-protocol_whitelist", "file", "-format_whitelist", _FORMATS,
        "-i", str(Path(path).resolve()), "-map", "0:a:0", "-af", ",".join(filters),
        "-ar", str(RATE), "-ac", "2", "-f", "f32le", "pipe:1",
    ]


def _gain_curve(x, positions, gains, eases):
    """Interpolate dB per sample using the outgoing frame key's easing."""
    result = np.interp(x, positions, gains)
    if not eases:
        return result
    start = max(0, bisect_right(positions, x[0]) - 1)
    for i in range(start, len(positions)-1):
        a, b = positions[i:i+2]
        if a > x[-1]:
            break
        ease = eases[i]
        if ease == "linear":
            continue
        part = slice(max(0, a-x[0]), b-x[0])
        if ease == "hold":
            result[part] = gains[i]
            continue
        u = (x[part] - a) / (b-a)
        if ease == "smooth":
            weight = u*u*(3-2*u)
        else:
            # Invert the same monotonic cubic x(s) used in curves.sample.
            def bezier(t, c1, c2):
                return 3*(1-t)*t*((1-t)*c1 + t*c2) + t**3
            lo, hi = np.zeros_like(u), np.ones_like(u)
            for _ in range(40):
                mid = (lo+hi)/2
                left = bezier(mid, ease[0], ease[2]) < u
                lo, hi = np.where(left, mid, lo), np.where(left, hi, mid)
            weight = bezier((lo+hi)/2, ease[1], ease[3])
        result[part] = gains[i] + (gains[i+1] - gains[i]) * weight
    return result


def _mix_track(bus: BinaryIO, t, path, fps, duck, meter: BinaryIO, delay):
    start = t.get("start", 0)
    pos, sample_end, source_first = sample_span(t, fps)
    count = sample_end - pos
    fi, fo = _fade_edges(t, fps)
    fade_in_n, fade_out_n = t.get("fade_in_samples", 0), t.get("fade_out_samples", 0)
    # A split or trim must not restart a fade or change sample alignment.
    origin = start - t.get("envelope_offset", 0)
    stop = origin + t.get("envelope_duration", t["duration"])
    elapsed = pos - _at(origin, fps)
    remaining = _at(stop, fps) - pos
    fade_in = _at(origin + t.get("fade_in", 0), fps) - _at(origin, fps)
    fade_out = _at(stop, fps) - _at(stop - t.get("fade_out", 0), fps)
    keys = t.get("gain_keys", [])
    if keys:
        positions = [_at(origin + key[0], fps) - pos for key in keys]
        gains = [key[1] for key in keys]
        eases = ([key[2] if len(key) > 2 else "linear" for key in keys]
                 if any(len(key) > 2 for key in keys) else None)
    pan = t.get("pan", 0)
    balance = np.array([min(1, 1 - pan), min(1, 1 + pan)], dtype=float)
    balance *= 10.0 ** (t.get("gain_db", 0) / 20)
    # Map both the clip and the original filter history onto the video's clock.
    # A late audio start consumes time on the bus. It must not shift gain keys,
    # ducking or EQ state, and must not allocate an unbounded delay buffer.
    first = _at(t.get("in", 0) - t.get("envelope_offset", 0), fps) + t.get("in_samples", 0) - delay
    wanted = source_first - delay
    first = min(first, wanted)
    leading = min(count, max(0, -wanted))
    for i in range(0, leading, _BLOCK):
        meter.write(bytes(min(leading - i, _BLOCK) * _STRIDE))
    if leading == count:
        return 0, 0, None, leading
    first = max(first, 0)
    command = _decoder(t, path, first, count - leading, max(0, wanted) - first)
    offset, peak = leading, 0.
    with tempfile.TemporaryFile() as err, subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=err,
    ) as decoder:
        try:
            while raw := decoder.stdout.read(_BLOCK * _STRIDE):
                chunk = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
                if offset + len(chunk) > count or not np.isfinite(chunk).all():
                    raise ValueError(f"Invalid decoded audio in {t['id']}")
                x = np.arange(offset, offset + len(chunk))
                level = np.ones(len(chunk))
                if keys:
                    level *= 10 ** (_gain_curve(x, positions, gains, eases) / 20)
                if fade_in and elapsed + offset < fade_in:
                    level *= np.sin(np.clip((elapsed + x) / (fade_in - 1), 0, 1) * (np.pi / 2))
                if fade_out and offset + len(chunk) > remaining - fade_out:
                    level *= np.sin(np.clip((remaining - 1 - x) / (fade_out - 1), 0, 1) * (np.pi / 2))
                if fade_in_n:
                    phase = np.clip((pos + x - fi) / (fade_in_n - 1), 0, 1)
                    level *= np.sin(phase * (np.pi / 2))
                if fade_out_n:
                    phase = np.clip((fo - 1 - pos - x) / (fade_out_n - 1), 0, 1)
                    level *= np.sin(phase * (np.pi / 2))
                if duck is not None:
                    # Only interpolate the interval we consume, even on very long edits.
                    left = (pos + offset) // _WINDOW
                    right = left + len(chunk) // _WINDOW + 3
                    window = duck[left:right]
                    level *= np.interp((pos + x) / _WINDOW - left, np.arange(len(window)), window)
                bus.seek((pos + offset) * _STRIDE)
                existing = np.frombuffer(bus.read(len(raw)), dtype="<f4").reshape(-1, 2)
                contribution = chunk * level[:, None] * balance
                if not np.isfinite(contribution).all() or np.max(np.abs(contribution)) > np.finfo(np.float32).max:
                    raise ValueError(f"Out-of-range level in {t['id']}")
                peak = max(peak, float(np.max(np.abs(contribution))))
                meter.write(contribution.astype("<f4").tobytes())
                data = existing + contribution
                bus.seek((pos + offset) * _STRIDE)
                bus.write(data.astype("<f4").tobytes())
                offset += len(chunk)
        except BaseException:
            decoder.kill()
            raise
        if decoder.wait():
            err.seek(0)
            msg = err.read(1024).decode("utf-8", "replace").strip()
            raise ValueError(f"Cannot decode audio {t['id']}: {msg}")
    if offset == leading:
        raise ValueError(f"No audio at requested in point for {t['id']}")
    return offset - leading, count - offset, round(20 * math.log10(peak), 3) if peak else None, leading


def _blocks(path):
    with Path(path).open("rb") as stream:
        while data := stream.read(_BLOCK * _STRIDE):
            yield np.frombuffer(data, dtype="<f4").reshape(-1, 2)


def _ducking(path, mix, samples):
    """Dialogue RMS detector, 6 dB soft knee, smoothed attack/release in linear amplitude."""
    envelope = np.ones(1 + (samples + _WINDOW - 1) // _WINDOW)
    attack = math.exp(-5 / mix.get("attack_ms", 20))
    release = math.exp(-5 / mix.get("release_ms", 300))
    threshold = mix.get("duck_threshold_db", -36)
    i = 0
    for block in _blocks(path):
        if len(block) % _WINDOW:
            block = np.pad(block, ((0, -len(block) % _WINDOW), (0, 0)))
        rms_sq = np.mean(block.astype(float).reshape(-1, _WINDOW, 2) ** 2, axis=(1, 2))
        db = 10 * np.log10(np.maximum(rms_sq, 1e-15))
        amount = np.clip((db - threshold + 3) / 6, 0, 1)
        for target in 10 ** (mix["duck_db"] * amount / 20):
            ratio = attack if target < envelope[i] else release
            envelope[i + 1] = target + (envelope[i] - target) * ratio
            i += 1
    return envelope


def _meter_command(path=None, raw=False, limit=None):
    """Meter the unprocessed mix and a fourfold 48 kHz peak branch separately."""
    options = (["-f", "f32le", "-ar", str(RATE), "-ac", "2"] if raw else
               ["-format_whitelist", _FORMATS])
    protocol, source = ("pipe", "pipe:0") if path is None else ("file", str(path.resolve()))
    trim = "" if limit is None else f"atrim=end_sample={int(limit)},"
    # Very short edits still need one 100 ms metadata packet and sufficient
    # interpolation history. Padding never reaches the 400 ms loudness gate.
    graph = ("[0:a:0]aresample=48000:osf=dbl," + trim + "asplit=2[i][p];"
             "[i]apad=whole_len=4800,ebur128=metadata=1,ametadata=print:key=lavfi.r128.I:file=i.txt[loud];"
             "[p]apad=whole_len=96,aresample=192000:osf=dbl,astats=metadata=1:reset=0:measure_perchannel=none:"
             "measure_overall=Peak_level,ametadata=print:key=lavfi.astats.Overall.Peak_level:file=p.txt[peak]")
    return [ffmpeg(), "-nostdin", "-v", "error", "-xerror", "-filter_complex_threads", "1",
            "-protocol_whitelist", protocol, *options, "-i", source, "-filter_complex", graph,
            "-map", "[loud]", "-map", "[peak]", "-f", "null", "-"]


def _meter_result(folder, stderr, returncode):
    if returncode:
        raise ValueError(f"Audio measurement failed: {stderr[-500:]}")
    def final(file, key):
        value = None
        with (Path(folder)/file).open() as stream:
            for line in stream:
                if line.startswith(key+"="):
                    value = float(line.partition("=")[2])
        if value == -math.inf:
            return None
        if value is None or not math.isfinite(value):
            raise ValueError(f"Audio measurement unavailable: {key}")
        return value
    loudness = final("i.txt", "lavfi.r128.I")
    peak = final("p.txt", "lavfi.astats.Overall.Peak_level")
    # The EBU integrator's lower sentinel also applies before its first 400 ms block.
    return (loudness if loudness is not None and loudness > -70 else None), peak


def _measure(path, raw=False, limit=None):
    with tempfile.TemporaryDirectory(prefix=".meter-") as folder:
        result = subprocess.run(_meter_command(path, raw, limit), cwd=folder, capture_output=True, text=True)
        return _meter_result(folder, result.stderr, result.returncode)


def _dialogue_gate(mix, tracks, fps):
    if mix.get("preset") != "netflix":
        return None
    regions = mix.get("dialogue_intervals")
    if regions is None:
        regions = sorted(sample_span(t, fps)[:2] for t in tracks if t.get("role") == "dialogue")
    merged = []
    for start, stop in regions:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], stop)
        else:
            merged.append([start,stop])
    return {"source": "explicit_samples" if "dialogue_intervals" in mix else "dialogue_clip_spans",
            "intervals": merged, "rate": RATE, "samples": sum(b-a for a,b in merged),
            "method": "EBU R128 on concatenated full-mix dialogue intervals. Peak covers full programme.",
            "certified": False}


def _levels(path, gate=None, raw=False, limit=None):
    programme, peak = _measure(path, raw=raw, limit=limit)
    if gate is None:
        return programme, peak, programme
    if gate["samples"] < 19200:
        return None, peak, programme
    # Use sample-accurate boundaries on the actual mixed programme, including
    # music under dialogue. Never infer speech from a full-programme meter.
    with tempfile.TemporaryDirectory(prefix=".dialogue-") as tmp:
        pcm = path
        if not raw:
            pcm = Path(tmp)/"decoded.f32"
            result = subprocess.run([ffmpeg(), "-v", "error", "-nostdin", "-xerror",
                "-protocol_whitelist", "file", "-format_whitelist", _FORMATS,
                "-i", str(path.resolve()), "-map", "0:a:0", "-ar", str(RATE),
                "-ac", "2", "-f", "f32le", str(pcm)], capture_output=True)
            if result.returncode:
                raise ValueError("Dialogue decode failed: "+result.stderr.decode(errors="replace")[-500:])
        target = Path(tmp)/"gate.f32"
        with pcm.open("rb") as source, target.open("wb") as out:
            for start, stop in gate["intervals"]:
                source.seek(start*_STRIDE)
                count = (stop-start)*_STRIDE
                while count:
                    buf = source.read(min(count, _BLOCK*_STRIDE))
                    if not buf:
                        raise ValueError("Dialogue gate exceeds decoded programme")
                    out.write(buf)
                    count -= len(buf)
        gated, _ = _measure(target, raw=True)
    return gated, peak, programme


def _meter_track(bus, track, path, fps, duck, ceiling, delay):
    """Analyze each clip after fader, EQ, pan and ducking without storing another stem."""
    with tempfile.TemporaryDirectory(prefix=".meter-") as folder, tempfile.TemporaryFile() as log, subprocess.Popen(
        _meter_command(raw=True), cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,
    ) as meter:
        try:
            samples, missing, sample_peak, leading = _mix_track(
                bus, track, path, fps, duck, meter.stdin, delay)
            meter.stdin.close()
        except BrokenPipeError as exc:
            raise ValueError(f"Audio meter stopped on {track['id']}") from exc
        except BaseException:
            meter.kill()
            raise
        meter.wait()
        log.seek(0)
        loudness, peak = _meter_result(folder, log.read().decode(errors="replace"), meter.returncode)
    pos, stop, source_first = sample_span(track, fps)
    if missing or leading:
        fi, fo = _fade_edges(track, fps)
        for start, end in ((fi, fi+track.get("fade_in_samples", 0)),
                           (fo-track.get("fade_out_samples", 0), fo)):
            for gap, limit in ((pos, pos+leading), (stop-missing, stop)):
                if max(start, gap) < min(end, limit):
                    raise ValueError(f"Insufficient decoded samples for fade in {track['id']}")
    highest = max((x for x in (sample_peak, peak) if x is not None), default=None)
    if highest is None:
        peak_status = "silent"
    elif highest > 0:
        peak_status = "above_zero"
    elif highest > ceiling:
        peak_status = "above_ceiling"
    else:
        peak_status = "ok"
    return {
        "role": track.get("role", "fx"), "integrated_lufs": loudness, "true_peak_db": peak,
        "start_sample": pos, "end_sample_exclusive": stop, "in_sample": source_first,
        "fade_in_samples": track.get("fade_in_samples", 0), "fade_out_samples": track.get("fade_out_samples", 0),
        "sample_peak_db": sample_peak, "peak_status": peak_status, "silent": highest is None,
        "samples": samples, "short": bool(missing), "padded_samples": missing,
        "source_offset_samples": delay, "leading_silence_samples": leading,
    }


def measure_audio(path: Path, mix=None) -> dict:
    """Recheck loudness and peak of the first audio stream, e.g. after AAC encoding."""
    path = Path(path).resolve()
    if path.suffix.lower() not in _AUDIO_EXT or not path.is_file():
        raise ValueError("Expected a local audio or video file")
    mix = mix or {}
    gate = mix.get("dialogue_gate")
    loudness, peak, programme = _levels(path, gate, limit=mix.get("samples"))
    report = {"integrated_lufs": loudness, "true_peak_db": peak, "silent": peak is None,
              "programme_integrated_lufs": programme, "dialogue_gate": gate}
    if mix:
        target, ceiling = mix.get("target_lufs"), mix.get("peak_db", -1)
        tolerance = mix.get("tolerance_lu", _TOLERANCE)
        error = None if loudness is None or target is None else round(loudness-target, 3)
        peak_ok = peak is None or peak <= ceiling
        status = ("above_ceiling" if not peak_ok else "unrequested" if target is None else
                  "silent" if peak is None else "unmeasurable" if error is None else
                  "met" if abs(error) <= tolerance else "out_of_tolerance")
        report.update(preset=mix.get("preset"), target_lufs=target, peak_db=ceiling,
                      loudness_unit=mix.get("loudness_unit","LUFS"), peak_oversample=4,
                      tolerance_lu=tolerance, loudness_error_lu=error, peak_met=peak_ok,
                      target_status=status, target_met=status=="met" if target is not None else None)
    return report


def _peak(path):
    peak = 0.0
    for block in _blocks(path):
        if not np.isfinite(block).all():
            raise ValueError("Non-finite samples on the mix bus")
        peak = max(peak, float(np.max(np.abs(block))))
    return 20 * math.log10(peak) if peak else None


def _write_pcm(path, dest, gain_db):
    scale = 2**23 * 10 ** (gain_db / 20)
    peak = 0
    with wave.open(str(dest), "wb") as stream:
        stream.setparams((2, 3, RATE, 0, "NONE", "not compressed"))
        for block in _blocks(path):
            codes = np.rint(block.astype(float) * scale).clip(-2**23, 2**23 - 1).astype("<i4")
            peak = max(peak, int(np.max(np.abs(codes))))
            packed = codes.view("u1").reshape(-1, 4)[:, :3]
            stream.writeframesraw(packed.tobytes())
    return round(20 * math.log10(peak / 2**23), 3) if peak else None


def _sum_clips(path, tracks, assets, fps, mix, samples, ceiling, short, track_meters, delays,
               *, duck=None, detect=True):
    with path.open("w+b") as bus:
        bus.truncate(samples * _STRIDE)
        for role in ("dialogue", "bed", "fx"):
            for track in tracks:
                if track.get("role", "fx") != role:
                    continue
                source = assets[track["source"]]
                if source not in delays:
                    delays[source] = _stream_offset(source)
                meter = _meter_track(bus, track, source, fps,
                                     duck if role == "bed" else None, ceiling, delays[source])
                track_meters[track["id"]] = meter
                if meter["short"]:
                    short[track["id"]] = meter["padded_samples"]
            if detect and role == "dialogue" and mix.get("duck_db", 0) < 0:
                bus.flush()
                duck = _ducking(path, mix, samples)


def render_audio(tracks, assets, fps, frames, mix, out: Path) -> dict:
    """Mix to a fresh WAV in fixed-size blocks with file-backed float buses."""
    validate_audio(tracks, assets, fps, frames, mix)
    preset = mix.get("preset")
    mix = {**_PRESETS.get(preset, {}), **mix}
    target, ceiling = mix.get("target_lufs"), mix.get("peak_db", -1.)
    tolerance = mix.get("tolerance_lu", _TOLERANCE)
    gate = _dialogue_gate(mix, tracks, fps)
    scope = "manual"
    if preset == "theatrical":
        scope = "house_preview"
    elif preset in ("broadcast","ebu_r128"):
        scope = "broadcast_reference" if (target, ceiling, tolerance) == (-23., -1., 1.) else "custom"
    elif preset:
        scope = "dialogue_reference" if preset == "netflix" else "programme_reference"
        if any(mix[k] != v for k, v in _PRESETS[preset].items()):
            scope = "custom"
    out = Path(out)
    if out.exists() or out.is_symlink():
        raise ValueError(f"Audio output already exists: {out.name}")
    samples = _at(frames, fps)
    short, track_meters, delays = {}, {}, {}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".mix-", dir=out.parent) as tmp:
        path, wav = Path(tmp) / "mix.f32", Path(tmp) / "master.wav"
        routing = {}
        if any(k in mix for k in ("channels", "buses", "reverb", "delay")) or any(
                "track" in t for t in tracks):
            from . import mixer
            routing = mixer.render(path, tracks, assets, fps, mix, samples, ceiling, short,
                                   track_meters, delays)
        else:
            _sum_clips(path, tracks, assets, fps, mix, samples, ceiling, short, track_meters, delays)

        sample_peak = _peak(path)
        loudness, true_peak, _ = _levels(path, gate, raw=True)
        gain = 0.0
        if target is not None and loudness is not None:
            gain = target - loudness
        # Preserve transients with one static gain change, reserving 0.02 dB for metering precision.
        peak = max((v for v in (sample_peak, true_peak) if v is not None), default=-math.inf)
        headroom = ceiling - peak - 0.02
        applied = min(headroom, gain)
        limited = applied < gain
        final_sample_peak = _write_pcm(path, wav, applied)
        final_lufs, final_tp, final_programme = _levels(wav, gate)
        # Near the absolute gate, a gain change can alter which blocks contribute
        # to the LUFS measurement. Keep only a demonstrably better second pass.
        if target is not None and final_lufs is not None and abs(target - final_lufs) > _TOLERANCE:
            proposed = applied + (target - final_lufs)
            correction = min(headroom, proposed)
            if abs(correction - applied) > .001:
                trial = Path(tmp) / "correction.wav"
                trial_peak = _write_pcm(path, trial, correction)
                trial_lufs, trial_tp, trial_programme = _levels(trial, gate)
                if (trial_lufs is not None and trial_tp is not None and trial_tp <= ceiling
                        and abs(target - trial_lufs) < abs(target - final_lufs)):
                    wav, applied, limited = trial, correction, correction < proposed
                    final_lufs, final_tp, final_sample_peak = trial_lufs, trial_tp, trial_peak
                    final_programme = trial_programme
        if final_tp is not None and final_tp > ceiling:
            raise ValueError("Measured true peak exceeds requested ceiling")
        os.link(wav, out)

    silent = final_sample_peak is None
    error = round(final_lufs - target, 3) if final_lufs is not None and target is not None else None
    if target is None:
        status = "unrequested"
    elif silent:
        status = "silent"
    elif error is None:
        status = "unmeasurable"
    elif abs(error) <= tolerance:
        status = "met"
    else:
        status = "peak_limited" if limited else "out_of_tolerance"
    return {
        "samples": samples, "sample_rate": RATE, "channels": 2, "bits": 24,
        "integrated_lufs": final_lufs, "true_peak_db": final_tp,
        "sample_peak_db": final_sample_peak,
        "applied_gain_db": round(applied, 3), "peak_limited": limited,
        "preset": preset, "preset_scope": scope, "peak_db": ceiling, "target_lufs": target,
        "loudness_unit": "LKFS" if preset in ("atsc", "atsc_a85", "netflix") else "LUFS",
        "target_met": status == "met" if target is not None else None, "target_status": status,
        "loudness_error_lu": error, "tolerance_lu": tolerance, "silent": silent,
        "dialogue_gate": gate, "programme_integrated_lufs": final_programme,
        "peak_oversample": 4, "peak_met": final_tp is None or final_tp <= ceiling,
        "short_tracks": short, "track_meters": track_meters, **routing,
    }
