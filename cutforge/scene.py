"""Declarative offline renderer. No user code, external assets, or shell commands."""
from __future__ import annotations

from bisect import bisect_right
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from . import seeds


def _attribute(name, kind, data):
    return name + b"\0" + kind + b"\0" + struct.pack("<I", len(data)) + data


# Fixed scanline layout shared by the renderer and the sequence reader. The
# header and offset table are constant for the entire shot, including the windows.
_EXR_PREFIX = (struct.pack("<II", 20000630, 2) +
               _attribute(b"cutforgeLayout", b"string", b"RGB32F-1") +
               b"dataWindow\0box2i\0" + struct.pack("<I", 16))


def _exr_header(width, height):
    window = struct.pack("<4i", 0, 0, width-1, height-1)
    # OpenEXR stores channels in lexicographic order. FLOAT=2, unit sampling.
    channels = b"".join(struct.pack("<2si4xii", name, 2, 1, 1)
                        for name in (b"B", b"G", b"R")) + b"\0"
    chroma = struct.pack("<8f", .64, .33, .30, .60, .15, .06, .3127, .329)
    header = b"".join((
        _EXR_PREFIX, window,
        _attribute(b"displayWindow", b"box2i", window),
        _attribute(b"channels", b"chlist", channels),
        _attribute(b"compression", b"compression", b"\0"),
        _attribute(b"lineOrder", b"lineOrder", b"\0"),
        _attribute(b"pixelAspectRatio", b"float", struct.pack("<f", 1)),
        _attribute(b"screenWindowCenter", b"v2f", struct.pack("<ff", 0, 0)),
        _attribute(b"screenWindowWidth", b"float", struct.pack("<f", 1)),
        _attribute(b"chromaticities", b"chromaticities", chroma),
        b"\0",
    ))
    first = len(header) + 8*height
    offsets = (first + y*(8 + width*12) for y in range(height))
    return header + struct.pack(f"<{height}Q", *offsets)


def _keys(data, allowed):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object in scene")
    extra = set(data).difference(allowed.split())
    if extra:
        raise ValueError(f"Unknown scene field(s): {', '.join(sorted(extra))}")


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Expected an integer in [{low}, {high}]")
    return value


def _number(value, low=-10000, high=10000):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"Expected a finite number in [{low}, {high}]")
    return value


def _vec(value, low=-10000, high=10000):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError("Expected a three-component vector")
    return [_number(v, low, high) for v in value]


def _sample(data, key, default, frame, frames):
    value = data.get(key, default)
    if not isinstance(value, dict):
        return value
    _keys(value, "keys ease")
    easing = value.get("ease", "linear")
    keys = value.get("keys")
    if easing not in ("smooth", "linear", "hold") or not isinstance(keys, list) or not keys:
        raise ValueError(f"Invalid animation for {key}")
    # Frame zero visits every animated property before any later queries.
    # Validate each list once, then seek logarithmically for subsequent frames.
    if frame == 0:
        previous = -1
        for pair in keys:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("Keyframes must be [frame, value] pairs")
            f, v = pair
            previous = _int(f, previous + 1, frames - 1)
            (_vec if isinstance(default, list) else _number)(v)
    index = max(0, bisect_right(keys, frame, key=lambda pair: pair[0]) - 1)
    a, start = keys[index]
    if index == len(keys) - 1 or frame <= a or easing == "hold":
        return start
    b, end = keys[index + 1]
    t = (frame - a) / (b - a)
    if easing == "smooth":
        t = t * t * (3 - 2 * t)
    if isinstance(start, list):
        return [x + (y - x) * t for x, y in zip(start, end)]
    return start + (end - start) * t


def _basis(rotation):
    x, y, z = map(math.radians, rotation)
    sx, sy, sz = map(math.sin, (x, y, z))
    cx, cy, cz = map(math.cos, (x, y, z))
    return [cy*cz, cy*sz, -sy,
            sx*sy*cz-cx*sz, sx*sy*sz+cx*cz, sx*cy,
            cx*sy*cz+sx*sz, cx*sy*sz-sx*cz, cx*cy]


