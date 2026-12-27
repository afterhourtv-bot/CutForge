"""Shape-preserving cubic channel curves and float hue/saturation/luma keys."""
import numpy as np
import cv2
from .curves import fields,number


def check_curves(node):
    fields(node,'op master red green blue hue_vs_hue hue_vs_sat','curves')
    if len(node)<2:
        raise ValueError('Curves need a master or channel')
    for k, points in node.items():
        if k=='op':
            continue
        if not isinstance(points,list) or not 2<=len(points)<=256:
            raise ValueError('Expected 2–256 curve points')
        last = -np.inf
        for pair in points:
            if not isinstance(pair,list) or len(pair)!=2:
                raise ValueError('Expected [x,y] control point')
            for val in pair:
                number(val,-1e5,1e5,'control point')
            if k.startswith('hue_vs_'):
                number(pair[0],0,360,'hue angle')
                number(pair[1],0 if k=='hue_vs_sat' else -360,4 if k=='hue_vs_sat' else 360,k)
                if pair[0]==360 and points[0][0]==0 and pair[1]!=points[0][1]:
                    raise ValueError('0 and 360 degrees must match')
            x = np.float32(pair[0])
            if x<=last:
                raise ValueError('Each curve requires strictly increasing inputs')
            last=x


def spline(pixels,points):
    # Monotone Hermite tangents. Extend the boundary tangents to avoid clipping HDR.
    x,y=np.array(points,np.float64).T
    h=np.diff(x)
    d=np.diff(y)/h
    m=np.zeros_like(x)
    m[0],m[-1]=d[0],d[-1]
    same=d[1:]*d[:-1]>0
    w1,w2=2*h[1:]+h[:-1],h[1:]+2*h[:-1]
    m[1:-1][same]=(w1[same]+w2[same])/(w1[same]/d[:-1][same]+w2[same]/d[1:][same])
    out=np.empty_like(pixels)
    for row in range(0,len(pixels),64):
        v=pixels[row:row+64]
        k=np.searchsorted(x,v,side='right').clip(1,len(x)-1)-1
        u=((v-x[k])/h[k]).clip(0,1)
        value=(1-u)**2*((1+2*u)*y[k]+u*h[k]*m[k])+u*u*((3-2*u)*y[k+1]+(u-1)*h[k]*m[k+1])
        value+=np.minimum(v-x[0],0)*m[0]+np.maximum(v-x[-1],0)*m[-1]
        out[row:row+64]=value
    return out


def apply_curves(image,node):
    out=spline(image,node['master']) if 'master' in node else image.copy()
    for i,k in enumerate(('red','green','blue')):
        if k in node:
            out[...,i]=spline(out[...,i],node[k])
    if 'hue_vs_hue' in node or 'hue_vs_sat' in node:
        def shift(h,s):
            def curve(name,default):
                if name not in node:
                    return default
                x,y=np.asarray(node[name]).T
                return np.interp(h,x,y,period=360).astype(np.float32)
            return h+curve('hue_vs_hue',0),s*curve('hue_vs_sat',1)
        out=_chroma(out,shift)
    return out


def _chroma(image,shift):
    # Offset each negative-valued pixel before conversion so chroma controls
    # preserve the floor and do not clip scene-linear highlights.
    base=np.minimum(image.min(axis=-1,keepdims=True),0)
    h,s,v=cv2.split(cv2.cvtColor(image-base,cv2.COLOR_RGB2HSV))
    h,s=shift(h,s)
    hsv=cv2.merge((h%360,s,v))
    return cv2.cvtColor(hsv,cv2.COLOR_HSV2RGB)+base


def check_warper(n):
    fields(n,'op points','warper')
    if not isinstance(n.get('points'),list) or not 1<=len(n['points'])<=64:
        raise ValueError('Color warper needs 1–64 points')
    for point in n['points']:
        fields(point,'hue saturation radius delta_hue delta_sat','warper control')
        for k,lo,hi in (('hue',0,360),('saturation',0,1),('radius',.001,2),
                        ('delta_hue',-360,360),('delta_sat',-1,1)):
            number(point.get(k,0 if k.startswith('delta_') else None),lo,hi,k)


def warp_color(img,n):
    def shift(h,s):
        x,y=cv2.polarToCart(s,h,angleInDegrees=True)
        dh=ds=0
        for p in n['points']:
            angle=np.deg2rad(p['hue'])
            u,v=np.float32(np.cos(angle)*p['saturation']),np.float32(np.sin(angle)*p['saturation'])
            w=np.maximum(0,1-((x-u)**2+(y-v)**2)/(p['radius']**2))
            w=w*w*(3-2*w)
            dh=dh+w*p.get('delta_hue',0)
            ds=ds+w*p.get('delta_sat',0)
        return h+dh,np.maximum(s+ds,0)
    return _chroma(img,shift)


def check_key(q):
    fields(q,'hue width feather saturation luma lightness model softness invert','qualifier')
    for name,hi in [('hue',360),('width',360),('feather',180),('softness',1)]:
        if name in q:
            number(q[name],0,hi,name)
    if type(q.get('invert',False)) is not bool:
        raise ValueError('Expected boolean invert')
    if q.get('model','hsv') not in ('hsl','hsv'):
        raise ValueError('Expected hsl or hsv qualifier model')
    for name in ('saturation','luma','lightness'):
        if name in q:
            pair=q[name]
            if not isinstance(pair,list) or len(pair)!=2:
                raise ValueError('Expected [low,high]')
            lo,hi=(0,1) if name=='saturation' else (-1e5,1e5)
            number(pair[0],lo,hi,name)
            number(pair[1],pair[0],hi,name)


def _soft(distance,falloff):
    if falloff==0:
        return (distance>=0).astype(np.float32)
    a=(1+distance/falloff).clip(0,1)
    return a*a*(3-2*a)


def matte(image,q,linear):
    h,s,_=cv2.split(cv2.cvtColor(np.maximum(image,0),cv2.COLOR_RGB2HSV))
    a=np.ones_like(h)
    if 'hue' in q or 'width' in q:
        delta=np.abs((h-q.get('hue',0)+180)%360-180)
        a *= _soft(q.get('width',30)/2-delta,q.get('feather',5))*(s>1e-6)
    if 'lightness' in q or q.get('model')=='hsl':
        lo,hi=image.min(-1),image.max(-1)
        light=(hi+lo)*.5
        if q.get('model')=='hsl':
            s=(hi-lo)/np.maximum(1-np.abs(2*light-1),1e-7)
    for k in ('saturation','luma','lightness'):
        if k not in q:
            continue
        weights=[.27222872,.67408177,.05368952] if linear else [.2126,.7152,.0722]
        v=s if k=='saturation' else light if k=='lightness' else cv2.transform(image,np.array([weights],np.float32))
        low,high=q[k]
        a *= _soft(np.minimum(v-low,high-v),q.get('softness',.02))
    return (1-a if q.get('invert') else a)[...,None]
