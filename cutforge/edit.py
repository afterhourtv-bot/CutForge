"""Pure, frame-addressed cuts. Media access and renderer validation live elsewhere."""
from copy import deepcopy


# Required/optional arguments. Reject typos rather than applying a partial command.
_FIELDS = {
    "split": ("id at right_id", ""),
    "trim": ("id start duration", ""),
    "move": ("id start", ""),
    "remove": ("id", ""),
    "add": ("track clip", "index"),
    "set": ("id values", ""),
    "duplicate": ("id new_id", "start"),
    "ripple_delete": ("start duration", ""),
    "insert_gap": ("start duration", ""),
    "freeze": ("id at duration", ""),
    "replace_frame": ("at source", "id in"),
}
_TRACKS = ("layers", "audio")


def _number(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a nonempty string ID")
    return value


def _span(clip):
    start = _number(clip.get("start", 0), "start")
    return start, start + _number(clip.get("duration"), "duration", 1)


def _index(project):
    maximum = _number(project.get("frames"), "frames", 1)
    ids = {}
    for track in _TRACKS:
        clips = project.get(track, [])
        if not isinstance(clips, list):
            raise ValueError(f"{track} must be a list")
        for i, clip in enumerate(clips):
            if not isinstance(clip, dict):
                raise ValueError(f"{track}[{i}] must be a clip object")
            uid = _name(clip.get("id"))
            if uid in ids:
                raise ValueError(f"ID already exists: {uid}")
            ids[uid] = (track, i)
            if _span(clip)[1] > maximum:
                raise ValueError(f"Clip {uid} exceeds project bounds")
            for field in ("in", "offset", "hold", "envelope_offset"):
                if field in clip:
                    _number(clip[field], field, -2**31 if track=="layers" and "source" in clip and field in ("offset","hold") else 0)
    return ids


def _unique(stem, taken):
    uid, n = stem, 2
    while uid in taken:
        uid = f"{stem}_{n}"
        n += 1
    taken.add(uid)
    return uid


def _slice(clip, track, left, right, uid=None):
    """Select [left, right) without rebasing keyframes or rounding source time."""
    a, b = _span(clip)
    if not a <= left < right <= b:
        raise ValueError(f"Select a nonempty range inside {clip['id']} [{a}, {b})")
    piece = deepcopy(clip)
    shift = left - a
    piece.update(id=uid or clip["id"], start=left, duration=right-left)
    if track == "layers":
        if "xmp" in piece:
            from .metadata import trim
            trim(piece["xmp"],shift,right-left)
        if shift:
            piece["offset"] = clip.get("offset", 0) + shift
    else:
        if shift:
            piece["in"] = clip.get("in", 0) + shift
        # Even with no fades, the origin preserves sub-frame audio rounding at 29.97.
        if "start_samples" in clip:
            piece.setdefault("envelope_start_samples", clip["start_samples"])
        for side, edge, disp in (("fade_in", a, "start_samples"), ("fade_out", b, "end_samples")):
            if side + "_samples" in clip:
                origin = a - clip.get("envelope_offset", 0)
                piece.setdefault(side + "_anchor", [edge-origin, clip.get(disp, 0)])
        if shift:
            piece.pop("start_samples", None)
        if right < b:
            piece.pop("end_samples", None)
        piece["envelope_duration"] = clip.get("envelope_duration", b-a)
        piece["envelope_offset"] = clip.get("envelope_offset", 0) + shift
    return piece


def _ripple(project, cmd, taken):
    cut, duration = cmd["start"], cmd["duration"]
    deleting = cmd["op"] == "ripple_delete"
    resume = cut + duration if deleting else cut
    shift = -duration if deleting else duration
    if resume > project["frames"] or project["frames"] + shift < 1:
        raise ValueError("Ripple range outside project or would remove the entire timeline")
    for track in _TRACKS:
        if track not in project:
            continue
        edited = []
        for clip in project[track]:
            a, b = _span(clip)
            if b <= cut:
                edited.append(clip)
            elif a >= resume:
                clip["start"] = a + shift
                edited.append(clip)
            else:
                if a < cut:
                    edited.append(_slice(clip, track, a, cut))
                if b > resume:
                    uid = clip["id"]
                    if a < cut:
                        uid = _unique(uid + "_part2", taken)
                    tail = _slice(clip, track, resume, b, uid)
                    tail["start"] += shift
                    edited.append(tail)
        project[track] = edited
    project["frames"] += shift


def _freeze(clip, cmd, taken):
    a, b = _span(clip)
    at = cmd["at"]
    end = at + cmd["duration"]
    if not a <= at < end <= b:
        raise ValueError("Freeze range must fit within the selected layer")
    pieces = []
    uid = clip["id"]
    if a < at:
        pieces.append(_slice(clip, "layers", a, at))
        uid = _unique(uid + "_hold", taken)
    still = _slice(clip, "layers", at, end, uid)
    still["hold"] = clip.get("hold", clip.get("offset", 0) + at - a)
    pieces.append(still)
    if end < b:
        resume = _unique(clip["id"] + "_resume", taken)
        pieces.append(_slice(clip, "layers", end, b, resume))
    return pieces


def _command(project, cmd, ids):
    if not isinstance(cmd, dict) or not isinstance(cmd.get("op"), str) or cmd["op"] not in _FIELDS:
        raise ValueError("Unknown edit operation")
    op = cmd["op"]
    required, optional = (set(s.split()) for s in _FIELDS[op])
    missing = required - cmd.keys()
    extra = cmd.keys() - required - optional - {"op"}
    if missing or extra:
        raise ValueError(f"{op} missing {sorted(missing)}, unsupported {sorted(map(str, extra))}")
    for key in ("start", "at", "duration", "index", "in"):
        if key in cmd:
            _number(cmd[key], key, 1 if key == "duration" else 0)
    for key in ("id", "right_id", "new_id", "source"):
        if key in cmd:
            _name(cmd[key])

    if op in ("ripple_delete", "insert_gap"):
        return _ripple(project, cmd, set(ids))
    if op == "replace_frame":
        if cmd["source"] not in project.get("assets", {}):
            raise ValueError("Unknown replacement asset")
        uid = cmd.get("id") or _unique(f"replacement_{cmd['at']}", set(ids))
        project.setdefault("layers", []).append({
            "id": uid, "source": cmd["source"], "start": cmd["at"],
            "duration": 1, "in": cmd.get("in", 0),
        })
        return
    if op == "add":
        if cmd["track"] not in _TRACKS or not isinstance(cmd["clip"], dict):
            raise ValueError("add requires track 'layers' or 'audio' and a clip object")
        clips = project.setdefault(cmd["track"], [])
        index = cmd.get("index", len(clips))
        if index > len(clips):
            raise ValueError("Index exceeds track length")
        clips.insert(index, deepcopy(cmd["clip"]))
        return

    uid = cmd["id"]
    if uid not in ids:
        raise ValueError(f"No clip with ID {uid}")
    track, index = ids[uid]
    clips = project[track]
    clip = clips[index]
    if op == "split":
        a, b = _span(clip)
        clips[index:index+1] = [
            _slice(clip, track, a, cmd["at"]),
            _slice(clip, track, cmd["at"], b, cmd["right_id"]),
        ]
    elif op == "trim":
        clips[index] = _slice(clip, track, cmd["start"], cmd["start"]+cmd["duration"])
    elif op == "move":
        clip["start"] = cmd["start"]
    elif op == "remove":
        clips.pop(index)
    elif op == "duplicate":
        copy = deepcopy(clip)
        copy["id"] = cmd["new_id"]
        if "start" in cmd:
            copy["start"] = cmd["start"]
        clips.insert(index+1, copy)
    elif op == "set":
        values = cmd["values"]
        if not isinstance(values, dict) or not values or "id" in values:
            raise ValueError("set requires a nonempty values object and cannot rename an ID")
        values=deepcopy(values)
        if isinstance(values.get('effects'),dict):
            patch=values['effects']
            if track!='layers' or set(patch)-{'copy_from','order','enable','disable'}:
                raise ValueError('Invalid grade stack selection')
            source=patch.get('copy_from',uid)
            if source not in ids or ids[source][0]!='layers':
                raise ValueError('Expected source clip ID')
            nodes=deepcopy(project['layers'][ids[source][1]].get('effects',[]))
            if set(patch)-{'copy_from'}:
                mapping={n.get('name'):n for n in nodes}
                if None in mapping or len(mapping)!=len(nodes):
                    raise ValueError('Use unique node names for reordering and bypass')
                order=patch.get('order',list(mapping))
                if not isinstance(order,list) or len(order)!=len(nodes) or set(order)!=set(mapping):
                    raise ValueError('Order requires every node name exactly once')
                for key in ('enable','disable'):
                    names=patch.get(key,[])
                    if not isinstance(names,list) or set(names)-mapping.keys():
                        raise ValueError('Unknown node name in '+key)
                    for name in names:
                        mapping[name]['enabled']=key=='enable'
                nodes=[mapping[name] for name in order]
            values['effects']=nodes
        clip.update(values)
    elif op == "freeze":
        if track != "layers":
            raise ValueError("freeze applies to video layers only")
        clips[index:index+1] = _freeze(clip, cmd, set(ids))


def apply(project: dict, operations: list[dict], *, root=None) -> dict:
    """Return an independent timeline. All operation times use the current edit clock."""
    if not isinstance(project, dict) or not isinstance(operations, list):
        raise ValueError("Expected a project object and a list of operations")
    result = deepcopy(project)
    ids = _index(result)
    for i, cmd in enumerate(operations):
        try:
            if root is not None and isinstance(cmd,dict):
                cmd=_times(result,cmd,ids,root)
            _command(result, cmd, ids)
            ids = _index(result)
        except ValueError as exc:
            raise ValueError(f"operations[{i}]: {exc}") from exc
    return result


def _times(project, operation, ids, root):
    from . import timecode
    cmd=deepcopy(operation)
    for k in ('start','at','duration','in'):
        if isinstance(cmd.get(k),str):
            rate=timecode.source_rate(project,cmd.get('source'),root) if k=='in' else project['fps']
            cmd[k]=timecode.parse(cmd[k],rate)
    if cmd.get('op')=='add' and cmd.get('track') in _TRACKS and isinstance(cmd.get('clip'),dict):
        key,track,old='clip',cmd['track'],{}
    elif cmd.get('op')=='set' and isinstance(cmd.get('values'),dict) and cmd.get('id') in ids:
        track,index=ids[cmd['id']]
        key,old='values',project[track][index]
    else:
        return cmd
    proxy={'fps':project['fps'],'assets':project['assets'],track:[{**old,**cmd[key]}]}
    normalized=timecode.normalize(proxy,root=root)[track][0]
    cmd[key]={k:normalized[k] for k in cmd[key]}
    return cmd
