"""Known-signal verification. The reference implementation never reads back a rendered baseline."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cutforge import media
from cutforge.engine import Timeline
from cutforge.scopes import measure, summary
from cutforge.monitor import dashboard

W,H=1024,64
TOLERANCE=3e-7
# Limited-range Y', Cb, Cr patches. Deliberately include legal endpoints and excursions.
PATCHES=[(64,512,512),(940,512,512),(250,409,960),(691,167,105),
         (127,960,471),(502,512,512),(12,512,512),(988,512,512)]
PALETTE=('8036ED','2147D9','29B1CA','65727F','47C489','EBADAD','F4CE60','F38341','EF4054')


def fixture(root):
    x=np.arange(W)
    neutral=np.full_like(x,512)
    up=np.array([x,neutral,neutral])
    bars=np.repeat(np.array(PATCHES).T,W//len(PATCHES),axis=1)
    planes=np.array([up,up[:,::-1],bars,up],dtype='<u2')
    raw=np.repeat(planes[:,:,None,:],H,axis=2)
    tags=['-color_range','tv','-colorspace','bt709','-color_trc','bt709','-color_primaries','bt709']
    clip=root/'reference.mkv'
    subprocess.run([media.ffmpeg(),'-nostdin','-v','error','-f','rawvideo','-s','1024x64',
                    '-pix_fmt','yuv444p10le','-framerate','24',*tags,'-i','pipe:0',
                    '-c:v','ffv1','-level','3','-threads','1',*tags,str(clip)],input=raw.tobytes(),check=True)
    project=dict(version=1,width=W,height=H,fps=24,frames=4,scopes=True,timecode='01:00:00:00',
                 assets={'ref':clip.name},layers=[dict(id='source',duration=3,source='ref'),
                     {'id':'half','start':3,'duration':1,'in':3,'source':'ref','effects':[
                         {'name':'half','op':'cdl','style':'no_clamp','slope':[.5]*3}]}])
    (root/'project.json').write_text(json.dumps(project,indent=2)+'\n')
    return project,planes


def reference(row,scale):
    """Independent BT.709 inverse in float64. Scope positions derive from the source code words."""
    y,cb,cr=(row.astype(float)-np.array([[64],[512],[512]]))/np.array([[876],[896],[896]])
    rgb=np.stack([y+1.5748*cr, y-.1873242729306488*cb-.4681242729306488*cr,
                  y+1.8556*cb],axis=1)*scale
    code=lambda v,n: np.rint(np.clip(v,0,1)*n).astype(int)
    # Round once to expected F32 values before nearest-bin decisions at half-code ties.
    traces=[code(v.astype('f4').astype(float),1023) for v in [*rgb.T,y*scale]]
    hist=np.stack([np.bincount(v,minlength=1024)*H for v in traces])
    wave=np.zeros((1024,W),int)
    wave[traces[-1],np.arange(W)]=H
    vector=np.zeros((513,513),int)
    for x,z in zip(code(cb*scale+.5,512),code(cr*scale+.5,512)):
        vector[z,x]+=H
    bands=np.digitize(y*scale,[0,.05,.18,.4,.55,.75,.95,np.nextafter(1.,2.)])
    palette=np.array([list(bytes.fromhex(s)) for s in PALETTE],dtype='u1')
    return {'rgb':np.tile(rgb[None],(H,1,1)),'histogram':hist,'waveform':wave,'vectorscope':vector,
            'false_rgb':np.tile(palette[bands][None],(H,1,1)),'false_bands':np.bincount(bands,minlength=9)*H,
            'below':int(np.count_nonzero(y*scale<0)*H),'above':int(np.count_nonzero(y*scale>1)*H)}


def compare(image,data,false,ref):
    if image.dtype!=np.float32 or not np.isfinite(image).all():
        raise AssertionError('Reference render must be finite F32')
    error=float(np.max(np.abs(image-ref['rgb'])))
    if error>TOLERANCE:
        raise AssertionError(f'Frame error {error} exceeds {TOLERANCE}')
    for key in ('waveform','vectorscope','histogram','false_bands','above','below'):
        np.testing.assert_array_equal(data[key],ref[key],err_msg=key)
    np.testing.assert_array_equal(np.rint(false*255).astype('u1'),ref['false_rgb'],err_msg='false color')
    return error


def verify(directory):
    root=Path(directory)
    root.mkdir(parents=True,exist_ok=False)
    project,planes=fixture(root)
    result={'source':'FFV1 yuv444p10le BT.709 TV, 1024x64, 24 fps','tolerance_rgb':TOLERANCE,
            'allowed_scope_bin_errors':0,'frames':[]}
    with Timeline(project,root) as timeline:
        for i,row in enumerate(planes):
            rgb=timeline.get(i)
            data,fc=measure(rgb)
            ref=reference(row,.5 if i==3 else 1.)
            error=compare(rgb,data,fc,ref)
            levels=int(np.unique(rgb[0,64:941,0]).size) if i==0 else None
            if i==0 and levels!=877:
                raise AssertionError('Precision loss on legal ramp')
            result['frames'].append({'index':i,'max_abs_rgb_error':error,'legal_steps':levels,
                 'scope_bin_mismatches':0,**summary(data)})
            np.savez_compressed(root/f'frame-{i}.npz',rgb=rgb,**{k:data[k] for k in
                                ('waveform','vectorscope','histogram')},false_color=fc)
            np.savez_compressed(root/f'expected-{i}.npz',**ref)
            dashboard(rgb,data,fc,i).save(root/f'scopes-{i}.png')
        # Negative controls ensure erroneous frames and scopes are actually rejected.
        bad=rgb.copy()
        bad[0,0,1]+=1/1023
        badwave=data['waveform'].copy()
        badwave[0,0]+=1
        for key,frame,observed in [('one_code',bad,data),('one_count',rgb,dict(data,waveform=badwave))]:
            try:
                compare(frame,observed,fc,ref)
            except AssertionError:
                result[key+'_rejected']=True
            else:
                raise AssertionError('Failed negative control '+key)
    result['status']='pass'
    (root/'verification.json').write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path,help='New folder for the clip, arrays and measurements')
    print(json.dumps(verify(parser.parse_args().directory),indent=2))
