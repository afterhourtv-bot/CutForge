"""Reproduce the reference HDR10+ render and exercise the public AUI end to end.

From source root with cinema dependencies and the pinned native tools installed:
    PYTHONPATH=. python tools/prove_dovi.py /path/to/new-folder
"""
import json
from pathlib import Path
import shutil
import sys

from cutforge import trust, hdrplus, dovi
from cutforge.commands import execute
from prove_hdrplus import project,derive


def metadata(scenes):
    # Scene data is obtained from the actual decoded HDR10+ SEI verification.
    frames=[]
    for scene_id,s in enumerate(scenes):
        for f in range(s['duration']):
            frames.append(dict(NumberOfWindows=1,TargetedSystemDisplayMaximumLuminance=0,
                 SceneFrameIndex=f,SceneId=scene_id,SequenceFrameIndex=len(frames),
                 LuminanceParameters=dict(AverageRGB=s['average_maxrgb'],MaxScl=s['maxscl'],
                    LuminanceDistributions=dict(DistributionIndex=hdrplus.PERCENTAGES,
                                                DistributionValues=s['percentiles']))))
    return dict(JSONInfo=dict(HDR10plusProfile='A',Version='1.0'),SceneInfo=frames,
        SceneInfoSummary=dict(SceneFirstFrameIndex=[s['start'] for s in scenes],
                              SceneFrameNumbers=[s['duration'] for s in scenes]),
        ToolInfo=dict(Tool='CutForge',Version='0.7.0'))


