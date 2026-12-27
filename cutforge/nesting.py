"""One clock for nested picture and sound. No intermediate re-encode or mixdown."""
from copy import deepcopy
from .edit import _slice
from .curves import fields,number
from .audio import validate_audio


def flatten(project,assets,fps):
    def visit(layers,tracks,frames,depth):
        if depth>8 or not isinstance(layers,list):
            raise ValueError('Expected a layer list up to 8 levels')
        if tracks or not isinstance(tracks,list):
            validate_audio(tracks,assets,fps,frames,{})
        merged=list(tracks)
        for c in layers:
            if not isinstance(c,dict):
                raise ValueError('Invalid nested layer')
            if 'comp' not in c:
                continue
            comp=c['comp']
            if isinstance(comp,list):
                # Lists can contain nested AV compositions too. The parent's trim
                # window below bounds them, without changing their source clock.
                sub,children=visit(comp,[],frames,depth+1)
            else:
                fields(comp,'frames layers audio','nested timeline')
                count=number(comp.get('frames'),1,10_000_000,'comp.frames',True)
                left=number(c.get('offset',0),0,count-1,'nested offset',True)
                number(c.get('duration'),1,count-left,'nested duration',True)
                number(c.get('hold',0),0,count-1,'nested still',True)
                sub,children=visit(comp.get('layers'),comp.get('audio',[]),count,depth+1)
                for layer in sub:
                    start=number(layer.get('start',0),0,count-1,'nested start',True)
                    number(layer.get('duration'),1,count-start,'nested duration',True)
            c['comp']=sub
            if not children:
                continue
            start=number(c.get('start',0),0,2**31,'start',True)
            window=number(c.get('offset',0),0,2**31,'offset',True)
            last=window+number(c.get('duration'),1,2**31,'duration',True)
            for track in children:
                left=track.get('start',0)
                first=max(left,window)
                end=min(last,left+track['duration'])
                if first>=end:
                    continue
                uid=str(c.get('id'))+'/'+track['id']
                cut=_slice(track,'audio',first,end,uid)
                cut['start']=start+first-window
                merged.append(cut)
        return layers,merged
    p=deepcopy(project)
    p['layers'],p['audio']=visit(p.get('layers'),p.get('audio',[]),p['frames'],0)
    return p
