"""Verified open-source RPU operations, delivery and loss-aware XML exchange."""
import base64
from fractions import Fraction
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from . import dovi_native as n, dovi_plan as plan, dovi_pixels, dovi_xml, trust
from .dovi_native import check, VERIFIER
from .dovi_mapping import validate_mapping,validate_joined

FIELDS={'dovi_analyze':('path','cuts threshold cm_version'),
        'dovi_inspect':('path','start count'),
        'dovi_extract':('path out',''),
        'dovi_inject':('path rpu out',''),
        'dovi_artifact':('path kind out',''),
        'dovi_metafier':('path',''),
        'dovi_tools':('','')}

BUILT='RPU built and verified with dovi_tool (open source)'


def status():
    # 'verified' is the legacy official-only field. Keep it false even when the
    # separate open-source checks all succeed.
    return dict(verified=False,verifier='Dolby CM Analyze + Metafier (official, not run)',
        official=dict(verifier='Dolby CM Analyze + Metafier',status='PENDING'),
        official_dolby_verification='PENDING',official_label='OFFICIAL DOLBY VERIFICATION: PENDING',
        cm_analyze=dict(verifier='Dolby CM Analyze',status='NOT RUN',version=None),
        metafier=dict(verifier='Dolby Metafier',status='NOT RUN',version=None),
        artistic_trims='PENDING LICENSE',trim_verifier='Dolby licensed trim host (not run)',
        open_source=dict(verifier=VERIFIER,status='NOT RUN',verified=False))


def _metafier():
    return os.environ.get('CUTFORGE_METAFIER') or shutil.which('metafier')


def fingerprint():
    return dict(**n.versions(),metafier_sha256=trust.content(Path(_metafier()))
                if _metafier() and Path(_metafier()).is_file() else None)


def metafier(path):
    op='dovi_metafier'
    binary=_metafier()
    check(binary and Path(binary).is_absolute() and os.access(binary,os.X_OK),op,
          'Metafier unavailable. OFFICIAL DOLBY VERIFICATION: PENDING','DOLBY_METAFIER_UNAVAILABLE')
    before=trust.content(path)
    # Preserve exact diagnostics for the external verifier. An exit status alone
    # must never promote the official CM Analyze + Metafier cross-check.
    info=dict(verifier='Dolby Metafier',xml_sha256=before,binary_sha256=trust.content(Path(binary)))
    for stage,args in [('version',['--version']),('validate',['--validate',str(path)])]:
        proc=subprocess.run([binary,*args],capture_output=True,stdin=subprocess.DEVNULL,timeout=1800)
        info[stage]=dict(exit_code=proc.returncode,stdout=proc.stdout.decode(errors='replace'),
                         stderr=proc.stderr.decode(errors='replace'))
        check(not proc.returncode,op,'Metafier '+stage+' failed','DOLBY_METAFIER_FAILED',evidence=info)
    check(trust.content(path)==before,op,'XML changed during verification','DOVI_XML_CHANGED')
    return dict(**info,status='EXTERNAL RESULT REQUIRES REVIEW',official_dolby_verification='PENDING',
                artistic_trims='PENDING LICENSE')


def _primary(hdr):
    display=hdr.get('mastering_display')
    if not display:
        return None
    xy=[float(Fraction(display[key+'_'+axis])) for key in ('red','green','blue','white_point')
        for axis in ('x','y')]
    return next((i for i,v in enumerate(dovi_xml._PRIMARIES)
                 if all(abs(a-b)<.000011 for a,b in zip(xy,v))),None)


