"""Run each numbered acceptance case on a new release directory."""
import json,sys,shutil
from pathlib import Path
from cutforge.commands import execute
from cutforge import trust
ROOT=Path(sys.argv[1]).resolve()
ROOT.mkdir(parents=True,exist_ok=True)
N=int(sys.argv[2])
OUT=dict(width=192,height=108,fps=24,delivery={'preset':'h264'})
requests=[]
def call(command,**args):
    req=dict(command=command,**args)
    requests.append(req)
    return execute(ROOT,req)
def read(name):return json.loads((ROOT/name).read_bytes())
def save(name,obj):(ROOT/name).write_bytes(trust.encode(obj))
def change(name,values):return dict(op=name,values=values,author='director')
def example():
    return dict(film_version=1,intent='Reveal the light before the close-up',sources={'u':'Umbra.mp4'},
                nodes={'room':dict(kind='scene',label='Interior'),'light':dict(kind='meaning',label='Reveal'),
                       'a':dict(kind='moment',source='u',at='5/2',span='1/2',audio=True),
                       'b':dict(kind='moment',source='u',at='13/2',span='1/2',audio=True)},
                edges=[['room','contains','a'],['room','contains','b'],['b','expresses','light']],
                rules={'weights':{'light':2}})
def prove(ops,base='master.json',output=None,extra=None):
    output=output or OUT
    stem=f'Step-{N:02d}'
    path=stem+'.json'
    old=call('read',project=base)
    dry=call('dry_run',project=base,operations=ops,output=output)
    assert dry['valid'],dry
    call('edit',project=base,operations=ops,output=output,out=path)
    revision=call('read',project=path)
    assert revision['operations'][-len(ops):]==ops
    result=call('compile',project=path,output=output)
    undo=call('undo',project=path,count=len(ops),out=stem+'-undo.json')
    assert undo['plan_hash']==old['plan_hash']
    req=dict(project=path,output=output,out=stem+'.mp4')
    movie=call('submit',**req)
    assert movie==call('submit',**req)
    qc=call('qc',path=movie['manifest'])
    assert len(qc['frame_hashes'])==result['plan']['frames'] and qc['story']==result['trace']
    evidence=dict(step=N,requests=requests,master_hash=revision['plan_hash'],compiled_hash=result['plan_hash'],
                  original_restored=True,idempotent=True,sha256=movie['sha256'],file=movie['out'],qc=qc,checks=extra or {})
    return evidence
def done(evidence):
    save(f'Step-{N:02d}-report.json',evidence)
    print(N,evidence['file'],evidence['sha256'],evidence['qc']['frames'],str(evidence['checks'])[:360],flush=True)
if N==1:
    shutil.copyfile(Path(__file__).resolve().parents[1]/'extension/demo.mp4',ROOT/'Umbra.mp4')
    call('create',data=example(),out='master.json')
    before=call('compile',project='master.json',output=OUT)
    base=call('submit',project='master.json',output=OUT,out='Initial.mp4')
    result=prove([change('film_rules',{'weights':{'light':-1}})])
    assert before['trace']['order']==['b','a'] and result['qc']['story']['order']==['a','b']
    assert base['sha256']!=result['sha256']
    result['checks']=dict(before=before['trace']['order'],after=result['qc']['story']['order'],changed_bytes=True)
    done(result)
if N==2:
    output=dict(OUT,width=160,height=90,fps='30000/1001',shutter=dict(angle=180,samples=2))
    ev=prove([change('film_sampling',dict(method='flow'))],output=output)
    assert ev['qc']['frames']==30 and len(ev['qc']['synthetic'])==2
    same=call('submit',project='Step-02.json',output=dict(output,shutter=dict(angle=0,samples=1)),out='Step-02-pin.mp4')
    assert same['sha256']!=ev['sha256']
    ev['checks']=dict(rate=output['fps'],shutter=180,sharp_sha256=same['sha256'],exposure_changed=True)
    done(ev)
