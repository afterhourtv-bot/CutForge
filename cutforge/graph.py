"""Explicit serial branches, weighted parallel grades, compositing and gallery lookup."""
from copy import deepcopy
import numpy as np

from . import media, secondary
from .curves import fields, control, sample

OPS=('serial','parallel','layer','outside','gallery')


def check(node,assets,depth):
    from .color import check_nodes, check_mask
    if depth>16:
        raise ValueError('Grade graph nesting exceeds 16')
    op=node['op']
    if op=='gallery':
        fields(node,'op grade','gallery node')
        if not isinstance(node.get('grade'),str) or not node['grade'].strip():
            raise ValueError('Expected a named gallery grade')
    elif op in ('serial','outside'):
        fields(node,'op nodes',op)
        check_nodes(node.get('nodes'),assets,depth+1)
    else:
        fields(node,'op branches',op)
        if not isinstance(node.get('branches'),list) or not 1<=len(node['branches'])<=64:
            raise ValueError('Expected 1 to 64 graph branches')
        for b in node['branches']:
            fields(b,'nodes mix qualifier mask',op+' branch')
            if 'mask' in b:
                check_mask(b['mask'])
            if 'qualifier' in b:
                secondary.check_key(b['qualifier'])
            if 'mix' in b:
                control(b['mix'],0,1,'mix')
            check_nodes(b.get('nodes'),assets,depth+1)


def expand(project,assets,management):
    """Resolve gallery references on a private timeline, retaining the serialized plan."""
    from .color import check_nodes
    p=deepcopy(project)
    gallery, groups=p.get('gallery',{}),p.get('groups',{})
    for mapping in (gallery,groups):
        if not isinstance(mapping,dict) or any(not isinstance(k,str) or not k.strip() for k in mapping):
            raise ValueError('Grades and groups require nonempty names')
    budget=16384

    def expand_stack(nodes,ancestors=(),depth=0):
        nonlocal budget
        if depth>16 or not isinstance(nodes,list):
            raise ValueError('Expected a grade stack with at most 16 nesting levels')
        stack=[]
        for n in nodes:
            budget-=1
            if budget<0 or not isinstance(n,dict):
                raise ValueError('Invalid or excessively large grade graph')
            row=dict(n)
            kind=row.get('op')
            if row.get('space','working')!='working' and not management.active:
                raise ValueError('A named ACES grade space requires color management')
            if kind=='gallery':
                label=row.pop('grade',None)
                if label not in gallery or label in ancestors:
                    raise ValueError(f'Missing or recursive gallery grade {label!r}')
                entry=gallery[label]
                row.update(op='serial',nodes=expand_stack(entry['effects'],ancestors+(label,),depth+1))
            elif kind in ('serial','outside'):
                row['nodes']=expand_stack(row.get('nodes'),ancestors,depth+1)
            elif kind in ('parallel','layer'):
                row['branches']=[dict(b,nodes=expand_stack(b['nodes'],ancestors,depth+1))
                                 for b in row['branches']]
            stack.append(row)
        return stack

    def resolve(nodes):
        check_nodes(nodes,assets)
        return expand_stack(nodes)

    for label,entry in gallery.items():
        fields(entry,'still effects','gallery grade')
        if 'still' in entry:
            path=assets.get(entry['still'])
            if not path or not path.is_file() or path.suffix.lower() not in media.IMAGE:
                raise ValueError(f'Expected a still image asset for grade {label}')
        check_nodes(entry.get('effects'),assets)
    for label,entry in gallery.items():
        expand_stack(entry['effects'],(label,))
    for group in groups.values():
        fields(group,'pre post','group')
        for k in ('pre','post'):
            if k in group:
                group[k]=resolve(group[k])
    def visit(layers):
        for c in layers:
            if not isinstance(c,dict):
                raise ValueError('Expected a clip object')
            if 'effects' in c:
                c['effects']=resolve(c['effects'])
            if 'group' in c:
                label=c['group']
                if label not in groups:
                    raise ValueError(f'Unknown grade group {label!r}')
                g=groups[label]
                c['effects']=[{'op':'serial','nodes':nodes}
                              for nodes in (g.get('pre'),c.get('effects'),g.get('post')) if nodes]
            if 'comp' in c:
                visit(c['comp'])
    visit(p.get('layers',[]))
    if 'effects' in p:
        p['effects']=resolve(p['effects'])
    return p


def selection(img,node,t,ease,linear):
    from .color import mask
    matte=1
    if 'qualifier' in node:
        matte=secondary.matte(img,node['qualifier'],linear)
    if 'mask' in node:
        h,w=img.shape[:2]
        matte=matte*mask(node['mask'],w,h,t,ease)
    if node.get('op')=='outside':
        matte=1-matte
    return sample(node.get('mix',1),t,ease)*matte


def render(img,n,t,assets,ease,linear,management):
    from .color import effects
    def run(nodes):
        return effects(img,nodes,t,assets,ease,linear,management)
    op=n['op']
    if op in ('serial','outside'):
        return run(n['nodes'])
    if op=='gallery':
        raise ValueError('Resolve gallery references before processing the grade')
    # Each branch receives the original signal. Layers composite in listed
    # order. Parallel deltas mix proportionally above a total weight of one.
    result=img if op=='layer' else np.zeros_like(img)
    weights=0
    for branch in n['branches']:
        rgb=run(branch['nodes'])
        weight=selection(img,branch,t,ease,linear)
        if op=='layer':
            result=result+(rgb-result)*weight
        else:
            result+=(rgb-img)*weight
            weights=weights+weight
    return result if op=='layer' else img+result/np.maximum(np.float32(1),np.asarray(weights,dtype=np.float32))
