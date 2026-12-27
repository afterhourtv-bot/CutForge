"""Read-only release audit. Requires Python 3.10+, ffmpeg and ffprobe.
Step 20 also requires c2pa-python and cryptography. No signing key is needed.

    python tools/check_frontier.py ../frontier-proof --through 6

Does not import the engine, execute recorded requests or re-render. Checks media,
edit history, receipts and decoded hashes. File consistency alone cannot establish
the identity of a signer or prove that every historical command was executed.
"""
import argparse
import base64
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def local(root,name):
    require(isinstance(name,str) and name and not Path(name).is_absolute(),'Invalid relative filename')
    path=root
    for part in Path(name).parts:
        require(part!='..','Path outside proof directory')
        path=path/part
        require(not path.is_symlink(),f'Unexpected symlink {name}')
    require(path.is_file(),f'Missing regular file {name}')
    return path


def pairs(entries):
    obj=dict(entries)
    require(len(entries)==len(obj),'Duplicate JSON field')
    return obj


def read(root,name):
    value=json.loads(local(root,name).read_bytes(),object_pairs_hook=pairs)
    require(isinstance(value,dict),f'Expected an object in {name}')
    # Reject nonfinite numbers even in optional fields.
    digest(value)
    return value


def digest(value):
    return sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,
                             separators=(',',':')).encode()).hexdigest()


def file_hash(path):
    h=sha256()
    with path.open('rb') as stream:
        while chunk:=stream.read(1024*1024):
            h.update(chunk)
    return h.hexdigest()


def inspect(args):
    result=subprocess.run(args,capture_output=True,stdin=subprocess.DEVNULL,timeout=600)
    require(not result.returncode and not result.stderr,
            f'{args[0]} failed: '+result.stderr.decode(errors='replace')[-600:])
    return result.stdout


def decode(path,qc):
    """Derive the 10-bit planar hash format from the actual decoded pixel format."""
    options=['-v','error','-protocol_whitelist','file','-format_whitelist','mov']
    raw=inspect(['ffprobe',*options,'-select_streams','v','-show_entries',
                 'stream=width,height,avg_frame_rate,pix_fmt,codec_name','-of','json',str(path)])
    video,=json.loads(raw)['streams']
    w,h=video['width'],video['height']
    fps=Fraction(video['avg_frame_rate'])
    require((w,h,fps)==(qc['width'],qc['height'],Fraction(str(qc['fps']))) and
            video['codec_name']==qc['video']['codec_name'] and video['pix_fmt']==qc['video']['pix_fmt'],
            f'Picture format mismatch in {path.name}')
    require(fps>0 and math.isclose(qc['duration_seconds'],float(qc['frames']/fps),abs_tol=1e-9),
            'Duration mismatch')
    match=re.fullmatch(r'(yuv(?:420|422|444)p)(?:10le)?',video['pix_fmt'])
    require(match and qc['hash_algorithm']=='sha256' and qc['hash_format']==match[1]+'10le',
            'Unexpected frame hash format')
    # Decode the final MP4 including any appended metadata boxes. The complete
    # container has a separate SHA-256, so a metadata-only edit is detectable.
    output=inspect(['ffmpeg','-nostdin',*options,'-xerror','-threads','1','-noautorotate','-i',str(path),
                    '-map','0:v:0','-fps_mode','passthrough','-pix_fmt',qc['hash_format'],
                    '-threads','1','-f','framehash','-hash','sha256','pipe:1'])
    hashes=[]
    for row in output.decode().splitlines():
        if not row or row.startswith('#'):
            continue
        stream,dts,pts,duration,size,checksum=map(str.strip,row.split(','))
        require(stream=='0' and int(pts)==int(dts)==len(hashes) and int(duration)==1 and int(size)>0,
                f'Discontinuous decode at {path.name} frame {len(hashes)}')
        require(len(hashes)<len(qc['frame_hashes']) and qc['frame_hashes'][len(hashes)]==checksum,
                f'Decoded hash mismatch at {path.name} frame {len(hashes)}')
        hashes.append(checksum)
    require(hashes and len(hashes)==qc['frames']==len(qc['frame_hashes']),'Decoded frame count mismatch')
    return hashes


