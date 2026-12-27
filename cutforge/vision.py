"""Streaming, local video measurements and motion paths for CutForge agents."""
from contextlib import contextmanager
from pathlib import Path
import math

import cv2
import numpy as np

from .media import VIDEO, probe


def _integer(name, value, minimum):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


@contextmanager
def _video(path, start, duration, step=1, *, measure=False):
    _integer("start", start, 0)
    _integer("step", step, 1)
    if duration is not None:
        _integer("duration", duration, 1)
    if not isinstance(path, (str, Path)) or not Path(path).is_file():
        raise ValueError("A local video file is required")
    path = Path(path).resolve()
    if path.suffix.lower() not in VIDEO:
        raise ValueError("Unsupported video container")
    metadata = probe(path)
    container = metadata.get("format", {}).get("format_name", "").split(",")[0]
    if container not in {"mov", "avi", "matroska", "mxf"}:
        raise ValueError("Unsupported video container")
    video = next((s for s in metadata["streams"] if s["codec_type"] == "video"), None)
    if not video:
        raise ValueError("No video stream found")
    cap = cv2.VideoCapture()
    try:
        if not cap.open(str(path), cv2.CAP_FFMPEG):
            raise ValueError("Could not open video")
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps <= 0:
            raise ValueError("Unknown frame rate")
        if start and not cap.set(cv2.CAP_PROP_POS_FRAMES, start):
            raise ValueError("Could not seek to the requested start frame")
        # The MJPEG BGR converter can round a native white Y sample to 254.
        # Decode the JPEG luminance directly for numerical analysis.
        jpeg = measure and video.get("codec_name")=="mjpeg" and cap.set(cv2.CAP_PROP_FORMAT,-1)
        info = dict(start=start, frames=0, fps=round(fps, 6),
                    avg_frame_rate=video.get("avg_frame_rate"))

        def frames():
            i = 0
            while (duration is None or i < duration) and cap.grab():
                info["frames"] = i + 1
                if i % step == 0:
                    ok, frame = cap.retrieve()
                    if not ok or frame is None:
                        raise ValueError(f"Could not decode frame {start + i}")
                    native_y=None
                    if jpeg:
                        native_y=cv2.imdecode(frame,cv2.IMREAD_GRAYSCALE)
                        frame=cv2.imdecode(frame,cv2.IMREAD_COLOR)
                        if native_y is None or frame is None:
                            raise ValueError(f"Invalid JPEG sample {start + i}")
                    h, w = frame.shape[:2]
                    if i == 0:
                        info.update(width=w, height=h)
                    elif (w, h) != (info["width"], info["height"]):
                        raise ValueError("Resolution changed inside the selected range")
                    yield (start+i,frame,native_y) if measure else (start+i,frame)
                i += 1
            if not i:
                raise ValueError("No frames in the selected range")
            if duration is not None and i < duration:
                info["truncated"] = True

        yield info, frames()
    except cv2.error as exc:
        raise ValueError("OpenCV could not process this video or region") from exc
    finally:
        cap.release()


def _small(frame, edge=384):
    h, w = frame.shape[:2]
    f = min(1, edge / max(h, w))
    if f == 1:
        return frame
    return cv2.resize(frame, (max(1, round(w*f)), max(1, round(h*f))), interpolation=cv2.INTER_AREA)


def _percentiles(hist):
    totals = np.cumsum(hist)
    return np.searchsorted(totals, totals[-1] * np.array([.01, .50, .99])).tolist()


def _color_hist(frame):
    return cv2.calcHist([frame], [0, 1, 2], None, [8]*3, [0, 256]*3)


def _difference(a, b):
    return sum(cv2.mean(cv2.absdiff(a, b))[:3]) / 3


def _cut(previous, current, hist_a, hist_b, delta):
    if delta < 24:
        return False
    shift = cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_BHATTACHARYYA)
    # Extremely different compositions can have very similar color distributions.
    if shift > .50 or delta > 74:
        return True
    if delta < 42:
        return False
    a = cv2.resize(previous, (12, 8), interpolation=cv2.INTER_AREA)
    b = cv2.resize(current, (12, 8), interpolation=cv2.INTER_AREA)
    return _difference(a, b) > 32


