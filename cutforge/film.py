"""Frame-local film effects in linear-light RGB. Inputs and outputs are unpremultiplied."""

from __future__ import annotations

import math

import cv2
import numpy as np

from .curves import number
from . import seeds

PARAMS = {
    "print_stock": {"amount": (0, 1), "contrast": (.5, 3), "warmth": (-1, 1), "saturation": (0, 2)},
    "gate_weave": {"amount": (0, 1), "horizontal_px": (0, 64), "vertical_px": (0, 64),
                   "rotation_deg": (0, 5), "period": (1, 240), "seed": (0, seeds.MAX_SEED)},
    "grain": {"amount": (0, .25), "size": (.25, 8), "roughness": (0, 1),
              "chroma": (0, 1), "seed": (0, seeds.MAX_SEED)},
    "halation": {"amount": (0, 2), "radius": (.25, 256), "threshold": (0, 64), "knee": (0, 1)},
    "bloom": {"amount": (0, 1), "radius": (.25, 256), "threshold": (0, 64), "knee": (0, 1)},
}

_DEFAULTS = {
    "print_stock": {"amount": 1., "contrast": 1.32, "warmth": .28, "saturation": 1.06},
    "gate_weave": {"amount": 1., "horizontal_px": .75, "vertical_px": .55,
                   "rotation_deg": .035, "period": 4., "seed": 0},
    "grain": {"amount": .015, "size": 1., "roughness": .45, "chroma": .12, "seed": 0},
    "halation": {"amount": .22, "radius": 9., "threshold": .6, "knee": .25},
    "bloom": {"amount": .18, "radius": 15., "threshold": .65, "knee": .35},
}
_Y_709 = np.array([[.2126, .7152, .0722]], np.float32)
_Y_AP1 = np.array([[.2722287168, .6740817658, .0536895174]], np.float32)


def _transfer(rgb, power):
    """Signed extension of a display power law; preserve negative and HDR values."""
    return np.copysign(np.power(np.abs(rgb), np.float32(power)), rgb)


def _texture(rng, height, width, sigma):
    # L2-normalize each separable kernel: white noise of variance one stays at
    # unit variance for all radii. Draw a margin so edge grains aren't mirrored.
    pad = max(1, math.ceil(3.5 * sigma))
    kernel = cv2.getGaussianKernel(2 * pad + 1, sigma, cv2.CV_32F)
    kernel /= np.linalg.norm(kernel)
    field = rng.standard_normal((height + 2 * pad, width + 2 * pad), dtype=np.float32)
    filtered = cv2.sepFilter2D(field, -1, kernel, kernel)
    return filtered[pad:-pad, pad:-pad]


def _grain(rgb, luminance, p, t, index):
    """Correlated emulsion density fluctuations with a mid-exposure variance peak."""
    h, w = luminance.shape
    rng = np.random.Generator(np.random.PCG64([p["seed"], t, index]))
    size = p["size"]
    # Independent bands, mixed at constant variance, are shared by all three layers.
    angle = (.12 + .76 * p["roughness"]) * math.pi / 2
    joint = _texture(rng, h, w, .40 * size) * math.cos(angle)
    joint += _texture(rng, h, w, 1.12 * size) * math.sin(angle)
    chroma = p["chroma"]
    joint *= math.sqrt(1 - chroma * chroma)

    # Finite grain occupancy u has variance proportional to u(1-u).
    # Roll off the relative density response in the shoulder. For small amounts
    # the absolute linear RMS peaks at 18% gray with amplitude near 'amount'.
    u = luminance / (luminance + .18)
    sigma = (p["amount"] * (8 / .18)) * np.sqrt(u * (1 - u)) * (1 - u) ** 2
    sigma = .75 * np.tanh(sigma / .75)
    correction = .5 * sigma * sigma
    out = np.empty_like(rgb)
    for c in range(3):
        field = joint
        if chroma:
            field = joint + chroma * _texture(rng, h, w, (.53 + .08 * c) * size)
        # Lognormal density modulation with the expected gain normalized to one.
        factor = np.exp(field * sigma - correction)
        out[..., c] = np.where(rgb[..., c] > 0, rgb[..., c] * factor, rgb[..., c])
    return out


def _highlights(rgb, luminance, threshold, knee):
    """Quadratic transition into linear excess light. Keep the source chromaticity."""
    width = threshold * knee
    excess = luminance - threshold
    if width > 1e-10:
        transition = np.clip(excess + width, 0, 2 * width)
        excess = np.maximum(excess, transition * transition / (4 * width))
    else:
        np.maximum(excess, 0, out=excess)
    gain = np.divide(excess, luminance, out=np.zeros_like(excess), where=luminance > 0)
    return np.maximum(rgb, 0) * gain[..., None]


def _spread(field, sigma):
    """Normalized symmetric diffusion with a continuous second moment.

    An odd box of half-width n has variance n(n+1)/3 per axis. Mix neighboring
    widths and convolve three times to reach sigma² without snapping animated
    radii. Half-sample reflection preserves both flat fields and total energy.
    """
    n = int((math.sqrt(1 + 4*sigma*sigma) - 1) / 2)
    blend = (sigma * sigma - n * (n + 1)) / (2 * (n + 1))
    width = 2*n + 1
    for _ in range(3):
        a = cv2.blur(field, (width, width), borderType=cv2.BORDER_REFLECT) if n else field
        if blend:
            b = cv2.blur(field, (width + 2, width + 2), borderType=cv2.BORDER_REFLECT)
            field = cv2.addWeighted(a, 1 - blend, b, blend, 0)
        else:
            field = a
    return field