def movie(root,name,*,legacy=False):
    path=local(root,name)
    note=name+'.manifest.json'
    m=read(root,note)
    plan,qc,receipt=m['plan'],m['qc'],m['export']
    spec={k:v for k,v in m.items() if k not in {'algorithm','job_id','plan','export','qc','dovi_payload'}}
    job=digest(spec)
    require(m['algorithm']=='sha256' and job==m['job_id']==receipt['job_id'],'Job identity mismatch')
    ticket=read(root,'.cutforge/'+job+'.json')
    require(ticket==dict(receipt,manifest_sha256=file_hash(local(root,note))),
            f'Job receipt differs from manifest {note}')
    require(receipt['out']==name and receipt['manifest']==note and
            file_hash(path)==receipt['sha256']==qc['output_sha256'],'Container SHA-256 mismatch')
    require(digest(plan)==m['plan_hash']==receipt['plan_hash']==qc['plan_hash'],'Compiled plan mismatch')
    assets={k:file_hash(local(root,v)) for k,v in plan['assets'].items()}
    require(assets==m['assets'],f'Source hashes differ for {name}')
    if not legacy:
        story=m['story']
        trace=story['trace']
        require(digest(story['master'])==trace['master_hash'] and trace==receipt['story']==qc['story']
                and trace['synthetic']==qc['synthetic'],'Story, synthetic disclosure or master mismatch')
        for key,value in story['master']['sources'].items():
            require(plan['assets'].get(key)==value,f'Changed source reference {key}')
    require(all(qc[k]==plan[k]==receipt[k] for k in ('width','height','frames')) and
            Fraction(str(plan['fps']))==Fraction(str(qc['fps'])) and
            receipt['qc_status']=='measured' and qc['decision']=='agent_review_required',
            'Incomplete delivery evidence')
    require(all(k in qc for k in ('audio','signal','gamut','dead_pixels','photosensitivity',
                                 'silence','black_frames','freeze_frames')),'Missing QC fields')
    hashes=decode(path,qc)
    shots={}
    for layer in plan['layers']:
        i,n=layer.get('start',0),layer['duration']
        require(0<=i<i+n<=len(hashes) and layer['id'] not in shots,'Invalid shot extent or duplicate ID')
        shots[layer['id']]=hashes[i:i+n]
    require(shots and shots==qc['shot_frame_hashes'],'Per-shot hashes differ')
    return m


def restore(doc,entry):
    require(digest(doc)==entry['after'],'Broken operation chain')
    require(entry['operation']['author'].strip(),'Missing operation author')
    for code,keys,*args in entry['inverse']:
        parent=doc
        for key in keys[:-1]:
            parent=parent[key]
        key=keys[-1]
        if code=='delete' and not args:
            del parent[key]
        elif code=='put' and len(args)==1:
            parent[key]=deepcopy(args[0])
        elif code=='splice' and len(args)==3:
            start,n,items=args
            require(0<=start<=start+n<=len(parent[key]),'Invalid undo splice')
            parent[key][start:start+n]=deepcopy(items)
        else:
            raise ValueError('Unsupported inverse operation')
    require(digest(doc)==entry['before'],'Inverse operation hash mismatch')


