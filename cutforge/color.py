"""Serial float32 grading and effects with per-node animated windows."""
from .floatgrade import validate_cdl, validate_lut, apply_cube, apply_cdl
import cv2
import numpy as np
from .curves import control, fields, sample
from . import film, wheels, secondary, seeds, graph

_META = {'name','enabled','qualifier','mask','mix'}


def body(node):
    return {k:v for k,v in node.items() if k not in _META and
            (k!='space' or node.get('op')=='lut')}


NODES = {
    'grade': {'exposure':(-8,8), 'contrast':(0,4), 'saturation':(0,4),
              'warmth':(-1,1),'tint':(-1,1),'lift':(-1,1),'gamma':(.1,5),
              'gain':(0,8),'shadows':(-1,1),'highlights':(-1,1)},
    'vignette': {'amount':(-1,1)},
    'blur': {'radius':(0,100)},
    'glow': {'radius':(0,100),'threshold':(0,1),'amount':(0,8)},
    'sharpen': {'radius':(0,10),'amount':(0,5)},
    **film.PARAMS, 'wheels':{}, 'log_wheels':{}, 'curves':{},
    'lut': {}, 'cdl': {},
    **{k:{} for k in graph.OPS},'warper':{},'hdr_wheels':{},
    'pixelate': {'block':(1,512)},
}
WINDOW = {'x':(-8,8),'y':(-8,8),'width':(.0001,16),'height':(.0001,16),
          'feather':(0,1),'rotation':(-36000,36000)}


def check_mask(m):
    fields(m,'shape invert '+' '.join(WINDOW),'mask')
    if m.get('shape','ellipse') not in ('ellipse','rect') or type(m.get('invert',False)) is not bool:
        raise ValueError('Invalid mask shape or invert')
    for key, limits in WINDOW.items():
        if key in m:
            control(m[key], *limits, key)


def check_nodes(nodes, assets, depth=0):
    if not isinstance(nodes, list):
        raise ValueError('effects must be a list')
    names=set()
    for node in nodes:
        if not isinstance(node,dict) or node.get('op') not in NODES:
            raise ValueError(f'Unknown color node {node!r}')
        op = node['op']
        if 'name' in node:
            label=node['name']
            if not isinstance(label,str) or not label.strip() or label in names:
                raise ValueError('Node names must be unique within a stack')
            names.add(label)
        if type(node.get('enabled',True)) is not bool:
            raise ValueError('enabled must be boolean')
        if 'qualifier' in node:
            secondary.check_key(node['qualifier'])
        options = dict(NODES[op],mix=(0,1))
        if 'space' in node and (op not in ('lut','cdl','wheels','grade','curves','warper') or
                node['space'] not in ('working','ACEScg','ACEScct','ACES2065-1')):
            raise ValueError('Unsupported grading space for '+op)
        if op in ('grain','gate_weave'):
            seeds.fixed(node.get('seed',0),op)
        if op in graph.OPS:
            if op=='outside' and not ('mask' in node or 'qualifier' in node):
                raise ValueError('Outside nodes need a mask or qualifier to invert')
            graph.check(body(node),assets,depth)
        elif op=='warper':
            secondary.check_warper(body(node))
        elif op=='hdr_wheels':
            wheels.check_hdr(body(node))
        elif op=='lut':
            validate_lut(body(node),assets)
        elif op=='cdl':
            validate_cdl(body(node),assets)
        elif op in ('wheels','log_wheels'):
            wheels.check(body(node))
        elif op=='curves':
            secondary.check_curves(body(node))
        else:
            fields(body(node),'op '+' '.join(options),'effect')
        for key, limits in options.items():
            if key in node:
                control(node[key], *limits, key)
        if 'mask' in node:
            check_mask(node['mask'])


def mask(m, w, h, t, ease):
    def v(k,d):
        return sample(m.get(k,d),t,ease)
    y,x = np.ogrid[:h,:w]
    x = x.astype(np.float32)+.5-w*v('x',.5)
    y = y.astype(np.float32)+.5-h*v('y',.5)
    angle = np.deg2rad(v('rotation',0))
    c,s = float(np.cos(angle)),float(np.sin(angle))
    u = (c*x+s*y)*(2/(w*v('width',.5)))
    vpos = (c*y-s*x)*(2/(h*v('height',.5)))
    if m.get('shape') == 'rect':
        d = np.maximum(np.abs(u),np.abs(vpos))
    else:
        d = np.sqrt(u*u+vpos*vpos)
    f = v('feather',0)
    a = ((1-d)/f+.5).clip(0,1) if f else (d<=1).astype(np.float32)
    if f:
        a *= a*(3-2*a)
    return (1-a if m.get('invert') else a)[...,None]


