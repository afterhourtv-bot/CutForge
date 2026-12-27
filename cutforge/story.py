"""Graph master. Only the compiler writes the disposable frame-indexed plan."""
from copy import deepcopy
from fractions import Fraction
import math
from pathlib import Path
import re
from . import media,trust,engine,seeds
from .source import Source

FIELDS={'compile':('project output','')}
from . import continuous
ACTIONS={'film_sampling':continuous.params}
PRE=[]
POST=[]
QUERIES={}

def require(ok,op,msg,code='STORY_INVALID',**ctx):
    if not ok:
        raise trust.Failure(code,op,msg,**ctx)

def keys(d,allowed,op):
    require(isinstance(d,dict) and not set(d)-set(allowed.split()),op,
            'Expected only '+allowed,fields=sorted(d) if isinstance(d,dict) else None)

def ident(s):
    return isinstance(s,str) and re.fullmatch('[A-Za-z0-9_-]{1,100}',s)

def rat(x):
    return Fraction(str(x))

def arrange(doc):
    op='compile'
    keys(doc,'film_version intent sources nodes edges rules settings',op)
    require(type(doc.get('film_version')) is int and doc['film_version']==1 and
            isinstance(doc.get('intent'),str) and doc['intent'].strip(),op,'Missing film_version 1 or intent')
    nodes=doc['nodes']
    require(isinstance(nodes,dict) and isinstance(doc['sources'],dict) and all(map(ident,doc['sources'])),op,'Invalid graph or sources')
    moments={}; scenes={}; meanings=set()
    for k,node in nodes.items():
        require(ident(k) and isinstance(node,dict),op,'Invalid node id or body')
        kind=node.get('kind')
        if kind=='moment':
            keys(node,'kind label source at span weight audio video sound',op)
            require(node['source'] in doc['sources'] and rat(node['at'])>=0 and rat(node['span'])>0
                    and type(node.get('audio',False)) is bool,op,'Invalid moment '+k)
            keys(node.get('video',{}),'effects x y rotation opacity scale fit mask input_space',op)
            keys(node.get('sound',{}),'gain_db pan fade_in fade_out',op)
            moments[k]=set()
        elif kind in ('scene','meaning'):
            keys(node,'kind label',op)
            if kind=='scene': scenes[k]=set()
            else: meanings.add(k)
        else: require(False,op,'Unknown node kind',node=k)
    require(moments,op,'A film requires at least one moment')
    owners={}; order_edges=[]; triples=set()
    for edge in doc['edges']:
        require(isinstance(edge,list) and len(edge)==3 and tuple(edge) not in triples,op,'Malformed or duplicate edge')
        a,r,b=edge; triples.add(tuple(edge))
        require(a in nodes and b in nodes and a!=b,op,'Dangling or self edge',edge=edge)
        if r=='contains' and a in scenes and b in moments and b not in owners:
            owners[b]=a;scenes[a].add(b)
        elif r=='expresses' and a in moments and b in meanings:
            moments[a].add(b)
        elif r=='before' and (a in moments or a in scenes) and (b in moments or b in scenes):
            order_edges.append((a,b))
        else: require(False,op,'Invalid relation',edge=edge)
    rules=doc.get('rules',{})
    keys(rules,'weights limit exclude',op)
    weights=rules.get('weights',{})
    excluded=rules.get('exclude',[])
    require(isinstance(weights,dict) and set(weights)<=meanings and isinstance(excluded,list)
            and set(excluded)<=moments.keys(),op,'Unknown meaning or excluded moment')
    deps={k:set() for k in moments}
    for a,b in order_edges:
        for item in scenes.get(b,{b}):
            deps[item].update(scenes.get(a,{a}))
    scores={k:float(nodes[k].get('weight',0))+math.fsum(float(weights.get(t,0)) for t in sorted(tags))
            for k,tags in moments.items()}
    require(all(math.isfinite(x) for x in scores.values()),op,'Non-finite graph weight')
    pool=set(moments); order=[]
    while pool:
        ready=[k for k in pool if not deps[k]&pool]
        require(ready,op,'Cyclic precedence','GRAPH_CYCLE',moments=sorted(pool))
        best=min(ready,key=lambda k:(-scores[k],k))
        pool.remove(best)
        if best not in excluded: order.append(best)
    limit=rules.get('limit',len(order))
    require(type(limit) is int and 1<=limit<=len(order),op,'Invalid selection limit')
    return dict(order=order[:limit],scores=scores,scenes=owners,meanings={k:sorted(v) for k,v in moments.items()},
                omitted=sorted(set(moments)-set(order[:limit])),reason='Highest score among eligible moments, ties by ID')

def invoke(fn,*args):
    try:return fn(*args)
    except trust.Failure:raise
    except Exception as exc:
        raise trust.fault(exc,getattr(fn,"operation",fn.__globals__.get("OP",fn.__name__))) from exc