def analyze(path: Path, start: int = 0, duration: int | None = None, step: int = 1) -> dict:
    """Return absolute source-frame ranges, sampled scopes and candidate hard cuts."""
    with _video(path, start, duration, step,measure=True) as (info, stream):
        hist = np.zeros((4, 256), np.int64)
        waveform = np.zeros((32, 24), np.int64)
        warnings, shots = [], []
        runs = {"black": None, "freeze": None}
        prev = prev_hist = prev_index = None
        pending = None
        shot_start, shot_sum, count, samples = start, 0., 0, 0

        def run(kind, active, now, first):
            if active and runs[kind] is None:
                runs[kind] = first
            if not active and runs[kind] is not None:
                length = now - runs[kind]
                if kind == "black" or length >= math.ceil(info["fps"] / 2):
                    warnings.append(dict(type=kind, start=runs[kind], duration=length))
                runs[kind] = None

        def finish(end):
            shots.append(dict(start=shot_start, duration=end-shot_start,
                              mean_luma=round(shot_sum / count, 2)))

        for i, full, native_y in stream:
            frame = _small(full)
            gray = _small(native_y) if native_y is not None else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            yhist = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel().astype(np.int64)
            hist[0] += yhist
            for channel in range(3):
                values = cv2.calcHist([frame], [channel], None, [256], [0, 256])
                hist[3-channel] += values.ravel().astype(np.int64)
            # Horizontal bins run left to right. Row zero is the brightest band.
            stripe = np.arange(gray.shape[1]) * 24 // gray.shape[1]
            cells = ((31 - (gray >> 3)).astype(np.int32) * 24 + stripe).ravel()
            waveform += np.bincount(cells, minlength=32*24).reshape(32, 24)
            black = bool(yhist[:12].sum() >= gray.size * .985)
            mean = cv2.mean(gray)[0]
            color_hist = _color_hist(frame)
            delta = _difference(prev, frame) if prev is not None else 0.
            run("black", black, i, i)
            run("freeze", prev is not None and not black and delta < .28, i, prev_index)
            boundary = prev is not None and _cut(prev, frame, prev_hist, color_hist, delta)
            # Delay a boundary for one sample so a flash won't become two cuts.
            if pending is not None:
                before, last_mean = pending
                if boundary and _difference(before, frame) < 12:
                    boundary = False
                else:
                    finish(prev_index)
                    shot_start, shot_sum, count = prev_index, 0., 0
                count += 1
                shot_sum += last_mean
                pending = None
            if boundary:
                pending = (prev, mean)
            else:
                count += 1
                shot_sum += mean
            prev, prev_hist, prev_index = frame, color_hist, i
            samples += 1
        end = start + info["frames"]
        if pending is not None:
            finish(prev_index)
            shot_start, shot_sum, count = prev_index, pending[1], 1
        finish(end)
        for kind in runs:
            run(kind, False, end, None)
        total = hist[0].sum()
        scopes = dict(
            luma_histogram=hist[0].tolist(), waveform=waveform.tolist(),
            p01_p50_p99={k: _percentiles(v) for k, v in zip("YRGB", hist)},
            black_clip_pct=round(float(hist[0, :2].sum()*100 / total), 4),
            white_clip_pct=round(float(hist[0, -2:].sum()*100 / total), 4),
        )
        return dict(**info, samples=samples, step=step, cuts=[s["start"] for s in shots[1:]],
                    shots=shots, warnings=sorted(warnings, key=lambda w: w["start"]), scopes=scopes)


def _motion(prev, gray, bounds=None):
    """Median inlier displacement after a forward/backward Lucas–Kanade check."""
    if bounds is None:
        left, top = 0, 0
        region = prev
    else:
        left, top, w, h = bounds
        # Run the pyramids on a padded neighborhood rather than the whole 4K plate.
        x, y = max(0, left-128), max(0, top-128)
        prev = prev[y:top+h+128, x:left+w+128]
        gray = gray[y:top+h+128, x:left+w+128]
        left, top = left-x, top-y
        region = prev[top:top+h, left:left+w]
    points = cv2.goodFeaturesToTrack(region, 150, .015, 5, blockSize=5)
    if points is None:
        return np.zeros(2), 0.
    points += (left, top)
    args = dict(winSize=(19, 19), maxLevel=3)
    moved, fwd, errors = cv2.calcOpticalFlowPyrLK(prev, gray, points, None, **args)
    back, rev, _ = cv2.calcOpticalFlowPyrLK(gray, prev, moved, None, **args)
    valid = ((fwd > 0) & (rev > 0) & (errors < 28) &
             (np.linalg.norm(points - back, axis=2) < 1.5))
    vectors = (moved - points)[valid]
    if not len(vectors):
        return np.zeros(2), 0.
    cluster = np.linalg.norm(vectors - np.median(vectors, axis=0), axis=1) < 2.5
    if not np.any(cluster):
        return np.zeros(2), 0.
    return np.median(vectors[cluster], axis=0), float(cluster.sum()) / max(8, len(points))


