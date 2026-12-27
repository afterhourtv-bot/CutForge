"""Source-side continuity with explicit unknowns and reviewable exceptions."""
import numpy as np
import cv2
from . import story,media,assist,audio
from .source import Source
from .story import keys,require,rat

OP='film_continuity'
def edge(s,end,doc,root,fps):
    name=doc['sources'][s['source']]
    path=media.local(root,name)
    source=Source(path,rat(s['source_rate']))
    at=rat(s['at'])
    try:
        # The discrete renderer advances from the truncated source in-point.
        idx=(int(at*source.fps)+int((s['duration']-1)*source.fps/fps) if end
             else int(at*source.fps)) if source.frames else 0
        frame=cv2.resize(source.get(idx)[...,:3],(64,36),interpolation=cv2.INTER_AREA)
    finally:source.close()
    db=None
    if doc['nodes'][s['id']].get('audio'):
        pcm=assist._pcm(path,48000,1)
        first=round(at*48000)-audio._stream_offset(path)
        count=audio._at(s['start']+s['duration'],fps)-audio._at(s['start'],fps)
        start=first+max(0,count-4800) if end else first
        stop=first+count if end else first+min(count,4800)
        x=pcm[max(0,start):max(0,stop)]
        if x.size:db=round(float(20*np.log10(max(1e-6,np.sqrt((x*x).mean())))),4)
    return frame,db

def post(doc,root,p,t,publishing):
    v=doc.get('settings',{}).get(OP)
    if v is None:return
    keys(v,'observations accept jump_threshold db_threshold',OP)
    observations=v.get('observations',{})
    require(isinstance(observations,dict) and observations.keys()<=set(t['scores']),OP,'Unknown observed moment')
    for obs in observations.values():
        keys(obs,'wardrobe prop direction eyeline',OP)
        require(all(isinstance(v,str) and v.strip() for v in obs.values()),OP,'Expected text observations')
    jump=v.get('jump_threshold',.15); db=v.get('db_threshold',6)
    require(type(jump) in (int,float) and type(db) in (int,float) and
            0<=jump<=1 and db>=0 and np.isfinite(db),OP,'Invalid review thresholds')
    accepted=v.get('accept',{})
    require(isinstance(accepted,dict) and all(isinstance(reason,str) and reason.strip() for reason in accepted.values()),OP,'Exceptions require a reason')
    events=[];ids=set()
    for a,b in zip(t['shots'],t['shots'][1:]):
        i,j=a['id'],b['id']
        u,x=edge(a,True,doc,root,rat(p['fps']))
        w,y=edge(b,False,doc,root,rat(p['fps']))
        diff=round(float(np.abs(u-w).mean()),6)
        missing=[];problems=[]
        if a['source']==b['source'] and rat(a['at'])+rat(a['span'])!=rat(b['at']) and diff<=jump:problems.append('jump_cut')
        if x is None or y is None:missing.append('audio')
        elif abs(x-y)>db:problems.append('level_jump')
        for key in ('wardrobe','prop','direction','eyeline'):
            l,r=[observations.get(k,{}).get(key) for k in (i,j)]
            if l is None or r is None:missing.append(key)
            elif (l==r if key=='eyeline' else l!=r):problems.append(key)
        issues=[]
        for kind in problems:
            ref=f'{i}/{j}/{kind}';ids.add(ref)
            issues.append(dict(id=ref,kind=kind,accepted=ref in accepted,reason=accepted.get(ref)))
        events.append(dict(pair=[i,j],frame=b['start'],mean_abs_delta=diff,source_rms_dbfs=[x,y],issues=issues,unknown=missing))
    require(accepted.keys()<=ids,OP,'Unknown continuity exception','STALE_EXCEPTION')
    t['choices'][OP]=dict(events=events,basis='Source endpoints and 100 ms pre-mix PCM. Authored continuity labels assume reverse eyelines.')
story.ACTIONS[OP]=lambda x,d,r:x
story.POST.append(post)
