"""Conform interchange through data-only adapters. Never open external URLs."""
from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
from urllib.parse import urlsplit, unquote, quote

from . import media, timecode, trust, seeds, audio

def _fps(value):
    value=float(value)
    for rate in (Fraction(n*1000,1001) for n in (24,30,48,60,120)):
        if abs(value-float(rate))<.0001:
            return rate
    return Fraction(str(value)).limit_denominator(100000)

def _fingerprint(timeline):
    obj=json.loads(timeline.to_json_string())
    obj['metadata'].pop('CutForge',None)
    return trust.digest(obj)

def _loss(dst,location,feature,reason,**kw):
    dst.append(dict(location=location,feature=feature,reason=reason,**kw))

def _export(p,root):
    import opentimelineio as ot
    rate=Fraction(str(p['fps']))
    RT=ot.opentime.RationalTime
    def span(start,length,fps):
        return ot.opentime.TimeRange(RT(float(start),float(fps)),RT(float(length),float(fps)))
    t=ot.schema.Timeline(name='CutForge')
    if 'timecode' in p:
        t.global_start_time=RT(timecode.parse(p['timecode'],rate),float(rate))
    losses=[]
    def private(key,where):
        _loss(losses,where,key,'Preserved in CutForge metadata only. Other editors may ignore it.',scope='external')
    for key in sorted(set(p)-{'version','fps','frames','timecode','layers','audio','assets'}):
        private(key,'project')
    used=set()
    for lane in ('layers','audio'):
        sound=lane=='audio'
        for c in p.get(lane,[]):
            name=c['id']
            track=ot.schema.Track(name=name,kind='Audio' if sound else 'Video')
            first=c.get('start',0)
            duration=c['duration']
            start=c.get('in',0)+c.get('offset',0)
            edge=(first+duration)/rate
            scale=rate
            if sound:
                first,stop,start=audio.sample_span(c,rate)
                duration=stop-first
                edge=Fraction(stop,48000)
                scale=48000
            if first:
                track.append(ot.schema.Gap(source_range=span(0,first,scale)))
            if 'source' in c:
                key=c['source']
                used.add(key)
                path=p['assets'][key]
                ref=ot.schema.ExternalReference(target_url=quote(path,safe='/'))
                if not sound:
                    src=Fraction(str(timecode.source_rate(p,key,root)))
                    start=c.get('in',0)+int(c.get('offset',0)*src/rate)
                    duration=duration*src/rate
                    scale=src
            else:
                ref=ot.schema.MissingReference()
                private('generated_or_nested_picture',name)
            item=ot.schema.Clip(name=name,media_reference=ref,source_range=span(start,duration,scale))
            for k in sorted(set(c)-{'id','start','duration','source','in','offset','in_samples','start_samples','end_samples'}):
                private(k,name)
            track.append(item)
            tail=Fraction(p['frames'],1)/rate-edge
            if tail>0:
                track.append(ot.schema.Gap(source_range=span(0,tail*rate,rate)))
            t.tracks.append(track)
    if not len(t.tracks):
        blank=ot.schema.Track(kind='Video')
        blank.append(ot.schema.Gap(source_range=span(0,p['frames'],rate)))
        t.tracks.append(blank)
    for key in sorted(set(p['assets'])-used):
        private('asset:'+key,'assets')
    t.metadata['CutForge']={'schema':1,'plan':json.dumps(p,sort_keys=True,allow_nan=False),
                             'plan_hash':trust.digest(p),'standard_hash':_fingerprint(t)}
    return t.to_json_string().encode(),losses

