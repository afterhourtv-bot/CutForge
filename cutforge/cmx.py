"""CMX3600 edit decision list import with line-addressed conform losses."""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import re

from . import media, metadata, timecode, trust
from .preflight import handles
from .source import _rate

_TC = re.compile(r'\d{2}:\d{2}:\d{2}[:;]\d{2}')
_REFERENCE = re.compile(r'\*\s*(FROM CLIP NAME|TO CLIP NAME|FROM CLIP|TO CLIP|'
                        r'FROM FILE|TO FILE|SOURCE FILE|SOURCE CLIP NAME)\s*:\s*(.+)',re.I)
_TRACKS = {'V','A','A1','A2','AA','B','AA/V','A/V','V/AA','V/A','VA','AV'}


def _label(value, drop):
    return value[:-3]+';'+value[-2:] if drop else value


def _day(fps,drop):
    return 24*timecode.parse('01:00:00;00' if drop else '01:00:00:00',fps)


def _span(start,end,day):
    if end < start and start >= day*23//24 and end < day//24:
        return day-start+end
    if end < start:
        raise ValueError('Out-point precedes in-point')
    return end-start


def _local_name(root, name):
    if not isinstance(name,str) or not name or '\\' in name or any(
            p.startswith('.') for p in Path(name).parts):
        raise trust.Failure('INVALID_RELINK','import','Expected a visible project-relative media path')
    return media.local(root,name,exists=False).relative_to(root).as_posix()


