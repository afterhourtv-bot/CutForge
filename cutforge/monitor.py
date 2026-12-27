"""Render a fixed-resolution review dashboard from full-resolution scope counts."""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .scopes import COLORS, MATRICES

_S = 2
_BG, _PANEL, _PLOT = "#0b0d10", "#15191f", "#090d11"
_TEXT, _SUB, _DIM = "#e5eaef", "#a7b2c1", "#7e8d9f"
_EDGE, _GRID, _MAJOR = "#292f37", "#1a232c", "#2e3a45"
_ACCENT = "#ffc070"
_NAMES = {"bt709": "BT.709", "bt2020": "BT.2020", "p3dci": "DCI-P3",
          "p3d65": "P3-D65", "smpte170m": "SMPTE 170M", "bt470bg": "BT.470 BG"}


@lru_cache(maxsize=24)
def _font(size, style):
    files = {
        "normal": ("Helvetica.ttc", 0, "DejaVuSans.ttf", "arial.ttf"),
        "bold": ("Helvetica.ttc", 1, "DejaVuSans-Bold.ttf", "arialbd.ttf"),
        "mono": ("Menlo.ttc", 0, "DejaVuSansMono.ttf", "consola.ttf"),
    }
    mac, i, linux, win = files[style]
    for path, index in [(Path("/System/Library/Fonts")/mac, i),
                        (Path("/usr/share/fonts/truetype/dejavu")/linux, 0),
                        (Path("C:/Windows/Fonts")/win, 0)]:
        if path.is_file():
            return ImageFont.truetype(str(path), size*_S, index=index)
    try:
        return ImageFont.load_default(size=size*_S)
    except TypeError:
        return ImageFont.load_default()


def _xy(*coords):
    return tuple(round(c*_S) for c in coords)


class _Canvas:
    def __init__(self):
        self.image = Image.new("RGB", _xy(1536, 900), _BG)
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x, y, text, size=13, fill=_SUB, style="normal", align="l"):
        self.draw.text(_xy(x, y), str(text), font=_font(size, style), fill=fill, anchor=align+"m")

    def line(self, x, y, x2, y2, fill=_GRID, width=1):
        self.draw.line(_xy(x, y, x2, y2), fill, width=max(1, round(width*_S)))

    def box(self, x, y, w, h, fill, radius=0, outline=None):
        self.draw.rounded_rectangle(_xy(x, y, x+w, y+h), radius*_S, fill, outline, _S)

    def panel(self, x, y, width, height, label, tag=""):
        self.box(x, y, width, height, _PANEL, 9, _EDGE)
        self.text(x+16, y+24, label, 16, _TEXT, "bold")
        if tag:
            self.text(x+width-16, y+24, tag, 12, _SUB, "mono", "r")

    def trace(self, x, y, width, height, counts, color):
        # Preserve sparse samples as well as peaks. Display scaling never rewrites counts.
        w, h = _xy(width, height)
        img = cv2.resize(counts[::-1].astype(np.float32), (w, h), interpolation=cv2.INTER_AREA)
        img = cv2.GaussianBlur(img, (5, 5), .88)
        active = img[img > 0]
        if not len(active):
            return
        scale = max(float(np.percentile(active, 99.5)), .001)
        intensity = np.log1p(12*img/scale).clip(0, np.log(13))/np.log(13)
        opacity = np.rint(255*np.sqrt(intensity)).astype(np.uint8)
        if isinstance(color, str):
            paint = Image.new("RGB", (w, h), color)
        else:
            paint = Image.fromarray(color)
        self.image.paste(paint, _xy(x, y), Image.fromarray(opacity))


def _header(c, w, h, matrix, at):
    for n, color in enumerate((_ACCENT, "#e7d6bf", "#f2f2f0")):
        x = 20 + 9*n
        c.draw.polygon([_xy(x, 44), _xy(x+7, 21), _xy(x+13, 21), _xy(x+6, 44)], fill=color)
    c.text(66, 33, "CUTFORGE", 19, _TEXT, "bold")
    c.line(194, 22, 194, 45, _MAJOR)
    c.text(214, 33, "Signal monitor", 17, _SUB)
    c.text(1134, 33, f"{w} × {h}  RGB", 14, _SUB, "mono", "r")
    c.line(1154, 24, 1154, 43, _MAJOR)
    c.text(1304, 33, _NAMES[matrix], 14, _TEXT, "mono", "r")
    c.box(1328, 15, 188, 36, "#271f17", 6, "#4b3827")
    c.text(1422, 33, f"FRAME  {at:07d}", 15, _ACCENT, "mono", "m")


