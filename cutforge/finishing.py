"""AP0 archival frames, named looks and a local-only Dolby analysis boundary."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import subprocess
from . import trim_review
from copy import deepcopy
import numpy as np
from . import engine,trust

AP0=(.7347,.2653,0.,1.,.0001,-.077,.32168,.33767)


def archive(p,folder,out):
    import OpenEXR
    original=trust.assets_of(p,folder)
    if p.get('proxy_mode'):
        raise trust.Failure('ORIGINAL_REQUIRED','archive','Archive requires original sources')
    out.parent.mkdir(parents=True,exist_ok=True)
    with engine.Timeline(p,folder) as tl,TemporaryDirectory(dir=out.parent) as temp:
        dest=Path(temp)/'ap0'
        dest.mkdir()
        if not tl.management.active:
            raise ValueError('Set ACES input and working configuration before archiving')
        header={'chromaticities':AP0,'compression':OpenEXR.ZIP_COMPRESSION,'colorSpace':'ACES2065-1'}
        hashes=[]
        for frame in range(tl.frames):
            rgb=np.ascontiguousarray(tl.management.archive(tl.working(frame)),dtype='<f4')
            path=dest/f'{frame:06d}.exr'
            OpenEXR.File(header,{'RGB':rgb}).write(str(path))
            with OpenEXR.File(str(path)) as check:
                decoded=check.channels()['RGB'].pixels
                if (not np.array_equal(decoded,rgb) or decoded.dtype!=np.float32
                  or not np.allclose(check.header()['chromaticities'],AP0,atol=1e-7)):
                    raise trust.Failure('EXR_VERIFY','archive','Archive frame or AP0 primaries changed',frame=frame)
            hashes.append(trust.content(path))
        if original!=trust.assets_of(p,folder):
            raise trust.Failure('SOURCE_CHANGED','archive','Source changed during archive')
        report={'trim_status':trim_review.status(),'encoding':'ACES2065-1','type':'OpenEXR RGB float32 ZIP','config':tl.management.config,
                'plan_hash':trust.digest(p),'media':original,'frames':tl.frames,'fps':str(tl.fps),
                'media_usage':tl.media_usage,'frame_hashes':hashes,'hash_algorithm':'sha256',
                'shot_frame_hashes':{x['id']:hashes[x.get('start',0):x.get('start',0)+x['duration']] for x in p['layers']}}
        (dest/'.manifest.json').write_bytes(trust.encode(report))
        dest.rename(out)
        return report


def capture(p,folder,root,data):
    from .commands import _path,_preview,_write
    name=data['name']
    if not isinstance(name,str) or not name.strip() or name in p.get('gallery',{}):
        raise ValueError('Expected a new gallery name')
    target=_path(root,data['out'],{'.png'},new=True)
    if not target.is_relative_to(folder):
        raise ValueError('Gallery still must be inside the project')
    clip=next((c for c in p['layers'] if c['id']==data['id']),None)
    at=trust.at_frame(p,data['at'])
    if not clip or not clip.get('start',0)<=at<clip.get('start',0)+clip['duration']:
        raise ValueError('Frame is outside the selected clip')
    info,buf=_preview(p,folder,at,False,False)
    grade=deepcopy(clip.get('effects',[]))
    assets=dict(p['assets'])
    gallery=dict(p.get('gallery',{}))
    key='still_'+name
    if key in assets:
        raise ValueError('Still asset name exists')
    assets[key]=target.relative_to(folder).as_posix()
    gallery[name]={'still':key,'effects':grade}
    operations=[{'op':'configure','values':{'gallery':gallery,'assets':assets}}]
    _write(target,buf)
    return {**info,'out':data['out'],'grade':grade,'operations':operations,'plan_hash':trust.digest(p)}


def analyze_dolby(p,folder,apply_trims=False):
    """Run an installed CM Analyze executable per shot, preserving the returned evidence."""
    if type(apply_trims) is not bool:
        raise ValueError('apply_trims must be a boolean')
    if apply_trims:
        raise trust.Failure('DOLBY_TRIM_HOST_UNAVAILABLE','dolby_analysis',
                            'PENDING LICENSE. Artistic trims are disabled.',trim_status=trim_review.status())
    binary=os.environ.get('CUTFORGE_CM_ANALYZE') or shutil.which('cm_analyze')
    if not binary or not Path(binary).is_absolute() or not os.access(binary,os.X_OK):
        raise trust.Failure('DOLBY_ANALYZER_UNAVAILABLE','dolby_analysis',
                            'CM Analyze is unavailable. No Dolby Vision metadata was produced.')
    if p.get('color',{}).get('output')!='pq1000' or p.get('proxy_mode'):
        raise ValueError('Use the PQ output transform and original sources')
    from . import hdr
    spec=p.get('delivery',{}).get('hdr')
    if not isinstance(spec,dict):
        raise trust.Failure('HDR10_REQUIRED','dolby_analysis','Supply explicit PQ mastering and light values')
    metadata=hdr.author(spec,'pq1000')
    if not all(hdr.blocks(metadata)):
        raise trust.Failure('HDR10_REQUIRED','dolby_analysis','Missing HDR10 mastering or content light block')
    shots=[]
    original=trust.assets_of(p,folder)
    plan_hash=trust.digest(p)
    with TemporaryDirectory(dir=folder) as temp:
        path=Path(temp)/'master.mp4'
        # Analyze the original base, independent of the open-source RPU plan.
        plan={**p,'delivery':{'preset':'hevc10','hdr':spec}}
        plan.pop('dovi',None)
        engine.render(plan,folder,path)
        from .media import ffmpeg
        for index,c in enumerate(p['layers']):
            a=c.get('start',0)
            b=a+c['duration']
            src=Path(temp)/f'{index}.mp4'
            xml=Path(temp)/f'{index}.xml'
            args=[ffmpeg(),'-v','error','-i',str(path),'-an','-vf',f'trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS',
                  '-pix_fmt','yuv420p10le','-c:v','libx265','-x265-params','lossless=1:pools=none:log-level=error:'+hdr.options(metadata),
                  '-color_primaries','bt2020','-color_trc','smpte2084','-colorspace','bt2020nc','-tag:v','hvc1',str(src)]
            subprocess.run(args,capture_output=True,check=True,timeout=7200)
            r=subprocess.run([binary,str(src),str(xml)],capture_output=True,timeout=7200)
            if r.returncode or not xml.exists():
                raise trust.Failure('DOLBY_ANALYSIS_FAILED','dolby_analysis',r.stderr.decode(errors='replace')[-700:],clip=c['id'])
            text=xml.read_text()
            blocks=trim_review.parse_metadata(text,c['id'])
            trims=c.get('dolby_trims',[])
            shot=dict(id=c['id'],start=a,duration=b-a,analysis_xml=text,levels=blocks,
                      xml_sha256=trust.content(xml),requested_trims=trims,source_sha256=trust.content(src))
            shots.append(shot)
    if original!=trust.assets_of(p,folder):
        raise trust.Failure('SOURCE_CHANGED','dolby_analysis','Media changed during analysis')
    return dict(shots=shots,plan_hash=plan_hash,assets=original,trim_status=trim_review.status(),trims_applied=False,
                status='analysis_only',embedded=False)


def finish(root,path,p,data):
    from .commands import _path
    if data['command']=='archive':
        return {**archive(p,path.parent,_path(root,data['out'],None,new=True)),'out':data['out']}
    if data['command']=='gallery':
        return capture(p,path.parent,root,data)
    if data['command']=='trim_review':
        return trim_review.review(p,path.parent)
    return analyze_dolby(p,path.parent,data.get('apply_trims',False))
