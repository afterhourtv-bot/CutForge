"""Exact static HDR10 metadata transfer for ungraded BT.2020/PQ trims.

Only canonical integer values reach the encoder. This module never generates,
estimates or updates mastering information from the image.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import re

_MASTER = "Mastering display metadata"
_LIGHT = "Content light level metadata"
_REQUIRED = {
    "codec_type": "video", "color_primaries": "bt2020", "color_transfer": "smpte2084",
    "color_space": "bt2020nc", "color_range": "tv",
}
_LOCATION = {"left": 0, "center": 1, "topleft": 2, "top": 3, "bottomleft": 4, "bottom": 5}
_PRIMARY = ("green", "blue", "red", "white_point")
_COORDS = tuple(f"{primary}_{axis}" for primary in _PRIMARY for axis in ("x", "y"))
_DYNAMIC = ("dovi", "dolby vision", "hdr10+", "hdr vivid", "dynamic hdr", "hdr dynamic",
            "smpte2094", "smpte 2094", "smpte st 2094")


def _units(record, key, scale, maximum):
    """Read a nonnegative ffprobe integer or rational exactly on the SEI grid."""
    value = record.get(key)
    if type(value) is int:
        rational = Fraction(value)
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}(?:/[1-9][0-9]{0,19})?", value):
        rational = Fraction(value)
    else:
        raise ValueError(f"HDR10 {key} must be an unsigned integer or rational")
    units = rational * scale
    if units.denominator != 1 or not 0 <= units <= maximum:
        raise ValueError(f"HDR10 {key} outside the representable range or precision")
    return int(units)


def _mastering(record):
    xy = tuple(_units(record, k, 50000, 50000) for k in _COORDS)
    green, blue, red, white = points = tuple(zip(xy[::2], xy[1::2]))
    if any(x == 0 or y == 0 or x + y > 50000 for x, y in points):
        raise ValueError("Invalid HDR10 mastering chromaticity")

    # A physical display has three distinct, non-collinear primaries with an
    # interior white point. Work in integer coordinates throughout.
    def area(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    triangle = area(green, blue, red)
    if not triangle or any(area(a, b, white) * triangle <= 0
                           for a, b in ((green, blue), (blue, red), (red, green))):
        raise ValueError("Invalid HDR10 mastering primaries or white point")
    maximum = _units(record, "max_luminance", 10000, 10000 * 10000)
    minimum = _units(record, "min_luminance", 10000, 10000 * 10000)
    if not minimum < maximum:
        raise ValueError("HDR10 mastering luminance range must increase")
    return xy, maximum, minimum


def _content_light(record):
    max_cll = _units(record, "max_content", 1, 10000)
    max_fall = _units(record, "max_average", 1, 10000)
    if not 0 < max_fall <= max_cll:
        raise ValueError("HDR10 requires known 0 < MaxFALL <= MaxCLL")
    return max_cll, max_fall


@dataclass(frozen=True)
class _Metadata:
    xy: tuple[int, ...]
    maximum: int
    minimum: int
    max_cll: int
    max_fall: int
    chroma_location: str | None


def _read(stream: dict) -> _Metadata:
    if not isinstance(stream, dict):
        raise ValueError("Expected a probed video stream")
    for key, expected in _REQUIRED.items():
        if stream.get(key) != expected:
            raise ValueError(f"HDR10 requires {key}={expected}")
    if stream.get("pix_fmt") not in ("yuv420p10le", "yuv420p10be", "p010le", "p010be"):
        raise ValueError("HDR10 transfer requires 10-bit 4:2:0 YUV")
    location = stream.get("chroma_location")
    if location is not None and (not isinstance(location, str) or location not in _LOCATION):
        raise ValueError("Unsupported HDR10 chroma location")
    entries = stream.get("side_data_list")
    if not isinstance(entries, list):
        raise ValueError("HDR10 source lacks static metadata")
    displays, levels = set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("side_data_type"), str):
            raise ValueError("Invalid HDR10 side data")
        kind = entry["side_data_type"]
        if any(token in kind.casefold() for token in _DYNAMIC):
            raise ValueError("Dynamic HDR metadata cannot be transferred as static HDR10")
        if kind == _MASTER:
            displays.add(_mastering(entry))
        elif kind == _LIGHT:
            levels.add(_content_light(entry))
    if len(displays) != 1 or len(levels) != 1:
        raise ValueError("Missing or conflicting HDR10 mastering display or content light metadata")
    return _Metadata(*displays.pop(), *levels.pop(), location)


def params(stream: dict) -> str:
    """Validated x265 options. No user strings are copied into the encoder command."""
    data = _read(stream)
    xy = data.xy
    primaries = "".join(f"{label}({xy[i*2]},{xy[i*2+1]})"
                        for i, label in enumerate(("G", "B", "R", "WP")))
    tags = [
        "hdr10=1", "repeat-headers=1", "colorprim=bt2020", "transfer=smpte2084",
        "colormatrix=bt2020nc", "range=limited",
    ]
    if data.chroma_location is not None:
        tags.append(f"chromaloc={_LOCATION[data.chroma_location]}")
    tags.extend([
        f"master-display={primaries}L({data.maximum},{data.minimum})",
        f"max-cll={data.max_cll},{data.max_fall}",
    ])
    return ":".join(tags)


def verify(source_stream: dict, dest_stream: dict) -> dict:
    """Compare exact canonical SEI values and video tags after a fresh destination probe."""
    source, dest = _read(source_stream), _read(dest_stream)
    if dest_stream.get("codec_name") != "hevc":
        raise ValueError("Expected HEVC HDR10 output")
    if source != dest:
        mismatches = [key for key in vars(source) if getattr(source, key) != getattr(dest, key)]
        raise ValueError("HDR10 transfer mismatch: " + ", ".join(mismatches))
    display = {name: f"{v}/50000" for name, v in zip(_COORDS, dest.xy)}
    display.update(max_luminance=f"{dest.maximum}/10000", min_luminance=f"{dest.minimum}/10000")
    return {
        "verified": True, "format": "HDR10", "scope": "static_metadata",
        **{key: dest_stream[key] for key in _REQUIRED},
        "pix_fmt": dest_stream["pix_fmt"], "chroma_location": dest.chroma_location,
        "mastering_display": display, "max_cll": dest.max_cll, "max_fall": dest.max_fall,
    }


# The legacy params()/verify() API above deliberately remains strict HDR10.
# The following paths also support HLG and partial or absent static metadata.
_TRANSFERS = {'pq': 'smpte2084', 'hlg': 'arib-std-b67'}


def author(spec, view):
    if not isinstance(spec,dict) or set(spec)-{'transfer','mastering_display','max_cll','max_fall'}:
        raise ValueError('Expected transfer and optional mastering_display, max_cll, max_fall')
    transfer=spec.get('transfer')
    if transfer not in _TRANSFERS or transfer+'1000' != view:
        raise ValueError('Author HDR metadata on a matching ACES pq1000 or hlg1000 output')
    entries=[]
    if 'mastering_display' in spec:
        display=spec['mastering_display']
        if not isinstance(display,dict) or set(display)!=set(_COORDS)|{'max_luminance','min_luminance'}:
            raise ValueError('Expected all mastering chromaticities and luminance limits')
        _mastering(display)
        entries.append(dict(display,side_data_type=_MASTER))
    if 'max_cll' in spec or 'max_fall' in spec:
        light=dict(side_data_type=_LIGHT,max_content=spec.get('max_cll'),max_average=spec.get('max_fall'))
        _content_light(light)
        entries.append(light)
    return dict(_REQUIRED,color_transfer=_TRANSFERS[transfer],chroma_location='left',
                pix_fmt='yuv420p10le',side_data_list=entries)


def blocks(stream, dynamic=False):
    displays, lights = set(), set()
    for entry in stream.get('side_data_list',[]):
        kind=entry['side_data_type']
        if kind==_MASTER:
            displays.add(_mastering(entry))
        elif kind==_LIGHT:
            if entry['max_content']==entry['max_average']==0:
                lights.add((0,0))
            else:
                lights.add(_content_light(entry))
        elif any(token in kind.casefold() for token in _DYNAMIC):
            if dynamic and '2094-40' in kind:
                continue
            raise ValueError('Dynamic HDR metadata cannot be transferred as static metadata')
    if len(displays)>1 or len(lights)>1:
        raise ValueError('Conflicting HDR static metadata')
    return next(iter(displays),None), next(iter(lights),None)


def source(src):
    from .hdrplus import _rows
    from .media import _FRAME_INFO
    stream=src.stream
    if (stream.get('color_transfer') not in _TRANSFERS.values() or stream.get('color_primaries')!='bt2020'
            or stream.get('color_space')!='bt2020nc' or stream.get('color_range')!='tv'
            or stream.get('pix_fmt') not in ('yuv420p10le','yuv422p10le','p010le')
            or stream.get('chroma_location','left') not in _LOCATION):
        raise ValueError('Expected limited-range 10-bit BT.2020 non-constant PQ or HLG')
    expected=blocks(stream)
    # Do not flatten changing per-frame metadata into the first frame's profile.
    for frame in _rows(src.path,'frame',_FRAME_INFO):
        kinds=frame['side_data_type']
        if any(token in kind.casefold() for kind in kinds for token in _DYNAMIC):
            raise ValueError('Source contains dynamic HDR data')
        for i,(name,keys) in enumerate(((_MASTER,(*_COORDS,'max_luminance','min_luminance')),
                                        (_LIGHT,('max_content','max_average')))):
            if name not in kinds:
                continue
            for values in zip(*(frame[key] for key in keys),strict=True):
                row=dict(zip(keys,values))
                actual=_mastering(row) if not i else ((0,0) if values==('0','0') else _content_light(row))
                if expected[i]!=actual:
                    raise ValueError('Changing static metadata in source')
    return stream


def options(stream):
    master,light=blocks(stream)
    tags=['repeat-headers=1','colorprim=bt2020','transfer='+stream['color_transfer'],
          'colormatrix=bt2020nc','range=limited','chromaloc='+str(_LOCATION[stream.get('chroma_location','left')])]
    if master:
        xy,hi,lo=master
        primaries=''.join(f'{k}({x},{y})' for k,x,y in zip(('G','B','R','WP'),xy[::2],xy[1::2]))
        tags.append(f'master-display={primaries}L({hi},{lo})')
    tags.append('max-cll=%d,%d'%light if light else 'cll=0')
    return ':'.join(tags)


def mov_boxes(stream):
    import struct
    master,light=blocks(stream)
    data=b''
    if master:
        xy,hi,lo=master
        data+=struct.pack('>I4s8HII',32,b'mdcv',*xy,hi,lo)
    if light:
        data+=struct.pack('>I4sHH',12,b'clli',*light)
    return data


def verify_output(src, dst, dynamic=False):
    master,light=blocks(src)
    if (master,light)!=blocks(dst,dynamic):
        raise ValueError('HDR static metadata mismatch')
    if any(src.get(k)!=dst.get(k) for k in ('color_space','color_primaries','color_transfer')):
        raise ValueError('HDR output color signal mismatch')
    pq=dst['color_transfer']=='smpte2084'
    display=None
    if master:
        xy,hi,lo=master
        display={name:f'{n}/50000' for name,n in zip(_COORDS,xy)}
        display.update(max_luminance=f'{hi}/10000',min_luminance=f'{lo}/10000')
    return {'verified':True,'format':'HDR10' if pq and master and light else 'PQ' if pq else 'HLG',
            'scope':'static_metadata',**{key:dst.get(key) for key in _REQUIRED},'pix_fmt':dst['pix_fmt'],
            'chroma_location':dst.get('chroma_location'),'mastering_display':display,
            'max_cll':light[0] if light else None,'max_fall':light[1] if light else None}