def _picture(c, image, x, false):
    c.panel(x, 70, 600, 382, "False color" if false else "Program",
            "LUMA BANDS" if false else "OUTPUT VIEW")
    c.box(x+14, 116, 572, 322, "#040608")
    h, w = image.shape[:2]
    scale = min(572/w, 322/h)
    size = (max(1, round(w*scale*_S)), max(1, round(h*scale*_S)))
    method = cv2.INTER_NEAREST if false else cv2.INTER_AREA if scale*_S < 1 else cv2.INTER_LINEAR
    rgb = cv2.resize(image, size, interpolation=method)
    picture = Image.fromarray(np.rint(rgb.clip(0, 1)*255).astype(np.uint8))
    c.image.paste(picture, _xy(x+300-size[0]/(2*_S), 277-size[1]/(2*_S)))


def _range(c, data):
    c.panel(1244, 70, 272, 382, "Signal range", "Y'  %")
    for x, field, label, count in [(1260, "y_min", "Minimum", "below"),
                                  (1390, "y_max", "Maximum", "above")]:
        amount = data[count]
        c.text(x, 126, label, 13, _SUB)
        value = 100*data[field]
        display = f"{value:.2f}" if abs(value) < 1000 else f"{value:.1e}"
        c.text(x, 151, display, 22, _TEXT, "mono")
        c.text(x, 177, f"{amount:,} {count}", 12, _ACCENT if amount else _DIM)
    c.line(1260, 197, 1500, 197, _EDGE)
    c.text(1260, 216, "Y' BANDS", 11, _SUB, "mono")
    c.text(1500, 216, "PIXELS", 11, _SUB, "mono", "r")
    labels = ["< 0", "0–5", "5–18", "18–40", "40–55", "55–75", "75–95", "95–100", "> 100"]
    bands = data.get("false_bands")
    for i in range(9):
        y = 242+23*i
        index = 8-i
        color = tuple(int(v) for v in np.rint(COLORS[index]*255))
        c.box(1260, y-5, 17, 10, color, 2)
        c.text(1288, y, labels[index], 12, _TEXT, "mono")
        if bands is not None:
            fraction = bands[index] / max(1, sum(bands))
            c.box(1347, y-2, 80, 4, _EDGE, 2)
            if fraction > 0:
                c.box(1347, y-2, max(1, 80*fraction), 4, color, 1)
            c.text(1500, y, f"{fraction*100:.1f}%", 12, _SUB, "mono", "r")


