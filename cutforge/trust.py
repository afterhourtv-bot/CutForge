"""Agent transaction boundaries, inverse edit log and content-addressed exports."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import contextlib
from fractions import Fraction

from . import media, timecode, edit, seeds


class Failure(ValueError):
    def __init__(self, code, operation, message, **context):
        self.detail = dict(code=code, operation=operation, message=str(message), **context)
        super().__init__(str(message))


def fault(exc, operation, **context):
    if isinstance(exc, Failure):
        return exc
    code = ("MISSING_MEDIA" if isinstance(exc,FileNotFoundError) or "File not found" in str(exc)
            else "OUTPUT_EXISTS" if isinstance(exc,FileExistsError) or "already exists" in str(exc)
            else "INVALID_JSON" if isinstance(exc,json.JSONDecodeError)
            else "DEPENDENCY" if isinstance(exc,ImportError)
            else "IO_ERROR" if isinstance(exc,OSError)
            else "INVALID_ARGUMENT" if isinstance(exc,(ValueError,TypeError,KeyError,IndexError,ArithmeticError))
            else "ENGINE_ERROR")
    return Failure(code, operation, str(exc) or type(exc).__name__, **context)


def encode(value):
    return (json.dumps(value,allow_nan=False,ensure_ascii=False,indent=2)+'\n').encode()


def digest(value):
    canonical=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def content(path):
    if path.is_dir():
        parts={}
        for child in sorted(path.rglob('*')):
            if child.is_symlink():
                raise Failure('UNSAFE_PATH','hash','Symlink in media directory')
            if child.is_file():
                parts[child.relative_to(path).as_posix()]=content(child)
        return digest(parts)
    with path.open('rb') as f:
        h=hashlib.sha256()
        for block in iter(lambda:f.read(1024*1024),b''):
            h.update(block)
        return h.hexdigest()


def inverse(old,new,path=()):
    """Small inverse edits. A list splice contains only the removed entries."""
    if isinstance(old,dict) and isinstance(new,dict):
        for key in sorted(new.keys()-old.keys()):
            yield ['delete',path+(key,)]
        for key in sorted(old.keys()-new.keys()):
            yield ['put',path+(key,),old[key]]
        for key in sorted(old.keys() & new.keys()):
            yield from inverse(old[key],new[key],path+(key,))
    elif isinstance(old,list) and isinstance(new,list):
        lo=0
        while lo<min(len(old),len(new)) and old[lo]==new[lo]:
            lo+=1
        a,b=len(old),len(new)
        while min(a,b)>lo and old[a-1]==new[b-1]:
            a-=1
            b-=1
        if a!=b:
            yield ['splice',path,lo,b-lo,old[lo:a]]
        else:
            for i in range(lo,a):
                yield from inverse(old[i],new[i],path+(i,))
    elif type(old)!=type(new) or old!=new:
        yield ['put',path,old]


def restore(p,entry):
    if digest(p)!=entry['after']:
        raise Failure('STALE_HISTORY','undo','Timeline differs from its edit log')
    p=copy.deepcopy(p)
    for op,path,*args in entry['inverse']:
        parent=p
        for key in path[:-1]:
            parent=parent[key]
        if op=='delete':
            del parent[path[-1]]
        elif op=='put':
            parent[path[-1]]=args[0]
        elif op=='splice':
            at,n,items=args
            parent[path[-1]][at:at+n]=items
        else:
            raise Failure('INVALID_LOG','undo','Unknown inverse operation')
    if digest(p)!=entry['before']:
        raise Failure('INVALID_LOG','undo','Inverse failed verification')
    return p


def history(path):
    log=path.with_name(path.name+'.ops.json')
    if log.is_symlink():
        raise Failure('UNSAFE_PATH','history','Log must be a regular local file')
    if not log.exists():
        return []
    items=json.loads(log.read_text())['operations']
    if not isinstance(items,list):
        raise Failure('INVALID_LOG','history','Expected operation list')
    return items


def apply_one(project,op,root):
    if str(op.get('op','')).startswith('dovi_'):
        from . import dovi_plan
        return dovi_plan.apply(project,op,root)
    if op.get('op')=='transition':
        from . import transitions
        return transitions.apply(project,op,root)
    if op.get('op') in ('roll','ripple','slip','slide','extend_to_playhead'):
        from . import trims
        return trims.apply(project,op,root)
    if op.get('op')=='track_window':
        from .motion import bind
        return bind(project,op)
    if op.get('op')=='adopt':
        if set(op)!={'op','plan'} or not isinstance(op['plan'],dict):
            raise ValueError('adopt requires an imported plan')
        return copy.deepcopy(op['plan'])
    if op.get('op')=='crossfade':
        from .audio import crossfade
        return crossfade(copy.deepcopy(project),op,root)
    if op.get('op')=='configure':
        values=op.get('values')
        if set(op)!={'op','values'} or not isinstance(values,dict) or not values:
            raise ValueError('configure needs a nonempty values object')
        return {**project,**copy.deepcopy(values)}
    return edit.apply(project,[op],root=root)


def revise(project,root,ops,log):
    if not isinstance(ops,list):
        raise ValueError('Expected operations array')
    if log and log[-1]['after']!=digest(project):
        raise Failure('STALE_HISTORY','edit','Read the current revision before editing')
    for i,operation in enumerate(ops):
        name=operation.get('op','edit') if isinstance(operation,dict) else 'edit'
        try:
            if not isinstance(operation,dict):
                raise ValueError('Operation must be an object')
            if name=='undo':
                count=operation.get('count',1)
                if set(operation)-{'op','count'} or type(count)!=int or not 1<=count<=len(log):
                    raise Failure('UNDO_RANGE','undo','Not enough operations',index=i)
                for _ in range(count):
                    project=restore(project,log.pop())
                continue
            result=seeds.normalize(apply_one(timecode.normalize(project,root=root),operation,root))
            from .tracks import guard
            guard(project,result,name)
            log.append(dict(operation=operation,before=digest(project),after=digest(result),
                            inverse=list(inverse(project,result))))
            project=result
        except Exception as exc:
            raise fault(exc,name,index=i) from exc
    return project,log


def save_revision(path,p,log):
    from .commands import _write
    if not log:
        _write(path,encode(p))
        return
    side=path.with_name(path.name+'.ops.json')
    _write(side,encode({'version':1,'operations':log}))
    try:
        _write(path,encode(p))
    except BaseException:
        side.unlink()
        raise


def at_frame(p,at):
    if not isinstance(at,str):
        return at
    fps=Fraction(str(p['fps']))
    return timecode.parse(at,fps)


def assets_of(p,folder):
    result={k:content(media.local(folder,v)) for k,v in sorted(p['assets'].items())}
    if 'dovi' in p:
        from . import dovi_plan
        for key,value in dovi_plan.inputs(p,folder).items():
            if 'dovi:'+key in result:
                raise Failure('DOVI_ASSET_COLLISION','dovi','Reserved asset name')
            result['dovi:'+key]=value
    return result


@contextlib.contextmanager
def locked(path):
    # A process crash releases an advisory lock. No duplicate worker on a retry.
    import fcntl
    if path.is_symlink():
        raise Failure('UNSAFE_PATH','submit','Unexpected lock symlink')
    with path.open('a+b') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        yield


def identity(p,assets,path):
    from . import __version__
    from .runtime import describe
    directory=p.get('delivery',{}).get('preset') in ('dcp','imf')
    extra={}
    if 'dovi' in p:
        from . import dovi
        extra['dovi_runtime']=dovi.fingerprint()
    return {**extra,'plan_hash':digest(p),'assets':assets,'engine_version':__version__,'runtime':describe(),
            'container':'sequence' if directory else path.suffix.lower()}


def submit(root,p,folder,output,*,fresh=False,story=None):
    from . import engine, feedback
    from .commands import _path, _write, _read
    p=seeds.normalize(p)
    if story is None and 'model_pass' in p:
        raise Failure('QUOTE_REQUIRED','film_tools','Submit the graph with its quoted tool selection')
    directory=p.get('delivery',{}).get('preset') in ('dcp','imf')
    out=_path(root,output,None if directory else {'.mov','.mp4'},new=True) if fresh else media.local(root,output,exists=False)
    if not fresh and (any(x.startswith('.') for x in Path(output).parts) or
            (root/output).is_symlink() or (not directory and out.suffix.lower() not in ('.mov','.mp4'))):
        raise ValueError('Invalid job output')
    from .proxies import resolve
    resolve(p,folder)
    assets=assets_of(p,folder)
    plan_hash=digest(p)
    spec=identity(p,assets,out)
    if story is not None: spec["story"]=story
    key=digest(spec)
    jobs=root/'.cutforge'
    if jobs.is_symlink():
        raise Failure('UNSAFE_PATH','submit','Unexpected job directory symlink')
    jobs.mkdir(exist_ok=True)
    ticket=jobs/(key+'.json')
    with locked(jobs/(key+'.lock')):
        if ticket.is_symlink():
            raise Failure('UNSAFE_PATH','submit','Unexpected job symlink')
        if not fresh and ticket.exists():
            record=_read(ticket)
            dest=media.local(root,record['out'])
            note=media.local(root,record['manifest'])
            if content(note)!=record['manifest_sha256'] or content(dest)!=record['sha256']:
                raise Failure('JOB_CORRUPT','submit','Job bytes differ from the verified delivery',job_id=key)
            if record['job_id']!=key:
                raise Failure('JOB_CORRUPT','submit','Invalid job identity')
            from .qc import check
            saved=_read(note)
            check(saved['qc'],p['frames'])
            if 'dovi' in p:
                from . import dovi
                dovi.validate_receipt(saved)
            return record
        if out.exists():
            raise Failure('OUTPUT_EXISTS','render','Output already exists')
        summary=engine.validate(p,folder)
        out.parent.mkdir(parents=True,exist_ok=True)
        side=out.with_name(out.name+'.manifest.json')
        if side.exists() or side.is_symlink():
            raise Failure('OUTPUT_EXISTS','manifest','Manifest already exists')
        with tempfile.TemporaryDirectory(dir=out.parent,prefix='.render-') as d:
            stage=Path(d)/out.name
            if p.get('delivery',{}).get('preset')=='imf':
                from . import imf
                report=imf.export(p,folder,stage)
                report.setdefault('media_usage',resolve(p,folder)[1])
                qc=report.pop('qc')
            else:
                report=engine.render(p,folder,stage)
                qc=None
            try:
                if qc is None:
                    qc=feedback.inspect_output(stage,summary['layers'])
                if story is not None and 'events' in story:
                    from . import notary
                    credential=notary.sign(stage,spec,key,p,qc)
                    signed=feedback.inspect_output(stage,summary['layers'])
                    if qc['frame_hashes']!=signed['frame_hashes']:
                        raise Failure('MEDIA_CHANGED','film_notary','Decoded pictures changed after embedding')
                    qc=signed
                    qc['provenance']=credential
                    report['bytes']=stage.stat().st_size
                    report['credentials']={k:v for k,v in credential.items() if k not in ('assertion','validation')}
                if qc['frames']!=summary['frames'] or len(qc['frame_hashes'])!=qc['frames']:
                    raise ValueError('Decoded frame count differs from plan')
                if assets_of(p,folder)!=assets:
                    raise Failure('SOURCE_CHANGED','render','Media changed during render')
            except Exception as exc:
                raise fault(exc,'feedback') from exc
            payload=report.pop('dovi_payload',None)
            if 'dovi' in p and not payload:
                raise Failure('QC_INCOMPLETE','dovi','Missing RPU evidence')
            record={**report,'out':output,'sha256':content(stage),'plan_hash':plan_hash,
                    'manifest':side.relative_to(root).as_posix(),'job_id':key}
            from . import trim_review
            record['trim_status']=trim_review.status()
            from . import dovi
            record.setdefault('dolby_vision',dovi.status())
            from .qc import enrich
            enrich(qc,p,record,stage)
            if story is not None:
                qc['story']=record['story']=story['trace']
                qc['synthetic']=story['trace']['synthetic']
                qc.setdefault('provenance',dict(embedded=False,status='UNSIGNED',capture='UNATTESTED'))
            record.update(qc_status='measured',decision='agent_review_required')
            manifest={**spec,'algorithm':'sha256','job_id':key,'plan':p,'export':record,'qc':qc}
            if payload:
                manifest['dovi_payload']=payload
                dovi.validate_receipt(manifest)
            _write(side,encode(manifest))
            record['manifest_sha256']=content(side)
            try:
                if directory:
                    stage.rename(out)
                else:
                    os.link(stage,out)
            except BaseException:
                side.unlink()
                raise
            if not ticket.exists():
                _write(ticket,encode(record))
            return record
