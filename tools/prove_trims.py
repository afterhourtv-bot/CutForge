"""Run after prove_hdrplus.py. Keep notes distinct from Dolby-generated metadata."""
from cutforge.commands import execute
from cutforge.trust import Failure
from pathlib import Path
import sys,json

def prove(root):
    def call(command,project,**kw):
        return execute(root,dict(command=command,project=project,**kw))
    edits=[dict(op='set',id='cut'+str(i),values={'dolby_trims':[dict(target_nits=100,gain=(i+1)*.1)]}) for i in range(2)]
    base=call('read','pq.json')
    dry=call('dry_run','pq.json',operations=edits)
    assert dry['valid'],dry
    call('edit','pq.json',operations=edits,out='trim.json')
    report=call('trim_review','trim.json')
    for shot,edit in zip(report['shots'],edits,strict=True):
        assert shot['requested_trims']==edit['values']['dolby_trims']
    call('undo','trim.json',count=2,out='before-trims.json')
    report['undo_restored_plan_hash']=call('read','before-trims.json')['plan_hash']==base['plan_hash']
    assert report['undo_restored_plan_hash']
    try:
        report['dolby']=call('dolby_analysis','trim.json')
    except Failure as exc:
        report['dolby']=exc.detail
    print(report['shots'],report['dolby'].get('code'))
    (root/'CutForge-Trim-Review.json').write_text(json.dumps(report,indent=2,allow_nan=False))

if __name__=='__main__':
    prove(Path(sys.argv[1]))
