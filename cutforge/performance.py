"""Align alternate takes to story beats using the native 48 kHz mixer."""
from . import story,audio,media
from .story import keys,require,rat
OP='film_performance'

def post(doc,root,p,t,publishing):
    v=doc.get('settings',{}).get(OP)
    if v is None:return
    keys(v,'beats',OP)
    shots={s['id']:s for s in t['shots']}
    beats=v['beats']
    require(isinstance(beats,dict) and beats and beats.keys()<=shots.keys(),OP,'Expected selected performance moments')
    report={}
    for k,b in beats.items():
        keys(b,'speaker emotion language words breath priority take in repair replace synthetic',OP)
        s=shots[k]
        rate=rat(p['fps'])
        start=audio._at(s['start'],rate)
        end=audio._at(s['start']+s['duration'],rate)
        rank=b['priority']
        require(type(rank) in (float,int) and 0<=rank<=1 and
                all(isinstance(b.get(f),str) and b[f].strip() for f in ['speaker','emotion','language']),OP,'Invalid performance cue')
        cues=[]
        for kind in ('words','breath'):
            last=0
            require(isinstance(b.get(kind,[]),list),OP,'Expected cue arrays')
            for item in b.get(kind,[]):
                keys(item,'at end text' if kind=='words' else 'at end',OP)
                i,j=[round(rat(item[f])*48000) for f in ('at','end')]
                require(last<=i<j<=end-start and (kind=='breath' or
                        isinstance(item.get('text'),str) and item['text'].strip()),OP,'Overlapping or out of range cue')
                last=j
                cues.append(dict(kind=kind,start_sample=start+i,end_sample=end if j==end-start else start+j,text=item.get('text')))
        require(cues and all(type(b.get(f,False)) is bool for f in ['synthetic','repair','replace']),OP,'Declare words or breaths and boolean controls')
        base=next((a for a in p['audio'] if a['id']=='audio_'+k),None)
        take=b.get('take')
        if take is not None:
            require(take in p['assets'] and 'synthetic' in b,OP,'Identify the take and declare its origin')
            if base and b.get('replace'):p['audio'].remove(base)
            elif base:base['gain_db']=base.get('gain_db',0)-round(18*rank,4)
            track=dict(id='dialogue_'+k,source=take,start=s['start'],duration=s['duration'],in_samples=round(48000*rat(b.get('in',0))))
            p['audio'].append(track)
        else:
            require(base is not None and 'in' not in b and 'replace' not in b,OP,'Missing dialogue source')
            track=base
        # A mixer may pad short clips with silence. A cue cannot claim words
        # or breaths in that padding, including a delayed stream's leading gap.
        path=media.local(root,p['assets'][track['source']])
        try:
            lo,hi=audio._available(path)
        except ValueError:
            from .assist import _pcm
            lo=audio._stream_offset(path)
            hi=lo+len(_pcm(path,48000,1))
        offset=track.get('in_samples',0)
        require(offset>=0 and all(lo<=offset+c['start_sample']-start and
                offset+c['end_sample']-start<=hi for c in cues),OP,
                'Cue exceeds available audio samples','PERFORMANCE_RANGE',moment=k,available=[lo,hi])
        track.update(role='dialogue',gain_db=track.get('gain_db',0)-round(12*(1-rank),4))
        if b.get('repair'):track.update(highpass_hz=85)
        if b.get('synthetic'):
            t['synthetic'].append(dict(operation=OP,moment=k,start=s['start'],duration=s['duration'],region='audio',kind='supplied synthetic voice'))
        report[k]=dict(cues=cues,track=track,performance=b,reason='Priority controls dialogue level and attenuation of the original bed')
    t['choices'][OP]=report

story.ACTIONS[OP]=lambda x,d,r:x
story.POST.append(post)