def _analysis_config(a,hdr):
    v4=a['parameters']['cm_version']=='4.0'
    display=hdr.get('mastering_display')
    primary=_primary(hdr)
    check(display and primary is not None and all(hdr.get(k) is not None for k in ('max_cll','max_fall')),
          'dovi_generate','Supply supported ST 2086 primaries, MaxCLL and MaxFALL','DOVI_MASTER')
    hi=Fraction(display['max_luminance'])
    lo=Fraction(display['min_luminance'])*10000
    check(hi.denominator==lo.denominator==1 and lo<=65535,'dovi_generate','Unrepresentable L6 luminance')
    def pq(nits):
        y=(float(nits)/10000.)**(2610/16384)
        return round(4095*((3424/4096+2413/128*y)/(1+2392/128*y))**(2523/32))
    cfg=dict(source_min_pq=pq(lo/10000),source_max_pq=pq(hi),
        cm_version='V40' if v4 else 'V29',profile='8.1',length=a['frames'],
        level6=dict(max_display_mastering_luminance=int(hi),min_display_mastering_luminance=int(lo),
                    max_content_light_level=hdr['max_cll'],max_frame_average_light_level=hdr['max_fall']),
        shots=[dict(start=s['start'],duration=s['duration'],metadata_blocks=[
            dict(Level1={k:s[k] for k in ('min_pq','avg_pq','max_pq')})]) for s in a['shots']])
    if v4:
        cfg['default_metadata_blocks']=[dict(Level9=dict(length=1,source_primary_index=primary))]
    return cfg


def _blocks(frame):
    dm=frame.get('vdr_dm_data') or {}
    for k in ('cmv29_metadata','cmv40_metadata'):
        for block in (dm.get(k) or {}).get('ext_metadata_blocks',[]):
            yield from block.items()


def _summary(frames):
    flags=[]; levels=set(); profiles=set(); changes=[]
    for index,frame in enumerate(frames):
        dm=frame.get('vdr_dm_data') or {}
        profiles.add(frame['dovi_profile'])
        levels.update(k for k,_ in _blocks(frame))
        refresh=dm.get('scene_refresh_flag')
        if refresh:
            flags.append(index)
        l1=next((v for k,v in _blocks(frame) if k=='Level1'),None)
        if refresh or not changes or changes[-1]['values']!=l1:
            changes.append(dict(start=index,values=l1))
    return dict(verifier=VERIFIER,frames=len(frames),profiles=sorted(profiles),levels=sorted(levels),
                scene_starts=flags,level1=changes,parsed_sha256=trust.digest(frames))


def _unlicensed(summary,op):
    check(not {'Level2','Level8'}.intersection(summary['levels']),op,
          'Artistic trim authoring and application are disabled. PENDING LICENSE','DOLBY_TRIM_HOST_UNAVAILABLE')


def _roundtrip(rpu,frames,p,hdr,folder):
    op='dovi_xml'
    data,desc=dovi_xml.export(frames,p['width'],p['height'],p['fps'],mastering_primary_index=_primary(hdr))
    xml=folder/'master.xml'
    xml.write_bytes(data)
    imported=folder/'reimported.bin'
    n.generate(plan._xml(xml,p),imported,op)
    after=n.verify(imported,folder,op,p['frames'])
    delta=dovi_xml.compare(frames,after)
    equal=rpu.read_bytes()==imported.read_bytes()
    result=dict(verifier=VERIFIER,writer='CutForge DVMD',xml_sha256=trust.content(xml),
                rpu_sha256=trust.content(rpu),reimported_sha256=trust.content(imported),
                bytes_identical=equal,**desc,comparison=delta)
    check(delta['metadata_equal'],op,'XML metadata changed on reimport','DOVI_XML_LOSS',comparison=result)
    # A different block order changes the CRC. Accept that only if ALL other
    # fields and all normalized display metadata are unchanged.
    def rest(row):
        return {k:v for k,v in row.items() if k not in ('vdr_dm_data','rpu_data_crc32')}
    check(all(rest(x)==rest(y) for x,y in zip(frames,after)),op,
          'XML changed mapping, header or payload','DOVI_XML_LOSS',comparison=result)
    result['status']='BYTE IDENTICAL' if equal else 'DISPLAY METADATA EQUAL, BINARY CHANGED'
    return result,xml,imported


