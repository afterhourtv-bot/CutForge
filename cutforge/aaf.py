"""Read binary AAF edits without resolving or opening embedded media locators."""
from fractions import Fraction
from math import ceil, floor
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote, urlsplit

from . import audio, media, timecode


def _name(raw):
    return PurePosixPath(unquote(urlsplit(str(raw)).path).replace("\\", "/")).name


def _safe(path):
    if (not isinstance(path, str) or not path or "\x00" in path or "\\" in path
            or PureWindowsPath(path).drive or ":" in path or path.startswith("/")
            or any(piece.startswith(".") or not piece for piece in path.split("/"))):
        raise ValueError("AAF relink must be a visible project-relative path")
    return path


def _clock(rate):
    value = Fraction(str(rate))
    if value <= 0:
        raise ValueError("AAF edit rates must be positive")
    return value


def _nearest(value):
    return floor(value + Fraction(1, 2))


def load(path: Path, *, rate=None, relink=None):
    """Return a version-1 plan and a list of location-specific conform losses."""
    try:
        import aaf2
    except ImportError as exc:
        raise ImportError("AAF import requires pyaaf2") from exc
    path = Path(path)
    relink = {} if relink is None else relink
    if not isinstance(relink, dict) or any(not isinstance(k, str) for k in relink):
        raise ValueError("Expected a map of AAF names to media paths")
    for target in relink.values():
        _safe(target)
    with path.open("rb") as stream:
        if stream.read(8) != bytes.fromhex("d0cf11e0a1b11ae1"):
            raise ValueError("Expected a binary AAF compound file")
    try:
        with aaf2.open(str(path), "r") as handle:
            return _composition(handle, rate, relink)
    except (ValueError, OSError, ImportError):
        raise
    except Exception as exc:
        raise ValueError(f"Unreadable or unsupported AAF timeline ({type(exc).__name__}): {exc}") from exc