def revision(root,stem,r,m):
    project=stem+'.json'
    doc=read(root,project)
    log=read(root,project+'.ops.json')
    require(log['version']==1 and doc==m['story']['master'] and digest(doc)==r['master_hash'],
            'Master revision mismatch')
    requests=r['requests']
    edits=[i for i,q in enumerate(requests) if q.get('command')=='edit' and q.get('out')==project]
    require(len(edits)==1 and edits[0]>=2,'Missing unique edit')
    i=edits[0]
    before,dry,edit,after,compile_req,undo,submit,retry,qc=requests[i-2:i+7]
    require([q['command'] for q in requests[i-2:i+7]]==
            ['read','dry_run','edit','read','compile','undo','submit','submit','qc'],
            'Incomplete acceptance request sequence')
    base=edit['project']
    ops=edit['operations']
    require(before['project']==dry['project']==base and dry['operations']==ops and
            all(q['project']==project for q in (after,compile_req,undo,submit)) and
            all(q['output']==m['story']['output'] for q in (dry,edit,compile_req,submit)) and
            submit==retry and submit['out']==r['file'] and qc['path']==m['export']['manifest'] and
            r['idempotent'] is True,'Inconsistent edit, retry or QC request')
    require(ops and undo['count']==len(ops) and undo['out']==stem+'-undo.json' and
            r['original_restored'] is True,'Missing undo evidence')
    entries=log['operations']
    require([e['operation'] for e in entries[-len(ops):]]==ops,'Log differs from requested operations')
    prior=read(root,base)
    require(base not in (project,undo['out']),'Self-referential revision')
    predecessor=entries[:-len(ops)]
    for name in (base,undo['out']):
        side=name+'.ops.json'
        if predecessor or (root/side).exists() or (root/side).is_symlink():
            require(read(root,side)==dict(version=1,operations=predecessor),'Previous log mismatch')
    restored=deepcopy(doc)
    for entry in reversed(entries[-len(ops):]):
        restore(restored,entry)
    require(digest(restored)==digest(prior)==digest(read(root,undo['out'])),'Undo differs from original')
    return [op['op'] for op in ops]


def reprojection_error(camera):
    """Recompute joint RMS from measured image points and both camera matrices."""
    def transform(matrix,point):
        return [math.fsum(a*b for a,b in zip(row,point,strict=True)) for row in matrix]
    def project(point):
        x,y,z=transform(camera['K'],point)
        require(z>0,'Point behind a calibrated camera')
        return x/z,y/z
    errors=[]
    for xyz,a,b in zip(camera['points'],camera['uv1'],camera['uv2'],strict=True):
        rotated=transform(camera['rotation'],xyz)
        other=[p+t for p,t in zip(rotated,camera['translation'],strict=True)]
        errors.extend((math.dist(project(xyz),a)**2,math.dist(project(other),b)**2))
    return math.sqrt(math.fsum(errors)/len(errors))


