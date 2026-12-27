"""First-camera depth proxy from calibrated tracks, with explicit uncertainty."""
from functools import lru_cache
from fractions import Fraction
from copy import deepcopy
import cv2
import numpy as np
from . import story,media,trust
from .source import Source

OP='film_world'
@lru_cache(4)
def estimate(path,digest,i,j,focal):
    from .reconstruct import solve
    model=solve(path,i,j,focal)
    src=Source(path,Fraction(24))
    try: y=src.get(i)[...,:3]@np.array([.2126,.7152,.0722],np.float32)
    finally:src.close()
    w=np.maximum(y-np.percentile(y,90),0)
    r,c=np.indices(w.shape)
    model['highlight_centroid']=[float((w*c).sum()/max(w.sum(),1e-9)/w.shape[1]),
                                 float((w*r).sum()/max(w.sum(),1e-9)/w.shape[0])]
    model['source_sha256']=digest
    return model

def validate(x):
    story.keys(x,'moment first second focal_px move light subject',OP)
    story.require(story.ident(x.get('moment')) and type(x.get('first')) is type(x.get('second')) is int
                  and 0<=x['first']<x['second'],OP,'Expected a moment and two increasing frame indices')
    story.require(type(x.get('focal_px')) in (int,float) and 0<x['focal_px']<1e7,OP,
                  'Expected a positive focal length in pixels')
    def vector(v):
        return isinstance(v,list) and len(v)==3 and all(type(n) in (int,float) and abs(n)<=5 for n in v)
    for k in ['move','light']:
        story.require(vector(x.get(k,[0,0,0])),OP,'Expected 3-vector')
    if 'subject' in x:
        s=x['subject']
        story.keys(s,'box offset',OP)
        box=s.get('box')
        story.require(isinstance(box,list) and len(box)==4 and all(type(v) in (int,float) for v in box)
                      and vector(s.get('offset')),OP,'Expected a normalized box and a 3-vector offset')
        a,b,c,d=box
        story.require(0<=a<c<=1 and 0<=b<d<=1,OP,'Invalid subject')
    return x

def post(doc,root,p,trace,publishing):
    x=doc.get('settings',{}).get(OP)
    if x is None:return
    validate(x)
    layer=next((l for l in p['layers'] if l['id']==x['moment']),None)
    story.require(layer and layer['in']==x['first'],OP,'Reference must start the selected moment')
    path=media.local(root,p['assets'][layer['source']])
    model=deepcopy(estimate(path,trust.content(path),x['first'],x['second'],x['focal_px']))
    points=[list(u)+[pt[2]] for pt,u in zip(model['points'],model['uv1'],strict=True)]
    layer['world']=dict(parameters=x,depth=points)
    trace['choices'][OP]=dict(camera=model,approximation='Nearest measured depth, reference camera, brightest-region centroid. Light source and depth between tracks are unknown.')
    trace['synthetic'].append(dict(operation=OP,region='full frame',start=layer['start'],duration=layer['duration'],
        moment=layer['id'],reason='Estimated geometry, light and nearest visible pixel fill at disocclusions'))

def nearest(mask):
    _,labels=cv2.distanceTransformWithLabels(mask,cv2.DIST_L2,5,labelType=cv2.DIST_LABEL_PIXEL)
    lookup=np.zeros(int(labels.max())+1,dtype=np.int64)
    valid=np.flatnonzero(mask.ravel()==0)
    lookup[labels.ravel()[valid]]=valid
    return lookup[labels]

def render(rgba,config):
    x=validate(config['parameters'])
    h,w=rgba.shape[:2]
    f=float(x['focal_px'])
    z=np.zeros((h,w),np.float32)
    for a,b,depth in config['depth']:
        z[min(h-1,max(0,round(b))),min(w-1,max(0,round(a)))]=depth
    story.require(np.any(z>0) and f>0,OP,'No positive depth')
    z=cv2.GaussianBlur(z.ravel()[nearest((z<=0).astype('uint8'))],(0,0),2)
    Y,X=np.indices((h,w),dtype=np.float32)
    xyz=np.stack(((X-w/2)*z/f,(Y-h/2)*z/f,z),axis=-1)
    color=rgba.copy()
    if 'light' in x:
        dy,dx=np.gradient(xyz,axis=(0,1))
        normal=np.cross(dx,dy)
        normal/=np.maximum(np.linalg.norm(normal,axis=2,keepdims=True),1e-8)
        L=np.array(x['light'],np.float32)
        color[...,:3]*=(.35+np.maximum(normal@L,0))[...,None]
    if 'subject' in x:
        a,b,c,d=x['subject']['box']
        xyz[(X>=a*w)&(Y>=b*h)&(X<c*w)&(Y<d*h)]+=np.float32(x['subject']['offset'])
    xyz-=np.float32(x.get('move',[0,0,0]))
    Z=xyz[...,2]
    tx=np.rint(f*xyz[...,0]/np.maximum(Z,1e-6)+w/2)
    ty=np.rint(f*xyz[...,1]/np.maximum(Z,1e-6)+h/2)
    valid=(Z>0)&(tx>=0)&(tx<w)&(ty>=0)&(ty<h)
    idx=np.flatnonzero(valid)
    story.require(len(idx)>0,OP,'Camera outside observed volume')
    # Float32 cannot address all individual pixels of an 8K image.
    target=ty[valid].astype('int64')*w+tx[valid].astype('int64')
    # Resolve occlusion by sorting first on destination and then ascending depth.
    order=np.lexsort((idx,Z[valid],target))
    keep=order[np.r_[True,np.diff(target[order])!=0]]
    index=np.full(h*w,-1,np.int64)
    index[target[keep]]=idx[keep]
    fill=nearest((index.reshape(h,w)<0).astype('uint8'))
    return color.reshape(-1,4)[index[fill]]

story.ACTIONS[OP]=lambda x,d,r:validate(x)
story.POST.append(post)
