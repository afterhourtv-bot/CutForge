"""Author a single-window ST 2094-40 application 4, version 1 metadata track.

Values are supplied by the colorist. The engine neither estimates metadata nor
certifies a display. HEVC prefix SEI is inserted in each sample without
transcoding pictures, touching audio packets or changing the presentation clock.
"""
from array import array
from bisect import bisect_left
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
import struct
import subprocess
import tempfile

from . import media
from .trust import Failure

PERCENTAGES = [1,5,10,25,50,75,90,95,99]


def _require(ok, message):
    if not ok:
        raise Failure('HDR_METADATA_ERROR','hdr10plus',message)


def validate(scenes, frames):
    _require(isinstance(scenes,list) and scenes,'Expected HDR10+ scene metadata')
    cursor = 0
    for i,scene in enumerate(scenes):
        label = f'HDR10+ scene {i}'
        _require(isinstance(scene,dict) and set(scene)=={
            'start','duration','maxscl','average_maxrgb','percentiles'},label+' fields')
        _require(type(scene['start']) is int and cursor==scene['start'] and
                 type(scene['duration']) is int and scene['duration']>0,label+' gap, overlap or duration')
        cursor += scene['duration']
        maxima, dist = scene['maxscl'], scene['percentiles']
        _require(isinstance(maxima,list) and len(maxima)==3 and isinstance(dist,list) and
                 len(dist)==9 and all(type(v) is int and 0<=v<=100000 for v in
                                     maxima+dist+[scene['average_maxrgb']]),label+' invalid values')
        samples = [dist[0],*dist[3:]]
        _require(dist[1:3]==[0,255] and samples==sorted(samples) and
                 max(samples[-1],scene['average_maxrgb'])<=max(maxima),
                 label+' invalid percentiles or MaxSCL')
    _require(cursor==frames,'HDR10+ scenes must cover every frame exactly once')


def _prefix(scene):
    # Registered ITU-T T.35 country/provider/oriented code and application ID.
    # No display-specific tone or saturation curve; no peak luminance grids.
    fields = [(1,8),(1,2),(0,27),(0,1)]
    fields.extend((n,17) for n in [*scene['maxscl'],scene['average_maxrgb']])
    fields.append((9,4))
    for p, value in zip(PERCENTAGES, scene['percentiles']):
        fields.extend([(p,7),(value,17)])
    fields.extend([(0,10),(0,1),(0,1),(0,1)])
    bits = ''.join(f'{n:0{width}b}' for n,width in fields)
    bits += '0'*(-len(bits)%8)
    payload = bytes.fromhex('b5003c000104')+int(bits,2).to_bytes(len(bits)//8,'big')
    nal = bytearray([39<<1,1])
    for b in bytes([4,len(payload)]) + payload + b'\x80':
        if b<4 and nal[-2:]==b'\0\0':
            nal.append(3)
        nal.append(b)
    return struct.pack('>I',len(nal))+nal


def _rows(path, section, entries):
    # Compact output retains repeated fields (three MaxSCL, nine percentiles).
    cmd=[media.ffprobe(),'-v','error','-protocol_whitelist','file','-format_whitelist',media._FORMATS,
         '-select_streams','v:0','-show_entries',entries,'-of','compact',str(path)]
    with tempfile.TemporaryFile() as log, subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=log) as proc:
        try:
            for line in proc.stdout:
                fields = line.decode(errors='replace').rstrip().split('|')
                if fields[0]!=section:
                    continue
                row=defaultdict(list)
                for field in fields[1:]:
                    key,sep,value=field.partition('=')
                    if sep:
                        row[key.split(':')[-1]].append(value)
                yield row
            _require(not proc.wait() and not log.tell(),'Unable to inspect output packets or pictures')
        finally:
            if proc.poll() is None:
                proc.kill()


def verify(path, scenes):
    frame=index=0
    for frame,row in enumerate(_rows(path,'frame','frame=pts:frame_side_data'),1):
        while index<len(scenes) and frame>scenes[index]['start']+scenes[index]['duration']:
            index+=1
        _require(index<len(scenes),'Unexpected HDR10+ frame')
        scene=scenes[index]
        def levels(field):
            return [Fraction(value)*100000 for value in row[field]]
        _require(any('2094-40' in t for t in row['side_data_type']) and
                 row['application version']==['1'] and row['num_windows']==['1'] and
                 levels('targeted_system_display_maximum_luminance')==[0] and
                 levels('fraction_bright_pixels')==[0] and
                 levels('maxscl')==scene['maxscl'] and levels('average_maxrgb')==[scene['average_maxrgb']] and
                 list(map(int,row['distribution_maxrgb_percentage']))==PERCENTAGES and
                 levels('distribution_maxrgb_percentile')==scene['percentiles'],
                 f'Decoded HDR10+ mismatch at frame {frame-1}')
    total=sum(s['duration'] for s in scenes)
    _require(frame==total,'HDR10+ frame count mismatch')
    return dict(verified=True,frames=total,scenes=scenes,application_version=1,windows=1,
                units='tenths of a nit except reserved slots 5 and 10',percentages=PERCENTAGES)