def _load(path,rate=None,relink=None):
    import opentimelineio as ot
    t=ot.adapters.read_from_string(path.read_text(),adapter_name='otio_json')
    if not isinstance(t,ot.schema.Timeline):
        raise ValueError('Expected an OTIO timeline')
    ext=t.metadata.get('CutForge')
    losses=[]
    relink=relink or {}
    if ext and ext.get('schema')==1 and _fingerprint(t)==ext.get('standard_hash'):
        p=json.loads(ext['plan'])
        if trust.digest(p)!=ext.get('plan_hash'):
            raise trust.Failure('PLAN_MISMATCH','import','Corrupt OTIO plan extension')
        if rate is not None and Fraction(str(rate))!=Fraction(str(p['fps'])):
            raise ValueError('Explicit rate disagrees with native OTIO plan')
        for key,old in p['assets'].items():
            p['assets'][key]=relink.get(key,relink.get(Path(old).name,old))
        return p,losses
    if ext:
        _loss(losses,'timeline','CutForge extension','Timeline was changed externally. Rebuilt from current native OTIO edits.')
    for key in t.metadata:
        if key!='CutForge':
            _loss(losses,'timeline','metadata.'+key,'Unmapped metadata')
    tracks=t.tracks
    if not len(tracks):
        raise ValueError('Empty timeline')
    fps=_fps(rate or (t.global_start_time.rate if t.global_start_time else t.duration().rate))
    def seconds(r):
        return Fraction(str(r.value))/_fps(r.rate)
    def integer(n,loc):
        if abs(n-round(n))>Fraction(1,1000000):
            _loss(losses,loc,'fractional boundary','Rounded to nearest edit unit',before=str(n),after=round(n))
        return round(n)
    p=dict(version=1,fps=str(fps),assets={},layers=[],audio=[],frames=integer(seconds(t.duration())*fps,'duration'))
    if t.global_start_time:
        p['timecode']=timecode.format_tc(integer(seconds(t.global_start_time)*fps,'origin'),fps)
        if fps in (Fraction(30000,1001),Fraction(60000,1001)):
            _loss(losses,'timeline','drop-frame notation','OTIO provides elapsed time. Used non-drop labels.')
    def unmapped(obj,loc):
        for k in ('effects','markers'):
            for i,val in enumerate(getattr(obj,k,())):
                _loss(losses,f'{loc}/{k}/{i}',val.name or val.schema_name(),'No equivalent mapped')
        for key in getattr(obj,'metadata',{}):
            _loss(losses,loc,'metadata.'+key,'Unmapped metadata')
    unmapped(tracks,'tracks')
    for i,track in enumerate(tracks):
        loc=f'track/{i}'
        if not isinstance(track,ot.schema.Track) or not track.enabled or track.kind not in ('Audio','Video'):
            _loss(losses,loc,'track','Disabled, nested or unknown track omitted')
            continue
        unmapped(track,loc)
        if track.source_range:
            _loss(losses,loc,'track.source_range','Track trim not applied')
        sound=track.kind=='Audio'
        for j,item in enumerate(track):
            where=f'{loc}/{j}'
            unmapped(item,where)
            if isinstance(item,ot.schema.Gap):
                continue
            if not isinstance(item,ot.schema.Clip) or not item.enabled:
                _loss(losses,where,item.schema_name(),'Unsupported or disabled item omitted')
                continue
            ref=item.media_reference
            name=item.name or f'clip_{i}_{j}'
            raw=getattr(ref,'target_url','')
            target=Path(unquote(urlsplit(raw).path)).name
            fallback=relink.get(name,relink.get(target,target))
            if not fallback:
                fallback=f'offline_{i}_{j}.mov'
                _loss(losses,where,'reference','No usable media reference')
            if raw and raw!=quote(target):
                _loss(losses,where,'source URL','Relinked under project directory',path=fallback)
            if len(item.media_references())>1:
                _loss(losses,where,'alternate references','Only active media is used')
            unmapped(ref,where+'/media')
            key=f'src_{i}_{j}'
            p['assets'][key]=fallback
            media.local(path.parent,fallback,exists=False)
            span=track.range_of_child(item)
            start=integer(seconds(span.start_time)*fps,where)
            end=integer(seconds(span.end_time_exclusive())*fps,where)
            r=item.trimmed_range()
            uid=f'{i}_{j}_{name}'
            clip=dict(id=uid,source=key,start=start,duration=max(1,end-start))
            if sound:
                from .audio import _at
                clip['in_samples']=integer(seconds(r.start_time)*48000,where)
                clip['start_samples']=integer(seconds(span.start_time)*48000,where)-_at(start,fps)
                clip['end_samples']=integer(seconds(span.end_time_exclusive())*48000,where)-_at(start+clip['duration'],fps)
            else:
                clip['in']=integer(Fraction(str(r.start_time.value)),where)
            p['audio' if sound else 'layers'].append(clip)
    size=(1920,1080)
    for c in p['layers']:
        src=media.local(path.parent,p['assets'][c['source']],exists=False)
        if src.is_file() and src.suffix.lower() in media.VIDEO|media.IMAGE:
            stream=next(s for s in media.probe(src)['streams'] if s['codec_type']=='video')
            size=stream['width'],stream['height']
            break
    p['width'],p['height']=[n+n%2 for n in size]
    _loss(losses,'timeline','dimensions','Inferred from first available picture or default 1920x1080')
    return p,losses

def convert(root,request):
    from .commands import _path,_read,_write
    root=Path(root)
    exporting=request['command']=='export_otio'
    source=_path(root,request['project'] if exporting else request['path'],
                 {'.json'} if exporting else {'.otio','.edl','.aaf','.fcpxml'})
    dest=_path(root,request['out'],{'.otio'} if exporting else {'.json'},new=True)
    if dest.parent!=source.parent:
        raise ValueError('Keep interchange files beside the project to preserve relative media paths')
    fmt='otio' if exporting else source.suffix[1:].lower()
    if exporting:
        p=seeds.normalize(timecode.normalize(_read(source),root=source.parent))
        payload,losses=_export(p,source.parent)
    else:
        from . import cmx,fcpxml,aaf
        loader={'otio':_load,'edl':cmx.load,'fcpxml':fcpxml.load,'aaf':aaf.load}[fmt]
        relink=request.get('relink') or {}
        if not isinstance(relink,dict):
            raise ValueError('relink must be a mapping')
        for value in relink.values():
            media.local(source.parent,value,exists=False)
        p,losses=loader(source,rate=request.get('rate'),relink=relink)
        p=seeds.normalize(p)
        payload=trust.encode(p)
    for key,value in p['assets'].items():
        if not media.local(dest.parent,value,exists=False).exists():
            _loss(losses,'assets/'+key,'offline','Relink before rendering',path=value)
    side=dest.with_name(dest.name+'.conform.json')
    note={'command':request['command'],'format':fmt,'out':request['out'],'plan_hash':trust.digest(p),
          'source_sha256':trust.content(source),'losses':losses,'loss_count':len(losses),
          'report':side.relative_to(root).as_posix()}
    _write(side,trust.encode(note))
    try:
        _write(dest,payload)
    except BaseException:
        side.unlink()
        raise
    if not exporting:
        note['operations']=[dict(op='adopt',plan=p)]
    return note
