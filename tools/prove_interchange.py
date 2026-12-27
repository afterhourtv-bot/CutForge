"""Reproduce the four ingest paths, equivalent cuts, OTIO round-trip and loss reports."""
from pathlib import Path
import sys,json,subprocess
import aaf2
from cutforge.commands import execute
from cutforge.media import ffmpeg

def prove(root):
    root.mkdir(parents=True)
    def cmd(command,**kw):
        return execute(root,dict(command=command,**kw))
    demo=Path(__file__).parents[1]/'extension/demo.mp4'
    subprocess.run([ffmpeg(),'-v','error','-i',str(demo),'-t','4','-vf','scale=384:216',
                    '-c:v','libx264','-threads','2','-ar','48000','-c:a','pcm_s24le',str(root/'Umbra.mov')],check=True)
    with aaf2.open(str(root/'timeline.aaf'),'w') as f:
        source=f.create.MasterMob('Umbra.mov')
        f.content.mobs.append(source)
        slot=source.create_timeline_slot(24)
        slot.segment=f.create.Filler('picture',96)
        comp=f.create.CompositionMob('CutForge')
        f.content.mobs.append(comp)
        track=comp.create_timeline_slot(24)
        track.segment=source.create_source_clip(slot.slot_id,start=48,length=24,media_kind='picture')
    (root/'timeline.edl').write_text('''TITLE: Umbra
FCM: NON-DROP FRAME
001 AX V C 00:00:02:00 00:00:03:00 00:00:00:00 00:00:01:00
* FROM CLIP NAME: Umbra.mov
''')
    (root/'timeline.fcpxml').write_text('''<fcpxml version="1.11">
  <resources><format id="r1" width="384" height="216" frameDuration="1/24s"/>
  <asset id="r2" format="r1" name="Umbra" hasVideo="1" hasAudio="1" start="0s" duration="4s">
   <media-rep kind="original-media" src="file:///Media/Umbra.mov"/>
  </asset></resources>
  <library><event><project><sequence format="r1" duration="1s" tcStart="0s" tcFormat="NDF">
   <spine><asset-clip ref="r2" offset="0s" start="2s" duration="1s">
     <marker start="5/2s" value="Cue" note="Check skin" duration="1/24s"/>
     <filter-video ref="missing"><param name="opacity" value="0.5"/></filter-video>
   </asset-clip></spine>
  </sequence></project></event></library>
</fcpxml>''')
    reports={}
    for ext in ('edl','aaf','fcpxml'):
        report=cmd('import',path='timeline.'+ext,out=ext+'.json',rate='24',relink={'AX':'Umbra.mov'})
        reports[ext]={k:v for k,v in report.items() if k!='operations'}
        plan=report['operations'][0]['plan']
        assert plan['frames']==24 and plan['layers'][0]['in']==48,plan
        assert all(all(k in item for k in ('location','reason','feature')) for item in report['losses'])
        cmd('validate',project=ext+'.json')
    reports['outbound']=cmd('export_otio',project='fcpxml.json',out='CutForge-Interchange.otio')
    back=cmd('import',path='CutForge-Interchange.otio',out='returned.json')
    assert back['plan_hash']==reports['fcpxml']['plan_hash'] and back['loss_count']==0,back
    reports['inbound']={k:v for k,v in back.items() if k!='operations'}
    cmd('edit',project='edl.json',operations=back['operations'],out='adopted.json')
    undo=cmd('undo',project='adopted.json',out='before.json')
    assert undo['plan_hash']==reports['edl']['plan_hash']
    results={}
    for name in ('edl','aaf','fcpxml','returned'):
        src=name+'.json'
        cmd('edit',project=src,out=name+'-384.json',operations=[{'op':'configure','values':{'width':384,'height':216}}])
        render=cmd('render',project=name+'-384.json',out=('CutForge-Interchange' if name=='returned' else name)+'.mov')
        manifest=json.loads((root/render['manifest']).read_text())
        results[name]=manifest['qc']['frame_hashes']
    assert all(h==results['edl'] for h in results.values())
    manifest['checks']={'conversions':reports,'hashes_by_import':results,'undo_import_hash':undo['plan_hash'],
                        'comparison_raster':[384,216]}
    (root/'CutForge-Interchange.json').write_text(json.dumps(manifest,indent=2,allow_nan=False))
    print('Matching picture hashes',len(results['returned']),{k:v['loss_count'] for k,v in reports.items()})

if __name__=='__main__':
    prove(Path(sys.argv[1]))
