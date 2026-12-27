"""Derive delivery views from one master using existing audio and camera tools."""
from copy import deepcopy
from . import story,assist,media
from .story import require,keys
OP='film_variants'

def pre(doc,root,out,t):
    variants=doc.get('settings',{}).get(OP)
    name=out.pop('variant',None)
    if variants is None and name is None:return
    require(isinstance(variants,dict) and variants and all(map(story.ident,variants)),OP,'Missing variant definitions')
    for spec in variants.values():
        keys(spec,'width height limit mix delivery reframe language title beats',OP)
        require(type(spec.get('reframe',False)) is bool and all(type(spec[k]) is int and spec[k]>0 for k in ('width','height')),OP,'Bad view size or reframe')
        require(all(2<=spec[k]<=8192 and spec[k]%2==0 for k in ('width','height')) and spec['width']*spec['height']<=35389440,OP,'Expected even variant dimensions up to 8K')
        if 'title' in spec:keys(spec['title'],'text size color font y',OP)
    if name is None:return
    require(name in variants,OP,'Unknown view','NO_VARIANT')
    v=variants[name]
    for key in ('width','height','mix','delivery'):
        if key in v:out[key]=deepcopy(v[key])
    if 'limit' in v:doc.setdefault('rules',{})['limit']=v['limit']
    if 'beats' in v:
        require(all(b['language']==v['language'] for b in v['beats'].values()),OP,'Dub language mismatch')
        doc['settings']['film_performance']=dict(beats=v['beats'])
    t['choices'][OP]=dict(name=name,view=v,master=t['master_hash'],camera={})

def post(doc,root,p,t,publishing):
    record=t['choices'].get(OP)
    if not record:return
    v=record['view']
    if v.get('reframe'):
        for layer in p['layers']:
            require(not set(layer)&{'x','y','scale','fit','extrapolate','world'},OP,'Conflicting framing control')
            result=assist._reframe(media.local(root,p['assets'][layer['source']]),layer,p,v)
            controls=result['operations'][-1]['values']
            # Avoid turning floating reduction noise into distinct job identities.
            for axis in ('x','y'):
                controls[axis]=[[frame,round(value,5)] for frame,value in controls[axis]]
            layer.update(controls)
            record['camera'][layer['id']]=dict(method=result['method'],keys=controls)
    if 'title' in v:
        p['layers'].append(dict(id='variant_title',start=0,duration=p['frames'],**v['title']))
story.ACTIONS[OP]=lambda x,d,r:x
story.PRE.insert(1,pre)
story.POST.append(post)
