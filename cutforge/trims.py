"""Pure edge edits. Timeline ranges and the playhead out-point are exclusive.

Positive deltas move an edit later. A slip translates the source window in
source frames without moving the clip's effects. A ripple moves subsequent
clips on the selected track, preserving other tracks and timeline markers.
"""
from copy import deepcopy
from fractions import Fraction

from . import audio, edit, media, metadata, timecode, transitions
from .tracks import track
from .trust import Failure

_ARGS = {
    'roll': {'left', 'right', 'delta'},
    'slip': {'id', 'delta'},
    'slide': {'id', 'delta'},
    'ripple': {'id', 'delta', 'edge'},
    'extend_to_playhead': {'id', 'edge', 'at'},
}


def _audio_edit(c, start, duration, head, slip, fps):
    """Keep the requested source sample exact after moving between frame phases."""
    old_start, old_in = c.get('start', 0), c.get('in', 0)
    _, _, source = audio.sample_span(c, fps)
    source += audio._at(old_start+head, fps) - audio._at(old_start, fps)
    source += audio._at(old_in+slip, fps) - audio._at(old_in, fps)
    if source < 0:
        raise ValueError('Audio edit exceeds the source head')
    # Keep automation in its original coordinate system. When extending
    # beyond the old origin, shift the origin and its keys together.
    offset = c.get('envelope_offset', 0) + head
    extra = max(0, -offset)
    offset = max(0, offset)
    if extra:
        for key in c.get('gain_keys', []):
            key[0] += extra
        for key in ('fade_in_anchor', 'fade_out_anchor'):
            if key in c:
                c[key][0] += extra
    envelope = max(c.get('envelope_duration', c['duration'])+extra, offset+duration)
    if offset or 'envelope_offset' in c:
        c['envelope_offset'] = offset
    if envelope != duration or 'envelope_duration' in c:
        c['envelope_duration'] = envelope
    c.update(start=start, duration=duration)
    c['in'] = max(offset, old_in+head+slip)
    correction = source - audio.sample_span(c, fps)[2]
    if correction:
        c['in_samples'] = c.get('in_samples', 0)+correction