def acceptance(root,n,r,m,extras):
    """Cross-check the report against independently addressable graph evidence."""
    checks=r['checks']
    require(isinstance(checks,dict) and checks,'Missing stage checks')
    q=m['qc']
    story=q['story']
    choices=story['choices']
    if n==1:
        old=extras['Initial.mp4']
        require(checks['before']==old['story']['trace']['order'] and checks['after']==story['order']
                and checks['before']!=checks['after'] and old['export']['sha256']!=r['sha256']
                and checks['changed_bytes'] is True,'Rule change evidence differs')
    if n==2:
        pin=extras['Step-02-pin.mp4']
        require(q['fps']==checks['rate'] and checks['shutter']==m['story']['output']['shutter']['angle']
                and checks['sharp_sha256']==pin['export']['sha256']!=r['sha256']
                and checks['exposure_changed'] is True and len(q['synthetic'])==2
                and q['frame_hashes']!=pin['qc']['frame_hashes'],'Exposure comparison differs')
    if n==3:
        model=choices['film_world']['camera']
        require(model['source_sha256']==m['assets']['cards'] and
                math.isclose(reprojection_error(model),model['rms_pixels'],abs_tol=1e-9) and
                model['rms_pixels']==checks['rms_pixels']<3 and
                len(model['points'])==checks['points']>=8 and checks['synthetic'] is True and q['synthetic'],
                'Reconstruction evidence differs')
    if n==4:
        idx=m['story']['master']['settings']['film_index']['index']['u']
        rows=idx['metrics']['seconds']
        require(len(rows)==checks['seconds'] and rows[checks['matched_second']]['quality']==checks['quality']
                and idx['sha256']==m['assets']['u'],'Index evidence differs')
    if n==5:
        require(q['gamut']==checks['gamut'] and not q['gamut']['warning'] and q['audio_check']['target_met']
                and q['frames']==checks['duration_frames'] and checks['lufs']==q['audio_check']['integrated_lufs']
                and checks['target']==choices['film_goals']['resolved']['lufs'],'Goal evidence differs')
    if n==6:
        perf=choices['film_performance']['a']
        bed=next(a for a in m['plan']['audio'] if a['id']=='audio_a')
        require(perf['cues'][0]['start_sample']==checks['start'] and bed['gain_db']==checks['bed_db']
                and checks['synthetic_voice']==perf['performance']['synthetic'] and q['synthetic']
                and checks['repair_highpass_hz']==perf['track']['highpass_hz'],'Performance evidence differs')

    if n==7:
        require(checks==choices['film_continuity']['events'][0] and checks['frame']==story['shots'][1]['start']
                and any(issue['accepted'] and issue['reason'] for issue in checks['issues']),
                'Continuity evidence differs')
    if n==8:
        edits=[e for e in q['synthetic'] if e['operation']=='film_synthesis']
        regions=[e['region'] for e in edits if isinstance(e['region'],dict)]
        tail,=[e for e in edits if e['region']=='full frame']
        start=tail['start']
        end=start+tail['duration']
        require(len(regions)==checks['altered_regions'] and tail['duration']==checks['generated_frames']
                and end==checks['next_start']==story['shots'][1]['start'] and
                q['frame_hashes'][start-1]!=q['frame_hashes'][end-1],
                'Synthetic region or extension evidence differs')

    if n==9:
        evolution=choices['film_evolve']
        generation,rank=evolution['selected']
        history=evolution['generations']
        require(checks['seed']==m['story']['master']['settings']['film_evolve']['seed']
                and sum(map(len,history))==checks['simulations']
                and history[generation][rank]==evolution['choice']==checks['selected']
                and checks['selected']['order']==story['order']
                and r['sha256']==file_hash(local(root,'Step-01.mp4')),'Evolution evidence differs')

    if n==10:
        viewer=choices['film_viewer']
        require(viewer['consent'] is True and viewer['frozen']==checks['intent']
                and checks['viewer_frames']==q['frames'] and checks['no_consent']['code']=='CONSENT_REQUIRED',
                'Viewer consent or variant evidence differs')

    if n==11:
        notes=choices['film_reactions']['notes']
        settings=m['story']['master']['settings']['film_reactions']
        require(settings['consent'] is True and settings['events']==[item['event'] for item in notes]
                and [item['frame'] for item in notes]==checks['frames']
                and all(0<=item['frame']<q['frames'] for item in notes)
                and checks['unchanged_picture_and_sound'] is True
                and r['sha256']==file_hash(local(root,'Initial.mp4')),'Reaction evidence differs')

    if n==12:
        learn,=[req for req in r['requests'] if req['command']=='learn_taste']
        profile=read(root,learn['out'])
        source=[read(root,ref) for ref in learn['manifests']]
        provenance=[dict(movie=doc['export']['sha256'],master=doc['story']['trace']['master_hash'])
                    for doc in source]
        settings=m['story']['master']['settings']['film_taste']
        result=choices['film_taste']
        require(profile==settings['profile'] and digest(profile)==settings['sha256']==checks['profile']
                and provenance==profile['evidence'] and profile['count']==checks['learned_from_shots']
                and profile['count']==sum(len(doc['story']['trace']['shots']) for doc in source)
                and result['proposal']==checks['proposal']['proposal'] and result['approved'] is True
                and checks['proposal']['approved'] is False and checks['approved_order']==story['order'],
                'Taste profile, evidence or approval differs')

    if n==13:
        diff=checks['merged']
        merge,=choices['film_merge']
        branches={}
        for req in r['requests']:
            if req['command']!='edit' or req['out']=='Step-13.json':
                continue
            branch=read(root,req['out'])
            log=read(root,req['out']+'.ops.json')['operations']
            require(req['operations']==[entry['operation'] for entry in log],'Branch operations differ')
            ancestor=deepcopy(branch)
            for entry in reversed(log):
                restore(ancestor,entry)
            require(digest(ancestor)==digest(read(root,req['project']))==diff['base_hash'],
                    'Branch ancestor differs')
            branches[req['out']]=branch
        denied=checks['denied']
        require(dict(diff,author='Ada')==merge and not diff['conflicts']
                and diff['ours']==digest(branches['Ada.json']) and diff['theirs']==digest(branches['Tao.json'])
                and checks['conflict']==[['nodes','a','weight']]
                and branches['Same.json']['nodes']['a']['weight']!=branches['Ada.json']['nodes']['a']['weight']
                and denied['code']=='REGION_LOCKED' and choices['film_lock'][denied['moment']]==denied['owner']
                and story['scores']=={'a':7.,'b':5.},'Merge, conflict or region evidence differs')

    if n==14:
        wide=extras['Step-14-wide.mp4']
        for key,doc in [('phone',m),('wide',wide)]:
            video=doc['qc']
            details=video['story']['choices']['film_variants']
            require(details['name']==key and [video['width'],video['height']]==checks[key]
                    and details['master']==r['master_hash'] and details['view']==
                    m['story']['master']['settings']['film_variants'][key],
                    f'Incorrect delivery view {key}')
        require(checks['other_sha256']==wide['export']['sha256'] and q['audio_check']==checks['loudness']
                and q['audio_check']['target_met'] and len(choices['film_variants']['camera']['b']['keys']['x'])==q['frames']==12
                and wide['qc']['frames']==24,'Variant camera, duration or audio evidence differs')

    if n==15:
        state_id=checks['state']
        require(re.fullmatch('[a-f0-9]{64}',state_id),'Invalid history key')
        state=read(root,'.film-history/'+state_id+'.state')
        require(digest(state)==state_id and state['master']==read(root,'Rejected.json')==
                read(root,'Recovery/restored.json')==m['story']['master'] and state['sources']==m['assets'],
                'Rejected, recalled and restored states differ')
        require(state['log']==read(root,'Rejected.json.ops.json')['operations']==
                read(root,'Recovery/restored.json.ops.json')['operations'],'Restored history differs')
        prior=deepcopy(state['master'])
        for entry in reversed(state['log']):
            restore(prior,entry)
        require(prior==read(root,'Reverted.json')==read(root,'master.json'),'Rejected cut undo differs')
        for key,h in state['sources'].items():
            require(file_hash(local(root,'.film-history/'+h+'.media'))==h==
                    file_hash(local(root/'Recovery',state['master']['sources'][key])),
                    'Restored or archived source bytes differ')
        # A fresh re-render shares the original job ID and its single ticket.
        # Its manifest must be identical apart from the two destination paths.
        name='Recovery/replay.mp4'
        replay=read(root,name+'.manifest.json')
        require(replay==dict(m,export=dict(m['export'],out=name,manifest=name+'.manifest.json'))
                and checks['byte_identical'] is True and r['sha256']==checks['rejected']==checks['fresh_replay']
                ==file_hash(local(root,name)),'Fresh replay differs from rejected cut')
        decode(local(root,name),replay['qc'])
        extras[name]=replay
    if n==16:
        quote=checks['quote']
        model=choices['film_tools']
        tool=quote['tool']
        unquoted=dict(m['plan'])
        config=unquoted.pop('model_pass')
        body={k:v for k,v in quote.items() if k!='token'}
        require(quote==model['quotes'][model['run']]==config.get('quote',quote)
                and quote['token']==digest(body)==m['story']['master']['settings']['film_tools']['token']
                and quote['assets']==m['assets'] and config['asset']==tool['model']
                and config['sha256']==quote['assets'][tool['model']] and quote['plan']==digest(unquoted)
                and quote['usd']==q['frames']*tool['usd_per_frame']==0
                and quote['estimate_ms']==q['frames']*tool['ms_per_frame']
                and checks['stale_rejected'] is True and q['synthetic'][0]['tool']==model['run']
                and r['sha256']!=file_hash(local(root,'Initial.mp4')),'Model quote or output differs')
    if n==17:
        choice=choices['film_defaults']
        proposal=choice['proposal']
        events={}
        for path in (root/'.film-history').glob('*.event'):
            event=read(root,'.film-history/'+path.name)
            require(digest(event)==path.stem,'Changed review event')
            events[path.stem]=event
        goals,=[s for s in proposal['suggestions'] if s['operation']=='film_goals']
        require(goals['count']==checks['reversed']==proposal['reversals']['film_goals']>=1
                and len(goals['evidence'])==goals['count']
                and all(events[h]['kind']=='undo' and any(op['op']=='film_goals'
                    for op in events[h]['operations']) for h in goals['evidence']),
                'Recommendation lacks verified undo evidence')
        requests=[e for e in events.values() if e['kind']=='requested' and e['section']=='audio_check'
                  and e['report']==file_hash(local(root,'Step-05.mp4'))]
        require(len(requests)>=checks['audio_requests']==proposal['sections_requested']['audio_check']>=1
                and proposal['overrides']['lufs']>=1 and proposal['automatic_changes'] is False
                and choice['applied_to_engine'] is False and checks['unchanged'] is True
                and r['sha256']==file_hash(local(root,'Initial.mp4')),'Review evidence differs')
    if n==18:
        rights=choices['film_rights']
        bad=read(root,'Uncleared.json')['settings']['film_rights']
        denied=checks['denied']
        require(denied['code']=='RIGHTS_BLOCKED' and bad['policy']=='block' and
                any(row['reason']=='WITHDRAWN' and any(e.get('consent')=='revoked' and e['id']==row['subject']
                    for e in bad['inventory'][row['asset']]['entries']) for row in denied['issues'])
                and not rights['blocked'] and not rights['issues'] and checks['permitted_use']==rights['use']
                and checks['files_written_on_denial']==0 and not any(root.glob('Forbidden.mp4*')),
                'Blocked or permitted delivery evidence differs')
    if n==19:
        legacy=movie(root,'Legacy.mp4',legacy=True)
        extras['Legacy.mp4']=legacy
        migration=choices['film_migrate']
        require(legacy['plan']==read(root,'Legacy.json')==read(root,'Step-01.mp4.manifest.json')['plan']
                and migration['source_hash']==legacy['plan_hash'] and not migration['losses']
                and checks['original']==legacy['export']['sha256']==r['sha256']
                and migration['assets']==m['assets']==legacy['assets']
                and migration['relink']==m['plan']['assets']!=legacy['plan']['assets']
                and checks['byte_identical'] is True and checks['source_changed_path'] is True,
                'Migration, relink or original delivery evidence differs')

