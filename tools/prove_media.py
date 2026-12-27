"""Real VFR -> fractional CFR -> proxy/original A/B, PCM and edit log proof."""
import json
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

from cutforge import media, audio, timecode
from cutforge.commands import execute

def prove(root):
    root.mkdir(parents=True)
    def cmd(name,**kw):
        return execute(root,dict(command=name,**kw))
    demo=Path(__file__).parents[1]/'extension/demo.mp4'
    subprocess.run([media.ffmpeg(),'-v','error','-ss','2','-i',str(demo),'-t','3.5','-vf',
        r'fps=30000/1001,scale=384:216,select=not(eq(mod(n\,8)\,7))','-fps_mode','vfr','-c:v','libx264',
        '-threads','2','-color_primaries','bt709','-color_trc','bt709','-colorspace','bt709',
        '-c:a','pcm_s24le','-ar','48000',str(root/'vfr.mov')],check=True)
    ing=cmd('ingest',path='vfr.mov',rate='30000/1001')
    assert ing['vfr'] and ing['warnings'] and ing['conformed'],ing
    rate=Fraction(30000,1001)
    base=dict(version=1,width=384,height=216,frames=60,fps=str(rate),timecode='00:00:59;10',
              assets={'plate':ing['path']},layers=[dict(id='take',source='plate',duration=60)],
              audio=[dict(id='left',source='plate',duration=30),
                     dict(id='right',source='plate',start=30,duration=30,**{'in':45})],
              delivery={'preset':'prores_422_hq'})
    cmd('create',data=base,out='base.json')
    xmp={'xmpDM:scene':'Umbra','xmpDM:shotName':'From VFR',
         'xmpDM:startTimecode':{'xmpDM:timeFormat':'2997DropTimecode','xmpDM:timeValue':'00:00:59;10'},
         'xmpDM:markers':[{'xmpDM:startTime':30,'xmpDM:name':'Cut','xmpDM:comment':'Sound overlaps here'}]}
    ops=[{'op':'set','id':'take','values':{'xmp':xmp}},
         {'op':'crossfade','left':'left','right':'right','samples':960}]
    pre=cmd('dry_run',project='base.json',operations=ops)
    assert pre['valid'],pre
    cmd('edit',project='base.json',operations=ops,out='edit.json')
    pr=cmd('proxies',project='edit.json',divisor=4)
    cmd('edit',project='edit.json',operations=pr['operations'],out='proxy.json')
    proxy=cmd('submit',project='proxy.json',out='proxy.mov')
    cmd('edit',project='proxy.json',operations=[{'op':'configure','values':{'proxy_mode':False}}],out='full.json')
    master=cmd('submit',project='full.json',out='CutForge-Time.mov')
    assert any(t['proxy'] for t in proxy['media_usage'])
    assert not any(t['proxy'] for t in master['media_usage'])
    data=json.loads((root/master['manifest']).read_text())
    assert data['qc']['audio']['samples']==96096,data['qc']['audio']
    assert data['qc']['fps']=='30000/1001' and data['qc']['frames']==60
    p=data['plan']
    a,b=[audio.sample_span(t,rate) for t in p['audio']]
    assert a[1]-b[0]==960
    assert p['layers'][0]['xmp']==xmp
    labels=[timecode.format_tc(i,rate,True) for i in range(1798,1803)]
    assert labels[2]=='00:01:00;02'
    data['checks']={'ingest':ing,'proxy_render':proxy,'edits':ops,'timecodes':labels,'audio_spans':[a,b],
                    'first_5_frame_lengths':[audio._at(k+1,rate)-audio._at(k,rate) for k in range(5)]}
    (root/'CutForge-Time.json').write_text(json.dumps(data,indent=2,allow_nan=False))
    print(data['qc']['audio'],labels,master['media_usage'])
if __name__=='__main__':
    prove(Path(sys.argv[1]))
