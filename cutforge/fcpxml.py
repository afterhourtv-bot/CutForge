"""FCPXML picture and sound conform. No media, DTD, or URL is dereferenced."""
from fractions import Fraction
from math import ceil
from pathlib import Path, PureWindowsPath
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from . import audio, timecode
from .trust import Failure

_STORY = {'asset-clip', 'video', 'audio', 'clip', 'gap', 'spine'}
_TIMING = {'name', 'start', 'duration', 'offset', 'lane', 'enabled', 'ref', 'srcEnable'}


def _invalid(message):
    return Failure('INVALID_FCPXML', 'import', message)


def _sec(text):
    if not isinstance(text,str) or not re.fullmatch(r'-?\d{1,20}(?:/\d{1,12}|\.\d{1,12})?s',text):
        raise _invalid(f'Invalid FCPXML time {text!r}')
    try:
        return Fraction(text[:-1])
    except ZeroDivisionError as exc:
        raise _invalid('Zero time denominator') from exc


def _format_rate(fmt):
    if fmt is None or 'frameDuration' not in fmt.attrib:
        return None
    step = _sec(fmt.get('frameDuration'))
    if step <= 0:
        raise _invalid('Expected positive frameDuration')
    return 1/step


def _relative(name):
    if (not isinstance(name,str) or not name.strip() or '\0' in name or '\\' in name
            or ':' in name or Path(name).is_absolute() or PureWindowsPath(name).drive
            or any(not s or s.startswith('.') for s in name.split('/'))):
        raise _invalid('Supply a visible, project-relative relink path')
    return name


def _document(path):
    with Path(path).open('rb') as handle:
        raw = handle.read(32*1024*1024+1)
    if len(raw) > 32*1024*1024:
        raise _invalid('XML exceeds 32 MiB')
    try:
        text = raw.decode('utf-8-sig')
        # Permit the standard empty declaration only, without any entity subset.
        text = re.sub(r'<!DOCTYPE\s+fcpxml\s*>','',text,count=1)
        if re.search(r'<!\s*(?:DOCTYPE|ENTITY)',text,re.I) or '\0' in text:
            raise _invalid('External DTDs and entity declarations are forbidden')
        doc = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise _invalid(f'Malformed UTF-8 XML: {exc}') from exc
    if doc.tag != 'fcpxml':
        raise _invalid('Expected fcpxml root')
    return doc


