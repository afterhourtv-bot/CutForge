"""Local, opt-in C2PA embedding. Never upgrade an unsigned source to camera evidence."""
import base64,os,subprocess
from pathlib import Path
from . import story,trust,media
from .story import keys,require
OP='film_notary'
LABEL='org.cutforge.provenance'

def post(doc,root,p,t,publishing):
    v=doc.get('settings',{}).get(OP)
    if v is None:return
    keys(v,'certificate_sha256',OP)
    import re
    require(re.fullmatch('[a-f0-9]{64}',v['certificate_sha256']),OP,'Pin an authorized signing certificate fingerprint')
    require(p.get('delivery',{}).get('preset')=='h264' and 'dovi' not in p,OP,'This signing path only supports H.264 MP4','SIGN_FORMAT')
    t['choices'][OP]=dict(**v,capture='UNATTESTED',intent='C2PA signed edit provenance')

def check_chain(data,pin,signature):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    cert=x509.load_pem_x509_certificate(data['certificate'].encode())
    require(cert.fingerprint(hashes.SHA256()).hex()==pin,OP,'Wrong signing certificate','SIGNER_MISMATCH')
    require(signature.get('alg','').lower()=='es256' and signature.get('cert_serial_number')==str(cert.serial_number),
            OP,'Unexpected signing identity','SIGNER_MISMATCH')
    prior=None
    for i,entry in enumerate(data['chain']):
        payload=entry['payload']
        require(payload['index']==i and payload['previous']==prior,OP,'Broken edit chain','CHAIN_INVALID')
        cert.public_key().verify(base64.b64decode(entry['signature'],validate=True),bytes.fromhex(trust.digest(payload)),ec.ECDSA(hashes.SHA256()))
        prior=trust.digest(entry)
    require(len(data['chain'])>=2 and data['chain'][0]['payload']['event']==dict(sources=data['sources'],capture='UNATTESTED')
            and data['chain'][-1]['payload']['event']=={k:data[k] for k in ('plan_hash','master_hash','synthetic','job_id','frame_set','audio')},
            OP,'Signed endpoints differ','CHAIN_INVALID')

def verify(movie,pin,expected=None):
    import c2pa
    try:
        with c2pa.Context.from_dict({'verify':{'remote_manifest_fetch':False,'ocsp_fetch':False}}) as context, c2pa.Reader(movie,context=context) as reader:
            active=reader.get_active_manifest()
            results=reader.get_validation_results()
            validation=results['activeManifest']
            failures=[status['code'] for status in validation.get('failure',[])]
            success=[status['code'] for status in validation.get('success',[])]
            embedded=reader.is_embedded()
            state=reader.get_validation_state()
            data,=[a['data'] for a in active['assertions'] if a['label']==LABEL]
        require(embedded and set(failures)<={'signingCredential.untrusted'} and 'claimSignature.validated' in success and any(
            s.startswith('assertion.bmffHash') and s.endswith('.match') for s in success),OP,
            'C2PA signature or MP4 binding failed','CREDENTIAL_INVALID',results=results)
        check_chain(data,pin,active['signature_info'])
        require(expected is None or data==expected,OP,'C2PA assertions changed','CREDENTIAL_INVALID')
        return dict(sdk=c2pa.sdk_version(),embedded=embedded,signature_verified=True,media_binding_verified=True,
                    state=state,trust='TRUSTED' if state=='Trusted' else 'UNTRUSTED',validation=results,
                    signed_steps=len(data['chain']),capture='UNATTESTED',assertion=data)
    except trust.Failure:raise
    except Exception as exc:raise trust.Failure('CREDENTIAL_INVALID',OP,str(exc) or type(exc).__name__) from exc

def audio_digest(path,plan):
    if not plan['audio']:return None
    args=[media.ffmpeg(),'-v','error','-nostdin','-i',str(path),'-map','0:a:0','-f','hash','-hash','sha256','-']
    return subprocess.check_output(args,text=True).strip()

def sign(path,spec,job,plan,qc):
    try:
        return _sign(path,spec,job,plan,qc)
    except trust.Failure:raise
    except Exception as exc:raise trust.Failure('SIGNING_FAILED',OP,str(exc) or type(exc).__name__) from exc

