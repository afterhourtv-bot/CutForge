"""Opt-in viewer compilation. Never request or infer an identity."""
from copy import deepcopy
from . import story,trust
from .story import keys,require,rat
OP='film_viewer'

def frozen(doc,keep_empty=False):
    base=deepcopy(doc)
    if 'settings' in base:
        base['settings'].pop(OP,None)
        if not base['settings'] and not keep_empty:base.pop('settings')
    return trust.digest(base)

def consent(doc,root,out,t):
    x=doc.get('settings',{}).get(OP)
    if x is None:return
    keys(x,'consent master_hash attention_seconds knowledge maximum_intensity moments',OP)
    require(x['consent'] is True,OP,'Explicit opt-in required','CONSENT_REQUIRED')
    require(x.get('master_hash') in (frozen(doc),frozen(doc,keep_empty=True)),
            OP,'Consent does not cover this version','CONSENT_STALE')
    limit=rat(x['attention_seconds'])
    def unit(v):
        return type(v) in (int,float) and 0<=v<=1
    require(unit(x.get('knowledge')) and unit(x.get('maximum_intensity')) and limit>0,OP,'Bad viewer preferences')
    fps=rat(out['fps'])
    frames=int(limit*fps)
    require(frames>0,OP,'Attention limit shorter than one output frame','VIEWER_DURATION')
    limit=frames/fps
    info=x['moments']
    require(info.keys()==story.arrange(doc)['scores'].keys(),OP,'Classify every moment before adapting')
    removed={};shortened={}
    for k,a in info.items():
        keys(a,'intensity explanation_until',OP)
        require(unit(a.get('intensity')) and unit(a.get('explanation_until',1)),OP,'Invalid moment rating')
        m=doc['nodes'][k]
        if a['intensity']>x['maximum_intensity']:removed[k]='intensity'
        elif x['knowledge']>a.get('explanation_until',1):removed[k]='already known'
        elif rat(m['span'])>limit:
            shortened[k]=[m['span'],str(limit)]
            m['span']=str(limit)
    rules=doc.setdefault('rules',{})
    rules['exclude']=sorted(set(rules.get('exclude',[]))|removed.keys())
    left=len(info)-len(rules['exclude'])
    require(left,OP,'No suitable moments','NO_SAFE_SELECTION')
    if 'limit' in rules:rules['limit']=min(left,rules['limit'])
    t['choices'][OP]=dict(frozen=x['master_hash'],consent=True,removed=removed,shortened=shortened,
                          evidence='Supplied ratings and explicit consent for this input master')

def verify(doc,root,p,t,publishing):
    """Other rules and synthetic extensions may alter the final cut length."""
    x=doc.get('settings',{}).get(OP)
    if x is None:return
    maximum=int(rat(x['attention_seconds'])*rat(p['fps']))
    for shot in t['shots']:
        duration=shot['duration']+shot.get('extension_frames',0)
        require(duration<=maximum,OP,'Compiled moment exceeds viewer limit','VIEWER_DURATION',
                moment=shot['id'],maximum_frames=maximum,actual_frames=duration)
        require(shot['id'] not in t['choices'][OP]['removed'],OP,
                'Excluded moment entered the compiled cut','NO_SAFE_SELECTION',moment=shot['id'])

story.ACTIONS[OP]=lambda x,d,r:x
story.PRE.insert(0,consent)
story.POST.append(verify)
