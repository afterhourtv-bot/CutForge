"""Bounded continuous-time reconstruction between two measured exposures."""
from fractions import Fraction
from functools import lru_cache
import numpy as np
from . import motion

def params(settings,doc,root):
    from .story import keys,require
    keys(settings,'method','film_sampling')
    require(settings.get('method') in ('flow','linear'),'film_sampling','Choose flow or linear')
    return settings

def shutter(x):
    from .story import keys,require
    keys(x,'angle samples','shutter')
    require(type(x['samples']) is int and 1<=x['samples']<=32 and 0<=Fraction(str(x['angle']))<=360,
            'shutter','Expected 0–360 degrees and 1–32 samples')
    return x

def validate(c,reader):
    from .story import require,keys
    keys(c,'at span method shutter','film_sampling')
    require(reader.frames and c['method'] in ('flow','linear') and Fraction(c['at'])>=0 and Fraction(c['span'])>0
        and (Fraction(c['at'])+Fraction(c['span']))*reader.fps<=reader.frames,'film_sampling','Invalid temporal window')
    shutter(c['shutter'])

def instant(src,t,method,*,fetch=None):
    fetch=src.get if fetch is None else fetch
    i=t.numerator//t.denominator
    a=fetch(i)
    if t==i or i==src.frames-1: return a
    b=fetch(i+1)
    f=np.float32(t-i)
    return motion.interpolate(a,b,f) if method=='flow' else a*(1-f)+b*f

def sample(reader,c,index,fps,management):
    x=c['exposure']
    count=x['shutter']['samples']
    span=Fraction(x['span'])
    exposure=Fraction(str(x['shutter']['angle']))/(360*fps)
    if exposure==0:count=1

    @lru_cache(maxsize=2)
    def prepare(i):
        # Both subframe interpolation and shutter integration must happen in
        # linear light. Weight RGB by coverage before mixing any transparency.
        image=reader.get(i)
        rgb=management.input(image[...,:3],c.get('input_space'))
        if not management.active:
            rgb=np.sign(rgb)*np.abs(rgb)**np.float32(2.2)
        alpha=image[...,3:4]
        return np.concatenate((rgb*alpha,alpha),axis=-1)

    total=None
    for j in range(count):
        offset=Fraction(index,fps)+exposure*Fraction(2*j+1,2*count)
        tick=Fraction(x['at'])+min(offset,max(0,span-Fraction(1,10**9)))
        data=instant(reader,tick*reader.fps,x['method'],fetch=prepare)
        if total is None:total=data.copy()
        else:total+=data
    total/=np.float32(count)
    total[...,:3]/=np.maximum(total[...,3:4],np.float32(1e-8))
    if not management.active:
        total[...,:3]=np.sign(total[...,:3])*np.abs(total[...,:3])**np.float32(1/2.2)
    return total
