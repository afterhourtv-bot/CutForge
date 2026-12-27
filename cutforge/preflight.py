"""Read-only media and edit checks. Frame ranges use [start, end)."""
from __future__ import annotations

from fractions import Fraction
from functools import lru_cache
from math import ceil, floor, isfinite
from pathlib import Path
import subprocess

from PIL import ImageFont

from . import audio, media, timecode, trust
from .color import check_nodes
from .source import Source

_ERRORS = (ValueError, TypeError, KeyError, OSError, ArithmeticError, subprocess.SubprocessError,
           IndexError, AttributeError, RuntimeError)


def handles(clip, source_frames, source_fps, timeline_fps):
    """Available head and tail in timeline frames, including retime and reverse.

    A null count represents an unbounded still/hold. The renderer samples
    in + floor((offset + t) * speed * source_fps / timeline_fps). Inverting
    those inequalities avoids off-by-one errors for fractional speeds.
    """
    n = clip['duration']
    speed = clip.get('speed', 1)
    if type(speed) not in (int, float) or not -128 <= speed <= 128 or not isfinite(speed):
        raise ValueError('Unsupported clip speed, use a number in [-128,128]')
    if type(n) is not int or n < 1 or any(type(clip.get(k, 0)) is not int or
            not (-2**31 if 'source' in clip and k in ('offset','hold') else 0) <= clip.get(k, 0) <= 2**31 for k in ('in', 'offset', 'hold')):
        raise ValueError('Invalid clip duration, in, offset or hold')
    if 'speed_ramp' in clip or clip.get('retime')=='optical_flow':
        from . import ramp
        return ramp.handles(clip,source_frames,Fraction(str(source_fps))/Fraction(str(timeline_fps)))
    step = Fraction(str(speed)) * Fraction(str(source_fps)) / Fraction(str(timeline_fps))
    point, offset = clip.get('in', 0), clip.get('offset', 0)
    first = point + floor(clip.get('hold', offset) * step)
    last = point + floor(clip.get('hold', offset + n - 1) * step)
    if source_frames is None:
        first = last = 0
    head = tail = None
    if source_frames is not None and 'hold' not in clip and step:
        if step > 0:
            lo, hi = ceil(-point / step), ceil((source_frames - point) / step) - 1
        else:
            lo, hi = floor((source_frames - point) / step) + 1, floor(-point / step)
        head = max(0, offset - lo)
        tail = max(0, hi - offset - n + 1)
    return dict(start=clip.get('start', 0), duration=n, source_frames=source_frames,
                first=first, last=last, head=head, tail=tail,
                in_bounds=source_frames is None or 0 <= min(first,last) <= max(first,last) < source_frames)