if N==3:
    import world_fixture
    world_fixture.make(ROOT/'parallax.mkv')
    doc=example()
    doc['sources']['cards']='parallax.mkv'
    doc['nodes']['a'].update(source='cards',at='0',audio=False)
    call('create',data=doc,out='calibration.json')
    op=change('film_world',dict(moment='a',first=0,second=23,focal_px=540.,move=[.1,0,0],
                light=[.45,.1,.6],subject=dict(box=[.2,.3,.4,.7],offset=[.12,0,0])))
    ev=prove([op],base='calibration.json')
    model=ev['qc']['story']['choices']['film_world']['camera']
    assert model['rms_pixels']<3 and len(model['points'])>=8
    ev['checks']=dict(points=len(model['points']),rms_pixels=model['rms_pixels'],synthetic=True,
                      fixture='Two observed views of rendered 3D cards. Sparse depth with a fixed reference view.')
    done(ev)
if N==4:
    annotation=dict(source='u',begin='5/2',end=3,object='mineral',place='studio',emotion='curiosity')
    ev=prove([change('film_index',dict(annotations=[annotation]))])
    data=call('find',project='Step-04.json',where=dict(object='mineral',place='studio'))
    rows=call('find',project='Step-04.json',where={})['matches']
    assert len(rows)==10 and len(data['matches'])==1 and data['matches'][0]['measurement']['second']==2
    ev['checks']=dict(seconds=len(rows),matched_second=2,quality=rows[2]['measurement']['quality'],label_origin='reviewed annotations')
    done(ev)
if N==5:
    goals=dict(lufs=-23,minimum_seconds='5/8',framing={'a':dict(subject=[.4,.5],target=[.5,.5])},
               legal_gamut=True,overrides={'lufs':-16})
    ev=prove([change('film_goals',goals)])
    assert not ev['qc']['gamut']['warning'] and ev['qc']['audio_check']['target_met'] and ev['qc']['frames']==30
    ev['checks']=dict(lufs=ev['qc']['audio_check']['integrated_lufs'],duration_frames=30,
                      gamut=ev['qc']['gamut'],target=-16)
    done(ev)
if N==6:
    import subprocess
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','flite=text=Go:voice=slt','-af','apad','-t','1','-ar','48000',str(ROOT/'Take.wav')],check=True)
    d=example()
    d['sources']['voice']='Take.wav'
    call('create',data=d,out='dialogue.json')
    cue=dict(speaker='Guide',language='en',emotion='urgent',priority=1,take='voice',repair=True,synthetic=True,
             words=[dict(at=0,end='.4',text='Go')],breath=[dict(at='.4',end='.49')])
    ev=prove([change('film_performance',dict(beats={'a':cue}))],base='dialogue.json')
    choice=ev['qc']['story']['choices']['film_performance']['a']
    assert choice['cues'][0]['start_sample']==24000 and ev['sha256']!=trust.content(ROOT/'Initial.mp4')
    ev['checks']=dict(start=24000,bed_db=-18,synthetic_voice=True,repair_highpass_hz=85)
    done(ev)
if N==7:
    obs=dict(b=dict(prop='glass',direction='left',eyeline='left',wardrobe='grey'),a=dict(prop='empty',direction='right',eyeline='left',wardrobe='black'))
    v=dict(observations=obs,accept={'b/a/prop':'Deliberate disappearance'})
    ev=prove([change('film_continuity',v)])
    cut=ev['qc']['story']['choices']['film_continuity']['events'][0]
    assert cut['frame']==12 and any(q['accepted'] for q in cut['issues']) and len(cut['issues'])>=4
    ev['checks']=cut
    done(ev)
if N==8:
    regions=[dict(kind='sky',box=[0,0,1,.18],top=[.07,.15,.24],bottom=[.78,.44,.2]),
             dict(kind='remove',box=[.45,.39,.52,.55]),dict(kind='clean',box=[0,.8,.2,.9])]
    ev=prove([change('film_synthesis',dict(moments={'b':dict(extend='1/8',regions=regions)}))])
    q=ev['qc']
    assert q['frames']==27 and len(q['synthetic'])==4 and q['story']['shots'][1]['start']==15
    assert q['frame_hashes'][11]!=q['frame_hashes'][14]
    ev['checks']=dict(altered_regions=3,generated_frames=3,next_start=15)
    done(ev)
