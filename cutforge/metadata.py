"""XMP Dynamic Media metadata for shot-local markers on the edit clock."""
from fractions import Fraction
from . import timecode

NAMESPACE='http://ns.adobe.com/xmp/1.0/DynamicMedia/'

def format_name(fps,drop):
    fps=Fraction(str(fps))
    rates={Fraction(24000,1001):'23976',Fraction(30000,1001):'2997',Fraction(60000,1001):'5994'}
    base=rates.get(fps,str(fps))
    if base in ('2997','5994'):
        base+='Drop' if drop else 'NonDrop'
    elif drop or base not in ('23976','24','25','30','50','60'):
        raise ValueError('No XMP Dynamic Media timecode for this rate')
    return base+'Timecode'

def check(meta,fps,frames):
    if not isinstance(meta,dict) or set(meta)-{'xmpDM:scene','xmpDM:shotName','xmpDM:startTimecode','xmpDM:markers'}:
        raise ValueError('Unknown XMP shot field')
    for k in ('xmpDM:scene','xmpDM:shotName'):
        if k in meta and not isinstance(meta[k],str):
            raise ValueError(k+' must be text')
    if 'xmpDM:startTimecode' in meta:
        tc=meta['xmpDM:startTimecode']
        if not isinstance(tc,dict) or set(tc)!={'xmpDM:timeFormat','xmpDM:timeValue'}:
            raise ValueError('Expected XMP timeFormat and timeValue')
        value=tc['xmpDM:timeValue']
        timecode.parse(value,fps)
        if format_name(fps,';' in value)!=tc['xmpDM:timeFormat']:
            raise ValueError('XMP format differs from timecode or project rate')
    markers=meta.get('xmpDM:markers',[])
    if not isinstance(markers,list):
        raise ValueError('Expected ordered XMP marker list')
    prev=0
    for marker in markers:
        if not isinstance(marker,dict) or set(marker)-{'xmpDM:startTime','xmpDM:duration','xmpDM:name','xmpDM:comment','xmpDM:type'}:
            raise ValueError('Invalid XMP marker')
        start=marker.get('xmpDM:startTime')
        duration=marker.get('xmpDM:duration',0)
        if type(start)!=int or type(duration)!=int or not prev<=start<frames or duration<0 or start+duration>frames:
            raise ValueError('XMP marker out of order or outside shot')
        prev=start
        for key in ('xmpDM:name','xmpDM:comment','xmpDM:type'):
            if key in marker and not isinstance(marker[key],str):
                raise ValueError('Marker labels must be strings')

def trim(meta,start,length):
    # The source timecode is a property of the original shot and stays fixed.
    if 'xmpDM:markers' not in meta:
        return
    out=[]
    for m in meta['xmpDM:markers']:
        a=m['xmpDM:startTime']
        b=a+max(1,m.get('xmpDM:duration',0))
        lo,hi=max(a,start),min(b,start+length)
        if lo<hi:
            m['xmpDM:startTime']=lo-start
            if m.get('xmpDM:duration'):
                m['xmpDM:duration']=hi-lo
            out.append(m)
    meta['xmpDM:markers']=out
