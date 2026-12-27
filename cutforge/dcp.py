"""Uncompressed cinema mastering handoff: P3 → X'Y'Z' TIFF sequence and optional stereo PCM."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import wave

import numpy as np

from .audio import render_audio


_FORMATS = {(1998, 1080): "2K Flat", (2048, 858): "2K Scope",
            (3996, 2160): "4K Flat", (4096, 1716): "4K Scope"}
_WHITE = {"p3-dci": (.314, .351), "p3-d65": (.3127, .329)}
_REEL = "CutForge.Reel_1"
_OFFSET = 512


def validate(tl):
    if not tl.management.active or tl.management.view not in _WHITE:
        raise ValueError("Cinema TIFF handoff requires ACES output p3-dci or p3-d65")
    if tl.fps != 24:
        raise ValueError("Cinema TIFF handoff requires exactly 24 fps")
    if (tl.w, tl.h) not in _FORMATS:
        raise ValueError("Use Flat 1998x1080 or 3996x2160, or Scope 2048x858 or 4096x1716")
    if type(tl.frames) is not int or tl.frames < 1:
        raise ValueError("Expected a nonempty timeline")


def _matrix(view):
    # P3 chromaticities, scaled to Y=1 at the selected projector white.
    x, y = _WHITE[view]
    white = np.array([x/y, 1., (1-x-y)/y])
    primaries = np.array([[.680, .265, .150], [.320, .690, .060], [0., .045, .790]])
    return primaries * np.linalg.solve(primaries, white)


def _codes(rgb, matrix):
    # Double precision only at the final quantizer to avoid half-step roundoff.
    # The display transform already ran in tl.get. Do not adapt the white again.
    light = np.clip(rgb.astype(np.float64), 0., 1.) ** 2.6
    normalized = (light @ matrix.T) * (48. / 52.37)
    signal = np.power(normalized.clip(0., 1.), 1/2.6)
    codes = np.floor(signal*4095 + .5).astype(np.uint16)
    return (codes << 4).astype(">u2")


def _header(width, height):
    """Classic TIFF with one uncompressed, contiguous, top-left big-endian strip."""
    def short(*args):
        return 3, len(args), struct.pack(">"+"H"*len(args), *args)

    def long(value):
        return 4, 1, struct.pack(">I", value)

    description = b"CutForge cinema X'Y'Z' 12-bit MSB, gamma 2.6\0"
    resolution = (5, 1, struct.pack(">II", 5, 1))
    tags = {
        256: long(width), 257: long(height), 258: short(16, 16, 16), 259: short(1),
        262: short(2), 270: (2, len(description), description), 273: long(_OFFSET),
        274: short(1), 277: short(3), 278: long(height), 279: long(width*height*6),
        282: resolution, 283: resolution, 284: short(1), 296: short(2), 339: short(1, 1, 1),
    }
    header = bytearray(_OFFSET)
    struct.pack_into(">2sHIH", header, 0, b"MM", 42, 8, len(tags))
    # The four zero bytes after the final entry terminate the IFD chain.
    pointer = 10 + 12*len(tags) + 4
    for n, (tag, (kind, pairs, raw)) in enumerate(sorted(tags.items())):
        if len(raw) > 4:
            header[pointer:pointer+len(raw)] = raw
            reference = struct.pack(">I", pointer)
            pointer += len(raw) + len(raw)%2
        else:
            reference = raw.ljust(4, b"\0")
        struct.pack_into(">HHI4s", header, 10+12*n, tag, kind, pairs, reference)
    if pointer > _OFFSET:
        raise ValueError("TIFF header exceeds strip offset")
    return bytes(header)


def _write_frame(path, frame, matrix, width, height):
    if (frame.dtype != np.float32 or frame.shape != (height, width, 3)
            or not np.isfinite(frame).all()):
        raise ValueError("Expected one finite float32 RGB frame at the project dimensions")
    header = _header(width, height)
    digest = sha256(header)
    clipped = 0
    with path.open("xb") as fp:
        fp.write(header)
        for top in range(0, height, 64):
            rgb = frame[top:top+64]
            clipped += int(np.count_nonzero(((rgb < 0) | (rgb > 1)).any(axis=2)))
            raw = _codes(rgb, matrix).tobytes()
            digest.update(raw)
            fp.write(raw)
    # Read back the exact sample order, including every low nibble, without an RGB decoder.
    actual = sha256()
    with path.open("rb") as fp:
        actual.update(fp.read(_OFFSET))
        while block := fp.read(1024*1024):
            if len(block)%2 or int(np.bitwise_or.reduce(np.frombuffer(block, dtype=">u2"))) & 15:
                raise ValueError(f"Invalid 12-bit alignment in {path.name}")
            actual.update(block)
    if path.stat().st_size != _OFFSET + width*height*6 or actual.digest() != digest.digest():
        raise ValueError(f"TIFF byte verification failed: {path.name}")
    return {"file": f"{_REEL}/{path.name}", "sha256": actual.hexdigest(), "clipped_pixels": clipped}


def _audio(tl, folder):
    path = folder / "audio.wav"
    report = render_audio(tl.p["audio"], tl.assets, tl.fps, tl.frames, tl.p.get("mix", {}), path)
    with wave.open(str(path), "rb") as src:
        if (src.getnchannels(), src.getsampwidth(), src.getframerate(), src.getnframes()) != (
                2, 3, 48000, 2000*tl.frames):
            raise ValueError("Stereo PCM length or format does not match the picture")
    checksum = sha256()
    with path.open("rb") as fp:
        while chunk := fp.read(1024*1024):
            checksum.update(chunk)
    return {"file": path.name, "sha256": checksum.hexdigest(), **report}


def export(tl, directory: Path) -> dict:
    """Write a mastering sequence into a fresh empty staging directory, never a packaged DCP."""
    validate(tl)
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir() or any(directory.iterdir()):
        raise ValueError("Cinema export requires an empty local staging directory")
    picture_bytes = (_OFFSET + tl.w*tl.h*6)*tl.frames
    if shutil.disk_usage(directory).free < picture_bytes:
        raise ValueError(f"Insufficient space for {picture_bytes} bytes of cinema picture data")
    view = tl.management.view
    digits = max(6, len(str(tl.frames-1)))
    report = {
        "preset": "dcp", "packaged_dcp": False, "format": _FORMATS[tl.w, tl.h],
        "width": tl.w, "height": tl.h, "fps": "24", "frames": tl.frames,
        "codec": "tiff", "pixel_format": "X'Y'Z' 12-bit MSB in 16-bit big-endian",
        "source_view": view, "white_xy": list(_WHITE[view]), "gamma": 2.6,
        "white_cd_m2": 48., "scale_cd_m2": 52.37, "picture_bytes": picture_bytes,
        "manifest": "manifest.json", "sequence": f"{_REEL}/{_REEL}.%0{digits}d.tif",
    }
    if "timecode" in tl.p:
        report["timecode"] = tl.p["timecode"]
    matrix = _matrix(view)
    with tempfile.TemporaryDirectory(dir=directory, prefix=".cinema-") as scratch:
        staging = Path(scratch)
        reel = staging / _REEL
        reel.mkdir()
        rows = []
        for i in range(tl.frames):
            path = reel / f"{_REEL}.{i:0{digits}d}.tif"
            rows.append(_write_frame(path, tl.get(i), matrix, tl.w, tl.h))
        report["clipped_pixels"] = sum(r["clipped_pixels"] for r in rows)
        if tl.p.get("audio"):
            report["audio"] = _audio(tl, staging)
        manifest = staging / report["manifest"]
        with manifest.open("x", encoding="utf-8") as fp:
            json.dump({**report, "images": rows}, fp, indent=2, allow_nan=False)
            fp.write("\n")
        # The parent publishes the entire staging directory only when export succeeds.
        os.rename(reel, directory / _REEL)
        if tl.p.get("audio"):
            os.link(staging/"audio.wav", directory/"audio.wav")
        os.link(manifest, directory/manifest.name)
    return report