def compile_film(original,root,output,*,publishing=False):
    op='compile'
    from .commands import _path
    doc=deepcopy(original)
    opts=deepcopy(output)
    trace={'master_hash':trust.digest(original),'intent':doc['intent'],'choices':{},'synthetic':[]}
    settings=doc.get('settings',{})
    require(isinstance(settings,dict) and settings.keys()<=ACTIONS.keys(),op,'Unknown film setting')
    for fn in PRE: invoke(fn,doc,root,opts,trace)
    trace.update(arrange(doc))
    shutter=opts.pop('shutter',None)
    sampling=settings.get('film_sampling')
    if shutter is not None:
        continuous.shutter(shutter)
        require(sampling,op,'Select a reconstruction method with film_sampling')
    keys(opts,'width height fps delivery mix color effects dovi gamut_goal',op)
    fps=rat(opts['fps'])
    require(1<=fps<=240,op,'Unsupported output rate')
    plan=dict(version=1,assets=deepcopy(doc['sources']),layers=[],audio=[],**opts)
    plan['fps']=str(fps)
    rates={}
    for name,value in doc['sources'].items():
        path=_path(root,value,media.VIDEO|media.IMAGE|media.AUDIO|media.EXTRA)
        if path.suffix.lower() in media.VIDEO:
            src=Source(path,fps)
            try: rates[name]=src.fps,src.frames
            finally: src.close()
        elif path.suffix.lower() in media.IMAGE: rates[name]=fps,None
    for k,node in doc['nodes'].items():
        if node['kind']!='moment': continue
        require(node['source'] in rates,op,'Moment must point at picture media',moment=k)
        rate,count=rates[node['source']]
        require(count is None or (rat(node['at'])+rat(node['span']))*rate<=count,
                op,'Moment exceeds source duration','STORY_RANGE',moment=k)
    trace['shots']=[]
    t=Fraction(0)
    for k in trace['order']:
        m=doc['nodes'][k]; name=m['source']; rate,count=rates[name]
        at=rat(m['at']); span=rat(m['span'])
        start=round(t*fps); t+=span; length=round(t*fps)-start
        require(length>0,op,'Moment shorter than a delivery frame',moment=k)
        layer={'id':k,'source':name,'start':start,'duration':length,'in':int(at*rate) if count else 0,
               **m.get('video',{})}
        if sampling and count:
            layer['exposure']=dict(at=str(at),span=str(span),method=sampling['method'],shutter=shutter or dict(angle=0,samples=1))
            trace['synthetic'].append(dict(operation='film_sampling',moment=k,start=start,duration=length,
                                        region='full frame',kind='temporal reconstruction',**layer['exposure']))
        plan['layers'].append(layer)
        if m.get('audio'):
            plan['audio'].append(dict(id='audio_'+k,source=name,start=start,duration=length,
                                      in_samples=round(at*48000),**m.get('sound',{})))
        trace['shots'].append(dict(id=k,start=start,duration=length,source=name,at=str(at),span=str(span),
                                   source_rate=str(rate),scene=trace['scenes'].get(k)))
        t+=synthesis.extend(doc,k,layer,trace["shots"][-1],plan,trace,fps,rate)
    plan['frames']=round(t*fps)
    trace['duration_seconds']=str(t)
    for fn in POST: invoke(fn,doc,root,plan,trace,publishing)
    plan=seeds.normalize(plan)
    engine.validate(plan,root)
    return dict(plan=plan,trace=trace,plan_hash=trust.digest(plan))

def change(doc,item,root,log=None):
    d=deepcopy(doc)
    op=item['op']
    require(isinstance(item.get('author'),str) and item['author'].strip(),op,'An author is required')
    if op=='film_node':
        keys(item,'op author id node',op)
        if item['node'] is None: del d['nodes'][item['id']]
        else: d['nodes'][item['id']]=deepcopy(item['node'])
    elif op=='film_relation':
        keys(item,'op author edge remove',op)
        if item.get('remove',False): d['edges'].remove(item['edge'])
        else: d['edges'].append(deepcopy(item['edge']))
    elif op=='film_rules':
        keys(item,'op author values',op)
        d.setdefault('rules',{}).update(deepcopy(item['values']))
    elif op=='film_intent':
        keys(item,'op author intent',op)
        d['intent']=item['intent']
    elif op=='film_migrate':d=migrate_film.migrate(item,root)
    elif op=='film_recall':d=recall.recall(item,root)
    elif op in ('film_merge','film_lock'):d=branches.edit(doc,item,root,log or [])
    elif op in ACTIONS:
        keys(item,'op author values',op)
        if item['values'] is None: del d['settings'][op]
        else:
            d.setdefault('settings',{})[op]=ACTIONS[op](deepcopy(item['values']),d,root)
    else: require(False,op,'Unknown film operation','UNKNOWN_OPERATION')
    branches.guard(doc,d,item["author"])
    arrange(d)
    return d