def _waveform(c, data):
    c.panel(20, 464, 600, 416, "Waveform", "Y'  /  SIGNAL %")
    x, y, w, h = 74, 524, 522, 318
    c.box(x, y, w, h, _PLOT)
    for i in range(11):
        yy = y+h*(1-i/10)
        major = i in (0, 5, 10)
        c.line(x, yy, x+w, yy, _MAJOR if major else _GRID)
        c.text(x-11, yy, i*10, 12, _TEXT if major else _DIM, "mono", "r")
    for i in range(9):
        xx = x+w*i/8
        c.line(xx, y, xx, y+h, _MAJOR if i == 4 else _GRID)
        if i%2 == 0:
            c.text(xx, y+h+19, str(i*100//8)+"%", 12, _SUB, "mono", "m")
    c.trace(x, y, w, h, data["waveform"], "#9efbe2")


def _vectorscope(c, data):
    c.panel(632, 464, 408, 416, "Vectorscope", "75% TARGETS")
    x, y, r = 836, 692, 152
    kr, kb = MATRICES[data["matrix"]]
    c.draw.ellipse(_xy(x-r, y-r, x+r, y+r), fill=_PLOT)
    for ring in (.25, .5, .75, 1.):
        d = ring*r
        c.draw.ellipse(_xy(x-d, y-d, x+d, y+d), outline=_MAJOR if ring == 1 else _GRID, width=_S)
    for theta in np.arange(0, np.pi, np.pi/6):
        dx, dy = r*np.cos(theta), r*np.sin(theta)
        c.line(x-dx, y-dy, x+dx, y+dy, _MAJOR if abs(dx*dy) < .1 else _GRID)
    c.text(x+2, y-r-12, "+Cr", 11, _SUB, "mono", "m")
    c.text(x+2, y+r+15, "−Cr", 11, _SUB, "mono", "m")
    c.text(x+r+11, y, "+Cb", 11, _SUB, "mono")
    c.text(x-r-11, y, "−Cb", 11, _SUB, "mono", "r")
    c.trace(x-r, y-r, 2*r, 2*r, data["vectorscope"], "#ebf5fb")
    targets = [
        ("R", (1,0,0), "#ff6874"), ("Yl", (1,1,0), "#ead866"), ("G", (0,1,0), "#6be3a2"),
        ("Cy", (0,1,1), "#52dce3"), ("B", (0,0,1), "#729ffe"), ("Mg", (1,0,1), "#ef83df"),
    ]
    for label, (red, green, blue), color in targets:
        luma = kr*red + (1-kr-kb)*green + kb*blue
        dx = .75*r*(blue-luma)/(1-kb)
        dy = -.75*r*(red-luma)/(1-kr)
        c.box(x+dx-5, y+dy-5, 10, 10, None, 1, color)
        c.text(x+dx*1.14, y+dy*1.14, label, 12, color, "mono", "m")


def _histogram(c, data):
    c.panel(1052, 464, 464, 416, "Histogram", "LOG COUNT  /  10-BIT BINS")
    x, y, w = 1100, 523, 390
    hist = np.log1p(data["histogram"].astype(np.float32))
    hist /= max(float(hist.max()), 1e-8)
    # Keep each column's tallest bin so single-code peaks survive reduction.
    start = np.floor(np.arange(w*_S)*1024/(w*_S)).astype(int)
    maximum = np.maximum.reduceat(hist, start, axis=1)
    channels = [("R", "#fd7581"), ("G", "#6ce5ae"), ("B", "#76a7ff"), ("Y'", "#d8e1ed")]
    for i, (label, color) in enumerate(channels):
        top = y+i*83
        bottom = top+70
        c.text(x-13, top+35, label, 14, color, "mono", "r")
        c.box(x, top, w, 70, _PLOT)
        for j in range(5):
            c.line(x+j*w/4, top, x+j*w/4, bottom, _MAJOR if j == 2 else _GRID)
        c.line(x, top+35, x+w, top+35, _GRID)
        points = [_xy(x+j/_S, bottom-68*level) for j, level in enumerate(maximum[i])]
        fill = tuple(round(v*.33) for v in bytes.fromhex(color[1:]))
        c.draw.polygon([_xy(x, bottom), *points, _xy(x+w, bottom)], fill)
        c.draw.line(points, fill=color, width=_S+1)
    for i, value in enumerate((0, 256, 512, 768, 1023)):
        c.text(x+w*i/4, 861, value, 12, _SUB, "mono", "m")


def dashboard(image: np.ndarray, data: dict, false_rgb: np.ndarray, at: int) -> Image.Image:
    """Build an RGB review sheet. Values outside the display range stay in measurements."""
    if (image.ndim != 3 or image.shape[-1] != 3 or image.shape != false_rgb.shape or not image.size
            or data.get("matrix") not in MATRICES
            or data["waveform"].shape != (1024, image.shape[1])
            or data["vectorscope"].shape != (513, 513)
            or data["histogram"].shape != (4, 1024)):
        raise ValueError("Scope counts and RGB frame dimensions do not match")
    c = _Canvas()
    _header(c, image.shape[1], image.shape[0], data["matrix"], at)
    _picture(c, image, 20, False)
    _picture(c, false_rgb, 632, True)
    _range(c, data)
    _waveform(c, data)
    _vectorscope(c, data)
    _histogram(c, data)
    return c.image.resize((1536, 900), Image.Resampling.LANCZOS)
