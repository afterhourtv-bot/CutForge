"""Track visibility, mutation guards and frame-addressable editor notes."""
from copy import deepcopy
from .curves import fields,number
from .trust import Failure


def track(c,kind):
    return c.get('track','V1' if kind=='video' else 'A1')


def guard(old,new,name):
    for key,state in old.get('tracks',{}).items():
        if not state.get('lock'):
            continue
        kind=state['kind']
        def region(p):
            clips=[c for c in p.get('audio' if kind=='audio' else 'layers',[]) if track(c,kind)==key]
            ids={x['id'] for x in clips}
            transitions=[t for t in p.get('transitions',[]) if t.get('id') in ids or t.get('left') in ids or t.get('right') in ids]
            return clips,transitions
        if region(old)!=region(new):
            raise Failure('TRACK_LOCKED',name,'Unlock the track before editing it',track=key)


def visible(p):
    states=p.get('tracks',{})
    if not isinstance(states,dict):
        raise ValueError('Expected track states keyed by track name')
    for name,v in states.items():
        fields(v,'kind mute solo lock','track')
        if not isinstance(name,str) or not name.strip() or v.get('kind') not in ('video','audio'):
            raise ValueError('Expected a named video or audio track')
        if any(type(x)!=bool for k,x in v.items() if k!='kind'):
            raise ValueError('Track switches must be booleans')
    markers=p.get('markers',[])
    if not isinstance(markers,list):
        raise ValueError('Expected marker list')
    for m in markers:
        fields(m,'at duration name note','marker')
        at=number(m.get('at'),0,p['frames']-1,'marker frame',True)
        number(m.get('duration',1),1,p['frames']-at,'marker duration',True)
        if not all(isinstance(m.get(k,''),str) for k in ('name','note')) or not (m.get('name') or m.get('note')):
            raise ValueError('Expected marker name or note')
    p=deepcopy(p)
    skipped=[]
    for field,kind in (('layers','video'),('audio','audio')):
        solo=any(s.get('solo') and s['kind']==kind for s in states.values())
        def keep(c):
            key=track(c,kind)
            if not isinstance(key,str) or not key.strip() or states.get(key,{}).get('kind',kind)!=kind:
                raise ValueError('Track name and kind must agree with clip type')
            s=states.get(key,{})
            if s.get('mute') or (solo and not s.get('solo')):
                skipped.append(c['id'])
                return False
            return True
        if field in p:
            p[field]=[c for c in p[field] if keep(c)]
    if 'transitions' in p:
        p['transitions']=[x for x in p['transitions'] if x.get('id') not in skipped and x.get('left') not in skipped and x.get('right') not in skipped]
    return p,skipped