def _bloom(rgb, highlights, radius, amount):
    # A normalized mixture of three PSF lobes. Redirect the selected energy
    # out of the direct image rather than adding it a second time.
    spread = _spread(highlights, .21 * radius) * .52
    spread += _spread(highlights, .72 * radius) * .33
    spread += _spread(highlights, 1.86 * radius) * .15
    return rgb + amount * (spread - highlights)


def _halation(rgb, highlights, radius, amount):
    # RGB approximation of light returning from a film support. Longer waves
    # penetrate farther and return more strongly. The two paths approximate a
    # tight primary halo and the weaker, diffuse reflection in the support.
    out = rgb.copy()
    for c, (distance, response) in enumerate(((1., 1.), (.63, .24), (.38, .045))):
        plane = highlights[..., c]
        if not np.any(plane):
            continue
        sigma = radius * distance
        reflected = _spread(plane, .48 * sigma) * .68
        reflected += _spread(plane, 1.45 * sigma) * .32
        # Suppress uniform-field veiling; retain the return on the dark side.
        out[..., c] += (amount * response) * np.maximum(reflected - plane, 0)
    return out


def _print_stock(rgb, p):
    """Synthetic subtractive print response in linear light.

    A sigmoidal characteristic in log exposure models toe and shoulder. Anchor
    neutral exposure to 18 percent gray, then model dye crossover and cross-talk.
    No claim of matching any measured manufacturer's negative/print pair.
    """
    density = np.log(np.maximum(rgb, np.float32(1.e-12)) / .18)
    exponent = density * p["contrast"] + np.log(.177 / .92)
    exponent += np.tanh(density * .5) * np.array([.08, 0, -.08], np.float32) * p["warmth"]
    transmittance = .003 + 1.097 / (1 + np.exp(-np.clip(exponent, -60, 60)))
    dye = np.array([[.973, .021, .006], [.012, .973, .015], [.005, .03, .965]], np.float32)
    out = cv2.transform(transmittance.astype(np.float32), dye)
    neutral = out.mean(axis=2, keepdims=True)
    out = neutral + p["saturation"] * (out - neutral)
    return rgb + (out - rgb) * p["amount"]


def _gate_weave(rgb, p, t, index):
    """Seekable subpixel film registration error interpolated between seeded knots."""
    pos = t / p["period"]
    knot = math.floor(pos)
    f = pos - knot
    f = f * f * (3 - 2*f)
    def displacement(k):
        rng = np.random.Generator(np.random.PCG64([p["seed"], index, k, 0x57455645]))
        return rng.uniform(-1, 1, 3)
    dx, dy, angle = p["amount"] * ((1 - f) * displacement(knot) + f * displacement(knot+1))
    h, w = rgb.shape[:2]
    affine = cv2.getRotationMatrix2D(((w-1)*.5, (h-1)*.5), angle*p["rotation_deg"], 1.)
    affine[0,2] += dx*p["horizontal_px"]
    affine[1,2] += dy*p["vertical_px"]
    return cv2.warpAffine(rgb, affine, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def apply_film(img: np.ndarray, op: str, params: dict, t: int, index: int, linear: bool) -> np.ndarray:
    """Apply one sampled film effect. Mixing and masks belong to the caller."""
    if not isinstance(op, str) or op not in PARAMS or not isinstance(params, dict):
        raise ValueError("Expected a film effect and a parameter object")
    if (not isinstance(img, np.ndarray) or img.dtype.kind != "f" or img.ndim != 3
            or img.shape[2] != 3 or not img.size or not np.isfinite(img).all()):
        raise ValueError("Film effects need finite floating-point RGB frames")
    if type(t) is not int or type(index) is not int or min(t, index) < 0 or type(linear) is not bool:
        raise ValueError("Invalid film timeline arguments")
    p = _DEFAULTS[op].copy()
    for name, value in params.items():
        if name not in PARAMS[op]:
            raise ValueError(f"Unsupported {op} parameter {name}")
        p[name] = (seeds.fixed(value, op) if name == "seed" else
                   number(value, *PARAMS[op][name], f"{op}.{name}"))
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            image = img.astype(np.float32, copy=False)
            if not p["amount"]:
                return image.copy()
            rgb = image if linear else _transfer(image, 2.4)
            luminance = cv2.transform(np.maximum(rgb, 0), _Y_AP1 if linear else _Y_709)
            if op == "print_stock":
                result = _print_stock(rgb, p)
            elif op == "gate_weave":
                result = _gate_weave(rgb, p, t, index)
            elif op == "grain":
                result = _grain(rgb, luminance, p, t, index)
            else:
                highlights = _highlights(rgb, luminance, p["threshold"], p["knee"])
                if not np.any(highlights):
                    return image.copy()
                effect = _bloom if op == "bloom" else _halation
                result = effect(rgb, highlights, p["radius"], p["amount"])
            if not linear:
                result = _transfer(result, 1 / 2.4)
            if not np.isfinite(result).all():
                raise ValueError("Non-finite film output")
            return result.astype(np.float32, copy=False)
    except FloatingPointError as exc:
        raise ValueError("Film processing exceeds float32 range") from exc