def _sign(path,spec,job,plan,qc):
    import c2pa
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    cfg=spec['story']['trace']['choices'][OP]
    require(path.suffix.lower()=='.mp4',OP,'Expected MP4','SIGN_FORMAT')
    require(all(os.getenv('CUTFORGE_SIGN_'+k) for k in ['CERT','KEY']),OP,'Configure local CUTFORGE_SIGN_CERT and CUTFORGE_SIGN_KEY','SIGNER_OFFLINE')
    certs=Path(os.environ['CUTFORGE_SIGN_CERT']).read_bytes()
    key=Path(os.environ['CUTFORGE_SIGN_KEY']).read_bytes()
    cert=x509.load_pem_x509_certificate(certs)
    pin=cert.fingerprint(hashes.SHA256()).hex()
    require(pin==cfg['certificate_sha256'],OP,'Signing certificate differs from authorized pin','SIGNER_MISMATCH')
    signer=serialization.load_pem_private_key(key,password=None)
    require(signer.public_key().public_numbers()==cert.public_key().public_numbers(),OP,'Signing key does not match','SIGNER_MISMATCH')
    data=dict(plan_hash=spec['plan_hash'],master_hash=spec['story']['trace']['master_hash'],synthetic=spec['story']['trace']['synthetic'],
              job_id=job,frame_set=trust.digest(qc['frame_hashes']),audio=audio_digest(path,plan))
    events=[dict(sources=spec['assets'],capture='UNATTESTED'),*spec['story']['events'],dict(data)]
    chain=[]
    for i,event in enumerate(events):
        payload=dict(previous=trust.digest(chain[-1]) if chain else None,index=i,event=event)
        sig=signer.sign(bytes.fromhex(trust.digest(payload)),ec.ECDSA(hashes.SHA256(),deterministic_signing=True))
        chain.append(dict(payload=payload,signature=base64.b64encode(sig).decode()))
    data.update(chain=chain,sources=spec['assets'],certificate=cert.public_bytes(serialization.Encoding.PEM).decode())
    manifest=dict(claim_generator_info=[dict(name='CutForge',version=spec['engine_version'])],format='video/mp4',title='CutForge delivery',
                  assertions=[dict(label=LABEL,data=data),dict(label='c2pa.actions.v2',data={'actions':[{'action':'c2pa.created','digitalSourceType':'http://cv.iptc.org/newscodes/digitalsourcetype/composite'}]})])
    dest=path.with_name('credentialed-'+path.name)
    info=c2pa.C2paSignerInfo(c2pa.C2paSigningAlg.ES256,certs,key,None)
    with c2pa.Signer.from_info(info) as handle,c2pa.Builder(manifest) as builder:
        builder.sign_file(path,dest,handle)
    result=verify(dest,pin,data)
    require([e['payload']['event'] for e in result['assertion']['chain'][1:-1]]==spec['story']['events'],
            OP,'Operation receipt mismatch','CHAIN_INVALID')
    require(audio_digest(dest,plan)==data['audio'],OP,'Audio changed after signing','MEDIA_CHANGED')
    dest.replace(path)
    return result

def query(root,req,path,doc,log):
    from . import qc
    from .commands import _read,_path
    report=qc.get(root,req['manifest'])
    info=_read(_path(root,req['manifest'],{'.json'}))
    require(trust.digest(doc)==report['story']['master_hash'],OP,'Different film master')
    result=verify(media.local(root,info['export']['out']),doc['settings'][OP]['certificate_sha256'],report['provenance']['assertion'])
    require(result['assertion']['frame_set']==trust.digest(report['frame_hashes']) and result['assertion']['job_id']==info['job_id'],OP,'Receipt differs')
    data=result['assertion']
    require(data['sources']==info['assets'] and data['master_hash']==trust.digest(doc) and data['plan_hash']==info['plan_hash']
            and data['synthetic']==report['synthetic'] and data['audio']==audio_digest(media.local(root,info['export']['out']),info['plan'])
            and [e['payload']['event'] for e in data['chain'][1:-1]]==info['story']['events'],
            OP,'Source, operation or stream evidence differs','CHAIN_INVALID')
    if log:
        require([trust.digest(e['operation']) for e in log]==[e['operation_hash'] for e in info['story']['events']],
                OP,'Operation log differs from signed history','CHAIN_INVALID')
    return result

story.ACTIONS[OP]=lambda x,d,r:x
story.POST.append(post)
story.QUERIES['verify_credentials']=query
story.FIELDS['verify_credentials']=('project manifest','')
