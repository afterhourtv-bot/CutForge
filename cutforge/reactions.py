"""Record voluntary reactions against the reviewed cut. Never activate sensors."""
from . import story,trust,timecode
from .story import keys,require,rat
OP='film_reactions'

def notes(doc,root,p,t,publishing):
    v=doc.get('settings',{}).get(OP)
    if v is None:return
    keys(v,'consent events',OP)
    require(v['consent'] is True,OP,'Only explicitly shared reactions can be recorded','CONSENT_REQUIRED')
    require(isinstance(v['events'],list) and v['events'],OP,'No shared events')
    rows=[];fps=rat(p['fps'])
    for x in v['events']:
        keys(x,'kind moment offset text target lag',OP)
        kind=x['kind'];k=x['moment']
        require(kind in ('pause','rewind','spoken','facial') and
                (kind not in ('spoken','facial') or isinstance(x.get('text'),str) and x['text'].strip()),
                OP,'Expected reaction or supplied transcript')
        s=next((s for s in t['shots'] if s['id']==k),None)
        require(s,OP,'Moment missing in this cut','STALE_REACTION')
        lag=rat(x.get('lag',0))
        at=rat(x['offset'])-lag
        require(lag>=0 and 0<=at<rat(s['span']),OP,'Reaction outside moment')
        frame=s['start']+int(at*fps)
        require(frame<s['start']+s['duration'],OP,'No frame at this presentation time')
        destination={}
        if kind=='rewind':
            target=rat(x['target'])
            require(0<=target<min(rat(x['offset']),rat(s['span']),s['duration']/fps),
                    OP,'Provide the seek destination relative to the same moment')
            destination['target_frame']=s['start']+int(target*fps)
        else:require('target' not in x,OP,'Only a rewind has a destination')
        try:
            tc=timecode.format_tc(frame,fps,drop=fps in timecode._DROP)
        except ValueError:
            tc=None  # The output clock cannot be represented with a two-digit frame field.
        rows.append(dict(event=x,frame=frame,timecode=tc,**destination,
                         moment=k,source_seconds=str(rat(s['at'])+at),presentation_seconds=str(frame/fps)))
    t['choices'][OP]=dict(notes=rows,basis='Shared pre-seek position less declared response latency. No inference of cause.')
story.ACTIONS[OP]=lambda x,d,r:x
story.POST.append(notes)
