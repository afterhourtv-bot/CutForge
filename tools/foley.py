"""Deterministic UMBRA sound effects. No samples, music, external service or model."""
from __future__ import annotations

import argparse
import json
import wave
from pathlib import Path

import numpy as np

RATE = 48_000
SPF = RATE // 24


def _noise(rng, n, low, high, slope=0.0):
    """Band-limited texture with a power-law spectral tilt."""
    f = np.fft.rfftfreq(n, 1 / RATE)
    x = np.fft.rfft(rng.normal(size=n))
    x *= (f + 1) ** (-slope) / np.sqrt((1 + (low / (f + 1))**8) * (1 + (f / high)**8))
    x[0] = 0
    y = np.fft.irfft(x, n)
    return y / max(1e-10, np.std(y))


def _wind(rng, n, low, high, width, slope=0.0):
    mono = _noise(rng, n, low, high, slope)
    sides = np.stack([_noise(rng, n, low, high, slope) for _ in range(2)], axis=1)
    return mono[:, None] + width * sides


def _motion(t, *points):
    """Sonic envelopes defined in seconds."""
    return np.interp(t, *zip(*points))[:, None]


def _room(rng, x, decay, amount):
    """Asymmetric early reflections, followed by a diffuse, damped stereo tail."""
    length = int(RATE * decay)
    n = 1 << (len(x) + length - 2).bit_length()
    excitation = np.fft.rfft(x.mean(axis=1), n)
    age = np.arange(length) / RATE
    reflections = []
    for _ in range(2):
        ir = _noise(rng, length, 180, 4500, .35) * np.exp(-age * 10 / decay)
        ir += _noise(rng, length, 54, 800, .18) * np.exp(-age * 6 / decay)
        ir[age < .057] = 0
        ir /= np.linalg.norm(ir)
        for distance, gain in ((.034, .35), (.072, -.28), (.165, .2), (.229, -.15)):
            ir[int(RATE * (distance + rng.uniform(-.01, .01)))] += gain
        reflections.append(np.fft.irfft(excitation * np.fft.rfft(ir, n), n)[:len(x)])
    return x + amount * np.stack(reflections, axis=1)


def _scatter(rng, x, start, end, count, *, water=False):
    """Microscopic mineral collisions or air bubbles, each with a different resonance."""
    for _ in range(count):
        pos = round(RATE * rng.uniform(start, end))
        life = rng.uniform(.003, .014) if water else rng.uniform(.001, .009)
        size = min(len(x) - pos, int(RATE * life * 7))
        t = np.arange(size) / RATE
        if water:
            f = np.clip(rng.lognormal(np.log(1050), .55), 310, 3800)
            body = np.sin(2 * np.pi * f * t * (1 + 3.1 * t))
            body += .23 * rng.normal(size=size)
        else:
            f = rng.uniform(1350, 4300)
            body = .4 * np.sin(2 * np.pi * f * t) + rng.normal(size=size)
            body += .18 * np.sin(2 * np.pi * f * 1.718 * t)
        body *= (1 - np.exp(-t * 6100)) * np.exp(-t / life)
        position = rng.uniform(.08, 1.49)
        gain = rng.uniform(.12, 1) ** 2
        x[pos:pos + size] += gain * body[:, None] * [np.cos(position), np.sin(position)]


def _cavern(rng, t):
    n = len(t)
    air = _wind(rng, n, 38, 107, .14, .5)
    air += .47 * _wind(rng, n, 140, 420, .75, .65)
    air += .15 * _wind(rng, n, 530, 3000, 1.4, .65)
    gust = .8 + .2 * np.tanh(_noise(rng, n, .3, 1.8))
    return air * gust[:, None]


def _fracture(rng, t):
    n = len(t)
    contact = .5 + .43 * np.tanh(_noise(rng, n, 3, 21))
    metal = .11 * _wind(rng, n, 700, 4100, .25, .4)
    for low, high, level in ((170, 290, .27), (431, 480, .13), (1770, 1990, .049)):
        metal += level * _wind(rng, n, low, high, .38)
    metal *= contact[:, None] * _motion(
        t, (0, 0), (.46, .25), (.67, 1), (1.25, .17), (1.75, .68),
        (2.1, .44), (2.59, 1.35), (2.9, .08), (3.2, 0),
    )
    grain = np.zeros_like(metal)
    for a, b, count in ((.32, .68, 95), (.65, .76, 91), (1.49, 1.7, 32), (2.23, 2.69, 147)):
        _scatter(rng, grain, a, b, count)
    return _room(rng, metal + grain * .19, 1.42, .68)


