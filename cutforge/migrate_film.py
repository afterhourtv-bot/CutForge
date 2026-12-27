"""Explicit v1 frame-plan importer for contiguous cuts. Refuse lossy imports."""
from . import story,media,trust
from .story import require,rat
from .source import Source
OP='film_migrate'

def exact(d,fields):
    lost=sorted(d.keys()-set(fields.split()))
    require(not lost,OP,'Unrepresented fields','MIGRATION_LOSS',fields=lost)

def migrate(item,root):
    from .commands import _read,_path
    story.keys(item,'op author source expected intent relink',OP)
    old=_read(_path(root,item['source'],{'.json'}))
    require(trust.digest(old)==item['expected'] and old['version']==1,OP,'Unrecognized or changed source plan')
    exact(old,'version assets fps width height layers frames delivery audio mix effects color')
    relink=item.get('relink',{})
    require(relink.keys()<=old['assets'].keys(),OP,'Unknown relink')
    assets={**old['assets'],**relink}
    hashes={}
    for key,ref in assets.items():
        before=media.local(root,old['assets'][key])
        after=media.local(root,ref)
        hashes[key]=trust.content(before)
        require(hashes[key]==trust.content(after),OP,'Media content changed','RELINK_MISMATCH',asset=key)
    audio={a['start']:a for a in old.get('audio',[])}
    require(len(audio)==len(old.get('audio',[])),OP,'Overlapping audio','MIGRATION_LOSS')
    nodes={};edges=[];previous=None;pos=0;fps=rat(old['fps'])
    for layer in old['layers']:
        exact(layer,'id source start duration in effects rotation opacity x y scale fit mask input_space')
        k=layer['id'];size=layer['duration'];key=layer['source']
        require(k not in nodes and layer['start']==pos,OP,'Overlapping, gapped or duplicate shots','MIGRATION_LOSS')
        src=Source(media.local(root,assets[key]),fps)
        try:at=rat(layer.get('in',0))/src.fps
        finally:src.close()
        node=dict(kind='moment',source=key,span=str(size/fps),at=str(at),audio=pos in audio)
        view={k:v for k,v in layer.items() if k not in ('id','start','duration','in','source')}
        if view:node['video']=view
        if pos in audio:
            a=audio.pop(pos)
            exact(a,'id source start duration in in_samples gain_db pan fade_in fade_out')
            require(a['source']==key and a['duration']==size and a.get('id','audio_'+k)=='audio_'+k and
                round(48000*rat(a.get('in',0))/fps)+a.get('in_samples',0)==round(at*48000),
                OP,'Detached or asynchronous sound','MIGRATION_LOSS',moment=k)
            sound={k:v for k,v in a.items() if k in ('gain_db','pan','fade_in','fade_out')}
            if sound:node['sound']=sound
        if previous:edges.append([previous,'before',k])
        nodes[k]=node
        pos+=size;previous=k
    require(pos==old['frames'] and not audio,OP,'Track length mismatch','MIGRATION_LOSS')
    out={k:old[k] for k in ('width','height','fps','delivery','mix','color','effects') if k in old}
    evidence=dict(source_hash=item['expected'],assets=hashes,relink=relink,losses=[],original_output=out,
                  from_schema='frame-plan-v1',to_schema='film-graph-v1')
    return dict(film_version=1,intent=item['intent'],sources=assets,nodes=nodes,edges=edges,settings={OP:evidence})

def post(doc,root,p,t,publishing):
    if OP in doc.get('settings',{}):
        t['choices'][OP]=doc['settings'][OP]
story.ACTIONS[OP]=migrate
story.POST.append(post)
