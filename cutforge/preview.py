"""Non-mutating preview of a proposed operation list."""
from . import trust, engine, timecode, seeds
from .curves import number
from .scopes import timeline_matrix
from .feedback import frame_stats
from io import BytesIO
from PIL import Image
import base64
import numpy as np


def compare(path,p,data):
    radius=number(data.get('radius',1),0,8,'preview radius',True)
    at=trust.at_frame(p,data['at'])
    draft,_=trust.revise(p,path.parent,data['operations'],trust.history(path))
    def samples(obj):
        obj=seeds.normalize(timecode.normalize(obj,root=path.parent))
        frames=[]
        with engine.Timeline(obj,path.parent) as tl:
            for i in range(max(0,at-radius),min(at+radius+1,tl.frames)):
                rgb=tl.get(i)
                thumb=Image.fromarray(np.rint(rgb.clip(0,1)*255).astype('uint8'))
                thumb.thumbnail((480,270))
                buf=BytesIO()
                thumb.save(buf,'PNG')
                frames.append(dict(at=i,scopes=frame_stats(rgb,timeline_matrix(tl)),
                                   image='data:image/png;base64,'+base64.b64encode(buf.getvalue()).decode('ascii')))
        return dict(plan_hash=trust.digest(obj),frames=frames,length=obj['frames'])
    return dict(before=samples(p),after=samples(draft),operations=data['operations'])
