"""Explicit director-supplied scoring model. No viewer analytics or tracking."""
from copy import deepcopy
import random,math
from . import story,trust
from .story import keys,require,rat

OP='film_evolve'
def retain_selection(doc,order):
    # A limit can omit moments that still have a high standalone node weight.
    # Clearing the meaning weights must never let an unscored moment back in.
    pool={k for k,v in doc['nodes'].items() if v['kind']=='moment'}
    if pool-set(order):
        doc.setdefault('rules',{})['exclude']=sorted(pool-set(order))

def prioritize(doc,order):
    # The graph still enforces precedence. The list is a temporary preference.
    retain_selection(doc,order)
    doc.setdefault('rules',{})['weights']={}
    for i,k in enumerate(order):
        doc['nodes'][k]['weight']=len(order)-i

def evolve(doc,root,out,t):
    x=doc.get('settings',{}).get(OP)
    if x is None:return
    keys(x,'seed population generations fitness moments arc select',OP)
    pop=x['population'];gens=x['generations']
    require(type(x['seed']) is int and type(pop) is int and 2<=pop<=64 and type(gens) is int and 1<=gens<=64,OP,'Invalid seed or population size')
    rng=random.Random(x['seed'])
    weights=x['fitness']
    keys(weights,'retention emotion comprehension',OP)
    require(weights and all(type(v) in (int,float) and math.isfinite(v) for v in weights.values())
            and any(weights.values()),OP,'Declare nonzero fitness preferences')
    table=x['moments']
    initial=story.arrange(doc)['order']
    require(len(initial)>=2 and isinstance(table,dict) and table.keys()==set(initial)
            and isinstance(x['arc'],list) and len(x['arc'])==len(initial)
            and len(initial)*gens*pop<=50000,OP,'Supply an arc and one response per selected moment')
    def unit(value):
        return type(value) in (int,float) and 0<=value<=1
    for row in table.values():
        keys(row,'drop emotion requires',OP)
        require(unit(row.get('drop')) and unit(row.get('emotion')) and
                isinstance(row.get('requires',[]),list) and set(row.get('requires',[]))<=set(initial),
                OP,'Invalid response model')
    require(all(unit(a) for a in x['arc']),OP,'Arc must be in [0,1]')
    def simulate(candidate):
        draft=deepcopy(doc)
        prioritize(draft,candidate)
        order=story.arrange(draft)['order']
        retention=[]; emotion=[]; comprehension=[]; seen=set(); stay=1
        for k in order:
            row=table[k]
            stay*=1-row['drop']
            retention.append(stay)
            emotion.append(row['emotion'])
            comprehension.append(int(set(row.get('requires',[]))<=seen))
            seen.add(k)
        count=len(order)
        metrics=dict(retention=sum(retention)/count,comprehension=sum(comprehension)/count,
                     emotion=1-sum(abs(a-b) for a,b in zip(emotion,x['arc']))/count)
        score=math.fsum(weights[k]*metrics[k] for k in sorted(weights))
        return dict(order=order,retention=retention,emotion=emotion,comprehension=comprehension,fitness=score)
    order=[initial,list(reversed(initial))]+[rng.sample(initial,len(initial)) for _ in range(pop-2)]
    log=[]
    for _ in range(gens):
        ranked=sorted((simulate(c) for c in order),key=lambda r:(-r['fitness'],r['order']))
        log.append(ranked)
        order=[ranked[0]['order']]
        for j in range(1,pop):
            child=rng.choice(ranked[:max(1,pop//2)])['order'][:]
            a,b=rng.sample(range(len(child)),2)
            child[a],child[b]=child[b],child[a]
            order.append(child)
    index=x.get('select',[gens-1,0])
    require(isinstance(index,list) and len(index)==2 and
            all(type(z) is int and 0<=z<cap for z,cap in zip(index,(gens,pop))),OP,'Unknown generation or rank')
    selected=log[index[0]][index[1]]
    prioritize(doc,selected['order'])
    t['choices'][OP]=dict(model='Director-defined simulation only',generations=log,selected=index,choice=selected)

story.ACTIONS[OP]=lambda x,d,r:x
# Solve cumulative frame boundaries against the selected order.
story.PRE.insert(next((i for i,f in enumerate(story.PRE)
                       if f.__module__==__package__+'.goals'),len(story.PRE)),evolve)