def _composition(handle, rate, relink):
    from aaf2 import components as C, mobs, mobslots
    losses = []
    def loss(location, feature, reason, **details):
        losses.append(dict(location=location, feature=feature, reason=reason, **details))

    candidates = list(handle.content.toplevel()) or list(handle.content.compositionmobs())
    if len(candidates) != 1:
        raise ValueError(f"Expected one unambiguous top-level AAF composition, found {len(candidates)}")
    mob = candidates[0]
    slots = list(mob.slots)
    picture = [s for s in slots if isinstance(s, mobslots.TimelineMobSlot) and s.media_kind == "Picture"]
    tc = [s for s in slots if isinstance(s, mobslots.TimelineMobSlot) and s.media_kind == "Timecode"]
    if rate is None and not (picture or tc):
        loss("composition", "editRate", "Audio-only timeline has no picture or timecode clock, using 24 fps")
    fps = _clock(rate if rate is not None else (picture or tc)[0].edit_rate if picture or tc else 24)
    if not 1 <= fps <= 240:
        raise ValueError("AAF project frame rate outside 1..240")
    plan = dict(version=1, fps=str(fps), frames=0, layers=[], audio=[], assets={})
    embedded = {str(item.mob_id) for item in handle.content.essencedata}
    asset_ids = {}
    if mob.name:
        loss("composition", "name", "Composition title is outside the project schema", value=mob.name)
    for key, value in mob.comments.items():
        loss("composition", "comment", "User metadata omitted", name=str(key), value=str(value))

    def source(c, where, kind, clock):
        """Follow master-to-file SourceClip links, stopping before tape metadata."""
        node = c
        names, filenames, visited = [], [], set()
        position = Fraction()
        source_clock = clock
        for _ in range(32):
            target = node.mob
            if target is None:
                loss(where, "source", "Unresolved source mob, needs relink", mob=str(node.mob_id))
                position += (node.start or 0) / source_clock
                break
            key = (str(target.mob_id), node.slot_id)
            if key in visited:
                raise ValueError(f"AAF source reference cycle at {where}")
            visited.add(key)
            if target.name:
                names.append(target.name)
            slot = node.slot
            source_clock = _clock(slot.edit_rate)
            position += ((node.start or 0) + slot.origin) / source_clock
            if isinstance(target, mobs.SourceMob):
                if key[0] in embedded:
                    loss(where, "embedded_essence", "Embedded stream requires external relink", mob=key[0])
                desc = target.descriptor
                if desc is None:
                    loss(where, "descriptor", "Missing file descriptor")
                    break
                for loc in desc.locator or []:
                    ref = loc.getvalue("URLString") or loc.getvalue("Name")
                    if ref and _name(ref):
                        filenames.append(_name(ref))
                        loss(where, "locator", "Only the basename retained for local relinking",
                             name=filenames[-1])
                    else:
                        loss(where, "locator", "Unreadable external reference")
                if kind == "Picture":
                    for d in desc.getvalue("FileDescriptors") or [desc]:
                        w = d.getvalue("DisplayWidth") or d.getvalue("StoredWidth")
                        h = d.getvalue("DisplayHeight") or d.getvalue("StoredHeight")
                        if w and h:
                            if not (2 <= w <= 8192 and 2 <= h <= 8192) or w % 2 or h % 2:
                                loss(where, "raster", "Unsupported AAF raster", width=w, height=h)
                            elif "width" not in plan:
                                plan.update(width=w, height=h)
                            elif (w,h) != (plan["width"],plan["height"]):
                                loss(where, "raster", "Conformed to first usable picture size", width=w, height=h)
                            break
                break
            if not isinstance(slot.segment, C.SourceClip) or not slot.segment.mob:
                if not isinstance(slot.segment, (C.SourceClip, C.Filler)):
                    loss(where, "source_chain", "Nonlinear chain requires a flattened relink",
                         component=type(slot.segment).__name__)
                break
            node = slot.segment
        else:
            raise ValueError(f"AAF source chain exceeds 32 links at {where}")
        aliases = names + filenames + [_name(n) for n in names] + [str(c.mob_id)]
        dest = next((relink[k] for k in aliases if k in relink), None)
        if dest is None:
            options = media.VIDEO | (media.IMAGE if kind == "Picture" else media.AUDIO)
            dest = next((n for n in filenames + [_name(n) for n in names]
                         if Path(n).suffix.lower() in options and not n.startswith(".")), None)
            if dest is None:
                dest = f"offline-{len(asset_ids)+1}" + (".mov" if kind == "Picture" else ".wav")
                loss(where, "media", "No usable filename, supply relink", names=names, placeholder=dest)
        dest = _safe(dest)
        uid = asset_ids.setdefault(dest, f"aaf{len(asset_ids)+1}")
        plan["assets"][uid] = dest
        return uid, position, source_clock, names[0] if names else dest

    def quant(t, clock, where, field):
        n = _nearest(t*clock)
        if n != t*clock:
            loss(where, field, "Rounded to nearest edit unit", original=str(t*clock), value=n)
        return n

    def element(component, kind, clock, loc, start, stop, skipped):
        if isinstance(component, C.Filler):
            return
        if isinstance(component, C.OperationGroup):
            name = component.operation.name
            loss(loc, "operation", "Effect bypassed", name=name)
            for i, param in enumerate(component.parameters):
                loss(f"{loc}/parameter[{i}]", "parameter", "Effect parameter omitted", name=str(param.auid))
            inputs = list(component.segments)
            if len(inputs) != 1 or inputs[0].length != component.length:
                for i, item in enumerate(inputs):
                    loss(f"{loc}/input[{i}]", type(item).__name__, "Cannot flatten a composite or timewarp")
                return
            component = inputs[0]
        if not isinstance(component, C.SourceClip):
            loss(loc, type(component).__name__, "Unsupported component retained as a gap",
                 start=str(start), end=str(stop))
            return
        for key in component.keys():
            if key not in {"StartTime","Length","SourceID","SourceMobSlotID","DataDefinition"}:
                loss(loc, key, "SourceClip property omitted")
        uid, position, source_clock, name = source(component, loc, kind, clock)
        pos = position + skipped
        if pos < 0:
            raise ValueError(f"Negative AAF source in-point at {loc}")
        if kind == "Picture":
            first = quant(start, fps, loc, "start")
            end = quant(stop, fps, loc, "end")
            if end <= first:
                loss(loc, "duration", "Picture span rounds to zero frames")
                return
            clip = dict(id=f"v{len(plan['layers'])+1}", source=uid, start=first, duration=end-first,
                        xmp={"xmpDM:shotName":name})
            clip["in"] = quant(pos, source_clock, loc, "source_in")
            plan["layers"].append(clip)
        else:
            first, end = floor(start*fps), ceil(stop*fps)
            a = quant(start, audio.RATE, loc, "start_sample")
            b = quant(stop, audio.RATE, loc, "end_sample")
            if b <= a:
                loss(loc, "duration", "Audio span rounds to zero samples")
                return
            clip = dict(id=f"a{len(plan['audio'])+1}", source=uid, start=first, duration=end-first,
                        start_samples=a-audio._at(first,fps), end_samples=b-audio._at(end,fps),
                        in_samples=quant(pos,audio.RATE,loc,"source_sample"))
            plan["audio"].append(clip)
        plan["frames"] = max(plan["frames"], end)

    for slot in slots:
        loc = f"slot[{slot.slot_id}]"
        kind = slot.media_kind
        if not isinstance(slot, mobslots.TimelineMobSlot) or kind not in ("Picture","Sound","Timecode"):
            loss(loc, type(slot).__name__, "Unsupported slot", kind=kind)
            if isinstance(slot.segment,C.Sequence):
                for i, item in enumerate(slot.segment.components):
                    loss(f"{loc}/component[{i}]", type(item).__name__, "Omitted with slot")
            continue
        clock = _clock(slot.edit_rate)
        if slot.name:
            loss(loc, "track_name", "Track naming omitted", name=slot.name)
        if slot.origin:
            loss(loc, "origin", "Slot origin ignored, retained source ordering", origin=slot.origin)
        segment = slot.segment
        if kind == "Timecode":
            if isinstance(segment,C.Sequence) and len(segment.components)==1:
                segment = segment.components[0]
            if isinstance(segment, C.Timecode) and clock == fps and "timecode" not in plan:
                try:
                    plan["timecode"] = timecode.format_tc(segment.start, fps, bool(segment.drop))
                    continue
                except ValueError as exc:
                    loss(loc, "timecode", str(exc))
                    continue
            loss(loc, "timecode", "Extra, mixed-rate or discontinuous timecode omitted")
            continue
        if kind == "Picture" and clock != fps:
            loss(loc, "rate", "Conformed picture edit clock", original=str(clock), target=str(fps))
        entries = list(segment.positions()) if isinstance(segment,C.Sequence) else [(0,0,segment)]
        span = slot.length / clock
        plan["frames"] = max(plan["frames"], ceil(span*fps) if kind=="Sound" else _nearest(span*fps))
        for i, pos, item in entries:
            where = f"{loc}/component[{i}]"
            if isinstance(item, C.Transition):
                if (i == 0 or i+1 == len(entries) or not 0 <= item.cutpoint <= item.length or
                    any(isinstance(entries[j][2],C.Transition) for j in (i-1,i+1))):
                    raise ValueError(f"Invalid AAF transition at {where}")
                group = item.getvalue("OperationGroup")
                loss(where, "transition", "Replaced overlap with a cut at its cut point",
                     duration=item.length, cutpoint=item.cutpoint, rate=str(clock),
                     name=group.operation.name if group else None)
                if group:
                    for j, param in enumerate(group.parameters):
                        loss(f"{where}/parameter[{j}]", "parameter", "Transition parameter omitted",
                             name=str(param.auid))
                continue
            prev = entries[i-1][2] if i else None
            nxt = entries[i+1][2] if i+1<len(entries) else None
            head = prev.cutpoint if isinstance(prev,C.Transition) else 0
            tail = nxt.length-nxt.cutpoint if isinstance(nxt,C.Transition) else 0
            if pos < 0 or item.length < head+tail:
                raise ValueError(f"Invalid AAF component extent at {where}")
            if item.length == head+tail:
                loss(where, "duration", "No visible interval after conforming transitions")
                continue
            element(item, kind, clock, where, (pos+head)/clock, (pos+item.length-tail)/clock, head/clock)
    if not plan["layers"] and not plan["audio"]:
        raise ValueError("AAF contains no supported picture or sound source edits")
    if "width" not in plan:
        plan.update(width=1920,height=1080)
        loss("composition", "raster", "No usable image descriptor, defaulted to 1920x1080")
    return plan, losses
