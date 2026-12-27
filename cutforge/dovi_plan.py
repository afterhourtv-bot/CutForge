"""Reversible RPU operations. Untrusted plans cannot choose executable paths."""
from copy import deepcopy
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from . import dovi_native as n, dovi_pixels, trust
from .dovi_native import check

SOURCES={'dovi_generate','dovi_import','dovi_extract'}
OPERATIONS=SOURCES|{'dovi_edit','dovi_xml','dovi_inject','dovi_clear'}
TYPES={'xml':{'.xml'},'hdr10plus':{'.json'},'dovi_import':n.BINARIES,'dovi_extract':n.STREAM}
PEAKS={'max-scl','max-scl-luminance','histogram','histogram99'}
EDIT_KEYS={'mode','remove_cmv4','remove_mapping','min_pq','max_pq','level6','level9','level11',
           'active_area','scene_cuts','remove','duplicate'}
LEVEL6={'max_display_mastering_luminance','min_display_mastering_luminance',
        'max_content_light_level','max_frame_average_light_level'}


def file(root,step):
    from .commands import _path
    op=step['op']
    try:
        return _path(root,step.get('path'),TYPES[step.get('source',op)])
    except Exception as exc:
        raise trust.fault(exc,op) from exc


def inputs(p,root):
    chain=p.get('dovi')
    if chain is None:
        return {}
    check(isinstance(chain,list) and chain and isinstance(chain[0],dict) and 'op' in chain[0],
          'dovi','Missing RPU source')
    if 'path' in chain[0]:
        return {'input_sha256':trust.content(file(root,chain[0]))}
    return {}


def _keys(obj,allowed,op):
    check(isinstance(obj,dict) and not set(obj)-set(allowed.split()),op,
          f'Expected only {allowed}',fields=list(obj) if isinstance(obj,dict) else None)


def _ranges(items,total,op):
    spans=[]
    for key in items:
        if key=='all' and isinstance(items,dict):
            continue
        m=re.fullmatch(r'(\d+)-(\d+)',key) if isinstance(key,str) else None
        check(m,op,'Expected inclusive start-end range')
        a,b=map(int,m.groups())
        check(0<=a<=b<total,op,'Edit range outside RPU','DOVI_FRAME_RANGE',range=key)
        spans.append((a,b))
    spans.sort()
    check(all(a[1]<b[0] for a,b in zip(spans,spans[1:])),op,
          'Overlapping ranges are ambiguous. Use separate operations.')
    return sum(b-a+1 for a,b in spans)


def editor(config,total):
    op='dovi_edit'
    _keys(config,' '.join(sorted(EDIT_KEYS)),op)
    check(config,op,'Empty edit')
    for k in ('min_pq','max_pq','mode'):
        if k in config:
            check(type(config[k]) is int and 0<=config[k]<=(5 if k=='mode' else 4095),op,'Invalid '+k)
    for k in ('remove_cmv4','remove_mapping'):
        if k in config:
            check(type(config[k]) is bool,op,'Expected boolean '+k)
    if 'level6' in config:
        _keys(config['level6'],' '.join(sorted(LEVEL6)),op)
        check(config['level6'].keys()==LEVEL6 and all(type(v) is int and 0<=v<=65535
              for v in config['level6'].values()),op,'Expected all four L6 fields')
    if 'level11' in config:
        _keys(config['level11'],'content_type whitepoint reference_mode_flag reserved_byte2 reserved_byte3',op)
    if 'scene_cuts' in config:
        cuts=config['scene_cuts']
        check(isinstance(cuts,dict) and cuts and all(type(v) is bool for v in cuts.values()),op,'Invalid scene flags')
        _ranges(cuts,total,op)
    if 'active_area' in config:
        area=config['active_area']
        _keys(area,'crop presets edits',op)
        check(type(area.get('crop',False)) is bool and (area.get('crop') or area.get('edits')),op,'Missing active area action')
        presets=area.get('presets',[])
        ids=set()
        for item in presets:
            _keys(item,'id left right top bottom',op)
            check(len(item)==5 and all(type(v) is int and 0<=v<=8191 for v in item.values())
                  and item['id'] not in ids,op,'Invalid or duplicate L5 preset')
            ids.add(item['id'])
        edits=area.get('edits',{})
        check(isinstance(edits,dict) and all(type(v) is int and v in ids for v in edits.values()),op,'Unknown L5 preset')
        _ranges(edits,total,op)
    remove=config.get('remove',[])
    check(isinstance(remove,list) and isinstance(config.get('duplicate',[]),list),op,'Expected range arrays')
    left=total-_ranges(remove,total,op)
    added=0
    for dup in config.get('duplicate',[]):
        _keys(dup,'source offset length',op)
        check(len(dup)==3 and all(type(v) is int for v in dup.values()) and 0<=dup['source']<left
              and 0<=dup['offset']<=left and 1<=dup['length']<=total,op,'Invalid duplicate range')
        added+=dup['length']
    check(left+added==total,op,'Removal and duplication must preserve the delivery length','DOVI_FRAME_COUNT')


def _xml(path,p):
    from .dovi_xml import validate_input
    return validate_input(path,p)


def _check_levels(info,op):
    batches=[info.get('default_metadata_blocks',[])]
    for shot in info['shots']:
        batches.append(shot['metadata_blocks'])
        batches.extend(e['metadata_blocks'] for e in shot['frame_edits'])
    for entries in batches:
        names=[next(iter(block)) for block in entries]
        check(not {'Level2','Level8'}.intersection(names),op,
              'PENDING LICENSE','DOLBY_TRIM_HOST_UNAVAILABLE')
        if info['cm_version']=='V29':
            check(not {'Level3','Level9','Level10','Level11','Level254'}.intersection(names),op,
                  'CMv4.0 extension in CMv2.9 generation','DOVI_CM_LEVEL')
        for key in ('Level1','Level3','Level5','Level6','Level9','Level11','Level254'):
            check(names.count(key)<=1,op,'Duplicate block '+key,'DOVI_CM_LEVEL')