def _slip_source(c, delta, project, root):
    point = c.get('in', 0)+delta
    if point >= 0:
        c['in'] = point
        return
    # A split may represent source frame 20 as in=0, offset=20. Rebase
    # whole periods of the rational clock only when no animation would move.
    tick = 'hold' if 'hold' in c else 'offset'
    if root is None or not c.get(tick, 0) or not c.get('speed', 1):
        raise ValueError('Slip exceeds the source head')
    if (any(c.get(k) for k in ('speed_ramp', 'effects', 'group', 'mask'))
            or any(isinstance(c.get(k), list) for k in ('x', 'y', 'rotation', 'scale', 'opacity'))):
        raise Failure('UNREPRESENTABLE_SLIP', 'slip',
                      'Negative source origin cannot be rebased without moving animation', clip=c['id'])
    rate = timecode.source_rate(project, c['source'], root)
    step = Fraction(str(c.get('speed', 1)))*Fraction(str(rate))/Fraction(str(project['fps']))
    cycles = -(point // abs(step.numerator))
    if step < 0:
        cycles = -cycles
    c['in'] = point+cycles*step.numerator
    c[tick] -= cycles*step.denominator


def _picture_edit(c, start, duration, head, slip, project, root):
    if slip:
        if 'source' in c:
            _slip_source(c, slip, project, root)
        elif 'comp' in c:
            key = 'hold' if 'hold' in c else 'offset'
            c[key] = c.get(key, 0)+slip
            if c[key] < 0:
                raise ValueError('Slip exceeds the compound clip head')
        else:
            raise ValueError('Slip requires a source or compound clip')
    if head and 'hold' not in c:
        offset = c.get('offset', 0)+head
        if 'comp' in c and offset < 0:
            raise ValueError('Trim exceeds the compound clip head')
        # A signed offset preserves subframe position and ramp integration.
        # Generated graphics without a source clock can begin at tick zero.
        c['offset'] = offset if 'source' in c else max(0, offset)
    if 'xmp' in c:
        metadata.trim(c['xmp'], head, duration)
    c.update(start=start, duration=duration)


def _apply(p, op, root):
    name = op['op']
    if name not in _ARGS or set(op) != _ARGS[name] | {'op'}:
        raise Failure('INVALID_OPERATION', name, 'Unexpected or missing trim fields',
                      expected=sorted(_ARGS.get(name, ())))
    if 'edge' in op and op['edge'] not in ('in', 'out'):
        raise Failure('INVALID_OPERATION', name, 'Expected edge in or out')
    delta = op.get('delta')
    if 'delta' in op and (type(delta) is not int or not 0 < abs(delta) <= 2**31):
        raise Failure('INVALID_OPERATION', name, 'Expected a nonzero signed frame delta')
    fps = Fraction(str(p['fps']))
    index = edit._index(p)

    def get(key):
        uid = op[key]
        if not isinstance(uid, str) or uid not in index:
            raise Failure('UNKNOWN_CLIP', name, 'No clip with this ID', clip=uid)
        field, pos = index[uid]
        return field, p[field][pos]

    field, c = get('left' if name == 'roll' else 'id')
    kind = 'video' if field == 'layers' else 'audio'
    lane = [x for x in p[field] if track(x, kind) == track(c, kind)]
    a, b = edit._span(c)
    changed = set()

    def change(clip, start, end, *, head=0, slip=0):
        if not 0 <= start < end <= 10_000_000:
            raise Failure('OUT_OF_RANGE', name, 'Trim would remove or displace a clip',
                          clip=clip['id'], start=start, end=end)
        try:
            if kind == 'video':
                _picture_edit(clip, start, end-start, head, slip, p, root)
            else:
                _audio_edit(clip, start, end-start, head, slip, fps)
        except Failure:
            raise
        except ValueError as exc:
            raise Failure('INSUFFICIENT_HANDLES', name, exc, clip=clip['id']) from exc
        changed.add(clip['id'])

    if name == 'slip':
        change(c, a, b, slip=delta)
    elif name == 'roll':
        other, right = get('right')
        first, end = edit._span(right)
        if other != field or track(c, kind) != track(right, kind) or first != b:
            raise Failure('NOT_ADJACENT', name, 'Roll requires one cut on one track')
        change(c, a, b+delta)
        change(right, b+delta, end, head=delta)
    elif name == 'slide':
        left = [x for x in lane if edit._span(x)[1] == a]
        right = [x for x in lane if edit._span(x)[0] == b]
        if len(left) != 1 or len(right) != 1:
            raise Failure('NOT_ADJACENT', name, 'Slide requires exactly one touching clip on either side')
        change(left[0], edit._span(left[0])[0], a+delta)
        change(c, a+delta, b+delta)
        change(right[0], b+delta, edit._span(right[0])[1], head=delta)
    elif name == 'ripple':
        head = delta if op['edge'] == 'in' else 0
        shift = -delta if op['edge'] == 'in' else delta
        change(c, a, b+shift, head=head)
        for other in lane:
            first, last = edit._span(other)
            if other is not c and first >= b:
                change(other, first+shift, last+shift)
        # A shorter track must never truncate unrelated audio, video or notes.
        ends = [edit._span(x)[1] for key in ('layers', 'audio') for x in p.get(key, [])]
        ends.extend(m['at']+m.get('duration', 1) for m in p.get('markers', []))
        p['frames'] = max(p['frames']+shift, max(ends))
    else:
        at = op['at']
        if isinstance(at, str):
            try:
                at = timecode.parse(at, fps)
            except ValueError as exc:
                raise Failure('INVALID_TIMECODE', name, exc) from exc
        if type(at) is not int or at < 0:
            raise Failure('OUT_OF_RANGE', name, 'Expected a timecode or nonnegative playhead frame')
        start, end = (at, b) if op['edge'] == 'in' else (a, at)
        for other in lane:
            first, last = edit._span(other)
            if other is not c and ((first < a and start < min(a, last)) or
                                   (last > b and end > max(b, first))):
                raise Failure('TRIM_COLLISION', name, 'Extension would overwrite another clip; use roll',
                              clip=other['id'])
        change(c, start, end, head=start-a)
        p['frames'] = max(p['frames'], end)
    if p['frames'] > 10_000_000:
        raise Failure('OUT_OF_RANGE', name, 'Trim exceeds the maximum project duration')
    edit._index(p)
    if kind == 'video':
        for uid, h in transitions.picture_handles(p, changed, root=root).items():
            if not h['in_bounds']:
                raise Failure('INSUFFICIENT_HANDLES', name, 'Trim exceeds the picture source', clip=uid, **h)
    elif root is not None:
        clips = [x for x in p['audio'] if x['id'] in changed]
        assets = {x['source']: media.local(root, p['assets'][x['source']]) for x in clips}
        audio.validate_audio(clips, assets, fps, p['frames'], {})
        limits = {k: audio._available(path) for k, path in assets.items()}
        for x in clips:
            pos, stop, first = audio.sample_span(x, fps)
            lo, hi = limits[x['source']]
            if first < lo or first+stop-pos > hi:
                raise Failure('INSUFFICIENT_HANDLES', name, 'Trim exceeds the audio source', clip=x['id'])
    if p.get('transitions'):
        transitions.check(p, root=root)
    return p


def apply(project, op, root=None):
    """Return a new plan or fail atomically, including handle checks at existing cuts."""
    name = op.get('op', 'trim') if isinstance(op, dict) else 'trim'
    try:
        return _apply(deepcopy(project), op, root)
    except Failure as exc:
        if exc.detail['operation'] == name:
            raise
        raise Failure(exc.detail['code'], name, exc, cause=exc.detail) from exc
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
        raise Failure('INVALID_TRIM', name, exc) from exc
