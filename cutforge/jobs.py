"""Local delivery intents, preflight estimates and serialized, resumable export."""
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

from . import trust,delivery,media,trim_review
from .curves import fields,number

# These are CutForge starting points. A platform or commissioning editor can
# provide a different delivery brief through values on an individual queue row.
PROFILES={
    'broadcast':('prores_422_hq','broadcast'),
    'atsc':('dnxhr_hqx','atsc'),
    'streaming':('hevc10','streaming'),
    'podcast':('h264','podcasts'),
    'dialogue_review':('prores_422_hq','netflix'),
    'youtube':('h264','streaming'),
    'instagram':('h264','streaming'),
    'tiktok':('h264','streaming'),
    'cinema':('dcp',None),
    'imf':('imf',None),
    **{k:(k,None) for k in delivery.PRESETS},
}
# Coefficients are intentionally visible and overridable. Includes decode/QC.
# bytes per picture pixel, processing seconds per output megapixel
RATES={'prores_422_hq':(.48,.24),'dnxhr_hqx':(.5,.24),'hevc10':(.034,.48),
       'h264':(.05,.29),'dcp':(6.,.38),'imf':(.8,.8)}


def profile(name):
    if not isinstance(name,str) or name not in PROFILES:
        raise trust.Failure('UNKNOWN_PRESET','preset','Unknown delivery profile',available=sorted(PROFILES))
    codec,loudness=PROFILES[name]
    return dict(preset=codec,mix=loudness,extension=delivery.PRESETS[codec][0] if codec in delivery.PRESETS else None)


def expand(project,item):
    fields(item,'name out profile values','render queue row')
    name=item.get('name')
    if not isinstance(name,str) or not name.strip():
        raise ValueError('Expected a unique job name')
    values=item.get('values',{})
    fields(values,'delivery mix color proxy_mode width height dovi','delivery overrides')
    plan=deepcopy(project)
    plan.pop('render_queue',None)
    if 'profile' in item:
        setting=profile(item['profile'])
        plan['delivery']={**plan.get('delivery',{}),'preset':setting['preset']}
        if setting['mix']:
            mix={k:v for k,v in plan.get('mix',{}).items()
                 if k not in ('preset','target_lufs','peak_db','tolerance_lu','dialogue_intervals')}
            if setting['mix']=='netflix' and 'dialogue_intervals' in plan.get('mix',{}):
                mix['dialogue_intervals']=plan['mix']['dialogue_intervals']
            plan['mix']={**mix,'preset':setting['mix']}
    plan.update(deepcopy(values))
    out=item.get('out')
    if not isinstance(out,str) or not out or '\\' in out or Path(out).is_absolute() or not Path(out).parts or any(
            part.startswith('.') for part in Path(out).parts):
        raise ValueError('Expected a visible relative output path')
    codec=plan.get('delivery',{}).get('preset')
    if codec in delivery.PRESETS:
        expected=delivery.PRESETS[codec][0]
        if Path(out).suffix.lower()!=expected:
            raise ValueError('Expected '+expected+' for '+codec)
    elif codec not in ('dcp','imf'):
        raise ValueError('Select a delivery preset for each job')
    return plan


def resolve(p):
    rows=p.get('render_queue',[])
    if not isinstance(rows,list) or len(rows)>128:
        raise ValueError('Expected at most 128 render jobs')
    result=[]
    paths=set()
    names=set()
    for i,row in enumerate(rows):
        try:
            plan=expand(p,row)
            path=Path(row['out'])
            if row['name'] in names or any(path==x or path in x.parents or x in path.parents for x in paths):
                raise ValueError('Duplicate name or overlapping destination')
            names.add(row['name'])
            paths.add(path)
            result.append((row,plan))
        except Exception as exc:
            raise trust.Failure('INVALID_QUEUE','queue',str(exc),index=i) from exc
    return result


