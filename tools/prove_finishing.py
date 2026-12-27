"""Real ACES 2.0 output, tracked grade, motion compensation, film, sound and EXR proof."""
from pathlib import Path
from copy import deepcopy
import json,sys,subprocess
import cv2
import numpy as np
from cutforge import media,trust
from cutforge.commands import execute

def prove(root):
    root.mkdir(parents=True)
    def call(command,**kw):
        return execute(root,dict(command=command,**kw))
    demo=Path(__file__).parents[1]/'extension/demo.mp4'
    subprocess.run([media.ffmpeg(),'-v','error','-ss','5.5','-i',str(demo),'-t','1.5','-vf','scale=320:180',
        '-pix_fmt','yuv422p10le','-c:v','prores_ks','-profile:v','3','-threads','1',
        '-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709',
        '-c:a','pcm_s24le','-ar','48000',str(root/'camera.mov')],check=True)
    color=dict(mode='aces',version='2.0',input='Camera Rec.709',grading='ACEScct',output='rec709',
               config='studio-config-v4.0.0_aces-v2.0_ocio-v2.5')
    fx=[dict(op='print_stock',amount=.25),dict(op='grain',amount=.008,seed=122),
        dict(op='halation',radius=4,threshold=.35,amount=.2),
        dict(op='bloom',radius=6,threshold=.4,amount=.08),
        dict(op='gate_weave',seed=808,horizontal_px=.5,vertical_px=.15)]
    grade=[dict(op='gallery',grade='warm'),
           dict(op='parallel',branches=[dict(nodes=[dict(op='grade',saturation=.95)],mix=.4),
                                       dict(nodes=[dict(op='grade',gain=1.01)],mix=.6)]),
           dict(op='grade',name='subject',gain=1.05)]
    p=dict(version=1,fps='24',frames=24,width=320,height=180,assets={'A':'camera.mov'},
           color=color,delivery={'preset':'prores_422_hq'},
           groups={'key':{'pre':[{'op':'hdr_wheels','highlight':{'master':-.1}}]}},
           gallery={'warm':{'effects':[dict(op='cdl',values=[1.01,1,.99,0,0,0,1,1,1,1],style='no_clamp')]}},
           layers=[dict(id='A',source='A',start=0,duration=24,group='key',effects=grade,
                        speed=.5,retime='optical_flow',temporal_nr={'radius':1,'strength':.55})],
           effects=fx,audio=[dict(id='stereo',source='A',duration=24)],mix={'preset':'broadcast'})
    call('create',data=p,out='base.json')
    xyz=np.array([[x,y,z] for x in [-1.,1.] for y in [-1.,1.] for z in [-1.,1.]])
    k=np.array([[300.,0.,160.],[0.,300.,90.],[0.,0.,1.]])
    obs=[]
    for f in (0,11,23):
        xy=cv2.projectPoints(xyz,np.array([0.,.012*f,.005*f]),np.array([f*.06,0.,9.]),k,None)[0].reshape(-1,2)
        obs.append([f,xy.tolist()])
    op=dict(op='track_window',id='A',node='subject',width=320,height=180,
                camera=k.tolist(),xyz=xyz.tolist(),observations=obs,axes=[[0,0,0],[1,0,0],[0,1,0]])
    pose=call('track_window',data=op)
    pre=call('dry_run',project='base.json',operations=[op])
    assert pre['valid'],pre
    call('edit',project='base.json',operations=[op],out='tracked.json')
    still=call('gallery',project='tracked.json',id='A',at=7,name='look',out='look.png')
    call('edit',project='tracked.json',operations=still['operations'],out='grade.json')
    call('edit',project='grade.json',operations=[dict(op='set',id='A',values={'effects':[dict(op='gallery',grade='look')]})],out='reused.json')
    a=call('frame',project='tracked.json',at=14)
    b=call('frame',project='reused.json',at=14)
    assert a['image']==b['image']
    arc=call('archive',project='tracked.json',out='ap0')
    assert arc['frames']==24 and len(arc['frame_hashes'])==24
    master=call('submit',project='tracked.json',out='CutForge-Finishing.mov')
    m=json.loads((root/master['manifest']).read_text())
    assert master['audio_check']['target_met'],master['audio_check']
    try:
        dv=call('dolby_analysis',project='tracked.json')
    except trust.Failure as exc:
        dv=exc.detail
    m['checks']=dict(poses_from_calibration_fixture=pose,archive=arc,grade_recall_equal=True,dolby=dv)
    (root/'CutForge-Finishing.json').write_text(json.dumps(m,indent=2,allow_nan=False))
    print(master['audio_check'],arc['encoding'],dv)
if __name__=='__main__':
    prove(Path(sys.argv[1]))