def _attach(payload,report,kind,raw):
    report.setdefault('artifacts',{})[kind]=dict(verifier=VERIFIER,sha256=sha256(raw).hexdigest(),bytes=len(raw))
    payload[kind]=base64.b64encode(raw).decode('ascii')


def deliver(p,root,master,report):
    """Called after HDR encoding, before decoded QC and publication."""
    chain=plan.validate(p,root)
    folder=master.parent
    step=chain[0]
    op=step['op']
    source=step.get('source',op)
    hdr=report.get('hdr',{})
    result=status()
    evidence=result['open_source']
    evidence.update(tools=n.versions(),source=source,operations=[],embedded=False)
    payload={}
    rpu=folder/'source.bin'
    if op=='dovi_extract':
        n.extract(plan.file(root,step),rpu)
    elif op=='dovi_import':
        shutil.copyfile(plan.file(root,step),rpu)
    else:
        spec=plan._source(step,p,root)
        if source=='analysis':
            a=dovi_pixels.analyze(master,**spec)
            spec=dict(config=_analysis_config(a,hdr),frames=p['frames'])
            evidence['pixel_analysis']=a
        if spec.get('xml_adjustments'):
            evidence['xml_adjustments']=dict(verifier=VERIFIER,changes=spec['xml_adjustments'])
        if source=='hdr10plus':
            evidence['hdr10plus']=dict(verifier=VERIFIER,peak=spec['peak'],
                method='First frame per HDR10+ scene, rounded to whole nits, CM-specific L1 bounds')
        effective=n.generate(spec,rpu)
        evidence['generator']=dict(verifier=VERIFIER,libdovi_and_cli_bytes_equal=True,
                                   effective_config_sha256=trust.digest(effective))
        _attach(payload,evidence,'config',trust.encode(spec.get('config',effective)))
        _attach(payload,evidence,'effective',trust.encode(effective))
    frames=n.verify(rpu,folder,op,p['frames'])
    summary=_summary(frames)
    if source=='analysis':
        a=evidence['pixel_analysis']
        check(summary['scene_starts']==[s['start'] for s in a['shots']] and
              all(v['values']==s['metadata_blocks'][0]['Level1'] for v,s in
                  zip(summary['level1'],spec['config']['shots'],strict=True)),op,
              'L1 readback differs from analysis','DOVI_ANALYSIS_MISMATCH')
    if op=='dovi_generate':
        _unlicensed(summary,op)
    evidence['operations'].append(dict(op=op,verifier=VERIFIER,rpu_sha256=trust.content(rpu),
                                       parsed_sha256=summary['parsed_sha256']))
    for i,step in enumerate(chain[1:],1):
        op=step['op']
        _unlicensed(summary,op)
        if op=='dovi_edit':
            if {'level9','level11'}.intersection(step['config']):
                check(not step['config'].get('remove_cmv4') and all((frame.get('vdr_dm_data') or {}).get('cmv40_metadata')
                      for frame in frames),op,'L9 and L11 edits require CMv4.0','DOVI_CM_LEVEL')
            config=folder/f'editor-{i}.json'
            config.write_bytes(trust.encode(step['config']))
            out=folder/f'edited-{i}.bin'
            n.run([n.cli(),'editor','-i',rpu,'-j',config,'-o',out],op)
            new=n.verify(out,folder,op,p['frames'])
            check(new!=frames,op,'Edit had no effect on any RPU','DOVI_NO_CHANGE',step=i)
            frames,rpu=new,out
            summary=_summary(frames)
        elif op=='dovi_xml':
            rt,xml,back=_roundtrip(rpu,frames,p,hdr,folder)
            evidence['xml_roundtrip']=rt
            _attach(payload,evidence,'xml',xml.read_bytes())
            _attach(payload,evidence,'reimported',back.read_bytes())
            if _metafier():
                result['metafier']=metafier(xml)
        elif op=='dovi_inject':
            from . import dovi_mux,hdrplus
            compatibility=validate_mapping(frames,hdr)
            stream=folder/'injected.hevc'
            evidence['hevc']=n.inject(master,rpu,stream,folder,p['frames'])
            evidence['joined']=validate_joined(stream,frames)
            movie=folder/'with-rpu.mp4'
            evidence['mux']=dovi_mux.mux(master,stream,movie,compatibility_id=compatibility)
            evidence['final_extraction']=n.verify_stream(movie,rpu,folder/'from-mp4.bin',p['frames'])
            if 'hdr10plus' in p['delivery']:
                report['hdr10plus']=hdrplus.verify(movie,p['delivery']['hdr10plus'])
            movie.replace(master)
            evidence['embedded']=True
        evidence['operations'].append(dict(op=op,verifier=VERIFIER,rpu_sha256=trust.content(rpu),
                                           parsed_sha256=summary['parsed_sha256']))
    _attach(payload,evidence,'rpu',rpu.read_bytes())
    evidence.update(verified=True,readback=summary,status=BUILT if chain[0]['op']=='dovi_generate'
                    else 'RPU read back and verified with '+VERIFIER)
    report.update(dolby_vision=result,dovi_payload=payload)