if N==9:
    x=dict(seed=723,population=6,generations=4,fitness=dict(comprehension=2,retention=1,emotion=1),
           moments={'a':dict(drop=.05,emotion=.2),'b':dict(drop=.3,emotion=.9,requires=['a'])},arc=[.2,.9])
    ev=prove([change('film_evolve',x)])
    model=ev['qc']['story']['choices']['film_evolve']
    assert len(model['generations'])==4 and model['choice']['order']==['a','b']
    assert ev['sha256']==read('Step-01-report.json')['sha256']
    ev['checks']=dict(seed=723,simulations=24,selected=model['choice'])
    done(ev)
if N==10:
    v=dict(consent=True,master_hash=trust.digest(read('master.json')),attention_seconds='3/8',
           knowledge=.1,maximum_intensity=.55,moments=dict(a=dict(intensity=.4,explanation_until=.6),b=dict(intensity=.8)))
    bad=call('dry_run',project='master.json',operations=[change('film_viewer',dict(v,consent=False))])
    assert bad['errors'][0]['code']=='CONSENT_REQUIRED'
    ev=prove([change('film_viewer',v)])
    assert ev['qc']['frames']==9 and ev['qc']['story']['order']==['a']
    ev['checks']=dict(no_consent=bad['errors'][0],viewer_frames=9,intent=v['master_hash'])
    done(ev)
if N==11:
    events=[dict(kind='rewind',moment='a',offset='1/4',target=0),
            dict(kind='spoken',moment='b',offset='1/3',lag='1/12',text='This drags'),
            dict(kind='pause',moment='a',offset='1/3'),dict(kind='facial',moment='b',offset='1/8',text='Shared brow tension')]
    ev=prove([change('film_reactions',dict(consent=True,events=events))])
    notes=ev['qc']['story']['choices']['film_reactions']['notes']
    assert [x['frame'] for x in notes]==[18,6,20,3]
    assert ev['sha256']==trust.content(ROOT/'Initial.mp4')
    ev['checks']=dict(frames=[18,6,20,3],unchanged_picture_and_sound=True)
    done(ev)
if N==12:
    learned=call('learn_taste',project='master.json',manifests=['Step-01.mp4.manifest.json','Step-05.mp4.manifest.json'],out='Taste.json')
    x=dict(profile=learned['profile'],sha256=learned['sha256'],approve=True)
    draft=call('dry_run',project='master.json',operations=[change('film_taste',dict(x,approve=False))],output=OUT)
    assert draft['trace']['order']==['b','a']
    ev=prove([change('film_taste',x)])
    assert ev['qc']['story']['order']==['a','b'] and read('Taste.json')['count']==4
    ev['checks']=dict(profile=x['sha256'],learned_from_shots=4,proposal=draft['trace']['choices']['film_taste'],approved_order=['a','b'])
    done(ev)
if N==13:
    def node(who,k,value):
        return dict(op='film_node',author=who,id=k,node=dict(example()['nodes'][k],weight=value))
    for branch,ops in [('Ada',[node('Ada','a',7),dict(op='film_lock',author='Ada',moment='a')]),
                       ('Tao',[node('Tao','b',3)]),('Same',[node('Tao','a',4)])]:
        call('edit',project='master.json',operations=ops,out=branch+'.json')
    conflict=call('film_diff',project='Ada.json',base='master.json',incoming='Same.json')
    deny=call('dry_run',project='Ada.json',operations=[node('Tao','a',5)])
    assert deny['errors'][0]['code']=='REGION_LOCKED' and conflict['conflicts']==[['nodes','a','weight']]
    diff=call('film_diff',project='Ada.json',base='master.json',incoming='Tao.json')
    ev=prove([dict(op='film_merge',author='Ada',base='master.json',incoming='Tao.json',
                   **{k:diff[k] for k in ('ours','theirs','base_hash')})],base='Ada.json')
    assert ev['qc']['story']['scores']==dict(a=7.,b=5.)
    ev['checks']=dict(conflict=conflict['conflicts'],denied=deny['errors'][0],merged=diff)
    done(ev)