def transition_handles(op, table, fps):
    """A centered odd dissolve spends the extra frame after the cut."""
    left, right = op.get('left'), op.get('right')
    if left not in table or right not in table or left == right:
        raise ValueError('Expected two distinct, available picture clips')
    a, b = table[left], table[right]
    if a['start'] + a['duration'] != b['start']:
        raise ValueError('Transition clips must meet at one cut')
    d = op.get('duration')
    if isinstance(d, str):
        d = timecode.parse(d, fps)
    align = op.get('alignment', 'center')
    if type(d) is not int or d < 1 or align not in ('start','center','end'):
        raise ValueError('Expected positive transition duration and start, center or end alignment')
    before = {'start':0, 'center':d//2, 'end':d}[align]
    after = d - before
    valid = (a['in_bounds'] and b['in_bounds'] and before <= a['duration'] and after <= b['duration']
             and (a['tail'] is None or after <= a['tail'])
             and (b['head'] is None or before <= b['head']))
    return dict(left=left, right=right, alignment=align, duration=d, cut=b['start'],
                before=before, after=after, required_right_head=before, required_left_tail=after,
                available_right_head=b['head'], available_left_tail=a['tail'], valid=valid)


def _audio_length(path):
    streams = media._probe(path, '-select_streams','a:0','-show_entries',
                           'stream=duration_ts,time_base,duration')['streams']
    if not streams:
        raise ValueError('Source has no audio stream')
    stream = streams[0]
    if 'duration_ts' in stream and 'time_base' in stream:
        duration = int(stream['duration_ts']) * Fraction(stream['time_base'])
    elif 'duration' in stream:
        duration = Fraction(stream['duration'])
    else:
        return None
    return audio._stream_offset(path) + round(audio.RATE * duration)


def _picture(path, fps):
    reader = Source(path, fps)
    try:
        return reader.frames, reader.fps
    finally:
        reader.close()


def _edit_error(exc):
    msg = str(exc).lower()
    if 'asset' in msg:
        return 'MISSING_ASSET'
    if 'no clip' in msg:
        return 'UNKNOWN_CLIP'
    if 'timecode' in msg or 'label' in msg:
        return 'INVALID_TIMECODE'
    if any(k in msg for k in ('range','bounds','inside','outside','integer','length')):
        return 'OUT_OF_RANGE'
    if 'unknown edit' in msg:
        return 'UNKNOWN_OPERATION'
    return 'INVALID_OPERATION'


def preflight(project, root, operations=None, *, log=None):
    """Collect independent findings without rendering or saving a project.

    Failed edits leave the last valid state available for subsequent checks.
    The ordinary renderer remains authoritative for complete schema validation.
    Probe caches are discarded on return, so relinking takes effect immediately.
    """
    errors, warnings, transitions = [], [], []
    picture = lru_cache(None)(_picture)
    sound = lru_cache(None)(_audio_length)
    font = lru_cache(None)(lambda path: ImageFont.truetype(str(path), 12))
    index, operation = None, 'validate'

    def issue(code, message, *, warning=False, **details):
        item = dict(code=code, operation=operation, index=index, message=str(message), **details)
        (warnings if warning else errors).append(item)

    def check_transition(op,table,fps,clips,previous):
        try:
            from .transitions import report
            result=report(op,table,fps,clips,previous)
            previous.append(result)
        except _ERRORS as exc:
            issue('INVALID_TRANSITION', exc)
            return
        transitions.append(dict(result, index=index))
        if not result['valid']:
            issue('INSUFFICIENT_HANDLES', 'Transition exceeds available media or visible clip duration',
                  **result)

    def scan(p):
        table = {}
        if not isinstance(p, dict):
            issue('INVALID_PLAN', 'Expected a project object')
            return table
        try:
            fps = Fraction(str(p.get('fps')))
            if not 1 <= fps <= 240 or max(fps.numerator, fps.denominator) > 2**31-1:
                raise ValueError
        except _ERRORS:
            issue('UNSUPPORTED_RATE', 'Expected a rational fps in [1,240]')
            fps = None
        paths = {}
        assets = p.get('assets')
        if not isinstance(assets, dict):
            issue('INVALID_ASSETS', 'Expected an asset map')
            assets = {}
        for key, name in assets.items():
            try:
                path = media.local(root, name)
                if not path.is_dir() and (not path.is_file() or path.suffix.lower() not in
                        media.VIDEO | media.AUDIO | media.IMAGE | media.EXTRA):
                    raise ValueError(f'Unsupported media asset {key}')
                paths[key] = path
            except _ERRORS as exc:
                code = 'OFFLINE_MEDIA' if 'File not found' in str(exc) else 'INVALID_ASSET'
                issue(code, exc, asset=key)
        def effects(nodes, context):
            if not isinstance(nodes, list):
                issue('INVALID_EFFECT', 'Expected a list of effects', **context)
                return
            for j, node in enumerate(nodes):
                try:
                    if isinstance(node,dict) and ('asset' in node or node.get('op')=='lut'):
                        if node.get('asset') not in paths:
                            issue('MISSING_ASSET','Unavailable color asset', effect=j, **context)
                            continue
                    check_nodes([node],paths)
                except _ERRORS as exc:
                    issue('INVALID_EFFECT',exc,effect=j,**context)

        def clock(value, rate):
            return timecode.parse(value, rate) if isinstance(value,str) else value

        def visit(seq, prefix, depth):
            if depth > 8 or not isinstance(seq, (dict,list)):
                issue('INVALID_COMPOSITION','Expected a nested timeline up to 8 levels',clip=prefix)
                return
            if isinstance(seq,list):
                seq = dict(layers=seq,frames=2**31)
            try:
                length = clock(seq.get('frames'),fps)
                if type(length) is not int or length < 1:
                    raise ValueError('Expected a positive frame count')
            except _ERRORS as exc:
                issue('INVALID_DURATION',exc,clip=prefix)
                length = None
            ids = set()
            for track in ('layers','audio'):
                clips = seq.get(track,[])
                if not isinstance(clips,list):
                    issue('INVALID_TRACK','Expected an array',track=track)
                    continue
                for i, original in enumerate(clips):
                    context = dict(track=track,clip_index=i)
                    if not isinstance(original,dict):
                        issue('INVALID_CLIP','Expected a clip object',**context)
                        continue
                    c = dict(original)
                    uid = c.get('id')
                    if not isinstance(uid,str) or not uid.strip() or uid in ids:
                        issue('INVALID_ID','Expected a unique clip ID',**context)
                        uid = f'{track}[{i}]'
                    ids.add(uid)
                    name = prefix+uid
                    context['clip'] = name
                    effects(c.get('effects',[]),context)
                    if 'font' in c:
                        try:
                            file = paths[c['font']]
                            if file.suffix.lower() not in {'.ttf','.ttc','.otf'}:
                                raise ValueError('Unsupported font file')
                            font(file)
                        except _ERRORS as exc:
                            issue('MISSING_FONT',f'Cannot open font {c["font"]}: {exc}',**context)
                    if 'comp' in c:
                        visit(c['comp'],name+'/',depth+1)
                    try:
                        start = c['start'] = clock(c.get('start',0),fps)
                        n = c['duration'] = clock(c.get('duration'),fps)
                    except _ERRORS as exc:
                        issue('INVALID_TIMECODE',exc,**context)
                        continue
                    if type(start) is not int or type(n) is not int or start < 0 or n < 1 or (
                            length is not None and start+n > length):
                        issue('TIMELINE_RANGE', 'Clip exceeds timeline bounds', **context)
                        if type(start) is not int or type(n) is not int or n < 1:
                            continue
                    if not isinstance(c.get('source',''),str) or (
                            ('source' in c or track=='audio') and c.get('source') not in paths):
                        issue('MISSING_ASSET',f'Unavailable source {c.get("source")}',**context)
                        continue
                    if not fps:
                        continue
                    try:
                        if track=='audio':
                            path = paths[c['source']]
                            c['in'] = clock(c.get('in',0),fps)
                            audio.validate_audio([c],paths,fps,length,{})
                            end = sound(path)
                            pos,stop,first = audio.sample_span(c,fps)
                            last=first+stop-pos
                            if end is None:
                                issue('UNKNOWN_AUDIO_DURATION','No source duration in media headers',
                                      warning=True,**context)
                            elif last > end + 1:
                                issue('SOURCE_RANGE','Audio exceeds available samples',end_sample=last,
                                      available_samples=end,**context)
                            continue
                        if 'source' in c:
                            frames, rate = picture(paths[c['source']], fps)
                        elif isinstance(c.get('comp'), dict):
                            frames, rate = clock(c['comp'].get('frames'),fps), fps
                        else:
                            frames, rate = None, fps
                        if not 1 <= rate <= 240:
                            issue('UNSUPPORTED_RATE',f'Unsupported source rate {rate}',**context)
                            continue
                        c['in'] = clock(c.get('in',0),rate)
                        h = handles(c,frames,rate,fps)
                        table[name] = h
                        if not h['in_bounds']:
                            issue('SOURCE_RANGE','Clip exceeds source frames',**h,**context)
                    except _ERRORS as exc:
                        msg = str(exc).lower()
                        code = ('UNSUPPORTED_RATE' if 'speed' in msg or 'frame rate' in msg else
                                'INVALID_TIMECODE' if 'label' in msg or 'timecode' in msg else
                                'INVALID_AUDIO' if track=='audio' else 'INVALID_SOURCE')
                        issue(code,exc,**context)
        if 'mix' in p:
            try:
                from . import mixer
                mixer.validate(p['mix'])
            except _ERRORS as exc:
                issue('INVALID_AUDIO',exc)
        effects(p.get('effects',[]),{})
        visit(p,'',0)
        items = p.get('transitions',[])
        if isinstance(items,list):
            previous=[]
            clips={c.get('id'):c for c in p.get('layers',[]) if isinstance(c,dict) and isinstance(c.get('id'),str)} if items and isinstance(p.get('layers'),list) else {}
            for op in items:
                check_transition(op,table,fps,clips,previous)
        else:
            issue('INVALID_TRANSITION', 'Expected a transition list')
        return table

    table = scan(project)
    state, history = project, list(log or [])
    if operations is not None and not isinstance(operations,list):
        issue('INVALID_PLAN','Expected an array of operations')
    elif isinstance(state,dict):
        for index, op in enumerate(operations or []):
            kind = op.get('op') if isinstance(op,dict) else None
            operation = kind if isinstance(kind,str) else 'unknown'
            try:
                candidate, updated = trust.revise(state,root,[op],history.copy())
                before = len(errors)
                prior=transitions[:]
                transitions.clear()
                available = scan(candidate)
                if len(errors)>before:
                    transitions[:]=prior+[r for r in transitions if not r['valid']]
                if len(errors) == before:
                    state,table,history = candidate,available,updated
            except _ERRORS as exc:
                code = _edit_error(exc)
                if isinstance(exc,trust.Failure) and exc.detail['code'] != 'INVALID_ARGUMENT':
                    code = exc.detail['code']
                if operation=='transition' and code=='INSUFFICIENT_HANDLES' and isinstance(exc,trust.Failure):
                    transitions.append({**exc.detail,'index':index})
                issue(code,str(exc).removeprefix('operations[0]: '))
    return dict(valid=not errors,errors=errors,warnings=warnings,handles=table,transitions=transitions)
