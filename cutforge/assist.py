"""Offline analysis yielding reviewable JSON edit operations."""
from fractions import Fraction
import math
import os
from pathlib import Path
import re
import subprocess

import cv2
import numpy as np

from . import audio, media, timecode, trust
from .source import Source

FIELDS={
    'transcribe': ('path','words model speakers'),
    'subtitles': ('project words','out size y'),
    'reframe': ('project id width height','smoothing'),
    'upscale': ('project id out model','seed'),
    'isolate': ('project id out model',''),
}


def with_scenes(root,report):
    from .vision import analyze
    path=media.local(root,report['path'])
    if path.suffix.lower() not in media.VIDEO:
        return report
    analysis=analyze(path)
    if analysis['frames']!=report['frames']:
        raise trust.Failure('SCENE_DECODE','ingest','Scene scan did not reach the final frame')
    cuts=analysis['cuts']
    edits=[dict(op='split',id='v1' if i==0 else f'v{i+1}',at=k,right_id=f'v{i+2}') for i,k in enumerate(cuts)]
    return {**report,'cuts':cuts,'shots':analysis['shots'],'operations':edits,
            'scene_method':'color histogram and spatial frame difference, flash rejection'}


def _validate_words(words):
    if not isinstance(words,list):
        raise ValueError('Expected a list of timed words')
    last=0
    out=[]
    for i,w in enumerate(words):
        if not isinstance(w,dict) or set(w)!={'word','start_ms','end_ms','speaker'}:
            raise ValueError(f'Word {i} needs word, speaker, start_ms and end_ms')
        a,b=w['start_ms'],w['end_ms']
        if type(a)!=int or type(b)!=int or not last<=a<b:
            raise ValueError(f'Invalid word time at index {i}')
        for k in ('speaker','word'):
            if (not isinstance(w[k],str) or not w[k].strip() or len(w[k])>128 or
                    any(ord(c)<32 for c in w[k]) or '-->' in w[k]):
                raise ValueError(f'Invalid {k} for word {i}')
        last=a
        out.append(dict(w))
    return out


def validate(records):
    """Assist settings are provenance only. Rendering never reruns recognition or training."""
    if not isinstance(records,dict):
        raise ValueError('Expected an assist provenance object')
    for key,record in records.items():
        if not isinstance(record,dict):
            raise ValueError('Invalid assist provenance')
        command=record.get('command')
        if command not in ('upscale','isolate','subtitles','reframe'):
            raise ValueError('Unknown assist provenance command')
        if key!=command+'_'+trust.digest(record)[:16]:
            raise ValueError('Assist provenance hash mismatch')
        names={
            'subtitles':'words size y',
            'reframe':'id width height smoothing source_sha256',
            'upscale':'id out model model_sha256 source_sha256 sha256 seed',
            'isolate':'id out model model_sha256 source_sha256 sha256',
        }
        if set(record)!={'command',*names[command].split()}:
            raise ValueError('Invalid assist provenance fields')
        for field in ('source_sha256','model_sha256','sha256'):
            if field in record and (not isinstance(record[field],str) or
                                    not re.fullmatch('[0-9a-f]{64}',record[field])):
                raise ValueError('Invalid assist content hash')
        for field in ('id','out'):
            if field in record and (not isinstance(record[field],str) or not record[field]):
                raise ValueError('Invalid assist label')
        if command=='subtitles':
            _validate_words(record['words'])
            _caption_options(record['size'],record['y'])
        elif command=='reframe':
            _crop_options(record['width'],record['height'],record['smoothing'])
        elif command=='upscale':
            if record['model']!='internal-2x' or type(record['seed'])!=int or not 0<=record['seed']<2**32:
                raise ValueError('Invalid upscale model or seed')
        elif record['model']!='rnnoise':
            raise ValueError('Invalid isolation model')


def _remember(plan,result,record):
    key=record['command']+'_'+trust.digest(record)[:16]
    validate({key:record})
    operations=result['operations']
    if operations[0]['op']!='configure':
        operations.insert(0,dict(op='configure',values={}))
    operations[0]['values']['assist']={**plan.get('assist',{}),key:record}
    result['settings']=record
    result['settings_key']=key
    return result