def dispatch(root,d):
    from .commands import _path,_write,_read
    from .qc import get
    cmd=d['command']
    if cmd=='dovi_tools':
        return {**status(),'tools':fingerprint(),'operations':sorted(plan.OPERATIONS)}
    if cmd=='dovi_metafier':
        return metafier(_path(root,d['path'],{'.xml'}))
    if cmd=='dovi_analyze':
        return dovi_pixels.analyze(_path(root,d['path'],n.STREAM),
            **{k:v for k,v in d.items() if k not in ('command','path')})
    if cmd=='dovi_artifact':
        kind=d['kind']
        types=dict(rpu='.bin',reimported='.bin',config='.json',effective='.json',xml='.xml')
        check(isinstance(kind,str) and kind in types,cmd,'Unknown artifact')
        path=_path(root,d['path'],{'.json'})
        qc=get(root,d['path'])
        meta=qc['dolby_vision']['open_source'].get('artifacts',{}).get(kind)
        check(meta,cmd,'This operation did not produce the requested artifact','DOVI_MISSING_ARTIFACT')
        raw=base64.b64decode(_read(path)['dovi_payload'][kind],validate=True)
        check(len(raw)==meta['bytes'] and sha256(raw).hexdigest()==meta['sha256'],cmd,
              'Artifact hash mismatch','QC_MISMATCH')
        _write(_path(root,d['out'],{types[kind]},new=True),raw)
        return dict(**meta,out=d['out'],official_dolby_verification='PENDING',artistic_trims='PENDING LICENSE')
    src=_path(root,d['path'],n.STREAM|(n.BINARIES if cmd=='dovi_inspect' else set()))
    versions=n.versions()
    with TemporaryDirectory(dir=root,prefix='.rpu-') as temp:
        folder=Path(temp)
        if cmd=='dovi_inject':
            rpu=_path(root,d['rpu'],n.BINARIES)
        elif src.suffix.lower() in n.BINARIES:
            rpu=src
        else:
            rpu=folder/'extracted.bin'
            n.extract(src,rpu)
        frames=n.verify(rpu,folder,cmd)
        summary=_summary(frames)
        result=dict(tools=versions,readback=summary,verifier=VERIFIER,rpu_sha256=trust.content(rpu),
                    artistic_trims='PENDING LICENSE',official_dolby_verification='PENDING')
        if cmd=='dovi_inspect':
            start=d.get('start',0)
            count=d.get('count',len(frames)-start if type(start) is int else 0)
            check(type(start) is type(count) is int and start>=0 and count>0 and start+count<=len(frames),
                  cmd,'Invalid inspection range','DOVI_FRAME_RANGE')
            return dict(**result,start=start,rpus=frames[start:start+count])
        if cmd=='dovi_inject':
            _unlicensed(summary,cmd)
            target=_path(root,d['out'],{'.hevc','.h265','.265'},new=True)
            out=folder/'output.hevc'
            result['hevc']=n.inject(src,rpu,out,folder,len(frames))
            result['joined']=validate_joined(out,frames)
            target.parent.mkdir(parents=True,exist_ok=True)
            os.link(out,target)
        else:
            _write(_path(root,d['out'],n.BINARIES,new=True),rpu.read_bytes())
        return dict(**result,out=d['out'])