def _boxes(data,start,end):
    while start+8<=end:
        size,tag=struct.unpack_from('>I4s',data,start)
        _require(8<=size<=end-start,'Unsupported or truncated movie box')
        yield tag,start,start+size
        start+=size


def _one(data,box,tag,skip=0):
    matches=[x for x in _boxes(data,box[1]+8+skip,box[2]) if x[0]==tag]
    _require(len(matches)==1,f'Expected one {tag!r} box')
    return matches[0]


def _increment(data,pos,n,fmt='>I'):
    old=struct.unpack_from(fmt,data,pos)[0]
    struct.pack_into(fmt,data,pos,old+n)


def _copy(src,dst,size):
    while size:
        buf=src.read(min(size,1024*1024))
        _require(bool(buf),'Short read in encoded output')
        dst.write(buf)
        size-=len(buf)


def attach(path, *, scenes=None, boxes=b''):
    """Only edit fresh, unfragmented FFmpeg staging files with trailing moov."""
    path=Path(path)
    length=path.stat().st_size
    moov=mdat=None
    with path.open('rb') as src:
        while src.tell()<length:
            pos=src.tell()
            size,tag=struct.unpack('>I4s',src.read(8))
            wide=size==1
            if wide:
                size=struct.unpack('>Q',src.read(8))[0]
            _require(8<=size<=length-pos,'Invalid movie atom')
            if tag==b'moov':
                _require(not wide and pos+size==length and size<=512*1024*1024,'Expected trailing movie index')
                moov=pos
            if tag==b'mdat':
                _require(mdat is None,'Fragmented output')
                mdat=(pos,size,wide)
            src.seek(pos+size)
        _require(moov is not None and mdat is not None,'Missing movie index or payload')
        src.seek(moov)
        index=bytearray(src.read())
    root=(b'moov',0,len(index))
    offset_tables=[]
    video=None
    for track in _boxes(index,8,len(index)):
        if track[0]!=b'trak':
            continue
        mdia=_one(index,track,b'mdia')
        handler=_one(index,mdia,b'hdlr')[1]+16
        minf=_one(index,mdia,b'minf')
        table=_one(index,minf,b'stbl')
        offset_tables.extend(b for b in _boxes(index,table[1]+8,table[2]) if b[0] in (b'stco',b'co64'))
        if index[handler:handler+4]==b'vide':
            _require(video is None,'Multiple video tracks')
            video=[root,track,mdia,minf,table]
    _require(video is not None,'Missing movie video track')
    stbl=video[-1]
    if boxes:
        desc=_one(index,stbl,b'stsd')
        entry=next(_boxes(index,desc[1]+16,desc[2]))
        point=_one(index,entry,b'colr',78)[1]
        for _,offset,_ in [*video,desc,entry]:
            _increment(index,offset,len(boxes))
        index[point:point]=boxes
        with path.open('r+b') as dst:
            dst.seek(moov)
            dst.write(index)
        return

    stsz=_one(index,stbl,b'stsz')[1]
    fixed,count=struct.unpack_from('>II',index,stsz+12)
    _require(count and not fixed,'Expected variable-size video packets')
    validate(scenes,count)
    # The encoder disables B frames. Check packet presentation order before
    # mapping scene indexes. Every track's chunk offsets share a byte clock.
    positions=array('Q')
    shifts=array('Q',[0])
    prefixes=[_prefix(scene) for scene in scenes]
    which=array('I')
    last_pts=None
    i=0
    for n,row in enumerate(_rows(path,'packet','packet=pos,size,pts')):
        offset,size,pts=[int(row[k][0]) for k in ('pos','size','pts')]
        _require(n<count and (last_pts is None or pts>last_pts) and
                 (not positions or positions[-1]<offset) and mdat[0]<offset<moov and
                 struct.unpack_from('>I',index,stsz+20+n*4)[0]==size,'Unexpected sample table')
        last_pts=pts
        if n>=scenes[i]['start']+scenes[i]['duration']:
            i+=1
        which.append(i)
        positions.append(offset)
        shifts.append(shifts[-1]+len(prefixes[i]))
        _increment(index,stsz+20+n*4,len(prefixes[i]))
    _require(count==len(positions),'Missing encoded packets')
    for kind,at,end in offset_tables:
        fmt,step=('>I',4) if kind==b'stco' else ('>Q',8)
        for p in range(at+16,end,step):
            offset=struct.unpack_from(fmt,index,p)[0]
            _increment(index,p,shifts[bisect_left(positions,offset)],fmt)
    pos,size,wide=mdat
    with path.open('rb') as src, tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as dst:
        _copy(src,dst,pos)
        dst.write(struct.pack('>I4sQ',1,b'mdat',size+shifts[-1]) if wide else
                  struct.pack('>I4s',size+shifts[-1],b'mdat'))
        src.seek(pos+(16 if wide else 8))
        for offset,i in zip(positions,which):
            _copy(src,dst,offset-src.tell())
            dst.write(prefixes[i])
        _copy(src,dst,moov-src.tell())
        dst.write(index)
    Path(dst.name).replace(path)