def _pcm(path, sr, nc):
    args=[media.ffmpeg(),'-v','error','-nostdin','-xerror','-protocol_whitelist','file',
          '-format_whitelist',media._FORMATS,'-i',str(path),'-map','0:a:0','-ac',str(nc),
          '-ar',str(sr),'-f','f32le','pipe:1']
    with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        raw=proc.stdout.read(512*1024**2+1)
        if len(raw)>512*1024**2:
            proc.kill()
            raise ValueError('Decoded sound exceeds 512 MiB, split the source')
        if proc.wait() or not raw:
            raise ValueError('Could not decode source audio')
    data=np.frombuffer(raw,'<f4').reshape(-1,nc)
    if not np.isfinite(data).all():
        raise ValueError('Invalid PCM samples')
    return data


def _label(words,pcm,count):
    # Anonymous spectral clusters, without identity inference. Caller supplies
    # speaker count. Estimate each voice from a window around its word.
    if type(count)!=int or not 1<=count<=16 or count>max(1,len(words)):
        raise ValueError('Expected a speaker count from 1 to 16, limited to word count')
    if count==1:
        for w in words:
            w['speaker']='S1'
        return
    features=[]
    for w in words:
        mid=(w['start_ms']+w['end_ms'])*8
        part=pcm[max(0,mid-4800):mid+4800]
        if len(part)<400:
            part=np.pad(part,(0,400-len(part)))
        blocks=np.lib.stride_tricks.sliding_window_view(part,400)[::160]
        p=np.abs(np.fft.rfft(blocks*np.hanning(400),n=512,axis=1))**2
        spec=np.log(np.mean(p[:,1:257].reshape(-1,32,8),axis=(0,2))+1e-8)
        features.append((spec-spec.mean())/max(1e-6,spec.std()))
    x=np.stack(features)
    centers=[x[0]]
    while len(centers)<count:
        distance=np.min([((x-y)**2).sum(axis=1) for y in centers],axis=0)
        if distance.max()<1e-8:
            raise ValueError('Insufficient acoustic variation for requested speakers')
        centers.append(x[int(np.argmax(distance))])
    for _ in range(20):
        ids=np.argmin([((x-y)**2).sum(axis=1) for y in centers],axis=0)
        centers=[x[ids==i].mean(axis=0) if np.any(ids==i) else c for i,c in enumerate(centers)]
    names={}
    for w,i in zip(words,ids):
        w['speaker']=names.setdefault(int(i),f'S{len(names)+1}')


def _transcribe(path,data):
    if 'words' in data:
        if 'model' in data or 'speakers' in data:
            raise ValueError('Supplied words already specify speaker labels and timing')
        return dict(model='supplied',words=_validate_words(data['words']),source_sha256=trust.content(path))
    model=data.get('model','pocketsphinx')
    pcm=_pcm(path,16000,1)[:,0]
    words=[]
    try:
        if model=='pocketsphinx':
            from pocketsphinx import Decoder, get_model_path
            d=Decoder(samprate=16000,loglevel='ERROR')
            d.start_utt()
            d.process_raw(np.rint(np.clip(pcm,-1,1)*32767).astype('<i2').tobytes(),False,True)
            d.end_utt()
            model_hash=trust.content(Path(get_model_path())/'en-us')
            for w in d.seg() or []:
                if w.word.startswith(('<','[')):
                    continue
                words.append(dict(word=re.sub(r'\(\d+\)$','',w.word),start_ms=w.start_frame*10,
                                  end_ms=min((w.end_frame+1)*10,math.ceil(len(pcm)/16))))
        elif model=='whisper':
            folder=Path(os.environ.get('CUTFORGE_WHISPER_DIR',''))
            if not folder.is_absolute() or not all((folder/k).is_file() for k in ('model.bin','tokenizer.json')):
                raise trust.Failure('MODEL_UNAVAILABLE','transcribe',
                                    'Set CUTFORGE_WHISPER_DIR to a local model including tokenizer.json')
            from faster_whisper import WhisperModel
            decoder=WhisperModel(str(folder),device='cpu',compute_type='float32',cpu_threads=1,
                                 num_workers=1,local_files_only=True)
            segments,_=decoder.transcribe(pcm,temperature=0,word_timestamps=True,beam_size=1)
            model_hash=trust.content(folder)
            for segment in segments:
                for w in segment.words:
                    a=round(w.start*1000)
                    words.append(dict(word=w.word.strip(),start_ms=a,end_ms=max(a+1,round(w.end*1000))))
        else:
            raise trust.Failure('MODEL_UNAVAILABLE','transcribe','Use pocketsphinx or locally installed whisper')
    except ImportError as e:
        raise trust.Failure('MODEL_UNAVAILABLE','transcribe',str(e)) from e
    count=data.get('speakers',1)
    _label(words,pcm,count)
    delay=round(audio._stream_offset(path)*1000/48000)
    for w in words:
        w['start_ms']=max(0,w['start_ms']+delay)
        w['end_ms']+=delay
    words=[w for w in words if w['end_ms']>w['start_ms']]
    return dict(model=model,source_sha256=trust.content(path),model_sha256=model_hash,words=_validate_words(words),
                speakers=count,labels='single speaker assumed' if count==1 else 'anonymous spectral clusters',
                warnings=['Review word timings, text and anonymous speaker assignments before delivery'])