def load(path: Path, *, rate=None, relink=None):
    """Keep record timing, represent unsupported transitions as cuts, never follow external links."""
    path = Path(path).resolve(strict=True)
    root = path.parent
    relink = {} if relink is None else relink
    if not isinstance(relink,dict):
        raise trust.Failure('INVALID_RELINK','import','Expected a reel or filename mapping')
    links = {k:_local_name(root,v) for k,v in relink.items()}
    losses, events = [], []
    fcm = None
    current = None

    def loss(line, feature, reason, **details):
        losses.append(dict(location=f'line {line}' if line else 'timeline',
                           feature=feature,reason=reason,**details))

    try:
        text = path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError:
        text = path.read_text(encoding='latin1')
        loss(None,'encoding','Non-UTF8 labels interpreted as ISO-8859-1')
    for line,raw in enumerate(text.splitlines(),1):
        row = raw.strip()
        if not row:
            continue
        if row.upper().startswith('TITLE:'):
            if row[6:].strip():
                loss(line,'title','Project has no timeline title field',text=row[6:].strip())
            continue
        if row.upper().startswith('FCM:'):
            mode = re.sub(r'[\s-]','',row[4:].upper())
            if mode not in ('DROPFRAME','NONDROPFRAME'):
                loss(line,'FCM','Unknown counting mode',text=row)
            elif fcm is not None and fcm!=(mode=='DROPFRAME'):
                loss(line,'FCM','Mixed counting modes cannot share a timeline, retained first',text=row)
            else:
                fcm = mode=='DROPFRAME'
            continue
        if row[0].isdigit():
            current = None
            fields = row.split()
            if (len(fields)<8 or not fields[0].isdigit() or
                    not all(_TC.fullmatch(label) for label in fields[-4:])):
                loss(line,'event','Malformed edit omitted',text=row)
                continue
            number,reel,channel,action = fields[:4]
            current=dict(line=line,number=number,reel=reel,channel=channel.upper(),
                         action=action.upper(),arguments=fields[4:-4],labels=fields[-4:],refs={})
            events.append(current)
            continue
        match = _REFERENCE.fullmatch(row)
        if match and current:
            key, value = match[1].upper(),match[2].strip().strip('"')
            if key in current['refs']:
                loss(line,'reference','Duplicate reference replaced',text=current['refs'][key])
            current['refs'][key] = value
        else:
            kind = ('motion' if row.upper().startswith('M2 ') else
                    'audio_routing' if row.upper().startswith('AUD ') else
                    'comment' if row.startswith('*') else 'directive')
            loss(line,kind,'Not translated to a plan operation',text=row,
                 event=current['number'] if current else None)
    semis = any(';' in label for event in events for label in event['labels'])
    drop = semis if fcm is None else fcm
    if not drop and semis:
        loss(None,'FCM','Semicolon labels conflict with NON-DROP FRAME, retained semicolon counting')
        drop=True
    if rate is None:
        rate = '30000/1001' if drop else '24'
        loss(None,'rate','EDL does not specify an exact playback rate',assumed_fps=rate)
    try:
        fps = Fraction(str(rate))
        day = _day(fps,drop)
    except (ValueError,ZeroDivisionError) as error:
        raise trust.Failure('UNSUPPORTED_RATE','import',str(error)) from error

    good=[]
    first_label=None
    for e in events:
        try:
            labels = [_label(tc,drop) for tc in e['labels']]
            source_in,source_out,edit_in,edit_out = [timecode.parse(tc,fps) for tc in labels]
            length = _span(edit_in,edit_out,day)
            source_length = _span(source_in,source_out,day)
            if not length:
                loss(e['line'],'zero_duration','Reference edit carries no record frames',event=e['number'],
                     reel=e['reel'],labels=labels)
                continue
            if first_label is None:
                first_label=edit_in
            if first_label>=day*23//24 and edit_in<day//24:
                edit_in+=day
            e.update(source_in=source_in,source_length=source_length,start=edit_in,duration=length,labels=labels)
            good.append(e)
        except ValueError as exc:
            loss(e['line'],'timecode',str(exc),event=e['number'],labels=e['labels'])
    if not good:
        raise trust.Failure('NO_USABLE_EVENTS','import','No valid non-empty CMX3600 edits',losses=losses)
    origin=min(e['start'] for e in good)
    plan=dict(version=1,frames=max(e['start']+e['duration'] for e in good)-origin,
              fps=str(fps),timecode=timecode.format_tc(origin,fps,drop),assets={},layers=[])
    cache, by_path = {}, {}
    previous = None
    for e in good:
        line,num,reel,channel = e['line'],e['number'],e['reel'],e['channel']
        start,n = e['start']-origin,e['duration']
        if channel not in _TRACKS:
            loss(line,'channel','Unsupported channel combination omitted',event=num,channel=channel)
            continue
        picture = 'V' in channel or channel=='B'
        audio = channel!='V'
        if audio and channel not in ('AA','AA/V','V/AA'):
            loss(line,'audio_routing','Imported stereo source mix instead of individual channel assignment',
                 event=num,channel=channel)
        action = e['action']
        args = e['arguments']
        if action!='C':
            d = int(args[0]) if args and args[0].isdigit() else None
            loss(line,'transition','Imported as a hard cut',event=num,transition=action,
                 duration=d,arguments=args,required_left_tail=d,available_left_tail=(
                     previous['tail'] if previous and previous['end']==start else None))
        elif args:
            loss(line,'edit_parameters','Unrecognized cut fields',event=num,arguments=args)
        if e['source_length'] != n and reel.upper() not in ('BL','BLK','BLACK'):
            loss(line,'source_duration','Retained record duration at normal speed, discarded source out-point',
                 event=num,source_frames=e['source_length'],record_frames=n)
        if picture and previous and previous['end'] > start:
            loss(line,'overlap','Overlapping record edits composited in file order',
                 event=num,overlap_frames=previous['end']-start)
        uid=f'{num}-{line}'
        if reel.upper() in ('BL','BLK','BLACK'):
            if picture:
                plan['layers'].append(dict(id='v'+uid,start=start,duration=n,solid='#000000'))
                previous={'end':start+n,'tail':None}
            continue
        refs=e['refs']
        name = refs.get('TO CLIP NAME') or refs.get('FROM CLIP NAME') or refs.get('SOURCE CLIP NAME')
        ref = (refs.get('TO FILE') or refs.get('TO CLIP') or refs.get('SOURCE FILE') or
               refs.get('FROM FILE') or refs.get('FROM CLIP') or name or reel)
        leaf=ref.replace('\\','/').rsplit('/',1)[-1]
        mapped=next((links[k] for k in (ref,leaf,name,reel) if k in links),None)
        if mapped is None:
            if ref!=leaf:
                loss(line,'source_path','Discarded external directory, relink by filename',event=num,path=ref)
            if not leaf or leaf.startswith('.'):
                leaf=f'unknown-{line}'
            mapped=_local_name(root,leaf if Path(leaf).suffix else leaf+'.mov')
        if mapped not in by_path:
            key=reel if reel not in plan['assets'] else f'{reel}-{line}'
            by_path[mapped]=key
            plan['assets'][key]=mapped
        key=by_path[mapped]
        if mapped not in cache:
            asset=media.local(root,mapped,exists=False)
            try:
                info=media.probe(asset) if asset.is_file() else None
                cache[mapped]=(info,None)
            except ValueError as exc:
                cache[mapped]=(None,str(exc))
        info,problem=cache[mapped]
        stream=None
        source_rate=fps
        point=e['source_in']
        if info is None:
            loss(line,'offline_media',problem or 'Media offline, assuming zero source origin and timeline rate',
                 event=num,reel=reel,path=mapped)
        else:
            streams=info['streams']
            stream=next((s for s in streams if s.get('codec_type')=='video'),None)
            if picture and not stream:
                loss(line,'missing_video','Source has no video stream',event=num,path=mapped)
            if audio and not any(s.get('codec_type')=='audio' for s in streams):
                loss(line,'missing_audio','Source has no audio stream, retained silence',event=num,path=mapped)
                audio=False
            if stream:
                if picture and 'width' not in plan:
                    plan.update({k:stream[k]+stream[k]%2 for k in ('width','height')})
                if Path(mapped).suffix.lower() in media.VIDEO:
                    source_rate=_rate(stream)
                if source_rate!=fps:
                    loss(line,'source_rate','Source in-point rescaled to nearest source frame',event=num,
                         source_rate=str(source_rate),timeline_rate=str(fps))
            tc=next((s['tags']['timecode'] for s in [*streams,info.get('format',{})]
                     if 'timecode' in s.get('tags',{})),None)
            if tc:
                try:
                    start_frame=timecode.parse(tc,source_rate)
                    base=round(start_frame*fps/source_rate)
                    point=_span(base,point,day)
                except ValueError as exc:
                    loss(line,'source_timecode',f'{exc}. Using zero source origin',event=num,timecode=tc)
        if picture:
            xmp={'xmpDM:shotName':name or leaf}
            try:
                xmp['xmpDM:startTimecode']={'xmpDM:timeFormat':metadata.format_name(fps,drop),
                                           'xmpDM:timeValue':e['labels'][0]}
            except ValueError as exc:
                loss(line,'shot_timecode',str(exc),event=num)
            layer=dict(id='v'+uid,source=key,start=start,duration=n,xmp=xmp)
            layer['in']=round(point*source_rate/fps)
            available=None
            if stream and str(stream.get('nb_frames','')).isdigit():
                h=handles(layer,int(stream['nb_frames']),source_rate,fps)
                available=h['tail']
                if not h['in_bounds']:
                    loss(line,'source_range','Source does not cover requested edit',event=num,handles=h)
            previous={'end':start+n,'tail':available}
            plan['layers'].append(layer)
        if audio:
            clip=dict(id='a'+uid,source=key,start=start,duration=n)
            clip['in']=point
            plan.setdefault('audio',[]).append(clip)
    if 'width' not in plan:
        plan.update(width=1920,height=1080)
        loss(None,'raster','No online picture reference, defaulted to 1920x1080')
    return plan,losses
