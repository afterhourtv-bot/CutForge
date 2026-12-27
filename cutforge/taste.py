"""Portable, inspectable statistics learned from verified graph deliveries."""
from collections import defaultdict
from statistics import median
from . import story,trust,qc
from .story import keys,require,rat
OP='film_taste'
def learn(root,req,path,doc,log):
    from .commands import _read,_write,_path
    names=req['manifests']
    require(isinstance(names,list) and names and all(isinstance(n,str) and n for n in names) and
            len(set(names))==len(names),'learn_taste','Expected distinct film manifests')
    samples=defaultdict(list);lengths=[];evidence=[]
    for name in names:
        result=qc.get(root,name)
        m=_read(_path(root,name,{'.json'}))
        require('story' in m,'learn_taste','Requires a graph export with cut decisions')
        s=result['story']; base=m['story']['master'];fps=rat(m['plan']['fps'])
        evidence.append(dict(movie=result['output_sha256'],master=s['master_hash']))
        for i,shot in enumerate(s['shots']):
            n=rat(shot['duration']+shot.get('extension_frames',0))/fps
            lengths.append(n)
            for label in {base['nodes'][tag].get('label',tag) for tag in s['meanings'][shot['id']]}:
                samples[label].append((n,1-i/max(1,len(s['shots'])-1)))
    profile=dict(taste_version=1,evidence=evidence,count=len(lengths),median_seconds=str(median(lengths)),
                 meanings={label:dict(count=len(data),hold=str(median([n for n,_ in data])),priority=median([q for _,q in data]))
                           for label,data in sorted(samples.items())})
    out=_path(root,req['out'],{'.json'},new=True)
    _write(out,trust.encode(profile))
    return dict(profile=profile,sha256=trust.digest(profile),out=req['out'])

def apply(doc,root,out,t):
    x=doc.get('settings',{}).get(OP)
    if x is None:return
    keys(x,'profile sha256 approve',OP)
    v=x['profile']
    require(isinstance(v,dict) and type(v.get('taste_version')) is int and v['taste_version']==1
            and trust.digest(v)==x.get('sha256') and type(x.get('approve')) is bool,OP,'Profile changed or approval missing')
    require(rat(v['median_seconds'])>0 and isinstance(v['meanings'],dict),OP,'Invalid profile duration or labels')
    for label,a in v['meanings'].items():
        require(isinstance(label,str) and isinstance(a,dict) and rat(a['hold'])>0 and
                type(a.get('priority')) in (int,float) and 0<=a['priority']<=1,OP,'Invalid learned hold or priority')
    data=story.arrange(doc)
    proposed={}
    for k in data['order']:
        tags=sorted({doc['nodes'][name].get('label',name) for name in data['meanings'][k]} & v['meanings'].keys())
        refs=[v['meanings'][tag] for tag in tags]
        target=median([rat(a['hold']) for a in refs]) if refs else rat(v['median_seconds'])
        priority=median([a['priority'] for a in refs]) if refs else .5
        node=doc['nodes'][k]
        edit=dict(span=str(min(target,rat(node['span']))),weight=priority)
        proposed[k]=dict(edit=edit,matching_labels=tags,learned_hold=str(target))
        if x['approve']:node.update(edit)
    if x['approve']:
        from .audience import retain_selection
        retain_selection(doc,data['order'])
        doc.setdefault('rules',{})['weights']={}
    t['choices'][OP]=dict(proposal=proposed,approved=x['approve'],method='Median observed duration capped at offered span and median relative earliness')
story.FIELDS['learn_taste']=('project manifests out','')
story.QUERIES['learn_taste']=learn
story.ACTIONS[OP]=lambda x,d,r:x
# Approved holds are proposals to the duration solver. Scoring can then
# reorder the selected moments without a subsequent taste override.
story.PRE.insert(next((i for i,f in enumerate(story.PRE)
                       if f.__module__ in {__package__+'.goals',__package__+'.audience'}),len(story.PRE)),apply)