if N==14:
    beat=dict(speaker='Guide',language='en',priority=1,emotion='urgent',take='voice',replace=True,synthetic=True,
              words=[dict(at=0,end='.4',text='Go')])
    vertical=dict(width=108,height=192,reframe=True,title=dict(text='GO',size=17,y=.8),language='en',limit=1,
                  beats={'b':beat},mix=dict(target_lufs=-16,peak_db=-1))
    views=dict(phone=vertical,wide=dict(width=192,height=108,language='es',title=dict(text='VAMOS',size=14)))
    ev=prove([change('film_variants',views)],base='dialogue.json',output=dict(OUT,variant='phone'))
    alt=call('submit',project='Step-14.json',output=dict(OUT,variant='wide'),out='Step-14-wide.mp4')
    q=call('qc',path=alt['manifest'])
    assert q['story']['master_hash']==ev['master_hash'] and ev['qc']['frames']==12 and q['frames']==24
    assert ev['qc']['audio_check']['target_met'] and len(ev['qc']['story']['choices']['film_variants']['camera']['b']['keys']['x'])==12
    ev['checks']=dict(phone=[108,192],wide=[192,108],other_sha256=alt['sha256'],loudness=ev['qc']['audio_check'])
    done(ev)
if N==15:
    old=call('edit',project='master.json',operations=[change('film_rules',dict(weights={'light':-3}))],out='Rejected.json')
    before=call('render',project='Rejected.json',output=OUT,out='Step-15.mp4')
    call('undo',project='Rejected.json',out='Reverted.json')
    assert old['state'] in [s['state'] for s in call('film_history',project='master.json')['states']]
    recovered=call('film_restore',project='master.json',state=old['state'],out='Recovery')
    ev=prove([dict(op='film_recall',author='director',state=old['state'])])
    other=call('render',project=recovered['project'],output=OUT,out='Recovery/replay.mp4')
    assert ev['sha256']==other['sha256']==before['sha256']
    ev['checks']=dict(state=old['state'],rejected=before['sha256'],fresh_replay=other['sha256'],byte_identical=True)
    done(ev)
if N==16:
    import onnx
    from onnx import helper as h,TensorProto as T
    def io(key):return h.make_tensor_value_info(key,T.FLOAT,[1,3,'h','w'])
    scale=h.make_tensor('scale',T.FLOAT,[1,3,1,1],[1.,.9,.75])
    g=h.make_graph([h.make_node('Mul',['rgb','scale'],['warm'])],'Warm',[io('rgb')],[io('warm')],[scale])
    onnx.save(h.make_model(g,opset_imports=[h.make_opsetid('',17)],ir_version=9),ROOT/'Warm.onnx')
    doc=example();doc['sources']['warm']='Warm.onnx'
    call('create',data=doc,out='Models.json')
    tool=dict(id='Warm',version='1',model='warm',input='RGB float32 NCHW',output='RGB float32 NCHW',ms_per_frame=2,usd_per_frame=0)
    quote=call('tool_quote',project='Models.json',output=OUT,tool=tool)
    op=change('film_tools',dict(registry=[tool],run='Warm',token=quote['token']))
    bad=call('dry_run',project='Models.json',operations=[op],output=dict(OUT,width=200))
    assert bad['errors'][0]['code']=='QUOTE_CHANGED'
    ev=prove([op],base='Models.json')
    assert ev['sha256']!=trust.content(ROOT/'Initial.mp4') and ev['qc']['synthetic'][0]['tool']=='Warm'
    ev['checks']=dict(quote=quote,stale_rejected=True,model='ONNX float channel multipliers')
    done(ev)
