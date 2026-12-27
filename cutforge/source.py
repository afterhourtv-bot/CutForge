"""Frame-indexed float32 sources. Decode signal values before color transforms."""
from fractions import Fraction
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile

import cv2
import numpy as np

from .media import IMAGE, VIDEO, ffmpeg, probe


def _sequence(path):
    # Unique filenames plus count and largest index prove contiguity in one pass.
    count, last, extension = 0, -1, None
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue
            match = re.fullmatch(r"([0-9]{6})\.(png|exr)", entry.name)
            if not match or not entry.is_file(follow_symlinks=False):
                raise ValueError("Expected only numbered PNG or EXR images, without symlinks")
            if extension and extension != match[2]:
                raise ValueError("Cannot mix file types in an image sequence")
            extension = match[2]
            count += 1
            last = max(last, int(match[1]))
    if not count or count != last+1:
        raise ValueError("Missing sequence image. Expected contiguous numbering from 000000")
    return count, extension


def _stream(path, count=False):
    meta = probe(path, count=count)
    kind = meta.get("format", {}).get("format_name", "").split(",")[0]
    stream = next((s for s in meta["streams"] if s.get("codec_type") == "video"), None)
    kinds = {"exr_pipe", "image2"} if path.suffix.lower() == ".exr" else {"mov", "avi", "matroska", "mxf"}
    if kind not in kinds or stream is None:
        raise ValueError(f"Unexpected source container: {path.name}")
    return stream


def _rate(stream):
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            value = Fraction(stream.get(key, "0"))
            if value > 0:
                return value
        except (TypeError, ValueError, ZeroDivisionError):
            continue
    raise ValueError("Cannot determine video frame rate")


# Kr, Kb for non-constant-luminance Y'CbCr. Transfer and gamut are handled by the IDT.
_MATRIX = {
    "bt709": (.2126, .0722), "bt2020nc": (.2627, .0593),
    "bt470bg": (.299, .114), "smpte170m": (.299, .114),
    "smpte240m": (.212, .087), "fcc": (.30, .11),
}
_SUBSAMPLING = {"444": (1, 1), "422": (2, 1), "420": (2, 2),
                "440": (1, 2), "411": (4, 1), "410": (4, 4)}


def _wire_format(fmt):
    """Avoid swscale's implicit YUV/RGB matrix, integer rescaling or clipping."""
    # Repack only; retain the source precision and subsampling on the pipe.
    aliases = {"nv12": "yuv420p", "nv21": "yuv420p", "yuyv422": "yuv422p",
               "uyvy422": "yuv422p", "yvyu422": "yuv422p", "nv16": "yuv422p",
               "x2rgb10le": "gbrp10le", "x2bgr10le": "gbrp10le"}
    if fmt in aliases:
        return aliases[fmt]
    semi = re.fullmatch(r"p([024])(10|12|16)(?:le|be)", fmt)
    if semi:
        sampling = {"0": "420", "2": "422", "4": "444"}[semi[1]]
        return f"yuv{sampling}p{semi[2]}le"
    if fmt in ("rgb24", "bgr24", "0rgb", "rgb0", "bgr0", "0bgr"):
        return "gbrp"
    if fmt in ("argb", "rgba", "bgra", "abgr"):
        return "gbrap"
    if re.fullmatch(r"(?:rgb|bgr)48(?:le|be)", fmt):
        return "gbrp16le"
    if re.fullmatch(r"(?:rgba|bgra)64(?:le|be)", fmt):
        return "gbrap16le"
    if fmt in ("rgbaf16le", "rgbaf32le"):
        return "gbrapf32le"
    if fmt in ("rgbf16le", "rgbf32le"):
        return "gbrpf32le"
    planar = re.fullmatch(r"(gbra?p|yuva?j?(?:444|422|420|440|411|410)p|gray)"
                          r"(?:(9|10|12|14|16|f32)(?:le|be))?", fmt)
    if planar:
        return planar[1] + ((planar[2]+"le") if planar[2] else "")
    raise ValueError(f"Unsupported native pixel format: {fmt}")


