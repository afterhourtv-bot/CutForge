"""Frame-addressed picture transitions on straight, working-space layers.

All windows use [start, end). For two-shot blends the first and last wholly
unmixed frames are immediately outside the window. Dips spend one frame on
the requested color and sample only the media that is visible on each side.
"""
from copy import deepcopy
from fractions import Fraction

import numpy as np

from . import media, motion, timecode
from .ocio_engine import GRAPHICS
from .trust import Failure

_PAIRS = ('cross_dissolve', 'dip_black', 'dip_white', 'wipe', 'smooth_cut')
_FADES = ('fade_in', 'fade_out')


def _invalid(message, **context):
    raise Failure('INVALID_TRANSITION', 'transition', message, **context)


def _spec(op, fps):
    if not isinstance(op, dict) or op.get('op', 'transition') != 'transition':
        _invalid('Expected a transition object')
    kind = op.get('type', 'cross_dissolve')
    if kind not in _PAIRS + _FADES:
        _invalid('Unknown picture transition', type=kind)
    fade = kind in _FADES
    keys = ('id',) if fade else ('left', 'right')
    fields = {'op', 'type', 'duration', 'alignment', *keys}
    if kind == 'wipe':
        fields.add('direction')
    if op.keys() - fields:
        _invalid('Unsupported transition fields', fields=sorted(op.keys() - fields))
    if any(not isinstance(op.get(k), str) or not op[k].strip() for k in keys):
        _invalid('Expected clip IDs in ' + ', '.join(keys))
    duration = op.get('duration')
    if isinstance(duration, str):
        try:
            duration = timecode.parse(duration, fps)
        except ValueError as exc:
            raise Failure('INVALID_TIMECODE', 'transition', exc) from exc
    if type(duration) is not int or not 1 <= duration <= 10_000_000:
        _invalid('Expected positive integer duration in frames')
    edge = {'fade_in': 'start', 'fade_out': 'end'}.get(kind, 'center')
    alignment = op.get('alignment', edge)
    if alignment not in ('start', 'center', 'end') or (fade and alignment != edge):
        _invalid(f'Expected {edge} alignment' if fade else 'Expected start, center or end alignment')
    item = dict(type=kind, duration=duration, alignment=alignment, **{k: op[k] for k in keys})
    if kind == 'wipe':
        item['direction'] = op.get('direction', 'right')
        if item['direction'] not in ('left', 'right', 'up', 'down'):
            _invalid('Expected wipe direction left, right, up or down')
    return item


def _ids(item):
    return (item['id'],) if 'id' in item else (item['left'], item['right'])


def report(op, table, fps, clips=None, previous=()):
    """Use preflight's rational source handles. A null handle is unbounded."""
    from .preflight import transition_handles

    item = _spec(op, fps)
    ids = _ids(item)
    for name in ids:
        if name not in table or (clips is not None and name not in clips):
            _invalid('Expected a top-level picture clip', clip=name)
    if clips is not None:
        track = clips[ids[0]].get('track', 'V1')
        if any(c.get('track', 'V1') != track for c in (clips[k] for k in ids)):
            _invalid('Transition clips must be on the same video track')
        if any('adjustment' in clips[k] for k in ids):
            _invalid('Adjustment layers have no independent picture')
        if len({clips[k].get('blend', 'normal') for k in ids}) > 1:
            _invalid('Pair transitions require matching layer blend modes')
        item['track'] = track
    d = item['duration']
    if 'id' in item:
        shot = table[item['id']]
        start = shot['start'] + (0 if item['type'] == 'fade_in' else shot['duration'] - d)
        item.update(start=start, end=start+d, available_head=shot['head'], available_tail=shot['tail'],
                    required_head=0, required_tail=0, valid=shot['in_bounds'] and d <= shot['duration'])
    else:
        try:
            item.update(transition_handles(item, table, fps))
        except (TypeError, ValueError) as exc:
            _invalid(str(exc))
        start = item['cut'] - item['before']
        item.update(start=start, end=start+d)
        if item['type'] in ('dip_black', 'dip_white'):
            a, b = (table[k] for k in ids)
            pivot = start + d//2
            head = max(0, item['cut'] - pivot - 1)
            tail = max(0, pivot - item['cut'])
            valid = (a['in_bounds'] and b['in_bounds'] and item['before'] <= a['duration']
                     and item['after'] <= b['duration'] and (b['head'] is None or head <= b['head'])
                     and (a['tail'] is None or tail <= a['tail']))
            item.update(required_right_head=head, required_left_tail=tail, valid=valid)
    for other in previous:
        if (set(ids).intersection(_ids(other)) and other['start'] < item['end']
                and item['start'] < other['end']):
            _invalid('Transition windows overlap on the same clip', clips=list(ids))
    return item