def luma(im,linear=False):
    return cv2.transform(im, (wheels._AP1 if linear else wheels._REC709)[None,:])[...,None]


def blur(im, radius):
    if radius<=0:
        return im
    h,w = im.shape[:2]
    if radius>6 and min(w,h)>10:
        s = max(1, int(radius/3))
        thumb = cv2.resize(im,(max(1,w//s),max(1,h//s)),interpolation=cv2.INTER_AREA)
        return cv2.resize(cv2.GaussianBlur(thumb,(0,0),radius/s),(w,h),interpolation=cv2.INTER_LINEAR)
    return cv2.GaussianBlur(im,(0,0),radius)


def effects(img, nodes, t, assets, ease='linear', linear=False, management=None):
    h,w = img.shape[:2]
    for index,n in enumerate(nodes):
        if not n.get('enabled',True):
            continue
        op = n['op']
        def v(k,d):
            return sample(n.get(k,d),t,ease)
        original=img
        managed=management is not None and management.active
        default=management.grading if managed and op in ('grade','wheels','curves','cdl','warper') else 'working'
        space=n.get('space',default)
        if not managed and space!='working':
            raise ValueError('Explicit ACES grade space needs active color management')
        convert=space not in ('working','ACEScg')
        if convert:
            if op=='grade' and 'exposure' in n:
                img=img*2**v('exposure',0)
            img=management.transform(img,'ACEScg',space)
        if op in graph.OPS:
            result=graph.render(img,n,t,assets,ease,linear,management)
        elif op=='hdr_wheels':
            result=wheels.process_hdr(img,n,t,ease,linear)
        elif op=='warper':
            result=secondary.warp_color(img,n)
        elif op=='grade':
            main = v('gain',1)*(1 if convert else 2**(v('exposure',0)/(1 if linear else 2.2)))
            temp, tint = v('warmth',0)*.25, v('tint',0)*.25
            gain = np.array([1+temp,1-tint,1-temp],np.float32)*main
            result = (img*gain+v('lift',0)-.42)*v('contrast',1)+.42
            if 'shadows' in n or 'highlights' in n:
                l = luma(result,linear).clip(0,1)
                result += (1-l)**2*v('shadows',0) + l*l*v('highlights',0)
            if 'gamma' in n:
                result=np.copysign(np.power(np.abs(result),1/v('gamma',1)),result)
            if 'saturation' in n:
                sat = v('saturation',1)
                result = result*sat+luma(result,linear)*(1-sat)
        elif op=='lut':
            result = apply_cube(img,validate_lut(body(n),assets),n.get('interpolation','tetrahedral'))
        elif op=='cdl':
            result = apply_cdl(img,validate_cdl(body(n),assets))
        elif op in film.PARAMS:
            params={key:v(key,0) for key in film.PARAMS[op] if key in n}
            result = film.apply_film(img,op,params,t,index,linear)
        elif op in ('wheels','log_wheels'):
            result = wheels.process(img,body(n),t,ease,linear)
        elif op=='curves':
            result = secondary.apply_curves(img,n)
        elif op=='vignette':
            y,x = np.ogrid[:h,:w]
            dist = ((x.astype(np.float32)+.5)/w-.5)**2+((y.astype(np.float32)+.5)/h-.5)**2
            result = img*(1-v('amount',.4)*(dist*2)**1.5)[...,None]
        elif op=='blur':
            result = blur(img,v('radius',6))
        elif op=='glow':
            result = img + blur(np.maximum(img-v('threshold',.65),0),v('radius',12))*v('amount',.5)
        elif op=='sharpen':
            result = img + (img-blur(img,v('radius',1)))*v('amount',.5)
        elif op=='pixelate':
            block = round(v('block',20))
            thumb = cv2.resize(img,(max(1,w//block),max(1,h//block)),interpolation=cv2.INTER_AREA)
            result = cv2.resize(thumb,(w,h),interpolation=cv2.INTER_NEAREST)
        else:
            raise ValueError(f'Unsupported effect {op}')
        if convert:
            result=management.transform(result,space,'ACEScg')
        img=original
        mix=graph.selection(img,n,t,ease,linear)
        img = result if np.isscalar(mix) and mix==1 else img+(result-img)*mix
        if img.dtype != np.float32 or not np.isfinite(img).all():
            raise ValueError(f'Invalid output from node {op} at frame {t}')
    return img