def _stamp(ms):
    s,ms=divmod(ms,1000)
    m,s=divmod(s,60)
    h,m=divmod(m,60)
    return f'{h:02}:{m:02}:{s:02},{ms:03}'


def _caption_options(size,y):
    if type(size)!=int or not 1<=size<=1500 or type(y) not in (float,int) or not 0<=y<=1:
        raise ValueError('Invalid subtitle size or vertical position')


def _subtitles(root,plan,data):
    from .commands import _path,_write
    words=_validate_words(data['words'])
    if not words:
        raise ValueError('No timed words available')
    fps=Fraction(str(plan['fps']))
    size=data.get('size',max(8,round(plan['height']*.055)))
    y=data.get('y',.86)
    _caption_options(size,y)
    limit=min(42,max(6,math.floor(.85*plan['width']/size)))
    groups=[]
    for w in words:
        a,b=w['start_ms'],w['end_ms']
        if b>math.ceil(plan['frames']*1000/fps):
            raise ValueError('Subtitles exceed timeline duration')
        if (groups and groups[-1]['speaker']==w['speaker'] and a-groups[-1]['end_ms']<600
            and b-groups[-1]['start_ms']<=4500 and len(groups[-1]['text'])+1+len(w['word'])<=limit):
            groups[-1]['text']+=' '+w['word']
            groups[-1]['end_ms']=max(groups[-1]['end_ms'],b)
        else:
            groups.append(dict(start_ms=a,end_ms=b,speaker=w['speaker'],text=w['speaker']+': '+w['word']))
    entries=[]
    edits=[]
    known={c['id'] for k in ('layers','audio') for c in plan.get(k,[])}
    for i,g in enumerate(groups,1):
        a,b,text=g['start_ms'],g['end_ms'],g['text']
        entries.append(f'{i}\n{_stamp(a)} --> {_stamp(b)}\n{text}\n\n')
        start=math.floor(a*fps/1000)
        end=min(plan['frames'],math.ceil(b*fps/1000))
        if i<len(groups):
            end=min(end,max(start+1,math.floor(groups[i]['start_ms']*fps/1000)))
        if not start<end:
            raise ValueError('Subtitle has no visible frame')
        uid=f'caption-{i}'
        while uid in known:
            uid+='_'
        known.add(uid)
        clip=dict(id=uid,text=text,size=size,start=start,duration=end-start,x=.5,y=y)
        edits.append(dict(op='add',track='layers',clip=clip))
    srt=''.join(entries)
    if 'out' in data:
        target=_path(root,data['out'],{'.srt'},new=True)
        _write(target,srt.encode('utf-8'))
    result=dict(cues=groups,srt=srt,operations=edits,out=data.get('out'),words=words)
    return _remember(plan,result,dict(command='subtitles',words=words,size=size,y=y))


def _crop_options(w,h,smooth):
    if (any(type(k)!=int or k%2 or not 2<=k<=8192 for k in (w,h)) or w*h>35389440
            or type(smooth)!=int or not 0<=smooth<=120):
        raise ValueError('Use even dimensions within 8K and smoothing from 0 to 120')


