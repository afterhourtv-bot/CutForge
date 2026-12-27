"""Declared, quoted, offline float-image extensions. No shell, URLs or Python plugins."""
from copy import deepcopy
from functools import lru_cache
import math
import numpy as np
from . import story,trust,media
from .story import require,keys
OP='film_tools'

def price(p,root,descriptor):
    keys(descriptor,'id model input output usd_per_frame ms_per_frame version',OP)
    require(story.ident(descriptor['id']) and descriptor['version'] and descriptor['input']==descriptor['output']=='RGB float32 NCHW',OP,'Unsupported contract')
    path=media.local(root,p['assets'][descriptor['model']])
    require(path.suffix=='.onnx' and all(math.isfinite(descriptor[k]) and descriptor[k]>=0 for k in ('usd_per_frame','ms_per_frame')),OP,'Expected ONNX and nonnegative estimates')
    base=dict(plan=trust.digest(story.seeds.normalize(p)),assets=trust.assets_of(p,root),tool=descriptor,
              estimate_ms=p['frames']*descriptor['ms_per_frame'],usd=p['frames']*descriptor['usd_per_frame'])
    return dict(**base,token=trust.digest(base))

def quote(root,req,path,doc,log):
    base=deepcopy(doc)
    base.get('settings',{}).pop(OP,None)
    p=story.compile_film(base,path.parent,req['output'])['plan']
    return price(p,path.parent,req['tool'])

def post(doc,root,p,t,publishing):
    v=doc.get('settings',{}).get(OP)
    if v is None:return
    keys(v,'registry run token',OP)
    registry=v['registry']
    require(isinstance(registry,list) and registry and len({d['id'] for d in registry})==len(registry),OP,'Expect unique tool IDs')
    quotes={d['id']:price(p,root,d) for d in registry}
    t['choices'][OP]=dict(quotes=quotes,run=v.get('run'),backend='onnx.reference.ReferenceEvaluator')
    if 'run' not in v:
        require('token' not in v,OP,'Unexpected token')
        return
    q=quotes[v['run']]
    require(q['token']==v.get('token'),OP,'Requote before executing the tool','QUOTE_CHANGED')
    require(q['usd']==0,OP,'No payment adapter is enabled','PAYMENT_DISABLED')
    k=q['tool']['model']
    p['model_pass']=dict(asset=k,sha256=q["assets"][k],quote=q)
    t['synthetic'].append(dict(operation=OP,tool=v['run'],region='full frame',kind='model output',start=0,duration=p['frames']))

def validate(plan,root):
    original=dict(plan)
    config=original.pop('model_pass')
    keys(config,'asset sha256 quote',OP)
    k=config.get('asset')
    require(k in original['assets'] and isinstance(config.get('quote'),dict) and 'tool' in config['quote'],OP,'Model requires an asset and a bound quote','QUOTE_REQUIRED')
    q=price(original,root,config['quote']['tool'])
    require(q==config['quote'] and q['tool']['model']==k and q['usd']==0 and q['assets'][k]==config.get('sha256'),
            OP,'Model, price or input changed','QUOTE_CHANGED')

@lru_cache(2)
def session(path,h):
    import onnx
    from onnx.reference import ReferenceEvaluator
    require(path.stat().st_size<=64*1024**2 and trust.content(path)==h,OP,'Model changed or too large','MODEL_MISMATCH')
    model=onnx.load(path,load_external_data=False)
    g=model.graph
    allowed={'Conv','Relu','Sigmoid','Mul','Add','Sub','Tanh','Clip','Identity','LeakyRelu'}
    require(not model.functions and not g.sparse_initializer and len(g.input)==len(g.output)==1 and
            all(not w.external_data and not w.data_location for w in g.initializer) and
            all(not n.domain and n.op_type in allowed and all(a.type in (1,2,6,7) for a in n.attribute) for n in g.node),
            OP,'Only self-contained float color/restoration models are supported','MODEL_UNSUPPORTED')
    onnx.checker.check_model(model)
    return ReferenceEvaluator(model)

def process(rgb,config,assets):
    try:
        tool=session(assets[config['asset']],config['sha256'])
        result=tool.run(None,{tool.input_names[0]:np.ascontiguousarray(rgb.transpose(2,0,1)[None])})[0]
        require(result.shape==(1,3,*rgb.shape[:2]) and result.dtype==np.float32 and np.isfinite(result).all(),OP,'Invalid model output','MODEL_OUTPUT')
        return result[0].transpose(1,2,0).copy()
    except Exception as exc:raise trust.fault(exc,OP) from exc
story.FIELDS['tool_quote']=('project output tool','')
story.QUERIES['tool_quote']=quote
story.ACTIONS[OP]=lambda x,d,r:x
story.POST.append(post)
