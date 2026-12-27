"""Mandatory delivery evidence. The agent retains the release decision."""
from . import trust,media

REQUIRED={'frames','duration_seconds','fps','frame_hashes','shot_frame_hashes','audio',
          'black_frames','freeze_frames','silence','gamut','dead_pixels','photosensitivity','signal'}


def check(qc,expected):
    absent=REQUIRED-set(qc)
    if absent:
        raise trust.Failure('QC_INCOMPLETE','feedback','Missing required measurements',missing=sorted(absent))
    if (qc['frames']!=expected or len(qc['frame_hashes'])!=expected
            or any(not isinstance(h,str) or len(h)!=64 for h in qc['frame_hashes'])):
        raise trust.Failure('QC_FRAME_COUNT','feedback','Incomplete decoded frame evidence')
    for k in ('photosensitivity','dead_pixels'):
        if not isinstance(qc[k],dict) or not qc[k].get('status'):
            raise trust.Failure('QC_INCOMPLETE','feedback','Missing '+k+' status')


def enrich(qc,p,report,stage):
    check(qc,p['frames'])
    audio_check=report.get('audio_check')
    if report.get('preset')=='dcp' and 'audio' in report:
        from .audio import measure_audio
        audio_check=measure_audio(stage/'audio.wav',report['audio'])
        report['audio_check']=audio_check
    if qc['audio'].get('present') and not audio_check:
        raise trust.Failure('QC_AUDIO','feedback','Missing delivery loudness measurement')
    review=dict(plan_hash=trust.digest(p),media_usage=report['media_usage'],
                suppressed_clips=report.get('suppressed_clips',[]),
                mastering=report.get('hdr'),hdr10plus=report.get('hdr10plus'),
                color_tags=report.get('color_tags'),audio_check=audio_check,
                trim_status=report['trim_status'],dolby_vision=report['dolby_vision'],decision='agent_review_required',
                output_sha256=report['sha256'])
    if p.get('gamut_goal'):
        review['gamut_goal']=dict(met=not qc['gamut']['warning'],margin=p['gamut_goal']['margin'],
                                  crf=6 if report.get('preset') in ('h264','hevc10') else None)
    qc.update(review)
    return review


def get(root,value):
    from .commands import _read
    path=media.local(root,value)
    if not path.name.endswith('.manifest.json') or not path.is_file():
        raise ValueError('Expected an export manifest path')
    doc=_read(path)
    qc=doc['qc']
    export=doc['export']
    actual=media.local(root,export['out'])
    if path!=actual.with_name(actual.name+'.manifest.json'):
        raise trust.Failure('QC_MISMATCH','qc','Sidecar points at another delivery')
    check(qc,doc['plan']['frames'])
    if 'story' in doc:
        story=doc['story']
        spec={k:v for k,v in doc.items() if k not in ('job_id','algorithm','plan','export','qc','dovi_payload')}
        if (trust.digest(spec)!=export['job_id'] or trust.digest(story['master'])!=story['trace']['master_hash']
                or qc.get('story')!=story['trace'] or qc.get('synthetic')!=story['trace']['synthetic']):
            raise trust.Failure('QC_MISMATCH','qc','Film master or evidence changed')
    if (trust.digest(doc['plan'])!=doc['plan_hash'] or qc.get('plan_hash')!=doc['plan_hash']
        or export['sha256']!=qc.get('output_sha256') or trust.content(actual)!=export['sha256']):
        raise trust.Failure('QC_MISMATCH','qc','Delivery or plan changed since measurement')
    if not isinstance(export['job_id'],str) or len(export['job_id'])!=64 or any(
            c not in '0123456789abcdef' for c in export['job_id']) or (root/'.cutforge').is_symlink():
        raise trust.Failure('QC_MISMATCH','qc','Invalid render receipt identity')
    receipt=root/'.cutforge'/(str(export['job_id'])+'.json')
    if receipt.parent==root/'.cutforge' and receipt.is_file() and not receipt.is_symlink():
        ticket=_read(receipt)
        if ticket['out']==export['out'] and ticket['manifest_sha256']!=trust.content(path):
            raise trust.Failure('QC_MISMATCH','qc','QC bytes differ from the render receipt')
    from .runtime import describe
    same_native=True
    if 'dovi' in doc['plan']:
        from . import dovi
        dovi.validate_receipt(doc)
        try:
            same_native=doc['dovi_runtime']==dovi.fingerprint()
        except trust.Failure:
            same_native=False  # Portable evidence remains readable on a host without native tools.
    return {**qc,'render_runtime':doc.get('runtime'),
            'same_runtime':same_native and doc['runtime']==describe() if 'runtime' in doc else None}