def _has_trim(obj):
    if isinstance(obj,list):
        return any(_has_trim(item) for item in obj)
    if isinstance(obj,dict):
        return bool({'Level2','Level8','level2','level8'}.intersection(obj)) or any(_has_trim(item) for item in obj.values())
    return False


def _source(step,p,root):
    op=step['op']
    if op in ('dovi_import','dovi_extract'):
        _keys(step,'op path',op)
        src=file(root,step)
        if op=='dovi_import':
            n.parse(src,op,p['frames'])
        return {}
    source=step.get('source')
    if source=='analysis':
        _keys(step,'op source cm_version threshold cuts',op)
        opts=dovi_pixels.options(**{k:v for k,v in step.items() if k not in ('op','source')})
        check(not opts['cuts'] or opts['cuts'][-1]<p['frames'],op,'Shot outside project','DOVI_FRAME_RANGE')
        return opts
    if source=='xml':
        _keys(step,'op source path',op)
        return _xml(file(root,step),p)
    check(source in ('json','hdr10plus'),op,'Expected analysis, xml, json or hdr10plus')
    _keys(step,'op source config'+(' path peak' if source=='hdr10plus' else ''),op)
    cfg=step.get('config',{})
    check(isinstance(cfg,dict),op,'Expected inline generator config')
    spec=dict(config=cfg,frames=p['frames'])
    if source=='hdr10plus':
        peak=step.get('peak','max-scl')
        check(peak in PEAKS,op,'Invalid HDR10+ peak source')
        spec.update(hdr10plus=str(file(root,step)),peak=peak)
    return spec


def validate(p,root):
    chain=p['dovi']
    check(isinstance(chain,list) and 1<=len(chain)<=128,'dovi','Expected 1 to 128 RPU steps')
    check(p.get('delivery',{}).get('preset')=='hevc10','dovi','Use an HEVC Main 10 delivery','DOVI_MASTER')
    check(not p.get('proxy_mode'),'dovi','Use originals for RPU delivery','DOVI_MASTER')
    n.versions()
    seen=set()
    for i,step in enumerate(chain):
        op=step.get('op') if isinstance(step,dict) else None
        try:
            check(isinstance(op,str) and op in OPERATIONS and op!='dovi_clear','dovi','Unknown RPU operation')
            check((op in SOURCES)==(i==0) and 'dovi_inject' not in seen and
                  ('dovi_xml' not in seen or op=='dovi_inject'),op,
                  'Expected a source, optional edits, optional XML then optional injection','DOVI_ORDER')
            check(not _has_trim(step.get('config')),op,'PENDING LICENSE','DOLBY_TRIM_HOST_UNAVAILABLE')
            if i==0:
                spec=_source(step,p,root)
                if op=='dovi_extract':
                    # A demux-only pass checks availability, CRC and length before
                    # a plan can consume any render time.
                    with TemporaryDirectory() as temp:
                        out=Path(temp)/'preflight.bin'
                        n.extract(file(root,step),out)
                        n.parse(out,op,p['frames'])
                if 'frames' in spec:
                    info=n.native('generate',op,**spec)
                    _check_levels(info,op)
            elif op=='dovi_edit':
                _keys(step,'op config',op)
                editor(step.get('config'),p['frames'])
                for preset in step['config'].get('active_area',{}).get('presets',[]):
                    check(preset['top']+preset['bottom']<p['height'] and
                          preset['left']+preset['right']<p['width'],op,
                          'Active area exceeds picture','DOVI_FRAME_RANGE')
            else:
                _keys(step,'op',op)
            seen.add(op)
        except Exception as exc:
            err=trust.fault(exc,op or 'dovi')
            err.detail.update(step=i)
            raise err from exc
    return chain


def apply(p,op,root):
    name=op['op']
    check(name in OPERATIONS,name,'Unknown RPU operation')
    result=deepcopy(p)
    if name=='dovi_clear':
        _keys(op,'op',name)
        check('dovi' in result,name,'No RPU plan to remove')
        del result['dovi']
    else:
        if name in SOURCES:
            result['dovi']=[]
        result.setdefault('dovi',[]).append(deepcopy(op))
        validate(result,root)
    return result


def validate_master(p,stream):
    from . import hdr
    steps=p['dovi']
    first=steps[0]
    inject=steps[-1]['op']=='dovi_inject'
    analysis=first.get('source')=='analysis'
    transfer=(stream or {}).get('color_transfer')
    if analysis:
        check(transfer=='smpte2084' and all(hdr.blocks(stream)),first['op'],
              'Analysis requires a PQ master with mastering display and light data','DOVI_MASTER')
    if inject:
        check(transfer in ('smpte2084','arib-std-b67'),'dovi_inject',
              'Signal the PQ or HLG master in delivery.hdr','DOVI_MASTER')
        if first['op']=='dovi_generate' and not any(step['op']=='dovi_edit' for step in steps):
            profile=first.get('config',{}).get('profile','8.1')
            expected=('8.1','Profile81') if transfer=='smpte2084' else ('8.4','Profile84')
            check(profile in expected,'dovi_inject','RPU profile does not match HDR transfer','DOVI_PROFILE')