def picture_handles(project, ids, *, root=None, tl=None):
    """Probe only referenced timelines or media. Never decode a video frame."""
    from .preflight import handles, _picture

    fps = Fraction(str(project['fps']))
    cache, table = {}, {}
    for c in project.get('layers', []):
        name = c['id']
        if name not in ids:
            continue
        count, rate = None, fps
        if 'source' in c:
            src = c['source']
            if tl is not None:
                reader = tl.sources[src]
                count, rate = reader.frames, reader.fps
            elif root is not None:
                if src not in cache:
                    if src not in project['assets']:
                        raise Failure('MISSING_ASSET', 'transition', 'Unknown picture source', clip=name)
                    cache[src] = _picture(media.local(root, project['assets'][src]), fps)
                count, rate = cache[src]
        elif isinstance(c.get('comp'), dict):
            count = c['comp']['frames']
        elif 'comp' in c and tl is not None:
            count = getattr(tl, 'comp_frames', {}).get(name)
        table[name] = handles(c, count, rate, fps)
    return table


def check(project, *, root=None, tl=None):
    items = project.get('transitions', [])
    if not isinstance(items, list):
        _invalid('Expected an array of picture transitions')
    if not items:
        return []
    fps = project['fps']
    specs = [_spec(op, fps) for op in items]
    clips = {c['id']: c for c in project['layers']}
    ids = {name for item in specs for name in _ids(item)}
    table = picture_handles(project, ids, root=root, tl=tl)
    reports = []
    for item in specs:
        result = report(item, table, fps, clips, reports)
        if not result['valid']:
            raise Failure('INSUFFICIENT_HANDLES', 'transition',
                          'Transition exceeds available media or visible duration', **result)
        reports.append(result)
    return reports


def apply(project, op, root=None):
    plan = deepcopy(project)
    if not isinstance(plan.setdefault('transitions', []), list):
        _invalid('Expected an array of picture transitions')
    plan['transitions'].append(_spec(op, plan['fps']))
    check(plan, root=root)
    return plan


def validate(tl):
    reports = check(tl.p, tl=tl)
    tl._transitions = reports
    tl._transition_clips = {c['id']: c for c in tl.p['layers']} if reports else {}
    return reports


def _sample(tl, uid, t):
    """Expose a validated handle without changing the source or keyframe clock."""
    c = tl._transition_clips[uid]
    local = t - c.get('start', 0)
    if 0 <= local < c['duration']:
        return tl.composite([c], t, False)
    extended = dict(c, start=t, duration=1, offset=c.get('offset', 0)+local)
    if 'text' in c:
        tl.cached[id(extended)] = tl.cached[id(c)]
    try:
        return tl.composite([extended], t, False)
    finally:
        if 'text' in c:
            del tl.cached[id(extended)]


def _premultiply(rgba):
    rgba[..., :3] *= rgba[..., 3:]
    return rgba


def _mix(tl, tr, t):
    i, n, kind = t-tr['start'], tr['duration'], tr['type']
    if kind in _FADES:
        frame = _sample(tl, tr['id'], t)
        frame[..., 3] *= (i if kind == 'fade_in' else n-i-1)/n
        return frame
    if kind in ('dip_black', 'dip_white'):
        center = n//2
        color = np.full(3, float(kind == 'dip_white'), np.float32)
        fill = np.empty((tl.h, tl.w, 4), np.float32)
        fill[:] = (*tl.management.input(color, GRAPHICS), 1)
        if i == center:
            return fill
        left = i < center
        u = (center-i)/(center+1) if left else (i-center)/(n-center)
        clip = _sample(tl, tr['left'] if left else tr['right'], t)
        result = fill*(1-u) + _premultiply(clip)*u
    else:
        a = _premultiply(_sample(tl, tr['left'], t))
        b = _premultiply(_sample(tl, tr['right'], t))
        u = np.float32((i+1)/(n+1))
        if kind == 'smooth_cut':
            result = motion.interpolate(a, b, u)
        else:
            if kind == 'wipe':
                direction = tr['direction']
                vertical = direction in ('up', 'down')
                length = tl.h if vertical else tl.w
                # Fractional coverage avoids integer rounding on the advancing edge.
                mask = np.clip(length*u-np.arange(length, dtype=np.float32), 0, 1)
                if direction in ('up', 'left'):
                    mask = mask[::-1]
                u = mask[:, None, None] if vertical else mask[None, :, None]
            result = (1-u)*a + u*b
    result[..., :3] /= np.maximum(result[..., 3:], 1e-7)
    return result


def layers(tl, t):
    """Replace the active clip in place so unrelated overlays keep their order."""
    stack = tl.p['layers']
    active = {}
    for tr in tl._transitions:
        if tr['start'] <= t < tr['end']:
            key = tr['id'] if 'id' in tr else tr['left'] if t < tr['cut'] else tr['right']
            try:
                active[key] = dict(id=key, _transition=_mix(tl, tr, t), start=t, duration=1,
                                   blend=tl._transition_clips[key].get('blend', 'normal'))
            except Exception as exc:
                raise Failure('TRANSITION_RENDER', 'transition', exc, frame=t, clips=list(_ids(tr))) from exc
    return [active.get(c['id'], c) for c in stack] if active else stack
