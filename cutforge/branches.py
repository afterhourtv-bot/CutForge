"""Project-local three-way merge with explicit graph-region ownership."""
from copy import deepcopy
from . import story,trust
from .story import keys,require
LOCK='film_lock';MERGE='film_merge'
absent=object()
def combine(a,b,c,path,conflicts):
    if b==c or c==a:return b
    if b==a:return c
    if all(isinstance(x,dict) for x in (a,b,c)):
        out={}
        for k in sorted(set(a)|set(b)|set(c)):
            val=combine(a.get(k,absent),b.get(k,absent),c.get(k,absent),path+[k],conflicts)
            if val is not absent:out[k]=val
        return out
    conflicts.append(path)
    return b

def ancestry(doc,history,base):
    ops=[]
    for entry in reversed(history):
        if trust.digest(doc)==base:break
        doc=trust.restore(doc,entry)
        ops.append(entry['operation'])
    require(trust.digest(doc)==base,MERGE,'Base is not an ancestor','WRONG_BASE')
    return ops[::-1]

def changelog(ops):
    result={}
    for item in ops:
        who=item['author']
        subject=item.get('id') or item.get('moment') or item.get('edge') or list(item.get('values',{}))
        text=item['op'].removeprefix('film_').replace('_',' ')
        result.setdefault(who,[]).append(dict(action=f'Changed {text} {subject}',operation=item))
    return result

def inspect(root,doc,log,request):
    from .commands import _read,_path
    base=_read(_path(root,request['base'],{'.json'}))
    path=_path(root,request['incoming'],{'.json'})
    other=_read(path)
    bh=trust.digest(base)
    left=ancestry(doc,log,bh);right=ancestry(other,trust.history(path),bh)
    conflicts=[]
    result=combine(base,doc,other,[],conflicts)
    return dict(base_hash=bh,ours=trust.digest(doc),theirs=trust.digest(other),
        conflicts=conflicts,ours_log=changelog(left),theirs_log=changelog(right),operations=right),deepcopy(result)

def guard(old,new,author):
    owners=old.get('settings',{}).get(LOCK,{})
    current=new.get('settings',{}).get(LOCK,{})
    for k,owner in owners.items():
        require(k not in current or k in new['nodes'],LOCK,'Release the lock before deleting the moment','REGION_LOCKED',moment=k)
        if owner==author:continue
        def region(d):
            return [d['nodes'].get(k),[e for e in d['edges'] if k in (e[0],e[2])]]
        require(current.get(k)==owner and region(old)==region(new),LOCK,'Region owned by another author','REGION_LOCKED',owner=owner,moment=k)

def edit(doc,item,root,log):
    op=item['op'];author=item['author']
    if op==LOCK:
        keys(item,'op author moment release',op)
        k=item['moment'];d=deepcopy(doc)
        owners=d.setdefault('settings',{}).setdefault(LOCK,{})
        require(doc['nodes'][k]['kind']=='moment' and type(item.get('release',False)) is bool,op,'Expected moment lock')
        if item.get('release'):del owners[k]
        else:owners[k]=author
        return d
    keys(item,'op author base incoming ours theirs base_hash',MERGE)
    diff,result=inspect(root,doc,log,item)
    require(all(diff[k]==item[k] for k in ('ours','theirs','base_hash')),op,'Branch changed','STALE_BRANCH')
    require(not diff['conflicts'],op,'Resolve conflicting edits first','MERGE_CONFLICT',paths=diff['conflicts'])
    for operation in diff['operations']:
        if operation['op']=='film_merge':continue
        if operation['op']=='film_node':
            k=operation['id']
            owner=doc.get('settings',{}).get(LOCK,{}).get(k)
            require(not owner or owner==operation['author'],op,'Incoming region is locked','REGION_LOCKED',moment=k)
    result.setdefault('settings',{}).setdefault(MERGE,[]).append(dict(author=author,**diff))
    return result

def post(d,root,p,t,publishing):
    settings=d.get('settings',{})
    for key in (LOCK,MERGE):
        if key in settings:t['choices'][key]=settings[key]

def query(root,req,path,doc,log):
    return inspect(path.parent,doc,log,req)[0]
story.FIELDS['film_diff']=('project base incoming','')
story.QUERIES['film_diff']=query
story.ACTIONS[LOCK]=story.ACTIONS[MERGE]=edit
story.POST.append(post)
