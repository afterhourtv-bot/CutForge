"""Run from the repository root with PYTHONPATH=. and a new output directory."""
import json
import shutil
import sys
from pathlib import Path
from cutforge.commands import execute

def prove(root):
    root.mkdir(parents=True)
    shutil.copyfile(Path(__file__).parents[1]/'extension/demo.mp4',root/'Umbra.mp4')
    def call(command,**kwargs):
        return execute(root,dict(command=command,**kwargs))
    base=call('init',path='Umbra.mp4',out='base.json')
    ops=[
        {'op':'ripple_delete','start':96,'duration':144},
        {'op':'ripple_delete','start':0,'duration':48},
        {'op':'split','id':'v1','at':24,'right_id':'v2'},
        {'op':'set','id':'v2','values':{'effects':[{'op':'grain','amount':.012,'seed':1247}]}},
        {'op':'configure','values':{'delivery':{'preset':'prores_422_hq'}}}
    ]
    ok=call('dry_run',project='base.json',operations=ops)
    assert ok['valid'],ok
    bad=call('dry_run',project='base.json',operations=[
        {'op':'set','id':'v1','values':{'in':99999}},
        {'op':'configure','values':{'fps':'1000/1'}},
        {'op':'add','track':'layers','clip':{'id':'title','text':'Hi','font':'absent','duration':6}},
        {'op':'configure','values':{'assets':{'src':'offline.mp4'}}},
        {'op':'split','id':'v1','at':2,'right_id':'v2'},
        {'op':'transition','left':'v1','right':'v2','duration':20,'type':'cross_dissolve','alignment':'center'}])
    assert not bad['valid'] and len(bad['errors'])>=4,bad
    assert not list(root.glob('*.mov'))
    result=call('edit',project='base.json',operations=ops,out='plan.json')
    undo=call('undo',project='plan.json',count=len(ops),out='undo.json')
    assert base['plan_hash']==undo['plan_hash']
    read=call('read',project='plan.json')
    assert read['operations']==ops and result['plan_hash']==read['plan_hash']
    call('frame',project='plan.json',at='00:00:01:00',out='frame.png')
    stats=call('scopes',project='plan.json',at='00:00:01:00')
    assert stats['at']==24
    one=call('submit',project='plan.json',out='CutForge-Trust.mov')
    repeat=call('submit',project='plan.json',out='retry.mov')
    assert one==repeat and not (root/'retry.mov').exists()
    two=call('render',project='plan.json',out='independent.mov')
    def manifest(r):return json.loads((root/r['manifest']).read_text())
    a,b=manifest(one),manifest(two)
    assert a['qc']['frame_hashes']==b['qc']['frame_hashes'] and one['sha256']==two['sha256']
    assert len(a['qc']['frame_hashes'])==48 and set(a['qc']['shot_frame_hashes'])=={'v1','v2'}
    a['checks']={'invalid_dry_run':bad,'valid_dry_run':ok,'original_plan_hash':base['plan_hash'],
                 'undone_plan_hash':undo['plan_hash'],'operations':ops,'repeat_submission':repeat['job_id'],
                 'independent_render_sha256':two['sha256'],'equal_frame_hashes':48,
                 'scopes_00:00:01:00':stats['scopes']}
    (root/'CutForge-Trust.json').write_text(json.dumps(a,indent=2,allow_nan=False))
    print(one['job_id'],one['sha256'],a['qc']['audio'],[e['code'] for e in bad['errors']])

if __name__=='__main__':
    prove(Path(sys.argv[1]))
