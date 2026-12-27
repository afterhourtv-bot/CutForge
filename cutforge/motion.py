"""Flow-compensated temporal operations and calibrated object-space grade windows."""
from fractions import Fraction

import cv2
import numpy as np

from .curves import fields,number
from .trust import Failure

def _flow(a,b):
    def luma(x):
        y=x[...,0]*.2126+x[...,1]*.7152+x[...,2]*.0722
        return np.ascontiguousarray(y*255,dtype=np.float32)
    return cv2.calcOpticalFlowFarneback(luma(a),luma(b),None,.5,4,19,4,7,1.5,0)

def _sample(x,field):
    yy,xx=np.indices(field.shape[:2],dtype=np.float32)
    return cv2.remap(x,xx+field[...,0],yy+field[...,1],cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REFLECT_101)

def _clean(reader,index,opts):
    frame=reader.get(index)
    if not opts:
        return frame
    radius=opts.get('radius',1)
    strength=opts.get('strength',.8)
    sigma=opts.get('threshold',.06)
    total=frame[...,:3].copy()
    norm=np.ones((*total.shape[:2],1),dtype=np.float32)
    for other in range(max(index-radius,0),min(reader.frames,index+radius+1)):
        if other==index:
            continue
        neighbor=reader.get(other)
        forward=_flow(frame,neighbor)
        backward=_sample(_flow(neighbor,frame),forward)
        registered=_sample(neighbor,forward)
        residual=np.mean((registered[...,:3]-frame[...,:3])**2,axis=-1,keepdims=True)
        disagreement=np.sum((forward+backward)**2,axis=-1,keepdims=True)
        w=np.exp(-residual/(2*sigma*sigma)-disagreement/2)*(strength/abs(index-other))
        total+=registered[...,:3]*w
        norm+=w
    frame=frame.copy()
    frame[...,:3]=total/norm
    return frame

def check(c,reader,fps):
    if c.get('retime','nearest') not in ('nearest','optical_flow'):
        raise ValueError('retime must be optical_flow or nearest')
    if 'temporal_nr' in c:
        opts=c['temporal_nr']
        fields(opts,'radius strength threshold','temporal_nr')
        number(opts.get('radius',1),1,4,'temporal_nr.radius',True)
        number(opts.get('strength',.8),0,4,'temporal_nr.strength')
        number(opts.get('threshold',.06),.00001,4,'temporal_nr.threshold')
    if 'temporal_nr' in c or c.get('retime')=='optical_flow':
        if reader.frames is None or reader.frames<2:
            raise Failure('NO_NEIGHBORS','temporal','Temporal operations require a moving source')
        if c.get('retime')=='optical_flow':
            for k in (0,c['duration']-1):
                if not 0<=position(c,k,reader.fps/fps)<=reader.frames-1:
                    raise Failure('INSUFFICIENT_HANDLES','optical_flow','Source lacks a required neighboring frame',clip=c['id'])

def position(c,t,ratio):
    tick=c.get('hold',t+c.get('offset',0))
    if 'speed_ramp' in c:
        from .ramp import displacement
        return c.get('in',0)+displacement(c['speed_ramp'],tick)*ratio
    return c.get('in',0)+tick*Fraction(str(c.get('speed',1)))*ratio

def read(reader,c,local,fps):
    pos=position(c,local,reader.fps/fps)
    i=int(pos//1)
    a=_clean(reader,i,c.get('temporal_nr'))
    if pos==i or c.get('retime')!='optical_flow':
        return a
    b=_clean(reader,i+1,c.get('temporal_nr'))
    t=np.float32(pos-i)
    return interpolate(a,b,t)

def interpolate(a,b,t):
    ab=_flow(a,b)
    ba=_flow(b,a)
    # Approximate inverse warps at time t using both forward and backward motion.
    left=_sample(a,-(1-t)*t*ab+t*t*ba)
    right=_sample(b,(1-t)**2*ab-(1-t)*t*ba)
    return (1-t)*left+t*right

def track_window(op):
    """Solve pose from measured 3D-to-2D correspondences, then project three window axes."""
    fields(op,'op id node width height camera xyz observations axes max_error feather shape','track_window')
    w=number(op['width'],1,32768,'width',True)
    h=number(op['height'],1,32768,'height',True)
    k=np.array(op['camera'],np.float64)
    pts=np.array(op['xyz'],np.float64)
    axes=np.array(op['axes'],np.float64)
    if (k.shape!=(3,3) or axes.shape!=(3,3) or pts.ndim!=2 or pts.shape[1]!=3 or
        len(pts)<6 or min(k[0,0],k[1,1])<=0 or not np.array_equal(k[2],[0,0,1]) or
        not all(np.isfinite(x).all() for x in (k,pts,axes))):
        raise ValueError('Expected camera intrinsics, six or more XYZ landmarks and three XYZ axis points')
    tol=number(op.get('max_error',2),0,100,'max_error')
    keys={f:[] for f in ['x','y','width','height','rotation']}
    report=[]
    for frame,xy in op['observations']:
        if type(frame)!=int or frame<0 or report and frame<=report[-1]['frame']:
            raise ValueError('Track frames must increase')
        uv=np.array(xy,np.float64)
        if uv.shape!=(len(pts),2) or not np.isfinite(uv).all():
            raise ValueError('Expected one measured image point for each XYZ landmark')
        ok,r,t=cv2.solvePnP(pts,uv,k,None,flags=cv2.SOLVEPNP_ITERATIVE)
        if not ok or np.min((np.vstack([pts,axes]) @ cv2.Rodrigues(r)[0].T + t.ravel())[:,2])<=0:
            raise Failure('POSE_LOST','track_window','3D pose is not visible',frame=frame)
        def project(p):
            return cv2.projectPoints(p,r,t,k,None)[0].reshape(-1,2)
        rms=float(np.sqrt(np.mean(np.sum((project(pts)-uv)**2,axis=1))))
        if not np.isfinite(rms) or rms>tol:
            raise Failure('POSE_ERROR','track_window','Reprojection error exceeds tolerance',frame=frame)
        p,a,b=project(axes)
        values=[p[0]/w,p[1]/h,2*np.linalg.norm(a-p)/w,2*np.linalg.norm(b-p)/h,
                np.degrees(np.arctan2(*(a-p)[::-1]))]
        for name,val in zip(keys,values):
            keys[name].append([frame,float(val)])
        report.append(dict(frame=frame,rms_pixels=rms,rotation=r.ravel().tolist(),translation=t.ravel().tolist()))
    if not report:
        raise ValueError('No measured points')
    keys['shape']=op.get('shape','ellipse')
    keys['feather']=op.get('feather',.05)
    return keys,report

def bind(project,op):
    from copy import deepcopy
    p=deepcopy(project)
    matches=[c for c in p['layers'] if c['id']==op['id']]
    if len(matches)!=1:
        raise ValueError('Tracking requires one existing shot')
    clip=matches[0]
    nodes=[n for n in clip.get('effects',[]) if n.get('name')==op['node']]
    if len(nodes)!=1:
        raise ValueError('Missing named grade for tracking')
    mask,measurements=track_window(op)
    if measurements[-1]['frame']>=clip['duration']:
        raise ValueError('Track exceeds clip')
    for field in ('x','y','width','height','rotation'):
        for key in mask[field]:
            key[0]+=clip.get('offset',0)
    nodes[0]['mask']=mask
    return p