class _Planes:
    """Convert planar samples to straight RGBA. Preserve headroom, footroom and alpha."""

    def __init__(self, stream):
        self.w, self.h = int(stream["width"]), int(stream["height"])
        if min(self.w, self.h) < 1 or self.w*self.h > 134_217_728:
            raise ValueError("Unsupported source dimensions")
        self.fmt = _wire_format(stream.get("pix_fmt", ""))
        self.rgb = self.fmt.startswith("gbr")
        self.yuv = self.fmt.startswith("yuv")
        self.alpha = self.fmt.startswith(("gbrap", "yuva"))
        depth = re.search(r"(9|10|12|14|16|32)le$", self.fmt)
        self.bits = int(depth[1]) if depth else 8
        self.dtype = np.dtype("<f4" if self.bits == 32 else "<u2" if self.bits > 8 else "u1")
        self.limited = stream.get("color_range") == "tv" or (
            self.yuv and stream.get("color_range") != "pc" and not self.fmt.startswith("yuvj"))
        if self.yuv:
            self.sx, self.sy = _SUBSAMPLING[re.search(r"([0-9]{3})p", self.fmt)[1]]
            self.cw, self.ch = (self.w+self.sx-1)//self.sx, (self.h+self.sy-1)//self.sy
            self.location = stream.get("chroma_location", "center" if not self.limited else "left")
            self.matrix = stream.get("color_space")
            if self.matrix in (None, "unknown", "unspecified"):
                self.matrix = "bt709" if self.w >= 1280 or self.h > 576 else "smpte170m"
            if self.matrix not in _MATRIX:
                raise ValueError(f"Unsupported YUV matrix: {self.matrix}")
            pixels = self.w*self.h + 2*self.cw*self.ch
        else:
            pixels = self.w*self.h*(3 if self.rgb else 1)
        self.size = (pixels + self.alpha*self.w*self.h) * self.dtype.itemsize
        rotation = next((int(d["rotation"]) for d in stream.get("side_data_list", [])
                         if d.get("side_data_type") == "Display Matrix" and "rotation" in d), 0)
        if rotation % 90:
            raise ValueError("Source display rotations must be multiples of 90 degrees")
        self.turns = (rotation // 90) % 4

    def _upsample(self, plane):
        if self.sx == self.sy == 1:
            return plane
        dx = 0 if "left" in self.location else (self.sx-1)/2
        dy = (self.sy-1)/2
        if self.location.startswith("top"):
            dy = 0
        elif self.location.startswith("bottom"):
            dy = self.sy-1
        matrix = np.array([[self.sx, 0, dx], [0, self.sy, dy]], np.float32)
        return cv2.warpAffine(plane, matrix, (self.w, self.h),
                              flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    def unpack(self, raw):
        data = np.frombuffer(raw, dtype=self.dtype)
        if self.bits == 32 and not np.isfinite(data).all():
            raise ValueError("Non-finite float source pixels")
        n = self.w*self.h
        out = np.empty((self.h, self.w, 4), np.float32)
        maximum = (1 << self.bits)-1 if self.bits < 32 else 1
        scale = 1 << (self.bits-8)
        black = 16*scale if self.limited else 0
        span = 219*scale if self.limited else maximum
        if self.alpha:
            out[..., 3] = data[-n:].reshape(self.h, self.w)
            out[..., 3] /= maximum
        else:
            out[..., 3] = 1
        if self.yuv:
            count = self.cw*self.ch
            yy = data[:n].reshape(self.h, self.w).astype(np.float32)
            yy -= black
            yy /= span
            chroma = data[n:n+2*count].reshape(2, self.ch, self.cw).astype(np.float32)
            chroma -= 128*scale
            chroma /= 224*scale if self.limited else maximum
            cb, cr = (self._upsample(p) for p in chroma)
            kr, kb = _MATRIX[self.matrix]
            kg = 1-kr-kb
            out[..., 0] = yy + (2-2*kr)*cr
            out[..., 2] = yy + (2-2*kb)*cb
            out[..., 1] = yy - (kb*(2-2*kb)/kg)*cb - (kr*(2-2*kr)/kg)*cr
        else:
            if self.rgb:
                g, b, r = data[:3*n].reshape(3, self.h, self.w)
                out[..., 0], out[..., 1], out[..., 2] = r, g, b
            else:
                out[..., :3] = data[:n].reshape(self.h, self.w, 1)
            if self.bits != 32:
                out[..., :3] -= black
                out[..., :3] /= span
        return np.ascontiguousarray(np.rot90(out, self.turns)) if self.turns else out


class _Reader:
    """One FFmpeg process during forward play, with a bounded reverse-frame cache."""

    def __init__(self, path, stream):
        self.path = path
        self.index = stream["index"]
        self.planes = _Planes(stream)
        self.next = 0
        self.proc = None
        self.log = None
        self.cache = {}
        self.window = max(1, min(12, (32*1024*1024)//self.planes.size))

    def _stop(self):
        if self.proc is not None:
            self.proc.stdout.close()
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
            self.proc = None
        if self.log is not None:
            self.log.close()
            self.log = None

    def close(self):
        self._stop()
        self.cache.clear()

    def _open(self, first):
        self._stop()
        self.cache.clear()
        # Decode to an exact frame ordinal, independent of B frames, edit lists or VFR.
        args = [ffmpeg(), "-nostdin", "-v", "error", "-xerror", "-threads", "2",
                "-filter_threads", "1", "-noautorotate", "-protocol_whitelist", "file",
                "-format_whitelist", "mov,matroska,webm,avi,mxf,exr_pipe,image2"]
        if self.path.suffix.lower() == ".exr":
            args += ["-f", "exr_pipe", "-apply_trc", "linear"]
        args += ["-i", str(self.path), "-map", f"0:{self.index}", "-an", "-sn", "-dn"]
        if first:
            args += ["-vf", f"trim=start_frame={first}"]
        args += ["-fps_mode", "passthrough", "-c:v", "rawvideo", "-threads", "1",
                 "-pix_fmt", self.planes.fmt, "-f", "rawvideo", "pipe:1"]
        self.log = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=self.log)
        self.next = first

    def get(self, index):
        if index not in self.cache:
            if self.proc is None or index < self.next or index > self.next+24:
                first = max(0, index-self.window+1) if index < self.next else index
                self._open(first)
            while self.next <= index:
                raw = self.proc.stdout.read(self.planes.size)
                if len(raw) != self.planes.size:
                    self.log.seek(0)
                    reason = self.log.read(800).decode(errors="replace")
                    self._stop()
                    raise ValueError(f"Truncated frame {self.next} in {self.path.name}: {reason}")
                self.cache[self.next] = raw
                self.next += 1
                if len(self.cache) > self.window:
                    del self.cache[min(self.cache)]
        return self.planes.unpack(self.cache[index])


def _scene_exr(path):
    """Fast path only for the renderer's exact uncompressed RGB32F layout."""
    from .scene import _EXR_PREFIX, _exr_header
    with path.open("rb") as f:
        if f.read(len(_EXR_PREFIX)) != _EXR_PREFIX:
            return None  # Other EXRs still use the general FFmpeg decoder.
        window = f.read(16)
        if len(window) != 16:
            raise ValueError("Truncated scene EXR window")
        x, y, xmax, ymax = struct.unpack("<4i", window)
        w, h = xmax+1, ymax+1
        if x or y or not (2 <= w <= 8192 and 2 <= h <= 8192):
            return None
        header = _exr_header(w, h)
        f.seek(0)
        # Third-party tools may preserve cutforgeLayout while editing metadata,
        # reorganizing channels, changing compression or moving scanlines.
        if f.read(len(header)) != header:
            return None
        if os.fstat(f.fileno()).st_size != len(header) + h*(8+12*w):
            raise ValueError("Invalid scene EXR length")
        dtype = np.dtype([("y", "<u4"), ("size", "<u4"), ("bgr", "<f4", (3, w))])
        lines = np.fromfile(f, dtype=dtype, count=h)
    if (len(lines) != h or not np.array_equal(lines["y"], np.arange(h))
            or not (lines["size"] == 12*w).all() or not np.isfinite(lines["bgr"]).all()):
        raise ValueError("Corrupt scene EXR scanlines")
    rgba = np.empty((h, w, 4), np.float32)
    rgba[..., :3] = lines["bgr"][:, ::-1].transpose(0, 2, 1)
    rgba[..., 3] = 1
    return rgba


def _image(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or linked image: {path.name}")
    if path.suffix.lower() == ".exr":
        scene = _scene_exr(path)
        if scene is not None:
            return scene
        # A generated 2x sequence contains a single interleaved float RGBA part.
        # Decode it in process to avoid launching two subprocesses per picture.
        try:
            import OpenEXR
        except ImportError:
            OpenEXR=None
        if OpenEXR is not None:
            try:
                with OpenEXR.File(str(path),header_only=True) as meta:
                    h=meta.header()
                    simple=(len(meta.parts)==1 and h['type']==OpenEXR.scanlineimage and
                            h['compression']==OpenEXR.ZIP_COMPRESSION and
                            {c.name for c in h['channels']}=={'R','G','B','A'} and
                            all(c.xSampling==c.ySampling==1 for c in h['channels']))
                    lo,hi=h['dataWindow']
                    if simple and not (1<=hi[0]-int(lo[0])+1<=8192 and 1<=hi[1]-int(lo[1])+1<=8192):
                        raise ValueError('Oversized EXR input')
                if simple:
                    with OpenEXR.File(str(path)) as exr:
                        raw=exr.channels()['RGBA'].pixels
                        if raw.dtype==np.float32:
                            if not np.isfinite(raw).all():
                                raise ValueError('Non-finite EXR values')
                            return raw.copy()
            except (RuntimeError,KeyError,IndexError) as exc:
                raise ValueError(f'EXR decode failed for {path.name}') from exc
        reader = _Reader(path, _stream(path))
        try:
            return reader.get(0)
        finally:
            reader.close()
    mode = cv2.IMREAD_COLOR if path.suffix.lower() in (".jpg", ".jpeg") else cv2.IMREAD_UNCHANGED
    raw = cv2.imread(str(path), mode)
    if raw is None or raw.dtype not in (np.uint8, np.uint16, np.float32):
        raise ValueError(f"Expected an 8-bit, 16-bit or float image: {path.name}")
    channels = 1 if raw.ndim == 2 else raw.shape[2]
    convert = {1: cv2.COLOR_GRAY2RGBA, 3: cv2.COLOR_BGR2RGBA, 4: cv2.COLOR_BGRA2RGBA}
    if channels not in convert:
        raise ValueError("Unsupported number of source channels")
    rgba = cv2.cvtColor(raw, convert[channels]).astype(np.float32)
    if raw.dtype != np.float32:
        rgba /= 65535 if raw.dtype == np.uint16 else 255
    elif not np.isfinite(rgba).all():
        raise ValueError("Non-finite float source pixels")
    return rgba


class Source:
    """One source per render. get() returns independently owned straight RGBA floats."""

    def __init__(self, path: Path, fps: Fraction):
        if type(fps) not in (int, Fraction) or fps <= 0:
            raise ValueError("Expected positive timeline FPS")
        self.fps = Fraction(fps)
        self.path = Path(path).resolve()
        self.stream = {}
        self._reader = None
        self._index = 0
        self._raw = None
        self._closed = False
        try:
            if self.path.is_dir():
                self.frames, self._extension = _sequence(self.path)
                self._raw = _image(self.path / f"000000.{self._extension}")
            elif self.path.suffix.lower() in IMAGE:
                self.frames = None
                if self.path.suffix.lower() == ".exr":
                    self.stream = _stream(self.path)
                self._raw = _image(self.path)
            elif self.path.suffix.lower() in VIDEO:
                self.stream = _stream(self.path)
                self.fps = _rate(self.stream)
                length = self.stream.get("nb_frames", "")
                if not str(length).isdigit() or int(length) <= 0:
                    length = _stream(self.path, count=True).get("nb_read_frames", "")
                if not str(length).isdigit() or int(length) <= 0:
                    raise ValueError("Cannot count video frames")
                self.frames = int(length)
                self._reader = _Reader(self.path, self.stream)
                planes = self._reader.planes
                self.width, self.height = (planes.h, planes.w) if planes.turns % 2 else (planes.w, planes.h)
                return
            else:
                raise ValueError(f"Unsupported source: {self.path.name}")
            self.height, self.width = self._raw.shape[:2]
        except (OSError, cv2.error, ValueError) as exc:
            self.close()
            raise ValueError(f"Source {self.path.name}: {exc}") from exc

    def get(self, index: int) -> np.ndarray:
        if self._closed:
            raise ValueError("Source is closed")
        if type(index) is not int or index < 0 or (self.frames is not None and index >= self.frames):
            raise ValueError(f"Source frame {index} outside {self.path.name}")
        try:
            if self._reader is not None:
                return self._reader.get(index)
            if self.frames is not None and self._index != index:
                raw = _image(self.path / f"{index:06d}.{self._extension}")
                if raw.shape[:2] != (self.height, self.width):
                    raise ValueError(f"Dimensions changed at source frame {index}")
                self._index, self._raw = index, raw
            return self._raw.copy()
        except (cv2.error, OSError) as exc:
            raise ValueError(f"Cannot read source frame {index}") from exc

    def close(self):
        if self._reader is not None:
            self._reader.close()
            self._reader = None
        self._raw = None
        self._closed = True
