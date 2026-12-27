"""Content-addressed local film history. Undo still uses inverse deltas."""
from pathlib import Path
import os,shutil,tempfile,re
from . import story,media,trust
from .story import require
OP='film_recall'
def vault(root):
    v=root/'.film-history'
    require(not v.is_symlink(),OP,'Unexpected symlink')
    v.mkdir(exist_ok=True)
    return v

def file(v,digest,suffix):
    require(re.fullmatch('[a-f0-9]{64}',digest),OP,'Invalid state ID')
    path=v/(digest+suffix)
    require(not path.is_symlink(),OP,'Unexpected symlink')
    return path

def save(root,doc,log):
    from .commands import _write
    v=vault(root)
    sources={}
    for key,ref in doc['sources'].items():
        path=media.local(root,ref)
        h=trust.content(path)
        dest=file(v,h,'.media')
        require(path.is_file(),OP,'Only regular media can be archived')
        if not dest.exists():
            with tempfile.TemporaryDirectory(dir=v) as tmp:
                temp=Path(tmp)/'copy'
                shutil.copyfile(path,temp)
                try:os.link(temp,dest)
                except FileExistsError:pass
        require(trust.content(dest)==h,OP,'Invalid archived media','CORRUPT_ARCHIVE')
        sources[key]=h
    state=dict(master=doc,sources=sources,log=log)
    ref=trust.digest(state)
    path=file(v,ref,'.state')
    if not path.exists():
        try:_write(path,trust.encode(state))
        except FileExistsError:pass
    load(root,ref)
    return ref

def load(root,ref):
    from .commands import _read
    v=vault(root)
    state=_read(file(v,ref,'.state'))
    require(trust.digest(state)==ref,OP,'State digest differs','CORRUPT_ARCHIVE')
    return state

def listing(root,req,path,doc,log):
    rows=[]
    for p in sorted(vault(path.parent).glob('*.state')):
        data=load(path.parent,p.stem)
        rows.append(dict(state=p.stem,master_hash=trust.digest(data['master']),sources=data['sources'],
                         operations=[e['operation'] for e in data['log']]))
    return dict(states=rows)

def restore(root,req,path,doc,log):
    from .commands import _path
    state=load(path.parent,req['state'])
    target=_path(root,req['out'],None,new=True)
    require(target.parent==path.parent,OP,'Choose a fresh adjacent directory')
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        repo=Path(tmp)/'restored';repo.mkdir()
        for k,h in state['sources'].items():
            ref=state['master']['sources'][k]
            dest=_path(repo,ref,None,new=True) if not media.local(repo,ref,exists=False).exists() else media.local(repo,ref)
            dest.parent.mkdir(parents=True,exist_ok=True)
            if not dest.exists():shutil.copyfile(file(vault(path.parent),h,'.media'),dest)
            require(trust.content(dest)==h,OP,'Media digest differs','CORRUPT_ARCHIVE')
        trust.save_revision(repo/'restored.json',state['master'],state['log'])
        repo.rename(target)
    return dict(project=req['out']+'/restored.json',state=req['state'])

def recall(item,root):
    story.keys(item,'op author state',OP)
    data=load(root,item['state'])
    for k,h in data['sources'].items():
        require(trust.content(media.local(root,data['master']['sources'][k]))==h,OP,'Use film_restore to recover changed media','MEDIA_CHANGED')
    return data['master']
story.ACTIONS[OP]=recall
story.FIELDS.update(film_history=('project',''),film_restore=('project state out',''))
story.QUERIES.update(film_history=listing,film_restore=restore)
