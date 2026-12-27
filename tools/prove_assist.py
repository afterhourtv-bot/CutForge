"""Real offline assist tools on a short 24fps moving test, the demo and a known speech fixture."""
from pathlib import Path
import sys,json,subprocess,shutil
from cutforge import media,trust
from cutforge.commands import execute

def prove(root):
    root.mkdir(parents=True)
    def call(command,**kw):
        return execute(root,dict(command=command,**kw))
    demo=Path(__file__).parents[1]/'extension/demo.mp4'
    subprocess.run([media.ffmpeg(),'-v','error','-ss','2','-i',str(demo),'-an','-t','3',
        '-vf','scale=128:72','-c:v','prores_ks','-profile:v','3','-threads','1',
        '-pix_fmt','yuv422p10le',str(root/'small.mov')],check=True)
    subprocess.run([media.ffmpeg(),'-v','error','-f','lavfi','-i',
        'flite=text=Five shots. One more cut. Roll the camera.:voice=slt','-af','apad','-t','3',
        '-ar','48000','-ac','2',str(root/'speech.wav')],check=True)
    ingest=call('ingest',path='small.mov')
    line=call('transcribe',path='speech.wav',model='pocketsphinx',speakers=1)
    known='Five shots. One more cut. Roll the camera.'
    def wer(ref,test):
        from re import findall
        ref=findall(r'[a-z]+',ref.lower())
        row=list(range(len(test)+1))
        for i,x in enumerate(ref):
            prev=row
            row=[i+1]
            for j,y in enumerate(test):
                row.append(min(prev[j+1]+1,row[-1]+1,prev[j]+(x!=y)))
        return row[-1]/len(ref)
    error=wer(known,[x['word'].lower() for x in line['words']])
    assert len(line['words'])>0
    words=[dict(word=w,start_ms=a,end_ms=b,speaker='S1') for w,a,b in zip(known.split(),
            [140,480,930,1160,1420,1770,2060,2160],[480,890,1160,1420,1770,2060,2160,2690],strict=True)]
    p=dict(version=1,fps='24',frames=72,width=256,height=144,assets={'A':'small.mov','B':'speech.wav'},
           delivery={'preset':'prores_422_hq'},layers=[dict(id='v1',source='A',duration=72)],
           audio=[dict(id='a1',source='B',duration=72,role='dialogue')],mix=dict(preset='podcasts'))
    call('create',data=p,out='base.json')
    base=call('read',project='base.json')
    last='base.json'
    ops=[]
    results={}
    def process(command,**kw):
        nonlocal last
        result=call(command,project=last,**kw)
        results[command]=result
        nxt=command+'.json'
        call('edit',project=last,out=nxt,operations=result['operations'])
        saved=call('read',project=nxt)['project']['assist'][result['settings_key']]
        assert saved==result['settings']
        last=nxt
        ops.extend(result['operations'])
    process('isolate',id='a1',model='rnnoise',out='clean.wav')
    process('upscale',id='v1',model='internal-2x',seed=19,out='enhanced')
    process('reframe',id='v1',width=144,height=144,smoothing=5)
    process('subtitles',words=words,out='CutForge-Assist.srt',size=8,y=.83)
    m=call('submit',project=last,out='CutForge-Assist.mov')
    r=json.loads((root/m['manifest']).read_bytes())
    assert r['qc']['frames']==72 and m['width']==144 and m['height']==144
    assert m['audio_check']['target_met']
    call('undo',project=last,count=len(ops),out='undo.json')
    assert call('read',project='undo.json')['plan_hash']==base['plan_hash']
    r['checks']=dict(ingest=ingest,transcript=line,script=known,word_error_rate=error,
        caption_source='Known flite test script with manually corrected timing',results=results,
        undo_hash=base['plan_hash'],limitations=['Single synthetic speaker','No separation of overlapping voices',
        'Word accuracy and upscale quality on unseen footage have not been established.'])
    (root/'CutForge-Assist.json').write_text(json.dumps(r,indent=2,allow_nan=False))
    print(len(ops),error,m['audio_check'])
if __name__=='__main__':
    prove(Path(sys.argv[1]))
