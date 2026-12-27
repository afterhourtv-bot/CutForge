"""Search time-tagged evidence with separate measured and human assertions."""
from functools import lru_cache
from copy import deepcopy
from pathlib import Path
from . import media,story,trust
from .story import keys,require

OP='film_index'
TAG_FIELDS=('identity','object','place','action','emotion','prop','wardrobe','speaker','note')

@lru_cache(6)
def analyze(path,digest,speech,speakers):
    from .meaning import measure
    return measure(path,speech=speech,speakers=speakers)

def index(v,doc,root):
    keys(v,'sources speech speakers annotations',OP)
    sources=v.get('sources',sorted(k for k,p in doc['sources'].items()
                                   if Path(p).suffix.lower() in media.VIDEO))
    require(isinstance(sources,list) and sources and len(set(sources))==len(sources)
            and set(sources)<=doc['sources'].keys(),OP,'Invalid source set')
    speech=v.get('speech',False); speakers=v.get('speakers',1)
    require(type(speech) is bool and type(speakers) is int and 1<=speakers<=16,OP,'Invalid ASR controls')
    data={}
    for name in sources:
        path=media.local(root,doc['sources'][name])
        require(path.suffix.lower() in media.VIDEO,OP,'Expected a video source')
        digest=trust.content(path)
        data[name]=dict(metrics=deepcopy(analyze(path,digest,speech,speakers)),sha256=digest)
    annotations=v.get('annotations',[])
    require(isinstance(annotations,list),OP,'Expected a list of annotations')
    durations={}
    for a in annotations:
        keys(a,'source begin end '+' '.join(TAG_FIELDS),OP)
        name=a.get('source')
        require(name in data and 'begin' in a and 'end' in a,OP,'Expected indexed source, begin and end')
        if name not in durations:
            # A final measurement bucket can contain less than one second.
            path=media.local(root,doc['sources'][name])
            stream=media._probe(path,'-select_streams','v:0','-show_entries',
                                'stream=duration_ts,time_base,nb_frames,avg_frame_rate')['streams'][0]
            duration=len(data[name]['metrics']['seconds'])
            if 'duration_ts' in stream and 'time_base' in stream:
                duration=stream['duration_ts']*story.rat(stream['time_base'])
            elif 'nb_frames' in stream and stream.get('avg_frame_rate') not in (None,'0/0','0/1'):
                duration=int(stream['nb_frames'])/story.rat(stream['avg_frame_rate'])
            durations[name]=duration
        require(0<=story.rat(a['begin'])<story.rat(a['end'])<=durations[name],
                OP,'Annotation outside indexed duration',source=name,duration=str(durations[name]))
        tags={k:a[k] for k in TAG_FIELDS if k in a}
        require(tags and all(isinstance(t,str) and t.strip() for t in tags.values()),OP,'Expected text annotations')
    return dict(request=v,index=data)

def inspect(doc,root):
    state=doc.get('settings',{}).get(OP)
    require(state,OP,'Index this project first','INDEX_MISSING')
    for name,entry in state['index'].items():
        path=media.local(root,doc['sources'][name])
        require(trust.content(path)==entry['sha256'],OP,'Indexed source changed','INDEX_STALE',source=name)
    return state

def query(root,req,path,doc,history):
    state=inspect(doc,path.parent)
    filters=req['where']
    keys(filters,'source text min_quality camera_motion has_face '+' '.join(TAG_FIELDS),'find')
    quality=filters.get('min_quality',0)
    require(type(quality) in (int,float) and 0<=quality<=1 and type(filters.get('has_face',False)) is bool,
            'find','Expected min_quality in [0,1] and a boolean has_face')
    require(all(isinstance(v,str) and v.strip() for k,v in filters.items() if k not in ('min_quality','has_face')),
            'find','Expected nonempty text search fields')
    require('source' not in filters or filters['source'] in state['index'],'find','Source was not indexed')
    require(filters.get('camera_motion','unknown') in ('left','right','up','down','static','unknown'),
            'find','Unknown camera motion')
    rows=[]
    for name,entry in state['index'].items():
        if name!=filters.get('source',name):continue
        for row in entry['metrics']['seconds']:
            t=row['second']
            if row['quality']<filters.get('min_quality',0): continue
            if 'camera_motion' in filters and row['camera_motion']!=filters['camera_motion']:continue
            if 'has_face' in filters and bool(row['faces'])!=filters['has_face']:continue
            words=[w for w in entry['metrics']['words'] if w['start_ms']<1000*(t+1) and w['end_ms']>1000*t]
            labels=[a for a in state['request'].get('annotations',[]) if a['source']==name
                    and story.rat(a['begin'])<t+1 and story.rat(a['end'])>t]
            if any(not any(a.get(k)==filters[k] for a in labels)
                   and not (k=='speaker' and any(w.get('speaker')==filters[k] for w in words)) for k in TAG_FIELDS if k in filters):
                continue
            text=' '.join([w['word'] for w in words]+[str(a[k]) for a in labels for k in TAG_FIELDS if k in a])
            if filters.get('text','').casefold() in text.casefold():
                rows.append(dict(source=name,measurement=row,reviewed_tags=labels,words=words))
    return dict(master_hash=trust.digest(doc),matches=rows)

def pre(doc,root,output,trace):
    if OP in doc.get('settings',{}):
        s=inspect(doc,root)
        trace['choices'][OP]={k:dict(source_hash=e['sha256'],seconds=len(e['metrics']['seconds']),
             words=len(e['metrics']['words']),index_hash=trust.digest(e['metrics'])) for k,e in s['index'].items()}

story.ACTIONS[OP]=index
story.FIELDS['find']=('project where','')
story.QUERIES['find']=query
story.PRE.append(pre)
