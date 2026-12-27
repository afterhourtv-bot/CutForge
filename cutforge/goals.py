"""Explicit constraints. Preserve in-gamut colors and compress along constant hue."""
from fractions import Fraction
import math
import numpy as np
from .story import ACTIONS,PRE,keys,require,rat,arrange
from . import media
from .source import Source

OP='film_goals'
def solve(doc,root,out,t):
    x=doc.get('settings',{}).get(OP)
    if x is None:return
    keys(x,'lufs ceiling minimum_seconds framing legal_gamut margin overrides',OP)
    override=x.get('overrides',{})
    keys(override,'lufs ceiling minimum_seconds framing legal_gamut margin',OP)
    params={k:v for k,v in x.items() if k!='overrides'}
    params.update(override)
    log=dict(resolved=params,overrides=override,decisions=[])
    t['choices'][OP]=log
    if 'lufs' in params:
        mix=out.setdefault('mix',{})
        mix.update(target_lufs=params['lufs'],peak_db=params.get('ceiling',-1),tolerance_lu=1.)
        log['decisions'].append(dict(target=mix,reason='Use the requested integrated loudness and true peak ceiling'))
    elif 'ceiling' in params:require(False,OP,'Provide a loudness goal with the ceiling')
    floor=rat(params.get('minimum_seconds',0))
    require(floor>=0 and type(params.get('legal_gamut',False)) is bool,OP,'Invalid constraint')
    if params.get('legal_gamut'):
        margin=params.get('margin',.045)
        require(type(margin) in (float,int) and 0<=margin<=.15,OP,'Invalid signal margin')
        out['gamut_goal']=dict(margin=margin)
        log['decisions'].append(dict(reason='Preserve hue and safe midtones. Reserve codec headroom around high-contrast edges',range=[64,940],margin=margin,neighborhood=5))
    if floor:
        fps=rat(out['fps'])
        require(1<=fps<=240,OP,'Unsupported output rate')
        minimum=math.ceil(floor*fps)
        cursor=Fraction(0)
        # The compiler rounds cumulative boundaries. A fractional minimum
        # rounded separately could otherwise yield a short cut or a zero span.
        for k in arrange(doc)['order']:
            m=doc['nodes'][k]
            current=rat(m['span'])
            span=max(floor,current)
            end=round(cursor*fps)+minimum
            if round((cursor+span)*fps)<end:
                span=end/fps-cursor
            if span!=current:
                log['decisions'].append(dict(moment=k,old=m['span'],new=str(span),
                    minimum_frames=minimum,reason='Minimum cut duration on the delivery clock'))
                m['span']=str(span)
            cursor+=span
    framing=params.get('framing',{})
    require(isinstance(framing,dict),OP,'Expected framing rules by moment')
    for key,rule in framing.items():
        keys(rule,'subject target',OP)
        require(doc['nodes'].get(key,{}).get('kind')=='moment',OP,'Unknown framing moment',moment=key)
        require(all(isinstance(rule.get(k),list) and len(rule[k])==2 and
                all(type(v) in (int,float) for v in rule[k]) for k in ('subject','target')),
                OP,'Expected two normalized subject and target coordinates',moment=key)
        m=doc['nodes'][key]; source=Source(media.local(root,doc['sources'][m['source']]),rat(out['fps']))
        try:
            r=max(out['width']/source.width,out['height']/source.height)
            ext=[source.width*r/out['width'],source.height*r/out['height']]
        finally:source.close()
        v=m.setdefault('video',{})
        require(not set(v).intersection(('x','y','rotation','scale','fit')),OP,'Conflicting camera controls')
        zoom=1.
        for a,b,r in zip(rule['subject'],rule['target'],ext,strict=True):
            require(0<a<1 and 0<=b<=1,OP,'Normalized point required')
            zoom=max(zoom,b/(a*r),(1-b)/((1-a)*r))
        px,py=[b-(a-.5)*z*zoom for a,b,z in zip(rule['subject'],rule['target'],ext)]
        v.update(scale=zoom,x=px,y=py)
        log['decisions'].append(dict(moment=key,solution=dict(x=px,y=py,scale=zoom),reason='Minimum zoom satisfying anchor and edge coverage'))

def compress(a,margin=0.045,wide=False):
    import cv2
    k=np.float32([.2627,.678,.0593] if wide else [.2126,.7152,.0722])
    original=a@k
    y=original.clip(margin,1-margin)
    d=a-original[...,None]
    kernel=np.ones((5,5),np.uint8)
    headroom=(1-margin-cv2.dilate(y,kernel))[...,None]
    footroom=(cv2.erode(y,kernel)-margin)[...,None]
    limit=np.where(d>0,headroom,footroom)/np.maximum(abs(d),1e-12)
    scale=limit.min(axis=2,keepdims=True).clip(0,1)
    # Leave protected tones bit-identical whenever they fit.
    return np.where((scale==1)&(y==original)[...,None],a,y[...,None]+d*scale).astype('f4')

ACTIONS[OP]=lambda x,d,r:x
PRE.append(solve)
