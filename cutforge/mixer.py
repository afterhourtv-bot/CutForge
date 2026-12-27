"""File-backed 48 kHz channel strips, submixes and post-fader wet returns.

Each channel feeds one dry output and either/both shared effects. Both returns
feed the master directly. No names in the JSON are used as paths or filters.
The timeline end truncates tails, so leave room for a decay when required.
"""
from __future__ import annotations

from collections import defaultdict
import math
import os
import subprocess

import numpy as np

from . import audio
from .audio import RATE, _number, _object, _STRIDE


FIELDS = {"channels", "buses", "reverb", "delay"}
_INSERTS = {"eq", "highpass_hz", "lowpass_hz", "dynamics", "gain_db", "pan"}
_DYNAMICS = {"threshold_db": (-60, 0), "ratio": (1, 20), "attack_ms": (.01, 2000),
             "release_ms": (.01, 9000), "makeup_db": (0, 36)}
_FX = {"reverb": {"predelay_ms": (0, 500), "decay_ms": (100, 10000)},
       "delay": {"time_ms": (1, 5000), "feedback": (0, .98)}}


def identifier(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} needs a nonempty string")


def _parameters(obj, limits, name):
    _object(obj, set(limits), name)
    for key, val in obj.items():
        _number(val, name + "." + key, *limits[key])


def check_dynamics(settings, name):
    _parameters(settings, _DYNAMICS, name)


def validate(mix):
    for fx, limits in _FX.items():
        _parameters(mix.get(fx, {}), limits, "mix." + fx)
    for group in ("buses", "channels"):
        mapping = mix.get(group, {})
        if not isinstance(mapping, dict):
            raise ValueError(f"mix.{group} must map names to mixer settings")
        for key, settings in mapping.items():
            identifier(key, "mix." + group)
            name = f"mix.{group}.{key}"
            if group == "buses" and key == "master":
                raise ValueError("master is a reserved bus name")
            allowed = _INSERTS | ({"bus", "sends"} if group == "channels" else set())
            _object(settings, allowed, name)
            audio._validate_eq(settings, name)
            if "dynamics" in settings:
                check_dynamics(settings["dynamics"], name + ".dynamics")
            _number(settings.get("gain_db", 0), name + ".gain_db", -120, 36)
            _number(settings.get("pan", 0), name + ".pan", -1, 1)
            bus = settings.get("bus", "master")
            identifier(bus, name + ".bus")
            if bus != "master" and bus not in mix.get("buses", {}):
                raise ValueError(f"{name} unknown output bus {bus}")
            _parameters(settings.get("sends", {}), {fx: (-120, 12) for fx in _FX},
                        name + ".sends")


def compressor(settings):
    """Stereo-linked, hard-knee peak compression. Numeric parameters validated above."""
    threshold = 10 ** (settings.get("threshold_db", -18) / 20)
    makeup = 10 ** (settings.get("makeup_db", 0) / 20)
    return (f"acompressor=threshold={threshold}:ratio={settings.get('ratio', 3)}:"
            f"attack={settings.get('attack_ms', 10)}:release={settings.get('release_ms', 150)}:"
            f"makeup={makeup}:knee=1:link=maximum:detection=peak")


class _Line:
    """Block-independent feedback delay with optional allpass output."""
    def __init__(self, lag, gain=0., diffuse=False):
        self.history = np.zeros(lag, np.float64)
        self.gain = gain
        self.diffuse = diffuse

    def __call__(self, x):
        d = len(self.history)
        memory = np.concatenate((self.history, x))
        if self.gain:
            for i in range(0, len(x), d):
                n = min(d, len(x) - i)
                memory[d+i:d+i+n] += self.gain * memory[i:i+n]
        self.history[:] = memory[-d:]
        delayed = memory[:len(x)]
        if self.diffuse:
            return delayed - self.gain * memory[d:]
        return delayed


def _effect(name, settings):
    """One stateful processor per stereo side. Return signal contains no dry path."""
    if name == "delay":
        lag = round(settings.get("time_ms", 250) * RATE / 1000)
        lines = [_Line(lag, settings.get("feedback", .3)) for _ in range(2)]
        return lambda x: np.column_stack([line(x[:, i]) for i, line in enumerate(lines)])

    # Schroeder topology. A loop of length d decays by 60 dB after RT60 samples.
    pre = round(settings.get("predelay_ms", 12) * RATE / 1000)
    rt60 = settings.get("decay_ms", 1200) * RATE / 1000
    sides = []
    # Distinct prime lengths avoid a common sample period on either side.
    for times, diffusors in (
        ((1213, 1297, 1429, 1559, 1619, 1741, 1871, 1999), (557, 433, 313, 181)),
        ((1249, 1361, 1471, 1597, 1657, 1777, 1907, 2039), (593, 467, 347, 223)),
    ):
        combs = [_Line(d, 10 ** (-3 * d / rt60)) for d in times]
        diffusion = [_Line(d, .55, True) for d in diffusors]
        sides.append((_Line(pre) if pre else None, combs, diffusion))

    def reverb(x):
        result = np.empty_like(x, dtype=np.float64)
        for i, (predelay, combs, diffusion) in enumerate(sides):
            signal = x[:, i] * .85 + x[:, 1-i] * .15
            if predelay:
                signal = predelay(signal)
            wet = sum(line(signal) * math.sqrt((1-line.gain**2)/len(combs)) for line in combs)
            for line in diffusion:
                wet = line(wet)
            result[:, i] = wet
        return result
    return reverb


