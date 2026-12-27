"""Frame-indexed, non-executable animation controls."""
from bisect import bisect_right
import math
import re


def fields(data, names, label):
    if not isinstance(data, dict):
        raise ValueError(f'{label} must be an object')
    extra = set(data) - set(names.split())
    if extra:
        raise ValueError(f'{label} unknown fields: {sorted(extra)}')


def number(value, lo, hi, label, integer=False):
    if (type(value) not in ((int,) if integer else (float,int))
            or not lo <= value <= hi or not math.isfinite(value)):
        raise ValueError(f'{label} must be {"an integer" if integer else "a number"} in [{lo},{hi}]')
    return value


def control(value, lo, hi, label):
    if not isinstance(value, list):
        return number(value, lo, hi, label)
    if not value:
        raise ValueError('Empty keyframes for '+label)
    prev = -1
    for pair in value:
        if not isinstance(pair, list) or len(pair) not in (2,3):
            raise ValueError(f'{label} expects [frame, value] pairs')
        prev = number(pair[0], prev+1, 2**31, label, True)
        number(pair[1], lo, hi, label)
        if len(pair)==3:
            ease=pair[2]
            if isinstance(ease,list) and len(ease)==4:
                for x in ease:
                    number(x,0,1,'Bezier control')
            elif ease not in ('linear','smooth','hold'):
                raise ValueError('Expected a segment ease or four cubic Bezier controls')


def sample(value, t, ease='linear'):
    if not isinstance(value, list):
        return value
    i = bisect_right(value, t, key=lambda k: k[0])
    if i == 0:
        return value[0][1]
    key=value[i-1]
    a, v = key[:2]
    if len(key)>2:
        ease=key[2]
    if i == len(value) or ease == 'hold':
        return v
    b, w = value[i][:2]
    u = (t-a)/(b-a)
    if isinstance(ease,list):
        def bezier(s,a,b):
            return 3*(1-s)*s*((1-s)*a+s*b)+s**3
        lo,hi=0.,1.
        for _ in range(40):
            mid=(lo+hi)/2
            if bezier(mid,ease[0],ease[2])<u:
                lo=mid
            else:
                hi=mid
        u=bezier((lo+hi)/2,ease[1],ease[3])
    if ease == 'smooth':
        u = u*u*(3-2*u)
    return v + (w-v)*u


def color(s):
    if isinstance(s,list) and len(s)==3:
        return tuple(number(v,0,1,'RGB component') for v in s)
    if not isinstance(s,str) or not re.fullmatch('#[0-9a-fA-F]{6}',s):
        raise ValueError('Expected #RRGGBB or three normalized RGB components')
    return tuple(v/255 for v in bytes.fromhex(s[1:]))
