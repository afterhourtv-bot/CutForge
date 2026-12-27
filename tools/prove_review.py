"""An agent makes a reversible creative decision after reading the real delivery report."""
from pathlib import Path
import json,sys
from cutforge.commands import execute

def prove(root):
    def call(command,**kw):
        return execute(root,dict(command=command,**kw))
    original='CutForge-QC-ProRes.mov.manifest.json'
    first=call('qc',path=original)
    assert first['gamut']['warning'] and first['gamut']['rgb_outside']>0
    source=json.loads((root/original).read_bytes())['plan']
    call('create',data=source,out='review-source.json')
    op=dict(op='configure',values={
        'effects':[dict(op='grade',name='QC review',space='working',lift=.0025,saturation=.9)]})
    call('edit',project='review-source.json',operations=[op],out='review.json')
    render=call('submit',project='review.json',out='CutForge-Review.mov')
    after=call('qc',path=render['manifest'])
    undo=call('undo',project='review.json',out='original.json')
    assert undo['plan_hash']==call('read',project='review-source.json')['plan_hash']
    assert first['plan_hash']==undo['plan_hash'] and first['plan_hash']!=render['plan_hash']
    assert first['frame_hashes']!=after['frame_hashes']
    assert after['audio_check']['target_met']
    report={'operation':op,'before':first,'after':after,'export':render,'undo_restored_source_plan':True,
            'reason':'Test the effect of a small scene-linear lift and 10% saturation reduction on decoded RGB excursions.',
            'decision':'A creative change for review. The original and all findings remain available.'}
    (root/'CutForge-Review.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    print(first['gamut'],after['gamut'])
if __name__=='__main__':
    prove(Path(sys.argv[1]))
