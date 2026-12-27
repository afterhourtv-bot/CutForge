"""Six-shot test edit. Real output, readback, reversible trims and independent level checks."""
from pathlib import Path
import sys,subprocess,json,shutil,hashlib
from cutforge.commands import execute
from cutforge import media,trust

def prove(root):
    root.mkdir(parents=True)
    def call(command,**kw):
        return execute(root,dict(command=command,**kw))
    demo=Path(__file__).parents[1]/'extension/demo.mp4'
    shutil.copyfile(demo,root/'demo.mp4')
    subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i',
        'flite=text=Six shots. One more cut. Roll the camera.:voice=slt','-af','apad','-t','4',
        '-ar','48000','-ac','2',str(root/'speech.wav')],check=True)
    layers=[{'id':f's{i}','source':'A','in':f,'duration':16,'start':16*i,'track':'V1'}
            for i,f in enumerate([10,47,87,110,159,199])]
    layers[2].update(speed_ramp=[[0,.4,'smooth'],[8,1.6],[16,.4]],retime='optical_flow')
    tracks=dict(V1=dict(kind='video'),title=dict(kind='video',lock=True),
                safety=dict(kind='video',mute=True),DX=dict(kind='audio'),AMB=dict(kind='audio'))
    layers.extend([dict(id='finish',adjustment=True,start=0,duration=96,
        effects=[dict(op='grade',saturation=[[0,.5,'smooth'],[72,1.1]])]),
        dict(id='bug',track='title',start=0,duration=96,comp=dict(frames=96,layers=[
            dict(id='slug',text='C U T F O R G E     /     0 5',size=9,x=.24,y=.89,
                 duration=96,opacity=[[0,0,[.4,0,.6,1]],[7,1],[88,1],[95,0]])])),
        dict(id='disabled',solid='#FF0000',track='safety',duration=96)])
    mix=dict(preset='podcasts',channels={'DX':dict(eq=[dict(hz=1000,db=-1,q=1)],
          dynamics=dict(threshold_db=-24,ratio=3,attack_ms=5,release_ms=100,makeup_db=1),
          gain_db=-1,bus='voice',sends=dict(reverb=-20,delay=-26)),'AMB':dict(gain_db=-8)},
          buses={'voice':dict(gain_db=-1)},reverb=dict(decay_ms=500,predelay_ms=15),
          delay=dict(time_ms=135,feedback=.2),duck_db=-9)
    p=dict(version=1,fps='24',frames=96,width=384,height=216,assets={'A':'demo.mp4','DX':'speech.wav'},
           layers=layers,tracks=tracks,delivery={'preset':'prores_422_hq'},
           markers=[dict(at=48,note='Check smooth cut at the ridge')],
           audio=[dict(id='line',track='DX',role='dialogue',source='DX',duration=96),
                  dict(id='bed',track='AMB',role='bed',source='A',duration=96)],mix=mix)
    call('create',out='base.json',data=p)
    def before(command,**kw):
        return call(command,project='base.json',**kw)
    locked=before('dry_run',operations=[dict(op='remove',id='bug')])
    assert locked['errors'][0]['code']=='TRACK_LOCKED',locked
    ops=[dict(op='transition',type='fade_in',id='s0',duration=5)]
    for i,kind in enumerate(('cross_dissolve','wipe','smooth_cut','dip_black','dip_white')):
        ops.append(dict(op='transition',left=f's{i}',right=f's{i+1}',type=kind,duration=7))
    ops.append(dict(op='transition',type='fade_out',id='s5',duration=5))
    check=before('dry_run',operations=ops)
    assert check['valid'] and len(check['transitions'])==7,check
    before('edit',operations=ops,out='final.json')
    result=call('submit',project='final.json',out='CutForge-Editing.mov')
    assert result['audio_check']['target_met'],result['audio_check']
    assert result['suppressed_clips']==['disabled']
    assert len(result['transitions'])==7
    assert result['mix']['channel_meters'] and result['mix']['return_meters']
    report=json.loads((root/result['manifest']).read_text())
    assert result['sha256']==hashlib.sha256((root/result['out']).read_bytes()).hexdigest()
    assert len(report['qc']['frame_hashes'])==96
    call('undo',project='final.json',count=7,out='restored.json')
    base_hash=before('read')['plan_hash']
    assert call('read',project='restored.json')['plan_hash']==base_hash
    trims={}
    for op in [dict(op='roll',left='s0',right='s1',delta=2),dict(op='slip',id='s1',delta=3),
               dict(op='slide',id='s1',delta=2),dict(op='ripple',id='s1',edge='out',delta=-2),
               dict(op='extend_to_playhead',id='s5',edge='out',at=95)]:
        name=op['op']
        view=before('trim_preview',operations=[op],at=94 if name=='extend_to_playhead' else 16)
        before('edit',out=name+'.json',operations=[op])
        done=call('read',project=name+'.json')
        assert done['plan_hash']==view['after']['plan_hash'] and done['plan_hash']!=base_hash
        call('undo',project=name+'.json',out=name+'-undo.json')
        assert call('read',project=name+'-undo.json')['plan_hash']==base_hash
        trims[name]=dict(operation=op,preview_matches_edit=True,plan_hash=done['plan_hash'],
                         undo_hash=base_hash,frames=done['project']['frames'])
    report['checks']=dict(trim_previews=trims,transition_undo_hash=base_hash,lock_rejection=locked['errors'][0],
                         source='Bundled Umbra demo and a local FFmpeg flite test voice')
    (root/'CutForge-Editing.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    print(result['audio_check'],len(trims),len(result['transitions']))
if __name__=='__main__':
    prove(Path(sys.argv[1]))