def load(path: Path, *, rate=None, relink=None):
    doc = _document(path)
    if relink is None:
        relink = {}
    if not isinstance(relink,dict):
        raise _invalid('Expected relink mapping')
    for value in relink.values():
        _relative(value)
    losses = []
    addresses = {doc:'/fcpxml'}
    for node in doc.iter():
        if addresses[node].count('/') > 64 or len(addresses) > 150000:
            raise _invalid('XML nesting or item count exceeds import limit')
        for i, child in enumerate(node):
            addresses[child] = f'{addresses[node]}/{child.tag}[{i+1}]'

    def lose(node, feature, reason, **fields):
        losses.append(dict(location=addresses[node],feature=feature,reason=reason,**fields))

    def drop(subtree, reason='Element not represented in the edit plan'):
        for element in subtree.iter():
            lose(element,element.tag,reason,attributes=dict(element.attrib))

    def attributes(node, accepted):
        for key in sorted(node.attrib.keys()-accepted):
            lose(node,'@'+key,'Attribute not represented',value=node.get(key))

    def rounded(value, node, feature):
        index = round(value)
        if value != index:
            lose(node,feature,'Rounded to nearest edit unit',original=str(value),result=index)
        return index

    resources = {}
    for entry in doc.findall('./resources/*'):
        key = entry.get('id')
        if key in resources or not key:
            raise _invalid('Resource IDs must be present and unique')
        resources[key] = entry

    projects = doc.findall('.//project/sequence')
    if not projects:
        projects = doc.findall('./sequence')
    if not projects:
        raise _invalid('No project sequence')
    seq = projects[0]
    spine = seq.find('spine')
    if spine is None:
        raise _invalid('Sequence has no spine')
    def wrappers(node):
        attributes(node, {'version'} if node is doc else set())
        for child in node:
            if child.tag in ('resources', 'sequence'):
                continue
            if child.tag in ('library', 'event', 'project'):
                wrappers(child)
            else:
                drop(child,'Catalog item outside the project sequence')
    wrappers(doc)
    attributes(spine,set())
    for other in projects[1:]:
        drop(other,'Only the first project is imported')
    for child in seq:
        if child is not spine:
            drop(child)
    attributes(seq,{'duration','format','tcStart','tcFormat'})
    fmt = resources.get(seq.get('format'))
    native = _format_rate(fmt)
    fps = Fraction(str(rate)) if rate is not None else native
    if fps is None or not 1 <= fps <= 240:
        raise _invalid('Expected sequence frameDuration or a valid rate override')
    if native != fps:
        lose(seq,'frameDuration','Timeline rate supplied externally',original=str(native),result=str(fps))
    if fmt is None or not all(k in fmt.attrib for k in ('width','height')):
        lose(seq,'format','Unspecified raster, using 1920 × 1080')
        w,h = 1920,1080
    else:
        w,h = int(fmt.get('width')),int(fmt.get('height'))
    if min(w,h)<2 or w%2 or h%2 or max(w,h)>8192 or w*h>35389440:
        raise _invalid('Unsupported sequence raster')
    origin = _sec(seq.get('tcStart','0s'))
    duration = _sec(seq.get('duration','0s'))
    plan = dict(version=1,width=w,height=h,fps=str(fps),assets={},layers=[],audio=[])
    if 'tcStart' in seq.attrib or 'tcFormat' in seq.attrib:
        try:
            plan['timecode'] = timecode.format_tc(rounded(origin*fps,seq,'tcStart'),fps,
                                                  seq.get('tcFormat')=='DF')
        except ValueError as exc:
            lose(seq,'tcStart',str(exc))
    # Some interchange writers use sequence-relative offsets even with tcStart.
    base = origin
    if len(spine) and origin and spine[0].get('offset')=='0s':
        base=Fraction(0)
        lose(seq,'offset','First item starts at zero, interpreted as sequence-relative')

    def bind(key, asset):
        if key in plan['assets']:
            return
        representations = asset.findall('media-rep')
        rep = next((x for x in representations if x.get('kind')=='original-media'),
                   representations[0] if representations else None)
        url = rep.get('src','') if rep is not None else asset.get('src','')
        name = unquote(urlsplit(url).path).replace('\\','/').split('/')[-1]
        target = relink.get(key,relink.get(name,name))
        if not target:
            target = key+'.mov'
            lose(asset,'src','No source URI, explicit relink required',placeholder=target)
        target = _relative(target)
        if url and url != target:
            lose(asset,'src','Media reference replaced with project-relative path',asset=key,path=target)
        if target in plan['assets'].values():
            lose(asset,'src','More than one asset references this local filename',path=target)
        plan['assets'][key] = target
        attributes(asset,{'id','src','start','format','hasVideo','hasAudio','name','duration'})
        for child in asset:
            if child is not rep:
                drop(child)
            else:
                attributes(child,{'kind','src'})
                for item in child:
                    drop(item)

    picture = []
    limit = duration if duration > 0 else Fraction(10_000_000,1)/fps
    serial = 0
    def walk(parent, anchor, local, lo, hi, lane, depth=0, owner=None):
        nonlocal serial
        if depth > 12:
            raise _invalid('Story nesting exceeds limit')
        cursor = local
        furthest = lo
        for item in parent:
            tag = item.tag
            if tag == 'marker' and owner is not None:
                position = rounded((_sec(item.get('start','0s'))-local)*fps,item,'marker.start')
                n = rounded(_sec(item.get('duration','0s'))*fps,item,'marker.duration')
                if not 0 <= position < owner['duration'] or n<0 or position+n>owner['duration']:
                    lose(item,'marker','Marker outside visible picture')
                    continue
                marker = {'xmpDM:startTime':position,'xmpDM:duration':n,
                          'xmpDM:name':item.get('value',''),'xmpDM:comment':item.get('note','')}
                owner.setdefault('xmp',{}).setdefault('xmpDM:markers',[]).append(marker)
                attributes(item,{'start','duration','value','note'})
                for child in item:
                    drop(child)
                continue
            if tag == 'adjust-conform' and owner is not None and item.get('type') in ('fit','fill','none'):
                owner['fit'] = {'fit':'contain','fill':'cover','none':'native'}[item.get('type')]
                attributes(item,{'type'})
                for child in item:
                    drop(child)
                continue
            offset = _sec(item.get('offset')) if 'offset' in item.attrib else cursor
            start = _sec(item.get('start','0s'))
            length = _sec(item.get('duration','0s'))
            if tag not in _STORY:
                drop(item)
                if parent.tag=='spine' and length and tag!='transition':
                    cursor = offset+length
                    furthest = max(furthest,anchor+cursor-local)
                continue
            if parent.tag=='spine':
                cursor = offset+length
            position = anchor+offset-local
            if tag=='spine' and not length:
                length = hi-position
            if length<=0:
                drop(item,'Missing or non-positive clip duration')
                continue
            a,b = max(position,lo), min(position+length,hi)
            furthest = max(furthest,b)
            if item.get('enabled')=='0' or a>=b:
                drop(item,'Disabled or outside visible timeline')
                continue
            attributes(item,_TIMING)
            order = lane + int(item.get('lane','0'))
            if item.get('lane') is not None:
                lose(item,'lane','Lane flattened into ordered picture layers or stereo mix',lane=order)
            layer = None
            if tag in ('asset-clip','video','audio'):
                key = item.get('ref')
                asset = resources.get(key)
                if asset is None or asset.tag!='asset':
                    drop(item,'Unresolved asset ID')
                    continue
                bind(key,asset)
                enabled = item.get('srcEnable','all')
                video = tag!='audio' and enabled!='audio' and asset.get('hasVideo','1')!='0'
                sound = tag!='video' and enabled!='video' and (tag=='audio' or asset.get('hasAudio')=='1')
                if enabled not in ('all','audio','video'):
                    lose(item,'srcEnable','Unknown component selection',value=enabled)
                if not video and not sound:
                    lose(item,'srcEnable','No active picture or sound component')
                first = start - _sec(asset.get('start','0s')) + a-position
                if first < 0:
                    raise _invalid(f'Negative source in at {addresses[item]}')
                serial += 1
                if asset.get('duration') and first + b-a > _sec(asset.get('duration')):
                    lose(item,'sourceRange','Edit exceeds declared asset duration',source=key)
                if video:
                    at = rounded(a*fps,item,'offset')
                    end = rounded(b*fps,item,'end')
                    source_rate = _format_rate(resources.get(asset.get('format'))) or native or fps
                    source_in = rounded(first*source_rate,item,'start')
                    if end > at:
                        layer = dict(id=f'v{serial}',source=key,start=at,duration=end-at,fit='contain',
                                     **{'in':source_in})
                        if item.get('name') or asset.get('name'):
                            layer['xmp'] = {'xmpDM:shotName':item.get('name') or asset.get('name')}
                        picture.append((order,layer))
                    else:
                        lose(item,'duration','Picture shorter than one edit frame')
                if sound:
                    at, end = int(a*fps), min(round(hi*fps),ceil(b*fps))
                    source_in = int(first*fps)
                    if end>at:
                        track = dict(id=f'a{serial}',source=key,start=at,duration=end-at,**{'in':source_in})
                        for name, seconds, edge in [('start_samples',a,at),('end_samples',b,end),
                                                   ('in_samples',first,source_in)]:
                            delta = rounded(seconds*48000,item,name)-audio._at(edge,fps)
                            if delta:
                                track[name] = delta
                        plan['audio'].append(track)
                    else:
                        lose(item,'duration','Sound outside edit frame bounds')
            elif tag in ('clip','spine'):
                lose(item,tag,'Nested container flattened into timeline')
            if tag=='gap' and item.get('name'):
                lose(item,'name','Gap represented by empty timeline space')
            walk(item,position,start,a,b,order,depth+1,layer)
            if layer and 'xmpDM:markers' in layer.get('xmp',{}):
                layer['xmp']['xmpDM:markers'].sort(key=lambda x:x['xmpDM:startTime'])
        return furthest

    tail = walk(spine,Fraction(0),base,Fraction(0),limit,0)
    plan['frames'] = rounded((duration or tail)*fps,seq,'duration')
    if not 1<=plan['frames']<=10_000_000:
        raise _invalid('Empty or unsupported sequence duration')
    plan['layers'] = [layer for _,layer in sorted(picture,key=lambda x:x[0])]
    for key, entry in resources.items():
        if entry.tag=='format':
            attributes(entry,{'id','width','height','frameDuration','name'})
            for child in entry:
                drop(child)
        elif key not in plan['assets']:
            drop(entry,'Unreferenced or unsupported resource')
    return plan, losses
