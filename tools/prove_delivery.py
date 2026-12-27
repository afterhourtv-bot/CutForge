"""Verify platform targets, queue identity, decoded QC, HDR and cinema frames."""
import sys,json,shutil,time
from pathlib import Path
from copy import deepcopy
from cutforge.commands import execute
from cutforge import trust
from prove_hdrplus import project,derive,inspect

def prove(root):
    root.mkdir(parents=True)
    def call(command,**kw):
        return execute(root,dict(command=command,**kw))
    shutil.copyfile(Path(__file__).parents[1]/'extension/demo.mp4',root/'umbra.mp4')
    pq=project('pq','hevc10')
    derive(pq,root)
    base={**pq,'color':{**pq['color'],'output':'rec709'},'delivery':dict(preset='prores_422_hq')}
    jobs=[dict(name='ProRes',profile='broadcast',out='CutForge-QC-ProRes.mov'),
          dict(name='DNxHR',profile='atsc',out='CutForge-QC-DNxHR.mov'),
          dict(name='HDR10Plus',profile='streaming',out='CutForge-QC-HDR.mp4',
               values=dict(delivery=pq['delivery'],color=pq['color']))]
    old=call('create',data=base,out='base.json')
    op=dict(op='configure',values=dict(render_queue=jobs))
    check=call('dry_run',project='base.json',operations=[op])
    assert check['valid'],check
    call('edit',project='base.json',operations=[op],out='queue.json')
    quote=call('quote',project='queue.json')
    assert len(quote['jobs'])==3 and not any((root/j['out']).exists() for j in jobs)
    before=time.perf_counter()
    results=call('queue',project='queue.json')
    seconds=time.perf_counter()-before
    assert results==call('queue',project='queue.json')
    assert call('undo',project='queue.json',out='undo.json')['plan_hash']==old['plan_hash']
    report=dict(artistic_trims="PENDING LICENSE",quote=quote,queue=results,elapsed_seconds=round(seconds,3),
                replay_identical=True,undo_restored=True,observations={})
    for row,q in zip(results['jobs'],quote['jobs'],strict=True):
        item=row['result']
        qc=call('qc',path=item['manifest'])
        assert item['sha256']==trust.content(root/item['out'])
        assert item['plan_hash']==q['plan_hash']==qc['plan_hash']
        assert len(qc['frame_hashes'])==24 and len(qc['shot_frame_hashes'])==2
        assert qc['audio_check']['target_met'],qc['audio_check']
        assert item['decision']==qc['decision']=='agent_review_required'
        report['observations'][row['name']]=qc
        print(row['name'],qc['frames'],qc['audio_check']['integrated_lufs'],qc['dead_pixels']['status'],qc['photosensitivity']['status'],flush=True)
        if row['name']=='HDR10Plus':
            report['independent_hdr_check']=inspect(root/item['out'],json.loads((root/item['manifest']).read_text()),'pq')
    report['actual_bytes']=sum(r['result']['bytes'] for r in results['jobs'])
    dcp=deepcopy(base)
    dcp.update(frames=6,width=2048,height=858,audio=[],delivery={'preset':'dcp'})
    dcp['layers']=dcp['layers'][:1]
    dcp["layers"][0].update(duration=6)
    dcp['color']['output']='p3-d65'
    call('create',data=dcp,out='cinema.json')
    dq=call('quote',project='cinema.json')
    seq=call('submit',project='cinema.json',out='CutForge-XYZ')
    qc=call('qc',path=seq['manifest'])
    assert qc["frames"]==6 and seq['packaged_dcp']==False
    assert seq['picture_bytes']==dq['estimated_bytes']
    report['cinema']=dict(export=seq,qc=qc,quote=dq)
    (root/'CutForge-Delivery.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    print('XYZ',seq['picture_bytes'],'movie estimates vs actual',quote['estimated_bytes'],report['actual_bytes'],
          quote['estimated_seconds'],report['elapsed_seconds'])
if __name__=='__main__':
    prove(Path(sys.argv[1]))