def credentials(root,r,m):
    """Read the embedded assertion offline, and verify every link with its public key."""
    import c2pa
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    path=local(root,r['file'])
    settings={'verify':{'remote_manifest_fetch':False,'ocsp_fetch':False}}
    with c2pa.Context.from_dict(settings) as ctx, path.open('rb') as src, \
            c2pa.Reader('video/mp4',src,context=ctx) as reader:
        require(reader.is_embedded(),'C2PA credential is not embedded')
        validation=reader.get_validation_results()['activeManifest']
        state=reader.get_validation_state()
        active=reader.get_active_manifest()
    success={status['code'] for status in validation['success']}
    failures={status['code'] for status in validation.get('failure',[])}
    require('claimSignature.validated' in success and 'assertion.bmffHash.match' in success
            and failures=={'signingCredential.untrusted'} and state=='Valid',
            f'Unexpected C2PA signature, trust or file binding status: {state}, {sorted(failures)}')
    data,=[item['data'] for item in active['assertions'] if item['label']=='org.cutforge.provenance']
    cert=x509.load_pem_x509_certificate(data['certificate'].encode())
    fingerprint=cert.fingerprint(hashes.SHA256()).hex()
    signing=active['signature_info']
    q=m['qc']
    proof=q['provenance']
    check=r['checks']
    require(fingerprint==check['certificate']==m['story']['master']['settings']['film_notary']['certificate_sha256']
            and str(cert.serial_number)==signing['cert_serial_number'] and signing['alg'].lower()=='es256',
            'Signer metadata differs from declared development certificate')
    require(proof['assertion']==data and proof['trust']==check['trust']=='UNTRUSTED'
            and proof['state']==state and proof['capture']=='UNATTESTED'
            and all(proof[k] is True for k in ('signature_verified','media_binding_verified','embedded'))
            and check['signature_verified'] is True and check['alteration_rejected'] is True,
            'C2PA readback differs from the report')
    audio=None
    if m['plan']['audio']:
        audio=inspect(['ffmpeg','-nostdin','-v','error','-xerror','-protocol_whitelist','file',
                       '-format_whitelist','mov','-i',str(path),'-map','0:a:0','-f','hash',
                       '-hash','sha256','pipe:1']).decode().strip()
    final=dict(plan_hash=m['plan_hash'],master_hash=r['master_hash'],synthetic=q['synthetic'],
               job_id=m['job_id'],frame_set=digest(q['frame_hashes']),audio=audio)
    require(data['sources']==m['assets'] and all(data[k]==v for k,v in final.items()),
            'Signed media, plan or synthetic declarations differ')
    operations=read(root,'Step-20.json.ops.json')['operations']
    edits=[dict(op=e['operation']['op'],author=e['operation']['author'],
                operation_hash=digest(e['operation']),before=e['before'],after=e['after']) for e in operations]
    expected=[dict(sources=m['assets'],capture='UNATTESTED'),*edits,final]
    require(edits==m['story']['events'] and len(expected)==len(data['chain'])==
            proof['signed_steps']==check['links']==4,'Signed edit history differs from the log')
    prior=None
    for i,(event,link) in enumerate(zip(expected,data['chain'],strict=True)):
        payload=dict(index=i,previous=prior,event=event)
        require(link['payload']==payload,f'Incorrect signed payload at link {i}')
        cert.public_key().verify(base64.b64decode(link['signature'],validate=True),
                                 bytes.fromhex(digest(payload)),ec.ECDSA(hashes.SHA256()))
        prior=digest(link)
    return dict(sdk=c2pa.sdk_version(),embedded=True,signature_verified=True,media_binding_verified=True,
                certificate_sha256=fingerprint,expires_utc=cert.not_valid_after_utc.isoformat(),
                trust='UNTRUSTED',capture='UNATTESTED',
                signed_links=len(expected),frame_set=final['frame_set'],audio=audio)


