"""Continuous, positive, piecewise-polynomial playback speed integrated in rational time."""
from fractions import Fraction
from .curves import number


def check(c):
    if 'speed_ramp' not in c:
        return
    if 'speed' in c:
        raise ValueError('Use speed or speed_ramp, choose one')
    points=c['speed_ramp']
    if not isinstance(points,list) or not 2<=len(points)<=4096:
        raise ValueError('Expected 2..4096 speed keys')
    last=-1
    for item in points:
        if not isinstance(item,list) or len(item) not in (2,3):
            raise ValueError('Expected [frame, speed, optional interpolation]')
        last=number(item[0],last+1,2**31,'speed frame',True)
        number(item[1],.001,128,'speed key')
        if len(item)>2 and item[2] not in ('smooth','linear','hold'):
            raise ValueError('Unknown speed interpolation')
    if points[0][0]!=0:
        raise ValueError('Start speed ramp at frame zero')


def displacement(keys,tick):
    result=Fraction()
    if tick<=0:
        return tick*Fraction(str(keys[0][1]))
    for left,right in zip(keys,keys[1:]):
        a,b=left[0],right[0]
        v,w=Fraction(str(left[1])),Fraction(str(right[1]))
        mode=left[2] if len(left)>2 else 'smooth'
        length=b-a
        u=Fraction(min(tick,b)-a,length)
        integral={'hold':0,'linear':u*u/2,'smooth':u**3-u**4/2}[mode]
        result+=length*(u*v+(w-v)*integral)
        if tick<=b:
            return result
    return result+(tick-keys[-1][0])*Fraction(str(keys[-1][1]))


def handles(c,frames,ratio):
    from .motion import position
    check(c)
    n=c['duration']
    def valid(t):
        x=position(c,t,ratio)
        return frames is None or (0<=x and (x<=frames-1 if c.get('retime')=='optical_flow' else x<frames))
    def count(t,d):
        if frames is None or 'hold' in c or c.get('speed',1)==0:
            return None
        if not valid(t):
            return 0
        lo,hi=0,1
        while valid(t+d*hi):
            lo,hi=hi,hi*2
        while hi>lo+1:
            m=(hi+lo)//2
            if valid(t+d*m):
                lo=m
            else:
                hi=m
        return lo
    return dict(start=c.get('start',0),duration=n,source_frames=frames,
                first=position(c,0,ratio)//1,last=position(c,n-1,ratio)//1,
                head=count(0,-1),tail=count(n-1,1),in_bounds=valid(0) and valid(n-1))
