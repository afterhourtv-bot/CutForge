"""Explicit display encodings, chroma siting, quantization and decoded stream checks."""
import numpy as np

from .scopes import MATRICES
from . import hdr, hdrplus

# Container, decoded codec, profile, FourCC, encoder input
PRESETS = {
    'h264': ('.mp4', 'h264', 'High', 'avc1', 'yuv420p'),
    'prores_422_hq': ('.mov', 'prores', 'HQ', 'apch', 'yuv422p10le'),
    'dnxhr_hqx': ('.mov', 'dnxhd', 'DNXHR HQX', 'AVdh', 'yuv422p10le'),
    'hevc10': ('.mp4', 'hevc', 'Main 10', 'hvc1', 'yuv420p10le'),
}
SDR = ('bt709', 'bt709', 'bt709')
PQ = ('bt2020', 'smpte2084', 'bt2020nc')
HLG = ('bt2020', 'arib-std-b67', 'bt2020nc')


def _hdr_source(tl, name):
    if not isinstance(name,str) or name not in tl.sources or tl.management.active or tl.p.get('effects'):
        raise ValueError('Pass through only an ungraded HDR10 asset with no display conversion')
    allowed={'id','xmp','start','duration','in','offset','source','fit'}
    clips=sorted(tl.p['layers'],key=lambda c:c.get('start',0))
    end=0
    for c in clips:
        if c.get('source')!=name or set(c)-allowed or c.get('start',0)!=end:
            raise ValueError('Static HDR metadata can accompany only contiguous cuts of the selected source')
        end+=c['duration']
    src=tl.sources[name]
    if end!=tl.frames or (src.width,src.height,src.fps)!=(tl.w,tl.h,tl.fps):
        raise ValueError('HDR metadata passthrough requires matching size, rate and full coverage')
    return hdr.source(src)


def _reject_unmanaged(tl,spec):
    if not tl.management.active and 'hdr' not in spec and any(
            src.stream.get('color_transfer') in ('smpte2084','arib-std-b67') or
            src.stream.get('color_primaries')=='bt2020' for src in tl.sources.values()):
        raise ValueError('Wide-gamut source needs an explicit display conversion or HDR10 passthrough')


def validate(tl):
    spec=tl.p.get('delivery',{})
    if not isinstance(spec,dict) or set(spec)-{'preset','hdr','hdr10plus'} or ('delivery' in tl.p and 'preset' not in spec):
        raise ValueError('Expected delivery.preset and optional HDR10 source ID in delivery.hdr')
    name=spec.get('preset')
    view=tl.management.view if tl.management.active else 'rec709'
    if name=='imf':
        from . import imf
        return imf.validate(tl)
    if name=='dcp':
        from . import dcp
        if 'hdr' in spec or 'hdr10plus' in spec:
            raise ValueError('DCP sequence export cannot use HDR10 metadata')
        dcp.validate(tl)
    elif 'delivery' in tl.p:
        _reject_unmanaged(tl,spec)
        if not isinstance(name,str) or name not in PRESETS:
            raise ValueError('Unknown delivery preset')
        if name=='dnxhr_hqx' and (tl.w<256 or tl.h<120):
            raise ValueError('DNxHR requires a raster at least 256 by 120')
        if name=='hevc10' and min(tl.w,tl.h)<16:
            raise ValueError('HEVC requires dimensions of at least 16')
        tl.hdr_metadata=None
        if 'hdr' in spec:
            if name=='h264':
                raise ValueError('HDR requires a 10-bit delivery profile')
            value=spec['hdr']
            tl.hdr_metadata=hdr.author(value,view) if isinstance(value,dict) else _hdr_source(tl,value)
        elif view!='rec709' and not (name!='h264' and view in ('pq1000','hlg1000')):
            raise ValueError('Select a matching output transform and delivery preset')
        if 'hdr10plus' in spec:
            m=tl.hdr_metadata
            if name!='hevc10' or not m or m['color_transfer']!='smpte2084' or not all(hdr.blocks(m)):
                raise ValueError('HDR10+ requires HEVC PQ with explicit mastering and light data')
            hdrplus.validate(spec['hdr10plus'],tl.frames)


def _downsample(plane, half_height, location):
    # Horizontal low-pass at even luma samples for left-sited MPEG chroma.
    # Centered JPEG-style samples use the midpoint of each pair.
    if 'left' in location:
        odd=plane[:,1::2]
        horizontal=.5*plane[:,::2]+.25*odd
        horizontal[:,0]+=.25*plane[:,0]
        horizontal[:,1:]+=.25*odd[:,:-1]
    else:
        horizontal=.5*(plane[:,::2]+plane[:,1::2])
    if not half_height:
        return horizontal
    if location.startswith(('top','bottom')):
        x=horizontal[::-1] if location.startswith('bottom') else horizontal
        v=_downsample(x.T,False,'left').T
        return v[::-1] if location.startswith('bottom') else v
    return .5*(horizontal[::2]+horizontal[1::2])