def revise(doc,ops,log,root,dry=False,reversals=None):
    errors=[]
    require(isinstance(ops,list),'edit','Expected operations')
    if log: require(log[-1]['after']==trust.digest(doc),'edit','Stale master','STALE_HISTORY')
    for i,item in enumerate(ops):
        name=item.get('op','edit') if isinstance(item,dict) else 'edit'
        try:
            if name=='undo':
                count=item.get('count',1)
                require(type(count) is int and 1<=count<=len(log),name,'Invalid undo count','UNDO_RANGE')
                draft=doc
                for entry in reversed(log[-count:]): draft=trust.restore(draft,entry)
                if reversals is not None:reversals.extend(e['operation'] for e in reversed(log[-count:]))
                del log[-count:]; doc=draft
            else:
                result=change(doc,item,root,log)
                log.append(dict(operation=item,before=trust.digest(doc),after=trust.digest(result),
                                inverse=list(trust.inverse(doc,result))))
                doc=result
        except Exception as exc:
            err=trust.fault(exc,name,index=i)
            err.detail.update(index=i,operation=name)
            if not dry: raise err from exc
            errors.append(err.detail)
    return doc,errors

DEFAULT=dict(width=320,height=180,fps=24,delivery={'preset':'h264'})

def dispatch(root,data,path,doc):
    from .commands import _path,_preview
    cmd=data['command']
    folder=path.parent
    log=[] if cmd=='create' else trust.history(path)
    if cmd=='read':
        return dict(project=doc,operations=[x['operation'] for x in log],plan_hash=trust.digest(doc))
    if cmd in QUERIES:
        return QUERIES[cmd](root,data,path,doc,log)
    original=(doc,list(log))
    issues=[];reversals=[]
    if cmd in ('edit','undo','dry_run'):
        ops=data.get('operations',[]) if cmd!='undo' else [dict(op='undo',count=data.get('count',1))]
        doc,issues=revise(doc,ops,log,folder,cmd=='dry_run',reversals)
    try:
        result=compile_film(doc,folder,data.get('output',DEFAULT),publishing=cmd in ('render','submit'))
    except Exception as exc:
        err=trust.fault(exc,'compile')
        if cmd=='dry_run':return dict(valid=False,errors=issues+[err.detail])
        raise err from exc
    if cmd=='compile': return result
    if cmd=='dry_run':return dict(valid=not issues,errors=issues,trace=result['trace'])
    if cmd in ('create','edit','undo'):
        out=_path(root,data['out'],{'.json'},new=True)
        require(out.parent==folder,cmd,'Keep film revisions in one folder')
        if cmd!="create":recall.save(folder,*original)
        state=recall.save(folder,doc,log)
        trust.save_revision(out,doc,log)
        if reversals:learning.record(folder,dict(kind='undo',state=state,out=out.name,operations=reversals))
        return dict(out=data['out'],plan_hash=trust.digest(doc),undo_depth=len(log),state=state,trace=result['trace'])
    if cmd in ('submit','render'):
        evidence=dict(master=doc,trace=result['trace'],output=data['output'])
        if 'film_notary' in doc.get('settings',{}):
            draft=doc
            for entry in reversed(log):draft=trust.restore(draft,entry)
            evidence['events']=[dict(op=e['operation']['op'],author=e['operation']['author'],
                operation_hash=trust.digest(e['operation']),before=e['before'],after=e['after']) for e in log]
        return trust.submit(root,result['plan'],folder,data['out'],fresh=cmd=='render',story=evidence)
    if cmd=='validate': return result['trace']
    if cmd=='quote':
        from . import jobs
        return jobs.run(root,folder,result['plan'],data)
    raise trust.Failure('FILM_COMMAND',cmd,'Use compile to obtain a standard plan')

def route(root,data):
    from .commands import _path,_read
    cmd=data['command']
    if cmd=='create' and isinstance(data['data'],dict) and 'film_version' in data['data']:
        path=_path(root,data['out'],{'.json'},new=True)
        return dispatch(root,data,path,data['data'])
    if 'project' in data and cmd in set(QUERIES)|{'compile','edit','read','dry_run','validate','submit','render','undo','quote'}:
        path=_path(root,data['project'],{'.json'})
        doc=_read(path)
        if 'film_version' in doc:
            if cmd in ('submit','render'):
                require('output' in data,cmd,'Choose delivery fps, dimensions and codec in output')
            return dispatch(root,data,path,doc)
        require(cmd not in set(QUERIES)|{'compile'} and 'output' not in data,cmd,'Expected a graph master')
    return None
from . import world
from . import semantic
from . import goals
from . import performance
from . import continuity
from . import synthesis
from . import audience
from . import personalize
from . import reactions
from . import taste
from . import branches
from . import variants
from . import recall
from . import registry
from . import learning
from . import clearance
from . import migrate_film
from . import notary