def _frame(spec, frame):
    frames = spec["frames"]
    cam = spec["camera"]

    def get(obj, key, default):
        return _sample(obj, key, default, frame, frames)

    eye = _vec(get(cam, "position", [0, 2, 6]))
    target = _vec(get(cam, "target", [0, 0, 0]))
    if math.hypot(eye[0] - target[0], eye[2] - target[2]) < 1e-4:
        raise ValueError("Camera must not point exactly along the Y axis")
    fields = [
        spec["width"], spec["height"], spec.get("samples", 1),
        frame / spec.get("fps", 24), *eye, *target,
        _number(get(cam, "lens", 40), 4, 600) / 36,
        _number(get(spec, "exposure", 1), 0, 32),
        _number(get(spec, "bloom", 0), 0, 8),
        _number(get(spec, "fog", 0), 0, 3),
        _number(get(spec, "ambient", .1), 0, 8),
        _number(get(spec, "dust", 0), 0, 64),
        *_vec(get(spec, "sky", [.05, .05, .05]), 0, 32),
        len(spec["objects"]), len(spec.get("lights", [])),
    ]
    for obj in spec["objects"]:
        _keys(obj, "name shape position size rotation color emission mirror bump scale roughness")
        shape = obj.get("shape")
        if shape not in ("box", "plane", "ring", "sphere"):
            raise ValueError(f"Unknown object shape {shape!r}")
        size = _vec(get(obj, "size", [1, 1, 1]), .0001)
        if shape == "ring" and size[0] <= size[1]:
            raise ValueError("Outer diameter must exceed inner diameter")
        fields.extend([
            shape, *_vec(get(obj, "position", [0, 0, 0])), *(s * .5 for s in size),
            *_basis(_vec(get(obj, "rotation", [0, 0, 0]))),
            *_vec(get(obj, "color", [.5, .5, .5]), 0, 32),
            _number(get(obj, "emission", 0), 0, 500),
            _number(get(obj, "mirror", 0), 0, 1),
            _number(get(obj, "bump", 0), 0, 1),
            _number(get(obj, "scale", 1), .001, 100),
            _number(get(obj, "roughness", .5), .04, 1),
        ])
    for light in spec.get("lights", []):
        _keys(light, "name position color power")
        fields.extend([*_vec(get(light, "position", [2, 5, 3])),
                       *_vec(get(light, "color", [1, 1, 1]), 0, 32),
                       _number(get(light, "power", 20), 0, 10000)])
    return " ".join(map(str, fields)) + "\n"


def validate_scene(spec):
    """Preflight all animated values, without compiling or touching output."""
    _keys(spec, "name seed width height frames fps format samples threads camera exposure bloom fog ambient dust sky objects lights")
    if spec.get("format", "png") not in ("png", "exr"):
        raise ValueError("Expected scene format png or exr")
    for k in ("width", "height"):
        _int(spec.get(k), 2, 8192)
    _int(spec.get("frames"), 1, 100000)
    seeds.fixed(spec.get("seed", 0), "scene")
    _number(spec.get("fps", 24), 1, 240)
    _int(spec.get("samples", 1), 1, 64)
    _int(spec.get("threads", 4), 1, 64)
    _keys(spec.get("camera"), "position target lens")
    for k, lo, hi in (("objects", 1, 256), ("lights", 0, 32)):
        items = spec.get(k, [])
        if not isinstance(items, list) or not lo <= len(items) <= hi:
            raise ValueError(f"Expected {lo} to {hi} {k}")
    for frame in range(spec["frames"]):
        _frame(spec, frame)


def render_scene(spec: dict, root: Path, out: Path) -> dict:
    """Render a fresh frame sequence with the CPU backend, or raise ValueError.

    The project root is passed for API consistency. This renderer is self-contained.
    The caller applies its own output-root policy.
    """
    spec = seeds.normalize(spec)
    validate_scene(spec)
    compiler = shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")
    if not compiler:
        raise ValueError("3D scenes require C++17 and zlib development headers")
    out = Path(out)
    if out.is_symlink():
        raise ValueError("Scene destination must not be a symlink")
    out = out.resolve()
    if out.exists():
        raise ValueError(f"Scene output already exists: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cutforge-", dir=out.parent) as scratch:
        folder = Path(scratch)
        binary = folder / "raytrace"
        source = Path(__file__).resolve().with_name("scene_native.cpp")
        cmd = [compiler, "-std=c++17", "-O3", "-pthread", str(source), "-lz", "-o", str(binary)]
        run = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if run.returncode:
            raise ValueError(f"3D backend failed to compile: {run.stdout[-1200:]}")
        fmt = spec.get("format", "png")
        header = _exr_header(spec["width"], spec["height"]) if fmt == "exr" else b""
        with (folder / "stream").open("w+b") as stream:
            stream.write(f"{spec['frames']} {spec.get('threads', 4)} {len(header)} {spec['seed']}\n".encode("ascii"))
            stream.write(header)
            for frame in range(spec["frames"]):
                stream.write(_frame(spec, frame).encode("ascii"))
            stream.seek(0)
            images = folder / "frames"
            images.mkdir()
            run = subprocess.run([str(binary)], cwd=images, stdin=stream)
            if run.returncode:
                raise ValueError(f"3D renderer failed with code {run.returncode}")
        if out.exists():
            raise ValueError(f"Scene output already exists: {out}")
        os.rename(images, out)
    return {"directory": str(out), "pattern": f"%06d.{fmt}", "frames": spec["frames"],
            "width": spec["width"], "height": spec["height"], "fps": spec.get("fps", 24),
            "backend": "cutforge-cpu", "seed": spec["seed"]}