def validate_receipt(doc):
    """Check all RPU claims and payload hashes even for a portable archived receipt."""
    if 'dovi' not in doc['plan']:
        return
    try:
        qc=doc['qc']
        dv=qc['dolby_vision']
        ev=dv['open_source']
        expected=doc['plan']['frames']
        steps=[s['op'] for s in doc['plan']['dovi']]
        def require(condition,reason):
            check(condition,'qc',reason,'QC_MISMATCH')
        require(dv==doc['export']['dolby_vision'] and dv['verified'] is False and
                dv['official_dolby_verification']==dv['official']['status']=='PENDING' and
                dv['artistic_trims']=='PENDING LICENSE','Invalid verification status')
        require(ev['verifier']==VERIFIER and ev['verified'] is True and
                ev['readback']['frames']==expected and ev['embedded']==('dovi_inject' in steps) and
                [s['op'] for s in ev['operations']]==steps,'Incomplete dovi_tool readback')
        require(all(doc['dovi_runtime'][k]==v for k,v in ev['tools'].items()),'Native tool versions changed')
        require(ev['artifacts'].keys()==doc['dovi_payload'].keys(),'Inconsistent RPU artifact inventory')
        for kind,meta in ev['artifacts'].items():
            data=base64.b64decode(doc['dovi_payload'][kind],validate=True)
            require(len(data)==meta['bytes'] and sha256(data).hexdigest()==meta['sha256'],
                    f'Corrupt {kind} payload')
        digest=ev['artifacts']['rpu']['sha256']
        require(ev['operations'][-1]['rpu_sha256']==digest,'RPU operation receipt mismatch')
        if steps[0]=='dovi_generate':
            require(ev['status']==BUILT and ev['generator']['libdovi_and_cli_bytes_equal'] is True,
                    'Missing independent generation check')
        if 'pixel_analysis' in ev:
            require([f['sha256'] for f in ev['pixel_analysis']['per_frame']]==qc['frame_hashes'],
                    'Analyzed pictures and delivered pictures differ')
        if 'dovi_xml' in steps:
            rt=ev['xml_roundtrip']
            require(rt['comparison']['metadata_equal'] is True and rt['frames']==expected and
                    ev['artifacts']['xml']['sha256']==rt['xml_sha256'] and
                    rt['rpu_sha256']==digest and rt['reimported_sha256']==ev['artifacts']['reimported']['sha256']
                    and rt['bytes_identical']==(digest==rt['reimported_sha256']),'Incomplete XML round trip')
        if ev['embedded']:
            require(ev['joined']['frames']==ev['mux']['frames']==expected and ev['mux']['verified'] is True,
                    'Missing MP4 verification')
            for name in ('hevc','final_extraction'):
                row=ev[name]
                require(row['bytes_identical'] is True and row['frames']==expected and
                        row['rpu_sha256']==digest,'Incomplete '+name)
    except trust.Failure:
        raise
    except (KeyError,ValueError,TypeError,AttributeError,IndexError) as exc:
        raise trust.Failure('QC_INCOMPLETE','qc','Missing or invalid Dolby Vision evidence: '+str(exc)) from exc
