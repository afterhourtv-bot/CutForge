"""Local evidence for reviewable recommendations. Never modify engine defaults."""
from collections import Counter,defaultdict
from . import story,trust,recall,qc
from .story import require,keys
OP='film_defaults'

def record(folder,event):
    from .commands import _read,_write
    path=recall.file(recall.vault(folder),trust.digest(event),'.event')
    try:_write(path,trust.encode(event))
    except FileExistsError:require(_read(path)==event,OP,'Changed observation','HISTORY_TAMPERED')

def review(root,req,path,doc,log):
    result=qc.get(root,req['manifest'])
    require(req['section'] in result and result['story']['master_hash']==trust.digest(doc),'report_section','Choose a matching report and section')
    event=dict(kind='requested',master=trust.digest(doc),report=result['output_sha256'],section=req['section'])
    record(path.parent,event)
    return dict(value=result[req['section']],recorded=event)

def propose(root,req,path,doc,log):
    from .commands import _read
    bucket=recall.vault(path.parent)
    undone=Counter();sections=Counter();evidence=defaultdict(list);overrides=Counter()
    for name in sorted(bucket.glob('*.event')):
        e=_read(name)
        require(name.stem==trust.digest(e),OP,'Changed observation','HISTORY_TAMPERED')
        if e['kind']=='requested':sections[e['section']]+=1
        if e['kind']=='undo':
            for op in e['operations']:
                k=op['op'];undone[k]+=1;evidence[k].append(name.stem)
    for name in sorted(bucket.glob('*.state')):
        state=recall.load(path.parent,name.stem)
        entry=state['log'][-1]['operation'] if state['log'] else {}
        if entry.get('op')=='film_goals':
            for k in (entry.get('values') or {}).get('overrides',{}):overrides[k]+=1
    suggestions=[dict(operation=k,propose='preview_first',reason='Previously reversed',count=undone[k],evidence=evidence[k]) for k in sorted(undone)]
    return dict(version=1,scope='this local folder',reversals=dict(undone),overrides=dict(overrides),
                sections_requested=dict(sections),suggestions=suggestions,automatic_changes=False)

def post(doc,root,p,t,publishing):
    x=doc.get('settings',{}).get(OP)
    if x is None:return
    keys(x,'proposal version decision',OP)
    require(type(x['version']) is int and x['version']>0 and x['decision'] in ('review','reject','recommend'),OP,'Unknown proposal revision')
    require(x['proposal']['version']==1 and x['proposal']['automatic_changes'] is False,OP,'Unrecognized recommendation')
    t['choices'][OP]=dict(**x,applied_to_engine=False)

story.ACTIONS[OP]=lambda x,d,r:x
story.POST.append(post)
story.FIELDS.update(report_section=('project manifest section',''),propose_defaults=('project',''))
story.QUERIES.update(report_section=review,propose_defaults=propose)
