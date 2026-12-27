"""Local, deterministic synthetic source regions. No network or model calls."""
from copy import deepcopy
import cv2,numpy as np
from . import story,motion,trust
from .story import keys,require,rat
OP='film_synthesis'

def validate(regions):
    require(isinstance(regions,list) and 0<len(regions)<=64,OP,'Declare one or more synthetic regions')
    for item in regions:
        require(isinstance(item,dict) and 'kind' in item,OP,'Missing synthetic region kind')
        keys(item,'kind box top bottom' if item.get('kind')=='sky' else 'kind box',OP)
        require(isinstance(item.get('box'),list) and len(item['box'])==4 and
                all(type(v) in (int,float) for v in item['box']),OP,'Expected four source coordinates')
        a,b,c,d=item['box']
        require(0<=a<c<=1 and 0<=b<d<=1,OP,'Invalid normalized source rectangle')
        if item['kind']=='sky':
            for f in ('top','bottom'):
                require(isinstance(item.get(f),list) and len(item[f])==3 and
                        all(type(v) in (int,float) and 0<=v<=16 for v in item[f]),OP,'Expected RGB sky values')
        else:require(item['kind'] in ('remove','clean') and (c-a)*(d-b)<.95,OP,'Require surrounding image for inpainting')

def render(x,items):
    x=x.copy()
    h,w=x.shape[:2]
    for s in items:
        i,j,k,l=map(int,np.round(np.array(s['box'])*[w,h,w,h]))
        require(k>i and l>j,OP,'Empty rectangle at source resolution')
        if s['kind']=='sky':
            x[j:l,i:k,:3]=np.linspace(s['top'],s['bottom'],l-j,dtype=np.float32)[:,None,:]
        else:
            mask=np.zeros((h,w),np.uint8);mask[j:l,i:k]=255
            if s['kind']=='clean':
                low=cv2.GaussianBlur(x[...,:3],(0,0),2)
                x[j:l,i:k,:3]=low[j:l,i:k]
            else:
                require((k-i)*(l-j)<w*h,OP,'No surrounding pixels remain at source resolution')
                for c in range(3):
                    x[...,c]=cv2.inpaint(x[...,c],mask,3,cv2.INPAINT_NS)
    return x

def predict(reader,idx,local,rate):
    require(idx>0,OP,'Need a pair of source frames')
    last=reader.get(idx)
    return motion._sample(last,motion._flow(last,reader.get(idx-1))*float((local+1)*rate))

def extend(doc,k,layer,s,p,t,fps,rate):
    v=doc.get('settings',{}).get(OP)
    if v is None:return 0
    keys(v,'moments',OP)
    require(isinstance(v.get('moments'),dict) and v['moments'] and
            v['moments'].keys()<=set(t['order']),OP,'Unknown or excluded moment')
    if k not in v['moments']:return 0
    action=v['moments'][k]
    keys(action,'regions extend',OP)
    try:
        n=rat(action.get('extend',0))
    except (ValueError,ZeroDivisionError) as exc:
        raise trust.Failure('STORY_INVALID',OP,'Invalid extension length') from exc
    require(0<=n<=2 and (n or action.get('regions')),OP,'Require regions or up to two seconds of extension')
    if 'regions' in action:
        validate(action['regions'])
        layer['generated_regions']=action['regions']
        for region in action['regions']:
            t['synthetic'].append(dict(operation=OP,moment=k,start=s['start'],duration=s['duration'],
                                      region=region,coordinates='source normalized'))
    if n:
        frames=round(n*fps)
        require(frames and 'exposure' not in layer and 'film_world' not in doc['settings'],OP,'Extension needs discrete observed exposures')
        idx=layer['in']+int((s['duration']-1)*rate/fps)
        require(idx>layer['in'],OP,'Insufficient observed frames')
        extra=deepcopy(layer)
        extra.update(id='extend_'+k,start=s['start']+s['duration'],duration=frames,speed=0,extrapolate=True)
        extra['in']=idx
        p['layers'].append(extra)
        t['synthetic'].append(dict(operation=OP,moment=k,start=extra['start'],duration=frames,region='full frame',kind='motion extrapolation',audio='silence'))
        s['extension_frames']=frames
    t['choices'][OP]=v
    if not n:return 0
    # Align the next cut with the exact end of this extension. Adding a whole
    # frame to a half-frame boundary can otherwise round to zero or two frames.
    elapsed=rat(s['span'])
    for previous in reversed(t['shots'][:-1]):
        if 'extension_frames' in previous:
            elapsed+=(previous['start']+previous['duration']+previous['extension_frames'])/fps
            break
        elapsed+=rat(previous['span'])
    return (extra['start']+frames)/fps-elapsed

story.ACTIONS[OP]=lambda x,d,r:x