def audit(root,n):
    stem=f'Step-{n:02d}'
    r=read(root,stem+'-report.json')
    require(r['step']==n and r['file']==stem+'.mp4','Unexpected step or movie filename')
    m=movie(root,r['file'])
    require(m['export']['sha256']==r['sha256'] and m['plan_hash']==r['compiled_hash'],
            'Report and manifest hashes differ')
    observed=r['qc']
    require(type(observed['same_runtime']) is bool and
            observed==dict(m['qc'],render_runtime=m['runtime'],same_runtime=observed['same_runtime']),
            'Report QC differs from measured manifest')
    ops=revision(root,stem,r,m)
    extras={}
    for request in r['requests']:
        if request['command']=='submit' and request['out']!=r['file']:
            name=request['out']
            if n==18 and name=='Forbidden.mp4' and request['project']=='Uncleared.json':
                continue
            if name not in extras:
                extras[name]=movie(root,name)
            require(extras[name]['story']['master']==read(root,request['project']) and
                    extras[name]['story']['output']==request['output'],'Comparison submit mismatch')
    acceptance(root,n,r,m,extras)
    comparisons={k:v['qc']['frames'] for k,v in extras.items()}
    signed=credentials(root,r,m) if n==20 else None
    return dict(step=n,file=r['file'],frames=m['qc']['frames'],sha256=r['sha256'],
                manifest_sha256=file_hash(local(root,m['export']['manifest'])),
                operations=ops,source_count=len(m['assets']),shots=len(m['qc']['shot_frame_hashes']),
                comparison_frames=comparisons,credentials=signed)


def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('root',nargs='?',type=Path,default=Path(__file__).resolve().parents[2]/'frontier-proof')
    parser.add_argument('--through',type=int,choices=range(1,21),default=20)
    args=parser.parse_args()
    results=[]
    for n in range(1,args.through+1):
        try:
            results.append(audit(args.root.resolve(strict=True),n))
        except Exception as exc:
            print(json.dumps(dict(operation='check_frontier',code='EVIDENCE_INVALID',step=n,
                                  message=str(exc) or type(exc).__name__,completed=len(results))),file=sys.stderr)
            return 1
    total=sum(r['frames']+sum(r['comparison_frames'].values()) for r in results)
    print(json.dumps(dict(operation='check_frontier',through=args.through,decoded_frames=total,
                          integrity='verified',signature_validation=results[-1]['credentials'] or 'not requested',steps=results),indent=2))
    return 0


if __name__=='__main__':
    sys.exit(main())