def _zero(path, samples):
    with path.open("wb") as stream:
        stream.truncate(samples * _STRIDE)


def _strip(path, settings, label):
    """Process the continuous channel/bus stem, retaining filter history across edits."""
    filters = audio._insert_filters(settings)
    if "gain_db" in settings:
        filters.append(f"volume={settings['gain_db']}dB:precision=double")
    if "pan" in settings:
        pan = settings["pan"]
        filters.append(f"pan=stereo|c0={min(1, 1-pan)}*c0|c1={min(1, 1+pan)}*c1")
    if not filters:
        return
    filtered = path.with_suffix(".processed")
    args = [audio.ffmpeg(), "-nostdin", "-v", "error", "-xerror", "-filter_threads", "1",
            "-protocol_whitelist", "file", "-f", "f32le", "-ar", str(RATE), "-ac", "2",
            "-i", str(path), "-af", ",".join(filters), "-f", "f32le", str(filtered)]
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode or filtered.stat().st_size != path.stat().st_size:
        raise ValueError(f"Insert processing failed on {label}: {result.stderr[-400:]}")
    filtered.replace(path)


def _meter(path, **details):
    loudness, peak = audio._measure(path, raw=True)
    return dict(active=True, integrated_lufs=loudness, true_peak_db=peak,
                silent=peak is None, **details)


def _accumulate(target, source, db=0.):
    scale = 10 ** (db/20)
    with target.open("r+b") as bus:
        for chunk in audio._blocks(source):
            start = bus.tell()
            data = np.frombuffer(bus.read(chunk.nbytes), "<f4").reshape(-1, 2)
            out = data + chunk.astype(np.float64) * scale
            if not np.isfinite(out).all() or np.abs(out).max() > np.finfo(np.float32).max:
                raise ValueError("Non-finite or out-of-range mixer signal")
            bus.seek(start)
            bus.write(out.astype("<f4").tobytes())


def _sidechain(path, clips, assets, fps, mix, samples, offsets):
    """Tap post-clip, pre-channel dialogue, independent of channel/bus order."""
    if mix.get("duck_db", 0) >= 0:
        return None
    _zero(path, samples)
    with path.open("r+b") as detector, open(os.devnull, "wb") as sink:
        for clip in clips:
            if clip.get("role") == "dialogue":
                source = assets[clip["source"]]
                if source not in offsets:
                    offsets[source] = audio._stream_offset(source)
                audio._mix_track(detector, clip, source, fps, None, sink, offsets[source])
    return audio._ducking(path, mix, samples)


def render(path, tracks, assets, fps, mix, samples, ceiling, short, track_meters, delays):
    """Reuse one stem per routing level so storage scales with length, not track count."""
    channels = mix.get("channels", {})
    buses = mix.get("buses", {})
    strips, groups = defaultdict(list), defaultdict(list)
    for clip in tracks:
        strips[clip.get("track", "A1")].append(clip)
    for key in sorted(strips):
        groups[channels.get(key, {}).get("bus", "master")].append(key)
    channel_meters = {k: {"active": False} for k in sorted(channels)}
    bus_meters = {k: {"active": False} for k in sorted(buses)}
    sends, returns = {}, {}
    channel = path.with_name("channel.f32")
    bus = path.with_name("submix.f32")
    _zero(path, samples)
    duck = _sidechain(channel, tracks, assets, fps, mix, samples, delays)
    for name in sorted(groups):
        output = path if name == "master" else bus
        if output == bus:
            _zero(bus, samples)
        for key in groups[name]:
            settings = channels.get(key, {})
            clips = strips[key]
            audio._sum_clips(channel, clips, assets, fps, mix, samples, ceiling, short,
                             track_meters, delays, duck=duck, detect=False)
            _strip(channel, settings, "channel " + key)
            channel_meters[key] = _meter(channel, clips=[c["id"] for c in clips], bus=name,
                                         sends=settings.get("sends", {}))
            _accumulate(output, channel)
            for fx, level in settings.get("sends", {}).items():
                if fx not in sends:
                    sends[fx] = path.with_name(fx + ".f32")
                    _zero(sends[fx], samples)
                _accumulate(sends[fx], channel, level)
        if output == bus:
            _strip(bus, buses[name], "bus " + name)
            bus_meters[name] = _meter(bus, channels=groups[name])
            _accumulate(path, bus)
    for fx in sorted(sends):
        process = _effect(fx, mix.get(fx, {}))
        with channel.open("wb") as wet:
            for block in audio._blocks(sends[fx]):
                wet.write(process(block.astype(np.float64)).astype("<f4").tobytes())
        returns[fx] = _meter(channel)
        _accumulate(path, channel)
    return dict(channel_meters=channel_meters, bus_meters=bus_meters, return_meters=returns)