if N==17:
    override=change('film_goals',dict(lufs=-23,overrides={'lufs':-16}))
    call('edit',project='master.json',operations=[override],out='Review.json')
    call('undo',project='Review.json',out='Review-undo.json')
    call('report_section',project='Step-05.json',manifest='Step-05.mp4.manifest.json',section='audio_check')
    data=call('propose_defaults',project='master.json')
    assert data['reversals']['film_goals']>=1 and data['sections_requested']['audio_check']>=1 and data['overrides']['lufs']>=1
    ev=prove([change('film_defaults',dict(proposal=data,version=1,decision='review'))])
    assert ev['sha256']==trust.content(ROOT/'Initial.mp4')
    ev['checks']=dict(reversed=data['reversals']['film_goals'],audio_requests=data['sections_requested']['audio_check'],unchanged=True)
    done(ev)
if N==18:
    film=dict(id='demo',kind='asset',license='cleared',uses=['internal_test'],evidence='Bundled demo, fixture assertion only')
    row=dict(sha256=trust.content(ROOT/'Umbra.mp4'),reviewed=True,entries=[film])
    rights=dict(policy='block',use='internal_test',as_of='2026-12-27',inventory={'u':row})
    denied=dict(film,id='test-subject',kind='likeness',consent='revoked')
    bad=dict(rights,inventory={'u':dict(row,entries=[film,denied])})
    call('edit',project='master.json',operations=[change('film_rights',bad)],out='Uncleared.json')
    try:call('submit',project='Uncleared.json',output=OUT,out='Forbidden.mp4')
    except trust.Failure as exc:
        failure=exc.detail
        assert failure['code']=='RIGHTS_BLOCKED' and not (ROOT/'Forbidden.mp4').exists()
    else:raise AssertionError('Missing rights block')
    ev=prove([change('film_rights',rights)])
    assert not ev['qc']['story']['choices']['film_rights']['issues']
    ev['checks']=dict(denied=failure,permitted_use='internal_test',files_written_on_denial=0)
    done(ev)
if N==19:
    original=read('Step-01.mp4.manifest.json')['plan']
    save('Legacy.json',original)
    before=call('render',project='Legacy.json',out='Legacy.mp4')
    shutil.copyfile(ROOT/'Umbra.mp4',ROOT/'Relink.mp4')
    op=dict(op='film_migrate',author='director',source='Legacy.json',intent='Preserve the recovered edit',
            expected=trust.digest(original),relink={'u':'Relink.mp4'})
    ev=prove([op])
    assert ev['sha256']==before['sha256'] and not ev['qc']['story']['choices']['film_migrate']['losses']
    ev['checks']=dict(original=before['sha256'],byte_identical=True,source_changed_path=True)
    done(ev)
if N==20:
    import os
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cutforge import notary
    pin=x509.load_pem_x509_certificate(Path(os.environ['CUTFORGE_SIGN_CERT']).read_bytes()).fingerprint(hashes.SHA256()).hex()
    edits={'a':dict(regions=[dict(kind='remove',box=[.48,.48,.54,.54])])}
    ev=prove([change('film_synthesis',dict(moments=edits)),change('film_notary',dict(certificate_sha256=pin))])
    result=call('verify_credentials',project='Step-20.json',manifest='Step-20.mp4.manifest.json')
    assert result['signed_steps']==4 and result['assertion']['synthetic']==ev['qc']['synthetic']
    assert result['assertion']['plan_hash']==ev['compiled_hash'] and result['capture']=='UNATTESTED'
    content=bytearray((ROOT/ev['file']).read_bytes())
    content[content.index(b'mdat')+113]^=1
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        modified=Path(tmp)/'changed.mp4'
        modified.write_bytes(content)
        try:notary.verify(modified,pin)
        except trust.Failure as exc:assert exc.detail['code']=='CREDENTIAL_INVALID'
        else:raise AssertionError('Altered media accepted')
    ev['checks']=dict(certificate=pin,trust=result['trust'],signature_verified=True,alteration_rejected=True,links=result['signed_steps'])
    done(ev)