def _reframe(path,clip,plan,data):
    from .engine import _time
    w,h=data['width'],data['height']
    smooth=data.get('smoothing',4)
    _crop_options(w,h,smooth)
    if clip.get('hold',clip.get('offset',0))<0:
        raise ValueError('Rebase a negative clip offset before writing keyframes')
    if clip.get('rotation',0)!=0:
        raise ValueError('Bake rotation before reframing')
    fps=Fraction(str(plan['fps']))
    reader=Source(path,fps)
    points=[]
    prev=None
    try:
        sw,sh=reader.width,reader.height
        factor=min(1,256/max(sw,sh))
        size=(max(1,round(sw*factor)),max(1,round(sh*factor)))
        for i in range(1 if 'hold' in clip else clip['duration']):
            idx=_time(clip,i,reader.fps/fps) if reader.frames is not None else 0
            small=cv2.resize(reader.get(idx)[...,:3],size,interpolation=cv2.INTER_AREA)
            gray=cv2.cvtColor(small,cv2.COLOR_RGB2GRAY)
            edges=cv2.magnitude(cv2.Sobel(gray,cv2.CV_32F,1,0),cv2.Sobel(gray,cv2.CV_32F,0,1))
            salience=edges+np.abs(gray-np.median(gray))
            if prev is not None:
                salience+=2*np.abs(gray-prev)
            prev=gray
            m=cv2.moments(salience)
            points.append([((m[k]/m['m00']+.5)/d if m['m00']>1e-6 else .5)
                           for k,d in zip(('m10','m01'),size)])
    finally:
        reader.close()
    scale=max(w/sw,h/sh)
    keys={'x':[],'y':[],'fit':'cover','scale':1}
    for i in range(len(points)):
        center=np.mean(points[max(0,i-smooth):i+smooth+1],axis=0)
        for j,(name,ratio) in enumerate((('x',sw*scale/w),('y',sh*scale/h))):
            pos=np.clip(.5+(.5-center[j])*ratio,1-ratio*.5,ratio*.5)
            keys[name].append([clip.get('hold',i+clip.get('offset',0)),float(pos)])
    result=dict(method='gradient, contrast and motion centroid',centers=points,
                operations=[dict(op='configure',values=dict(width=w,height=h)),
                            dict(op='set',id=clip['id'],values=keys)])
    return _remember(plan,result,dict(command='reframe',id=clip['id'],width=w,height=h,
                                      smoothing=smooth,source_sha256=trust.content(path)))


def dispatch(root,data):
    from .commands import _path,_read
    cmd=data['command']
    if cmd=='transcribe':
        return _transcribe(_path(root,data['path'],media.AUDIO|media.VIDEO),data)
    project=_path(root,data['project'],{'.json'})
    p=timecode.normalize(_read(project),root=project.parent)
    if cmd=='subtitles':
        return _subtitles(root,p,data)
    track='audio' if cmd=='isolate' else 'layers'
    clip=next((c for c in p.get(track,[]) if c['id']==data['id']),None)
    if not clip or 'source' not in clip:
        raise trust.Failure('UNKNOWN_CLIP',cmd,'Expected a top-level media clip',clip=data['id'])
    path=media.local(project.parent,p['assets'][clip['source']])
    if cmd=='reframe':
        return _reframe(path,clip,p,data)
    if p.get('proxy_mode'):
        raise trust.Failure('ORIGINAL_REQUIRED',cmd,'Disable proxies before neural processing')
    out=_path(root,data['out'],{'.wav'} if cmd=='isolate' else None,new=True)
    if not out.is_relative_to(project.parent) or out.is_relative_to(path):
        raise ValueError('Choose a new output inside the project and outside the source')
    from .assist_models import generate
    result=generate(path,out,p,data)
    key=cmd+'_'+result['sha256'][:16]
    while key in p['assets']:
        key+='_'
    assets={**p['assets'],key:out.relative_to(project.parent).as_posix()}
    result.update(out=data['out'],operations=[
        dict(op='configure',values=dict(assets=assets)),
        dict(op='set',id=clip['id'],values=dict(source=key))])
    settings={k:result[k] for k in ('out','model','model_sha256','source_sha256','sha256','seed') if k in result}
    return _remember(p,result,dict(command=cmd,id=clip['id'],**settings))