def _water(rng, t):
    n = len(t)
    surface = .6 * _wind(rng, n, 115, 650, .58, .54)
    surface += .32 * _wind(rng, n, 800, 5800, 1.25, .5)
    surface *= (.66 + .34 * np.tanh(_noise(rng, n, 1.4, 7)))[:, None]
    surface *= _motion(t, (0, 0), (.51, .3), (1.35, 1), (1.75, .8), (2.45, .2), (3.28, 0))
    spray = np.zeros_like(surface)
    for a, b, count in ((.56, 1.47, 103), (1.38, 1.92, 181), (2.13, 2.66, 49)):
        _scatter(rng, spray, a, b, count, water=True)
    flow = surface + .64 * spray
    pan = np.interp(t, [0, 1.3, 2.72], [.78, .48, .19])
    flow *= np.column_stack((pan, 1 - pan))
    return _room(rng, flow, 1.9, .51)


def _vacuum(rng, t):
    n = len(t)
    rush = .8 * _wind(rng, n, 54, 168, .19)
    rush += .5 * _wind(rng, n, 190, 450, .53)
    sweep = np.interp(t, [0, .7, 1.35, 1.76, 1.8], [0, .06, .23, 1, 0])
    rush += sweep[:, None] * .34 * _wind(rng, n, 620, 4150, 1)
    pan = np.interp(t, [.5, 1.4, 1.77], [.1, .85, .5])
    return rush * sweep[:, None] * np.column_stack((pan, 1 - pan))


def _impact(rng, t):
    n = len(t)
    # A single transient with quickly falling pressure, then enclosure vibration.
    pressure = 2 * np.pi * (35 * t + 9 * (1 - np.exp(-t * 12)))
    impulse = (1 - np.exp(-t * 240)) * (
        2.0 * np.sin(pressure) * np.exp(-t * 3.35) +
        .55 * np.sin(pressure * 2.13) * np.exp(-t * 4.7)
    )
    hit = impulse[:, None] + .82 * _wind(rng, n, 53, 178, .21) * np.exp(-t[:, None] * 2)
    hit += .72 * _wind(rng, n, 193, 1220, .4) * np.exp(-t[:, None] * 11)
    hit += .6 * _wind(rng, n, 1000, 6400, .7) * np.exp(-t[:, None] * 52)
    hit += .24 * _wind(rng, n, 72, 450, .78, .5) * np.exp(-t[:, None] * .9)
    hit *= (1 - np.exp(-t[:, None] * 1400))
    debris = np.zeros_like(hit)
    _scatter(rng, debris, .12, .47, 113)
    _scatter(rng, debris, .64, 1.52, 60)
    _scatter(rng, debris, 1.55, 2.41, 21)
    return _room(rng, hit + debris * .085, 3.7, .67)


def build(out: Path) -> dict:
    """Create separate stereo stems and return an editable CutForge audio fragment."""
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    plan = {
        "assets": {}, "audio": [],
        "mix": {"target_lufs": -16, "peak_db": -1.6},
    }
    # Stem, seed, generator, start frame, length, gain dB, fades, clip-relative automation.
    cues = [
        ("cavern", 411, _cavern, 0, 238, -9, 9, 47,
         [[0, -3], [36, 0], [67, 2], [87, -3], [108, -4], [119, -14], [129, 2], [184, 0]]),
        ("fracture", 783, _fracture, 0, 100, -5, 2, 17, []),
        ("tide", 196, _water, 48, 120, -5, 6, 28, [[0, 0], [54, 0], [71, -12]]),
        ("vacuum", 108, _vacuum, 74, 44, -4, 3, 1, []),
        ("impact", 950, _impact, 120, 118, 0, 0, 36, []),
    ]
    for uid, seed, effect, start, frames, db, fade_in, fade_out, keys in cues:
        path = out / f"foley-{uid}.wav"
        t = np.arange(frames * SPF) / RATE
        data = effect(np.random.default_rng(seed), t)
        # Restrained soft saturation contains unusually sharp individual grains.
        data = np.tanh(data / (np.max(np.abs(data)) * .67))
        data[0] = data[-1] = 0
        pcm = np.rint(data * 26800).astype("<i2")
        with path.open("xb") as raw, wave.open(raw, "wb") as handle:
            handle.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
            handle.writeframes(pcm.tobytes())
        asset_id = f"foley_{uid}"
        plan["assets"][asset_id] = path.name
        plan["audio"].append({
            "id": uid, "source": asset_id, "role": "bed" if uid == "cavern" else "fx",
            "start": start, "duration": frames, "gain_db": db, "fade_in": fade_in,
            "fade_out": fade_out, "gain_keys": keys,
        })
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    folder = parser.parse_args().out
    fragment = build(folder)
    with (folder / "foley.json").open("x") as handle:
        json.dump(fragment, handle, indent=2)
        handle.write("\n")