def pack(rgb, fmt, matrix, location='left'):
    """Return planar Y, Cb, Cr. The first quantizer is at the selected encoder input."""
    if rgb.dtype!=np.float32 or fmt not in ('yuv420p','yuv420p10le','yuv422p10le'):
        raise ValueError('Expected float32 for direct YUV packing')
    kr,kb=MATRICES[matrix]
    wide=matrix=='bt2020' and fmt!='yuv420p'
    def quantize(values):
        if not np.isfinite(values).all():
            raise ValueError('Non-finite HDR signal')
        # Preserve legal excursions up to the reserved 10-bit synchronization words.
        return np.rint(np.clip(values,4,1019) if wide else values).astype(dtype)
    r,g,b=np.moveaxis(rgb if wide else np.clip(rgb,0,1),-1,0)
    y=g+kr*(r-g)+kb*(b-g)
    factor,dtype=(1,'u1') if fmt=='yuv420p' else (4,'<u2')
    yield quantize(y*(219*factor)+16*factor)
    for delta,coeff in ((b,kb),(r,kr)):
        c=_downsample(delta-y,fmt.startswith('yuv420'),location)
        yield quantize(c*(112*factor/(1-coeff))+128*factor)


class Movie:
    def __init__(self,tl,path):
        spec=tl.p.get('delivery',{})
        self.name=spec.get('preset','prores_422_hq' if path.suffix.lower()=='.mov' else 'h264')
        suffix,self.codec,self.profile,self.tag,self.fmt=PRESETS[self.name]
        if suffix!=path.suffix.lower():
            raise ValueError('Expected '+suffix+' for '+self.name)
        view=tl.management.view if tl.management.active else 'rec709'
        if view not in ('rec709','pq1000','hlg1000') or (view!='rec709' and self.name=='h264'):
            raise ValueError('A video file requires a compatible SDR or HDR output transform')
        _reject_unmanaged(tl,spec)
        self.metadata=getattr(tl,'hdr_metadata',None)
        self.scenes=spec.get('hdr10plus')
        self.boxes=b''
        self.location='left'
        self.tags=PQ if view=='pq1000' else HLG if view=='hlg1000' else SDR
        x265='pools=none:frame-threads=1:log-level=error'
        if self.metadata:
            self.tags=PQ if self.metadata['color_transfer']=='smpte2084' else HLG
            if self.name=='hevc10':
                self.location=self.metadata.get('chroma_location','left')
                x265+=':'+hdr.options(self.metadata)
                if self.scenes:
                    x265+=':bframes=0'
            else:
                self.boxes=hdr.mov_boxes(self.metadata)
        elif self.tags!=SDR:
            x265+=':cll=0'
        self.matrix='bt709' if self.tags==SDR else 'bt2020'
        flags='+write_colr' if self.scenes or self.boxes else '+write_colr+faststart'
        self.tags_args=['-color_primaries',self.tags[0],'-color_trc',self.tags[1],'-colorspace',self.tags[2],
                        '-color_range','tv','-chroma_sample_location',self.location]
        self.args={
            'h264':['-c:v','libx264','-profile:v','high','-crf','16','-preset','fast'],
            'prores_422_hq':['-c:v','prores_ks','-profile:v','3'],
            'dnxhr_hqx':['-c:v','dnxhd','-profile:v','dnxhr_hqx'],
            'hevc10':['-c:v','libx265','-profile:v','main10','-crf','14','-tag:v','hvc1','-x265-params',x265],
        }[self.name]+['-pix_fmt',self.fmt,'-threads','2','-movflags',flags]+self.tags_args
        if tl.p.get('gamut_goal') and '-crf' in self.args:
            self.args[self.args.index('-crf')+1]='6'
        self.minimum,self.maximum=np.inf,-np.inf
        self.below=self.above=0

    def write(self,pipe,frame):
        self.minimum=min(self.minimum,float(frame.min()))
        self.maximum=max(self.maximum,float(frame.max()))
        self.below+=int(np.count_nonzero(frame<0))
        self.above+=int(np.count_nonzero(frame>1))
        for plane in pack(frame,self.fmt,self.matrix,self.location):
            pipe.write(plane.tobytes())

    def finalize(self,movie):
        from . import hdrplus
        if getattr(self, 'boxes', None):
            hdrplus.attach(movie, boxes=self.boxes)
        if getattr(self, 'scenes', None):
            hdrplus.attach(movie, scenes=self.scenes)
            self.dynamic_report=hdrplus.verify(movie,self.scenes)

    def verify(self,stream):
        expected=dict(codec_name=self.codec,profile=self.profile,codec_tag_string=self.tag,pix_fmt=self.fmt,
                      color_primaries=self.tags[0],color_transfer=self.tags[1],color_space=self.tags[2])
        # QuickTime nclc cannot signal full vs narrow. ProRes HQ may omit the flag.
        if self.name!='prores_422_hq' or stream.get('color_range') not in (None,'unknown'):
            expected['color_range']='tv'
        if self.name in ('h264','hevc10'):
            expected['chroma_location']=self.location
        for k,value in expected.items():
            if stream.get(k)!=value:
                raise ValueError(f'Encoded {k} mismatch, expected {value}, decoded {stream.get(k)}')
        info={'preset':self.name,'profile':self.profile,'color_tags':list(self.tags),
              'color_range':stream.get('color_range'),'quantization_range':'tv',
              'pre_encode_rgb':{'min':self.minimum,'max':self.maximum,
                                'below':self.below,'above':self.above}}
        if self.metadata is not None:
            info['hdr']=hdr.verify_output(self.metadata,stream,bool(self.scenes))
            if self.scenes:
                info['hdr10plus']=self.dynamic_report
        return info