def prove(dest):
    root=Path(dest).resolve()
    root.mkdir(parents=True)
    log=[]
    def write(file,data):
        (root/file).write_bytes(trust.encode(data))
    def read(file):
        return json.loads((root/file).read_bytes())
    def call(command,**kw):
        request=dict(command=command,**kw)
        log.append(request)
        write('commands.json',log)
        return execute(root,request)
    def edit(stem,ops,base='base.json'):
        project=stem+'.json'
        pre=call('dry_run',project=base,operations=ops)
        assert pre['valid'],pre
        receipt=call('edit',project=base,operations=ops,out=project)
        state=call('read',project=project)
        assert state['operations'][-len(ops):]==ops and receipt['plan_hash']==state['plan_hash']
        return project
    def render(stem,ops):
        job=edit(stem,ops)
        movie=stem+'.mp4'
        receipt=call('submit',project=job,out=movie)
        assert receipt==call('submit',project=job,out=movie)
        qc=call('qc',path=receipt['manifest'])
        assert qc['audio_check']['target_met'] and qc['frame_hashes']==baseqc['frame_hashes']
        dv=qc['dolby_vision']
        assert dv['official_dolby_verification']=='PENDING' and dv['verified'] is False
        assert dv['artistic_trims']=='PENDING LICENSE'
        ev=dv['open_source']
        assert ev['verified'] and ev['embedded'] and ev['final_extraction']['bytes_identical']
        assert ev['readback']['frames']==ev['mux']['frames']==24
        if ops[0]['op']=='dovi_generate':
            assert ev['status']==dovi.BUILT and ev['generator']['libdovi_and_cli_bytes_equal']
        for kind in ev['artifacts']:
            suffix=dict(rpu='.bin',xml='.xml',reimported='.reimported.bin',
                        config='.config.json',effective='.effective.json')[kind]
            call('dovi_artifact',path=receipt['manifest'],kind=kind,out=stem+suffix)
        check=call('dovi_extract',path=movie,out=stem+'.extracted.bin')
        assert check['rpu_sha256']==trust.content(root/(stem+'.bin'))
        parsed=call('dovi_inspect',path=movie)
        assert parsed['readback']==ev['readback']
        write(stem+'.readback.json',parsed)
        info=dict(verifier=ev['verifier'],status=ev['status'],movie=movie,sha256=receipt['sha256'],
                  plan_hash=receipt['plan_hash'],readback=ev['readback'],rpu_sha256=check['rpu_sha256'],
                  final_extraction=ev['final_extraction'],same_cached_job=True,
                  base_decoded_picture_hashes_identical=True,xml_roundtrip=ev.get('xml_roundtrip'))
        if info['xml_roundtrip']:
            rt=info['xml_roundtrip']
            assert rt['comparison']['change_count']==0 and rt['bytes_identical']
            assert (root/(stem+'.bin')).read_bytes()==(root/(stem+'.reimported.bin')).read_bytes()
        proof['exports'][stem]=info
        write('CutForge-Dovi-QC.json',proof)
        print(stem,check['rpu_sha256'],flush=True)
        return qc,parsed['rpus']
    shutil.copyfile(Path(__file__).resolve().parents[1]/'extension/demo.mp4',root/'umbra.mp4')
    pq=project('pq','hevc10')
    derive(pq,root)
    pq['mix']=dict(preset='streaming')
    base=call('create',data=pq,out='base.json')
    basejob=call('submit',project='base.json',out='base.mp4')
    baseqc=call('qc',path=basejob['manifest'])
    scenes=pq['delivery']['hdr10plus']
    hdrplus.verify(root/'base.mp4',scenes)
    write('hdr10plus.json',metadata(scenes))
    proof=dict(verifier=dovi.VERIFIER,tools=call('dovi_tools')['tools'],official_dolby_verification='PENDING',
               official_label='OFFICIAL DOLBY VERIFICATION: PENDING',artistic_trims='PENDING LICENSE',
               original_master_sha256=basejob['sha256'],exports={})
    print('Original master',basejob['sha256'],flush=True)
    xml={'op':'dovi_xml'}
    inject={'op':'dovi_inject'}
    v4='CutForge-Dovi-CM40'
    for version,stem in [('4.0',v4),('2.9','CutForge-Dovi-CM29')]:
        ops=[dict(op='dovi_generate',source='analysis',cm_version=version),xml,inject]
        qc,frames=render(stem,ops)
        evidence=qc['dolby_vision']['open_source']
        assert evidence['readback']['scene_starts']==[0,12]
        analysis=call('dovi_analyze',path='base.mp4',cm_version=version)
        assert analysis==evidence['pixel_analysis']
        assert [x['sha256'] for x in analysis['per_frame']]==baseqc['frame_hashes']
        assert analysis['cuts']==[12] and len(frames)==24
        assert call('undo',project=stem+'.json',count=3,out=stem+'.undo.json')['plan_hash']==base['plan_hash']
        proof['exports'][stem].update(shots=analysis['shots'],undo_restored=True)
        if version=='4.0':
            proof['delivery_qc']=qc
            main=frames
            original=call('submit',project=stem+'.json',out=stem+'.mp4')
            second=call('render',project=stem+'.json',out='repeat.mp4')
            assert second['sha256']==original['sha256']
            proof['exports'][stem]['fresh_repeat_sha256']=second['sha256']
    _,v=render('from-xml',[dict(op='dovi_generate',source='xml',path=v4+'.xml'),inject])
    assert v==main
    cfg=read(v4+'.config.json')
    _,v=render('from-json',[dict(op='dovi_generate',source='json',config=cfg),inject])
    assert v==main
    basecfg={k:v for k,v in cfg.items() if k not in ('shots','length')}
    _,v=render('from-hdr10plus',[dict(op='dovi_generate',source='hdr10plus',path='hdr10plus.json',
                                      config=basecfg,peak='max-scl'),xml,inject])
    assert [i for i,f in enumerate(v) if f['vdr_dm_data']['scene_refresh_flag']]==[0,12]
    crop=dict(active_area=dict(presets=[dict(id=1,left=0,right=0,top=4,bottom=4)],edits={'12-23':1}))
    _,v=render('edited',[dict(op='dovi_extract',path=v4+'.mp4'),dict(op='dovi_edit',config=crop),xml,inject])
    assert v[:12]==main[:12] and all(f!=g for f,g in zip(v[12:],main[12:]))
    def bars(frame):
        rows=frame['vdr_dm_data']['cmv29_metadata']['ext_metadata_blocks']
        return next(b['Level5'] for b in rows if 'Level5' in b)
    assert all(bars(f)['active_area_top_offset']==4 for f in v[12:])
    undo=call('undo',project='edited.json',count=3,out='restored.json')
    assert undo['undo_depth']==1
    call('edit',project='restored.json',operations=[inject],out='restored-injected.json')
    restored=call('submit',project='restored-injected.json',out='restored.mp4')
    assert restored['sha256']==original['sha256']
    proof['editor']=dict(verifier=dovi.VERIFIER,changed_frames=list(range(12,24)),before=bars(main[12]),
                         after=bars(v[12]),undo_and_reinject_sha256=restored['sha256'],restored_byte_exact=True)
    direct=call('dovi_inject',path='base.mp4',rpu=v4+'.bin',out='injected.hevc')
    back=call('dovi_extract',path='injected.hevc',out='stream.bin')
    assert direct['rpu_sha256']==back['rpu_sha256']==trust.content(root/(v4+'.bin'))
    proof['annex_b']=direct
    proof['negative_controls']=[]
    for step in [dict(op='dovi_generate',source='json',config={'length':23}),
                 dict(op='dovi_generate',source='json',config={'length':24,'typo':4}),
                 dict(op='dovi_generate',source='analysis',cuts=[24])]:
        dry=call('dry_run',project='base.json',operations=[step])
        assert not dry['valid'] and dry['errors'][0]['operation']=='dovi_generate'
        proof['negative_controls'].append(dry['errors'][0])
    proof['decision']='agent_review_required'
    write('CutForge-Dovi-QC.json',proof)
    print('Verified',len(proof['exports']),'RPU deliveries, XML, editor, undo, injection and extraction',flush=True)


if __name__=='__main__':
    if not __debug__:
        raise SystemExit('Assertions required. Disable Python optimization.')
    prove(sys.argv[1])