def _match(gray, predicted, reference, adaptive):
    h, w = reference.shape
    height, width = gray.shape
    pad = min(160, max(32, w//2, h//2))
    x, y = np.rint(predicted).astype(int)
    left, top = max(0, x-pad), max(0, y-pad)
    area = gray[top:min(height, y+h+pad), left:min(width, x+w+pad)]
    if area.shape[0] < h or area.shape[1] < w:
        return None, 0.
    fixed = cv2.matchTemplate(area, reference, cv2.TM_CCOEFF_NORMED)
    recent = cv2.matchTemplate(area, adaptive, cv2.TM_CCOEFF_NORMED)
    score = .42 * fixed + .58 * recent
    yy, xx = np.ogrid[:score.shape[0], :score.shape[1]]
    proximity = np.hypot(xx + left - x, yy + top - y)
    _, _, _, (dx, dy) = cv2.minMaxLoc(score - .12 * proximity / pad)
    return (left + dx, top + dy), float(score[dy, dx])


def track(path: Path, box: list[int], start: int = 0, duration: int | None = None) -> dict:
    """Follow the center of a pixel rectangle until reliable matching stops."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError("box must be [left, top, width, height] in pixels")
    for name, value in zip(("left", "top", "width", "height"), box):
        _integer(name, value, 4 if name in {"width", "height"} else 0)
    x0, y0, w0, h0 = box
    xs, ys, confidence = [], [], []
    lost_at = prev = None
    with _video(path, start, duration) as (info, stream):
        for i, full in stream:
            gray = cv2.cvtColor(full, cv2.COLOR_BGR2GRAY)
            height, width = gray.shape
            if prev is None:
                if x0+w0 > width or y0+h0 > height:
                    raise ValueError("box exceeds decoded frame boundaries")
                x, y, w, h = box
                reference = gray[y:y+h, x:x+w].copy()
                if reference.std() < 4:
                    # A solid target may only be identifiable by its outline.
                    pad = max(3, min(w, h)//6)
                    x, y = max(0, x-pad), max(0, y-pad)
                    w, h = min(width, x0+w0+pad)-x, min(height, y0+h0+pad)-y
                    reference = gray[y:y+h, x:x+w].copy()
                if reference.std() < 4:
                    raise ValueError("Choose a box with visible texture or edges")
                adaptive = reference.copy()
                anchor = (x0+w0/2-x, y0+h0/2-y)
                quality = 1.
            else:
                delta, strength = _motion(prev, gray, (x, y, w, h))
                prediction = np.array([x, y]) + (delta if strength > .15 else 0)
                position, corr = _match(gray, prediction, reference, adaptive)
                if position is None or corr < .56:
                    lost_at = i
                    break
                x, y = position
                agreement = math.exp(-math.dist(position, prediction) / 5)
                quality = min(1., corr * (.8 + .2*agreement))
                if quality >= .72:
                    adaptive = cv2.addWeighted(adaptive, .87, gray[y:y+h, x:x+w], .13, 0)
            xs.append([i-start, round((x+anchor[0]) / width, 7)])
            ys.append([i-start, round((y+anchor[1]) / height, 7)])
            confidence.append(round(quality, 4))
            prev = gray
        info["frames"] = len(xs)
        return dict(**info, x=xs, y=ys, confidence=confidence, lost_at=lost_at)


def stabilize(path: Path, start: int = 0, duration: int | None = None, radius: int = 12) -> dict:
    """Return normalized center and zoom keys for full-frame translation stabilization."""
    _integer("radius", radius, 1)
    if radius > 240:
        raise ValueError("radius must not exceed 240 frames")
    prev = None
    moves, confidence, starts = [], [], [0]
    with _video(path, start, duration) as (info, stream):
        for i, frame in stream:
            gray = cv2.cvtColor(_small(frame, 720), cv2.COLOR_BGR2GRAY)
            if prev is None:
                d, q = np.zeros(2), 1.
            else:
                d, q = _motion(prev, gray)
                if q < .23:
                    starts.append(i-start)
                    d = np.zeros(2)
            moves.append(d / gray.shape[::-1])
            confidence.append(round(q, 4))
            prev = gray
        correction = np.zeros((len(moves), 2))
        for first, end in zip(starts, starts[1:]+[len(moves)]):
            path_xy = np.cumsum(moves[first:end], axis=0)
            if end-first > 2:
                smooth = cv2.GaussianBlur(path_xy, (1, 2*radius+1), 0,
                                          sigmaY=radius/2, borderType=cv2.BORDER_REPLICATE)
                correction[first:end] = smooth - path_xy
        # Solve zoom*(0.5-abs(offset)) >= 0.5 for an edge-free crop.
        limit = .5 - .5/1.18
        peak = float(np.max(np.abs(correction)))
        zoom = 1 / (1 - 2 * min(peak, limit))
        zoom = math.ceil(zoom*1e6) / 1e6
        center = .5 + np.clip(correction, -limit, limit) * zoom
        return dict(**info, x=[[i, round(float(v), 7)] for i, v in enumerate(center[:, 0])],
                    y=[[i, round(float(v), 7)] for i, v in enumerate(center[:, 1])],
                    scale=zoom, confidence=confidence, limited=peak > limit,
                    resets=[start+i for i in starts[1:]])
