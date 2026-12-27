"""Float32 primary and log wheels. Chroma controls preserve weighted brightness."""
import colorsys

import numpy as np

from .curves import control, fields, sample


_PRIMARY = {"lift": (-1, 1), "gamma": (-2, 2), "gain": (-6, 6)}
_LOG = {"shadows": (-6, 6), "mids": (-6, 6), "highlights": (-6, 6)}
_RANGES = {"low": (-24, 24), "high": (-24, 24), "softness": (.01, 24)}
_AP1 = np.array([.2722287168, .6740817658, .0536895174], np.float32)
_REC709 = np.array([.2126, .7152, .0722], np.float32)


def _zones(node, t, ease):
    low = sample(node.get("low", -2), t, ease)
    high = sample(node.get("high", 2), t, ease)
    if low >= high:
        raise ValueError("log_wheels requires low < high")
    return low, high, sample(node.get("softness", 1), t, ease)


def check(node):
    if not isinstance(node, dict) or node.get("op") not in ("wheels", "log_wheels"):
        raise ValueError("Expected wheels or log_wheels")
    logarithmic = node["op"] == "log_wheels"
    specs = _LOG if logarithmic else _PRIMARY
    fields(node, "op " + " ".join(specs) + (" low high softness" if logarithmic else ""), "wheels")
    for name, bounds in specs.items():
        wheel = node.get(name, {})
        fields(wheel, "hue strength master", name)
        control(wheel.get("hue", 0), -36000, 36000, name+".hue")
        control(wheel.get("strength", 0), 0, 1, name+".strength")
        control(wheel.get("master", 0), *bounds, name+".master")
    if logarithmic:
        times = {0}
        for key, bounds in _RANGES.items():
            if key in node:
                control(node[key], *bounds, key)
                if isinstance(node[key], list):
                    times.update(pair[0] for pair in node[key])
        for t in times:
            _zones(node, t, "linear")


def _wheel(wheel, t, ease, weights):
    master = np.float32(sample(wheel.get("master", 0), t, ease))
    hue = sample(wheel.get("hue", 0), t, ease) % 360
    strength = np.float32(sample(wheel.get("strength", 0), t, ease))
    rgb = np.array(colorsys.hsv_to_rgb(hue/360, 1., 1.), np.float32)
    tint = strength * (rgb - rgb.dot(weights))
    return master, tint


def _luma(img, weights):
    return np.einsum("...c,c->...", img, weights)[..., None]


def _lgg(img, lift, gamma, gain):
    # Pivot lift at white. Extend the power curve with odd symmetry below zero.
    rgb = img + (1-img)*lift
    if np.any(gamma != 0):
        rgb = np.copysign(np.power(np.abs(rgb), np.exp2(-gamma)), rgb)
    return rgb * np.exp2(gain)


def _primary(img, knobs, weights, zones):
    (lift, lc), (gamma, gc), (gain, hc) = knobs
    neutral = _lgg(img, lift, gamma, gain)
    if not any(np.any(c) for c in (lc, gc, hc)):
        return neutral
    colored = _lgg(img, lift + lc*.18, gamma + gc*.5, gain + hc)
    # The nonlinear transform can change luma even with a zero-luma wheel offset.
    return colored - _luma(colored-neutral, weights)


def _smooth(x):
    x = x.clip(0, 1)
    return x*x*(3-2*x)


def _log(img, knobs, weights, zones):
    (shadows, sc), (mids, mc), (highlights, hc) = knobs
    low, high, width = zones
    luminance = _luma(img, weights)
    stops = np.log2(np.maximum(luminance, np.float32(1e-12))/.18)
    s = 1-_smooth((stops-low)/width+.5)
    h = _smooth((stops-high)/width+.5)
    # s + m + h = 1, even when the two transitions overlap.
    gain = np.exp2(mids + s*(shadows-mids) + h*(highlights-mids))
    tint = mc + s*(sc-mc) + h*(hc-mc)
    return gain*(img + np.maximum(luminance, 0)*tint)


def process(img, node, t, ease="linear", linear=False):
    """Apply a validated wheel node using ACEScg AP1 or legacy Rec.709 weights."""
    if img.ndim < 1 or img.shape[-1] != 3:
        raise ValueError("Wheels require RGB input")
    logarithmic = node["op"] == "log_wheels"
    specs = _LOG if logarithmic else _PRIMARY
    weights = _AP1 if linear else _REC709
    knobs = [_wheel(node.get(k, {}), t, ease, weights) for k in specs]
    zones = _zones(node, t, ease) if logarithmic else None
    fn = _log if logarithmic else _primary
    source = np.asarray(img, dtype=np.float32).reshape(-1, 3)
    out = np.empty(source.shape, dtype=np.float32)
    try:
        with np.errstate(over="raise", invalid="raise"):
            for i in range(0, len(source), 65536):
                block = fn(source[i:i+65536], knobs, weights, zones)
                if not np.isfinite(block).all():
                    raise ValueError("Non-finite wheel output")
                out[i:i+len(block)] = block
    except FloatingPointError as exc:
        raise ValueError("Wheel result exceeds float32 range") from exc
    return out.reshape(img.shape)


# Six overlapping HDR zones measured in scene stops relative to 18% gray.
_HDR_ZONES = ('black','dark','shadow','light','highlight','specular')
_HDR_CENTERS = (-8.,-4.,-1.,1.,4.,8.)


def check_hdr(node):
    fields(node,'op global '+' '.join(_HDR_ZONES),'hdr_wheels')
    for name in (*_HDR_ZONES,'global'):
        w=node.get(name,{})
        fields(w,'hue strength master saturation','hdr_wheels.'+name)
        for k,lo,hi in (('hue',-36000,36000),('strength',0,1),('master',-12,12),('saturation',0,4)):
            if k in w:
                control(w[k],lo,hi,name+'.'+k)


def process_hdr(img,node,t,ease,linear):
    weights=_AP1 if linear else _REC709
    l=_luma(img,weights)
    zone=np.log2(np.maximum(l,1e-12)/.18)
    gain,tint=_wheel(node.get('global',{}),t,ease,weights)
    saturation=np.float32(sample(node.get('global',{}).get('saturation',1),t,ease))
    for i,k in enumerate(_HDR_ZONES):
        if k not in node:
            continue
        # Smoothstep interpolation partitions neighboring control points.
        center=_HDR_CENTERS[i]
        factor=1
        if i:
            left=_HDR_CENTERS[i-1]
            factor=_smooth((zone-left)/(center-left))
        if i+1<len(_HDR_CENTERS):
            factor=factor*(1-_smooth((zone-center)/(_HDR_CENTERS[i+1]-center)))
        master,color=_wheel(node[k],t,ease,weights)
        gain=gain+factor*master
        tint=tint+factor*color
        saturation=saturation+factor*(sample(node[k].get('saturation',1),t,ease)-1)
    return np.exp2(gain)*(l+(img-l)*saturation+np.maximum(l,0)*tint)
