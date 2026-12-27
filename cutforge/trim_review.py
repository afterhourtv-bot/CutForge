"""Per-shot HDR measurements, operator intent and Dolby XML handoff.

The luminance review is deliberately independent from Dolby content mapping.
No content-mapping metadata is guessed from RGB statistics.
"""
from xml.etree import ElementTree as ET
import numpy as np
from . import trust
from .curves import fields,number

CONTROLS=('lift','gain','gamma','saturation','chroma_weight','tone_detail')


def status():
    return {'status':'PENDING LICENSE','applied':False,'embedded':False,
            'reason':'Artistic trims are disabled. Operator notes are preserved.'}


def validate(trims):
    if not isinstance(trims,list) or len(trims)>24:
        raise ValueError('Expected up to 24 per-target trims')
    targets=set()
    for t in trims:
        fields(t,'target_nits '+' '.join(CONTROLS),'trim')
        target=number(t.get('target_nits'),1,10000,'target_nits')
        if target in targets or not set(t).intersection(CONTROLS):
            raise ValueError('Specify one or more controls per unique trim target')
        targets.add(target)
        for k in CONTROLS:
            if k in t:
                number(t[k],-1,1,k)


def parse_metadata(text,clip):
    """Read actual XML elements verbatim. Do not reinterpret a CM version's values."""
    if '<!ENTITY' in text or '<!DOCTYPE' in text or len(text)>16_000_000:
        raise trust.Failure('INVALID_DOLBY_XML','dolby_analysis','Unsafe or oversized metadata',clip=clip)
    def tag(n):
        return n.tag.rsplit('}',1)[-1]
    try:
        root=ET.fromstring(text)
    except ET.ParseError as exc:
        raise trust.Failure('INVALID_DOLBY_XML','dolby_analysis',str(exc),clip=clip) from exc
    output=[]
    for node in root.iter():
        name=tag(node)
        if name in ('Level1','Level2','Level8','ImageCharacter','TrimPass'):
            values=[{'name':tag(x),'text':x.text.strip(),'attributes':dict(x.attrib)}
                    for x in node.iter() if x.text and x.text.strip() and not len(x)]
            if values:
                output.append({'element':name,'attributes':dict(node.attrib),'values':values})
    if not any(x['element'] in ('Level1','ImageCharacter') for x in output):
        raise trust.Failure('MISSING_ANALYSIS','dolby_analysis','Missing per-shot analysis',clip=clip)
    return output


def luma(rgb):
    # ST 2084 EOTF in cd/m², followed by BT.2020 luminance coefficients.
    v=np.maximum(rgb.astype('float64'),0)**(32/2523)
    d=2413/128-2392/128*v
    if (d<=0).any():
        raise ValueError('PQ samples outside EOTF domain')
    return (10000*(np.maximum(v-3424/4096,0)/d)**(16384/2610)) @ [0.2627,0.6780,0.0593]


def review(p,folder):
    from .engine import Timeline
    if p.get('color',{}).get('output')!='pq1000' or p.get('proxy_mode'):
        raise trust.Failure('PQ_ORIGINAL_REQUIRED','trim_review','Select PQ output and original media')
    assets=trust.assets_of(p,folder)
    with Timeline(p,folder) as tl:
        summary=[]
        for i in range(tl.frames):
            y=luma(tl.get(i))
            summary.append([float(y.min()),float(y.mean()),float(y.max())])
    shots=[]
    for c in p['layers']:
        a=c.get('start',0)
        frames=summary[a:a+c['duration']]
        shots.append(dict(id=c['id'],start=a,duration=len(frames),
            min_nits=min(x[0] for x in frames),mean_nits=sum(x[1] for x in frames)/len(frames),
            max_nits=max(x[2] for x in frames),requested_trims=c.get('dolby_trims',[])))
    if assets!=trust.assets_of(p,folder):
        raise trust.Failure('SOURCE_CHANGED','trim_review','Source changed during review')
    return dict(plan_hash=trust.digest(p),media=assets,shots=shots,frames_min_mean_max_nits=summary,
                basis='Composite PQ ST 2084, BT.2020 luminance before encoding',
                dolby_metadata_generated=False,trims_applied=False,trim_status=status())


def verify_response(request,response):
    """Check the host's readback against the original request and retain its evidence."""
    from hashlib import sha256
    clip=request['clip']
    bad=trust.Failure('DOLBY_TRIM_MISMATCH','dolby_analysis',
                     'Trim readback, license host validation or XML levels missing',clip=clip)
    if (not isinstance(response,dict) or response.get('request_sha256')!=trust.digest(request)
        or response.get('validated') is not True or response.get('readback')!=request['trims']
        or not isinstance(response.get('xml'),str) or not response.get('validator')):
        raise bad
    text=response['xml']
    levels=parse_metadata(text,clip)
    if not any(x['element'] in ('Level2','Level8','TrimPass') for x in levels):
        raise bad
    return dict(xml=text,levels=levels,xml_sha256=sha256(text.encode()).hexdigest(),
                request_sha256=trust.digest(request),readback=response['readback'],
                validator=response['validator'],validation_source='configured_host')
