"""Frame-accurate, 24-hour wall labels for integer and 1000/1001 edit clocks."""
from copy import deepcopy
from fractions import Fraction
import re


_LABEL = re.compile(r"([0-9]{2}):([0-9]{2}):([0-9]{2})([:;])([0-9]{2})")
_DROP = {Fraction(30000, 1001): 2, Fraction(60000, 1001): 4}


def _clock(fps, drop):
    if isinstance(fps, bool) or type(drop) is not bool:
        raise ValueError("Expected a frame rate and a boolean drop flag")
    try:
        rate = Fraction(str(fps))
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError("Invalid frame rate for timecode") from exc
    nominal = round(rate)
    if not 1 <= nominal <= 100 or rate not in (nominal, Fraction(nominal*1000, 1001)):
        raise ValueError("Two-digit timecode needs integer or 1000/1001 fps with 1–100 labels per second")
    if drop and rate not in _DROP:
        raise ValueError("Use semicolon labels only at 30000/1001 or 60000/1001 fps")
    return nominal, _DROP[rate] if drop else 0


def parse(tc: str, fps: Fraction) -> int:
    """Count real elapsed frames from midnight. Semicolons select drop-frame numbering."""
    match = _LABEL.fullmatch(tc) if isinstance(tc, str) else None
    if match is None:
        raise ValueError("Expected HH:MM:SS:FF or HH:MM:SS;FF")
    h, m, s, f = (int(match[i]) for i in (1, 2, 3, 5))
    nominal, skipped = _clock(fps, match[4] == ";")
    if h >= 24 or m >= 60 or s >= 60 or f >= nominal:
        raise ValueError(f"Invalid label for the specified rate: {tc}")
    minutes = 60*h + m
    if minutes % 10 and s == 0 and f < skipped:
        raise ValueError(f"Nonexistent drop-frame label: {tc}")
    return (60*minutes+s)*nominal + f - skipped*(minutes-minutes//10)


def format_tc(frame: int, fps: Fraction, drop: bool = False) -> str:
    """Turn a nonnegative frame count into a label, wrapping every 24 timecode hours."""
    if type(frame) is not int or frame < 0:
        raise ValueError("Frame must be a nonnegative integer")
    nominal, skipped = _clock(fps, drop)
    # A ten-minute cycle starts with one full minute and then nine shorter ones.
    block = nominal*600 - 9*skipped
    count = frame % (block*6*24)
    cycles, rem = divmod(count, block)
    short_minutes = max(0, (rem-skipped)//(nominal*60-skipped))
    clock = count + skipped*(9*cycles + short_minutes)
    seconds, f = divmod(clock, nominal)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    sep = ";" if drop else ":"
    return f"{hours:02}:{minutes:02}:{seconds:02}{sep}{f:02}"


def source_rate(project, name, root):
    """Resolve one asset clock through the same local-file boundary as the renderer."""
    from . import media
    from .source import _rate, _stream
    assets = project.get("assets")
    if not isinstance(name, str) or not isinstance(assets, dict) or name not in assets:
        raise ValueError("Unknown video asset for source timecode")
    path = media.local(root, assets[name])
    if path.is_dir() or path.suffix.lower() in media.IMAGE:
        return project.get("fps")
    if path.suffix.lower() not in media.VIDEO:
        raise ValueError("Expected a video, image or sequence for a source in-point")
    return _rate(_stream(path))


def normalize(project: dict, source_fps=None, *, root=None) -> dict:
    """Copy and normalize elapsed labels. A video in-point is in its source's own clock."""
    if not isinstance(project, dict):
        raise ValueError("Expected a project object")
    result = deepcopy(project)
    fps = result.get("fps")
    if "timecode" in result:
        parse(result["timecode"], fps)
    rates = {}

    def video_rate(name):
        if not isinstance(name, str):
            raise ValueError("Expected a source ID")
        if name not in rates:
            if root is not None:
                rates[name] = source_rate(result, name, root)
            elif callable(source_fps):
                rates[name] = source_fps(name)
            elif isinstance(source_fps, dict):
                rates[name] = source_fps.get(name, fps)
            else:
                rates[name] = fps
        return rates[name]

    def convert(obj, key, rate):
        if isinstance(obj.get(key), str):
            obj[key] = parse(obj[key], rate)

    def visit(sequence, depth):
        if depth > 8:
            raise ValueError("Nested timelines may be at most 8 levels deep")
        if isinstance(sequence, list):
            sequence = {"layers": sequence}
        if not isinstance(sequence, dict):
            raise ValueError("Expected a list or a nested timeline object")
        convert(sequence, "frames", fps)
        for track in ("layers", "audio"):
            clips = sequence.get(track, [])
            if not isinstance(clips, list):
                raise ValueError(f"{track} must be an array")
            for clip in clips:
                if not isinstance(clip, dict):
                    raise ValueError(f"Expected a clip in {track}")
                for field in ("start", "duration"):
                    convert(clip, field, fps)
                if isinstance(clip.get("in"), str):
                    rate = fps
                    if track == "layers" and "source" in clip:
                        rate = video_rate(clip["source"])
                    convert(clip, "in", rate)
                if "comp" in clip:
                    visit(clip["comp"], depth+1)
    visit(result, 0)
    return result