def estimate(p,calibration=None):
    codec=p.get('delivery',{}).get('preset','prores_422_hq')
    bpp,spm=RATES[codec]
    params=calibration or {}
    fields(params,'seconds_per_megapixel startup_seconds bytes_per_pixel','calibration')
    spm=number(params.get('seconds_per_megapixel',spm),.001,1e5,'seconds_per_megapixel')
    startup=number(params.get('startup_seconds',2.4),0,3600,'startup_seconds')
    if codec=='dcp' and 'bytes_per_pixel' in params and params['bytes_per_pixel']!=6:
        raise ValueError('The cinema TIFF format uses six bytes per picture pixel')
    bpp=number(params.get('bytes_per_pixel',bpp),.00001,128,'bytes_per_pixel')
    seconds=float(p['frames']/Fraction(str(p['fps'])))
    pixels=p['frames']*p['width']*p['height']
    def work(layers):
        total=0.
        for c in layers:
            nodes=len(c.get('effects',[]))
            weight=1+nodes*.12+3*('temporal_nr' in c)+2*(c.get('retime')=='optical_flow')
            if 'comp' in c:
                nested=c['comp']
                weight+=work(nested if isinstance(nested,list) else nested['layers'])
            total+=c['duration']*weight/p['frames']
        return total
    complexity=max(1.,work(p['layers']))+.15*len(p.get('effects',[]))+.4*bool(p.get('color'))
    audio=bool(p.get('audio')) or any(isinstance(c.get('comp'),dict) and c['comp'].get('audio') for c in p['layers'])
    t=startup+pixels*spm*complexity/1e6+(3+seconds*.03 if audio else 0)
    a=seconds*(24000 if codec in ('hevc10','h264') else 288000) if audio else 0
    size=round(pixels*bpp+a+(p['frames']*512 if codec=='dcp' else 4096))
    return dict(trim_status=trim_review.status(),plan_hash=trust.digest(p),preset=codec,duration_seconds=seconds,estimated_bytes=size,
                estimated_seconds=round(t,3),paid_service_cost_usd=0,rendered=False,
                method='heuristic',coefficients=dict(startup_seconds=startup,seconds_per_megapixel=spm,
                    bytes_per_pixel=bpp,complexity=round(complexity,4)),
                exclusions=['power and host costs','scratch and JSON files','cache hits','content-dependent encoder variation'])


def run(root,folder,p,data):
    from . import engine
    rows=resolve(p)
    quotes=[]
    if not rows:
        if data['command']=='queue':
            raise trust.Failure('EMPTY_QUEUE','queue','Set render_queue before executing jobs')
        engine.validate(p,folder)
        return estimate(p,data.get('calibration'))
    for i,(row,plan) in enumerate(rows):
        try:
            path=media.local(root,row['out'],exists=False)
            if (root/row['out']).is_symlink() or path==root:
                raise ValueError('Unsafe queue destination')
            engine.validate(plan,folder)
            if plan['delivery']['preset']=='imf':
                from . import imf
                for tool in ('opj_compress','as-02-wrap','java'):
                    imf._tool(tool)
                imf._classpath()
            side=path.with_name(path.name+'.manifest.json')
            if path.exists() or side.exists() or side.is_symlink():
                from .commands import _read
                identity=trust.identity(plan,trust.assets_of(plan,folder),path)
                ticket=root/'.cutforge'/(trust.digest(identity)+'.json')
                if (not ticket.is_file() or ticket.is_symlink() or ticket.parent.is_symlink()
                    or _read(ticket).get('out')!=row['out']):
                    raise trust.Failure('OUTPUT_EXISTS','queue','Destination occupied',out=row['out'])
                receipt=_read(ticket)
                if (not path.exists() or not side.is_file() or side.is_symlink() or
                    trust.content(side)!=receipt['manifest_sha256'] or trust.content(path)!=receipt['sha256']):
                    raise trust.Failure('JOB_CORRUPT','queue','Existing job failed integrity check',out=row['out'])
            quotes.append(dict(name=row['name'],out=row['out'],**estimate(plan,data.get('calibration'))))
        except Exception as exc:
            cause=trust.fault(exc,data['command']).detail
            raise trust.Failure('JOB_PREFLIGHT',data['command'],str(exc),index=i,name=row['name'],cause=cause) from exc
    if data['command']=='quote':
        return dict(trim_status=trim_review.status(),plan_hash=trust.digest(p),rendered=False,jobs=quotes,
                    estimated_bytes=sum(q['estimated_bytes'] for q in quotes),
                    estimated_seconds=round(sum(q['estimated_seconds'] for q in quotes),3))
    results=[]
    for i,(row,plan) in enumerate(rows):
        try:
            result=trust.submit(root,plan,folder,row['out'])
            results.append(dict(name=row['name'],requested=row['out'],result=result))
        except Exception as exc:
            raise trust.Failure('JOB_FAILED','queue',str(exc),index=i,name=row['name'],
                                cause=trust.fault(exc,'submit').detail,completed=results) from exc
    return dict(trim_status=trim_review.status(),plan_hash=trust.digest(p),jobs=results,decision='agent_review_required')
