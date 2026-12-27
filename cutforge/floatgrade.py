"""File-backed ASC CDL and .cube transforms on unpremultiplied floating-point RGB.

These operations do not change the project's transfer function, gamut, or alpha.
The caller chooses their placement in the color pipeline and composites any mask.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import numpy as np

from .curves import fields

_ONE = (1., 1., 1.)
_ZERO = (0., 0., 0.)
_STYLES = ("v1.2", "no_clamp")
_METHODS = ("tetrahedral", "trilinear")
_CDL_EXT = (".cc", ".ccc", ".cdl")
_F32_MAX = float(np.finfo(np.float32).max)
_DECIMAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?"
_ROW = re.compile(rf"{_DECIMAL}[ \t]+{_DECIMAL}[ \t]+{_DECIMAL}")
_BLOCK = 65536


def _number(x, label):
    if (type(x) not in (int, float) or not -_F32_MAX <= x <= _F32_MAX or not math.isfinite(x)
            or (x != 0 and np.float32(x) == 0)):
        raise ValueError(f"{label} requires finite float32 values")
    return float(x)


def _triplet(values, label):
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        raise ValueError(f"{label} requires three RGB numbers")
    return tuple(_number(value, label) for value in values)


@dataclass(frozen=True)
class CDL:
    slope: tuple[float, float, float] = _ONE
    offset: tuple[float, float, float] = _ZERO
    power: tuple[float, float, float] = _ONE
    saturation: float = 1.
    style: str = "v1.2"

    def __post_init__(self):
        for name in ("slope", "offset", "power"):
            object.__setattr__(self, name, _triplet(getattr(self, name), name))
        object.__setattr__(self, "saturation", _number(self.saturation, "saturation"))
        if min(self.slope) < 0 or min(self.power) <= 0 or self.saturation < 0:
            raise ValueError("CDL requires slope >= 0, power > 0 and saturation >= 0")
        if self.style not in _STYLES:
            raise ValueError("CDL style must be v1.2 or no_clamp")


def _file(path, extensions, max_size):
    if not isinstance(path, (str, Path)):
        raise ValueError("Expected a local color transform file")
    path = Path(path).resolve()
    if path.suffix.lower() not in extensions or not path.is_file():
        raise ValueError(f"Expected a local {'/'.join(extensions)} file")
    stat = path.stat()
    if not 0 < stat.st_size <= max_size:
        raise ValueError("Color transform file is empty or too large")
    return path, (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)


def _asset(node, assets):
    key = node.get("asset")
    if not isinstance(key, str) or not key or key not in assets:
        raise ValueError("Missing color asset")
    return assets[key]


def _decimals(text, count, label):
    parts = text.split()
    if len(parts) != count or not all(re.fullmatch(_DECIMAL, p) for p in parts):
        raise ValueError(f"{label} expects {count} decimal numbers")
    return tuple(_number(float(p), label) for p in parts)


def _child(parent, name, optional=False):
    children = parent.findall(name)
    if optional and not children:
        return None
    if len(children) != 1:
        raise ValueError(f"Expected exactly one CDL {name}")
    return children[0]


def _xml_numbers(parent, name, count):
    elem = _child(parent, name)
    if len(elem):
        raise ValueError(f"Unexpected XML children in {name}")
    return _decimals(elem.text or "", count, name)


@lru_cache(maxsize=16)
def _read_cdl(path, stamp):
    # Only self-contained UTF-8 XML. No entity declarations, DTDs or external references.
    xml = path.read_text(encoding="utf-8-sig")
    if "\x00" in xml or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I):
        raise ValueError("CDL requires self-contained UTF-8 XML without a DTD")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid CDL XML: {exc}") from exc
    for elem in root.iter():
        elem.tag = elem.tag.split("}")[-1]
        if elem.tag in ("ColorCorrectionRef", "include"):
            raise ValueError("External CDL references are unsupported")
    if root.tag == "ColorCorrection":
        entries = [root]
    elif root.tag == "ColorCorrectionCollection":
        entries = root.findall("ColorCorrection")
    elif root.tag == "ColorDecisionList":
        entries = [_child(d, "ColorCorrection") for d in root.findall("ColorDecision")]
    else:
        raise ValueError("Unsupported CDL root")
    if not entries or len(entries) != len(list(root.iter("ColorCorrection"))):
        raise ValueError("Invalid CDL collection")
    corrections = {}
    for entry in entries:
        key = entry.get("id")
        if key is not None and not key.strip():
            raise ValueError("Empty CDL id")
        if key in corrections or (len(entries) > 1 and key is None):
            raise ValueError("Collections need a unique id on every ColorCorrection")
        sop = _child(entry, "SOPNode")
        sat = _child(entry, "SatNode", optional=True)
        corrections[key] = CDL(
            _xml_numbers(sop, "Slope", 3),
            _xml_numbers(sop, "Offset", 3),
            _xml_numbers(sop, "Power", 3),
            _xml_numbers(sat, "Saturation", 1)[0] if sat is not None else 1.,
        )
    return corrections


def load_cdl(path, correction_id=None, style="v1.2") -> CDL:
    """Read a single correction, requiring a unique explicit id for collections."""
    corrections = _read_cdl(*_file(path, _CDL_EXT, 4 * 1024 * 1024))
    if correction_id is None:
        if len(corrections) != 1:
            raise ValueError("Select a correction by id for multi-correction CDL files")
        grade = next(iter(corrections.values()))
    elif isinstance(correction_id, str) and correction_id in corrections:
        grade = corrections[correction_id]
    else:
        raise ValueError("Unknown CDL correction id")
    return CDL(grade.slope, grade.offset, grade.power, grade.saturation, style)


def validate_cdl(node, assets) -> CDL:
    """Parse an inline CDL or an asset reference. Parent validates common mask/mix."""
    fields(node, "op mask mix asset id slope offset power saturation style values", "cdl")
    if node.get("op", "cdl") != "cdl":
        raise ValueError("Expected a cdl node")
    style = node.get("style", "v1.2")
    if "values" in node:
        v=node["values"]
        if (not isinstance(v,list) or len(v)!=10 or "style" not in node or
                any(k in node for k in ("asset","id","slope","offset","power","saturation"))):
            raise ValueError("CDL values require exactly 10 numbers and an explicit style")
        return CDL(v[:3],v[3:6],v[6:9],v[9],style)
    if "asset" in node:
        if any(k in node for k in ("slope", "offset", "power", "saturation")):
            raise ValueError("Use either an external or inline CDL")
        if "id" in node and (not isinstance(node["id"], str) or not node["id"].strip()):
            raise ValueError("CDL id must be a nonempty string")
        return load_cdl(_asset(node, assets), node.get("id"), style)
    if "id" in node:
        raise ValueError("A CDL id requires an asset")
    return CDL(node.get("slope", _ONE), node.get("offset", _ZERO),
               node.get("power", _ONE), node.get("saturation", 1.), style)


def _pixels(img):
    if (not isinstance(img, np.ndarray) or img.dtype.kind != "f" or not img.ndim
            or img.shape[-1] != 3 or not img.size):
        raise ValueError("Expected nonempty floating-point RGB (..., 3)")
    with np.errstate(over="ignore"):
        pixels = img.astype(np.float32, copy=False).reshape(-1, 3)
    if not np.isfinite(pixels).all():
        raise ValueError("Non-finite RGB input")
    return pixels


def apply_cdl(img: np.ndarray, cdl: CDL) -> np.ndarray:
    """Forward SOP then Rec.709 luma saturation. No-clamp preserves negative SOP bases."""
    if not isinstance(cdl, CDL):
        raise ValueError("Expected a validated CDL")
    pixels = _pixels(img)
    result = np.empty(pixels.shape, np.float32)
    slope, offset, power = np.asarray([cdl.slope, cdl.offset, cdl.power], dtype=np.float32)
    saturation = np.float32(cdl.saturation)
    clamp = cdl.style == "v1.2"
    try:
        with np.errstate(over="raise", invalid="raise"):
            for i in range(0, len(pixels), _BLOCK):
                values = result[i:i + _BLOCK]
                np.multiply(pixels[i:i + _BLOCK], slope, out=values)
                values += offset
                if clamp:
                    np.clip(values, 0, 1, out=values)
                if cdl.power != _ONE:
                    np.power(values, power, where=values >= 0, out=values)
                if saturation != 1:
                    luma = (values[:, 0] * .2126 + values[:, 1] * .7152 + values[:, 2] * .0722)
                    values -= luma[:, None]
                    values *= saturation
                    values += luma[:, None]
                if clamp:
                    np.clip(values, 0, 1, out=values)
    except FloatingPointError as exc:
        raise ValueError("CDL result exceeds float32 range") from exc
    return result.reshape(img.shape)


@dataclass(frozen=True, eq=False)
class Cube:
    """Red axis varies fastest in the flattened lattice, then green, then blue."""
    size: int
    data: np.ndarray
    low: np.ndarray
    high: np.ndarray
    shaper: np.ndarray | None = None
    shaper_range: tuple[float, float] = (0., 1.)


def _cube_header(options):
    size = options.get("LUT_3D_SIZE")
    length = options.get("LUT_1D_SIZE", 0)
    if size is None or not 2 <= size <= 129:
        raise ValueError("Expected LUT_3D_SIZE from 2 through 129")
    if "LUT_1D_SIZE" in options and not 2 <= length <= 65536:
        raise ValueError("Expected LUT_1D_SIZE from 2 through 65536")
    if not length and "LUT_1D_INPUT_RANGE" in options:
        raise ValueError("LUT_1D_INPUT_RANGE requires a 1D shaper")
    if ("DOMAIN_MIN" in options or "DOMAIN_MAX" in options) and ("LUT_3D_INPUT_RANGE" in options or length):
        raise ValueError("Ambiguous cube domains. Use separate input ranges for combined LUTs")
    lo, hi = options.get("LUT_3D_INPUT_RANGE", (0., 1.))
    low = np.array(options.get("DOMAIN_MIN", (lo,) * 3), np.float32)
    high = np.array(options.get("DOMAIN_MAX", (hi,) * 3), np.float32)
    shape_range = options.get("LUT_1D_INPUT_RANGE", (0., 1.))
    if np.any(low >= high) or np.float32(shape_range[0]) >= np.float32(shape_range[1]):
        raise ValueError("LUT input ranges must increase in every channel")
    return size, length, low, high, shape_range


@lru_cache(maxsize=4)
def _read_cube(path, stamp):
    options = {}
    data, count, pending = None, 0, []
    with path.open(encoding="utf-8-sig") as fp:
        for line_number, raw in enumerate(fp, 1):
            line = raw.partition("#")[0].strip()
            if not line:
                continue
            if _ROW.fullmatch(line):
                if data is None:
                    size, length, low, high, shape_range = _cube_header(options)
                    data = np.empty((size ** 3 + length, 3), np.float32)
                if count + len(pending) >= len(data):
                    raise ValueError("Extra LUT data")
                pending.append(line)
                if len(pending) == 8192 or count + len(pending) == len(data):
                    chunk = np.fromstring(" ".join(pending), dtype=np.float64, sep=" ").reshape(-1, 3)
                    if np.any(np.abs(chunk) > _F32_MAX) or not np.isfinite(chunk).all():
                        raise ValueError("Out-of-range LUT samples")
                    data[count:count + len(chunk)] = chunk
                    count += len(chunk)
                    pending.clear()
                continue
            key, *args = line.split()
            if data is not None or key in options:
                raise ValueError(f"Invalid or duplicate LUT directive on line {line_number}")
            if key == "TITLE":
                options[key] = " ".join(args)
            elif key in ("LUT_3D_SIZE", "LUT_1D_SIZE") and len(args) == 1 and re.fullmatch("[0-9]+", args[0]):
                options[key] = int(args[0])
            elif key in ("DOMAIN_MIN", "DOMAIN_MAX", "LUT_3D_INPUT_RANGE", "LUT_1D_INPUT_RANGE"):
                options[key] = _decimals(" ".join(args), 3 if key.startswith("DOMAIN") else 2, key)
            else:
                raise ValueError(f"Unsupported LUT directive or invalid values on line {line_number}")
    if data is None or count != len(data):
        raise ValueError("Missing LUT data")
    for array in (data, low, high):
        array.setflags(write=False)
    return Cube(size, data[length:], low, high, data[:length] if length else None, shape_range)


def load_cube(path) -> Cube:
    """Load an IRIDAS/Resolve .cube, optionally with a leading RGB shaper."""
    return _read_cube(*_file(path, (".cube",), 128 * 1024 * 1024))


def validate_lut(node, assets) -> Cube:
    fields(node, "op mask mix asset interpolation space size", "lut")
    if node.get("op", "lut") != "lut" or node.get("interpolation", "tetrahedral") not in _METHODS:
        raise ValueError("Expected a lut with tetrahedral or trilinear interpolation")
    if "space" in node or "size" in node:
        if node.get("space") not in ("ACEScg","ACEScct","ACES2065-1","working"):
            raise ValueError("Declare the LUT input/output color space")
        if node.get("size") not in (33,65) or "interpolation" not in node:
            raise ValueError("Declared LUT requires size 33 or 65 and interpolation")
    cube=load_cube(_asset(node, assets))
    if "size" in node and cube.size!=node["size"]:
        raise ValueError("LUT dimensions differ from the declared grid")
    return cube


def _tetrahedral(grid, idx, frac, size):
    # The six permutations of the channel fractions specify the six tetrahedra
    # on the 000--111 diagonal. Only the four contributing corners are fetched.
    r, g, b = frac.T
    max_rg = np.maximum(r, g)
    high = np.maximum(max_rg, b)
    low = np.minimum(np.minimum(r, g), b)
    mid = np.maximum(np.minimum(r, g), np.minimum(max_rg, b))
    first = np.where(r == high, 1, np.where(g == high, size, size * size))
    last = np.where(r == low, 1, np.where(g == low, size, size * size))
    diagonal = 1 + size + size * size
    out = grid[idx] * (1 - high)[:, None]
    out += grid[idx + first] * (high - mid)[:, None]
    out += grid[idx + diagonal - last] * (mid - low)[:, None]
    out += grid[idx + diagonal] * low[:, None]
    return out


def _trilinear(grid, idx, frac, size):
    r, g, b = frac.T
    result = np.zeros((len(idx), 3), dtype=np.float64)
    for z in (0, 1):
        for y in (0, 1):
            weight = (b if z else 1 - b) * (g if y else 1 - g)
            corner = idx + size * (y + z * size)
            result += grid[corner] * (weight * (1 - r))[:, None]
            result += grid[corner + 1] * (weight * r)[:, None]
    return result


def apply_cube(img: np.ndarray, cube: Cube, interpolation="tetrahedral") -> np.ndarray:
    """Clamp coordinates to the supplied domain. Leave output values unbounded."""
    if not isinstance(cube, Cube) or interpolation not in _METHODS:
        raise ValueError("Expected a Cube and tetrahedral or trilinear interpolation")
    pixels = _pixels(img)
    result = np.empty(pixels.shape, np.float32)
    interpolate = _tetrahedral if interpolation == "tetrahedral" else _trilinear
    size = cube.size
    # Widen only block-local interpolation math, keeping image and LUT storage float32.
    span = cube.high.astype(np.float64) - cube.low
    for i in range(0, len(pixels), _BLOCK):
        block = pixels[i:i + _BLOCK].astype(np.float64)
        if cube.shaper is not None:
            lo, hi = cube.shaper_range
            pos = np.clip((block - lo) / (hi - lo), 0, 1) * (len(cube.shaper) - 1)
            index = np.minimum(pos.astype(np.int32), len(cube.shaper) - 2)
            f = pos - index
            channels = np.arange(3)
            block = (cube.shaper[index, channels] * (1 - f) + cube.shaper[index + 1, channels] * f)
        pos = np.clip((block - cube.low) / span, 0, 1) * (size - 1)
        base = np.minimum(pos.astype(np.int32), size - 2)
        indices = base[:, 0] + size * (base[:, 1] + size * base[:, 2])
        result[i:i + _BLOCK] = interpolate(cube.data, indices, pos - base, size)
    return result.reshape(img.shape)
