"""Frame-accurate, file-backed compositor. All source media is read-only."""
from __future__ import annotations
from fractions import Fraction
import os
from pathlib import Path
import subprocess
import tempfile

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import media, metadata, proxies, motion
from .audio import validate_audio, render_audio, measure_audio
from .color import check_nodes, effects, check_mask, mask
from .curves import fields, number, color, control, sample
from .source import Source
from . import timecode, nesting, delivery
from .ocio_engine import Management, GRAPHICS

ANIM = {'x':(-16,16),'y':(-16,16),'scale':(.001,100),'rotation':(-36000,36000),'opacity':(0,1)}
CONTENT = ('source','text','solid','comp','adjustment')
COMMON = 'id track dolby_trims xmp group start duration ease offset hold mask blend effects '+' '.join(ANIM)
SPECIFIC = {'source':'source in speed speed_ramp fit key input_space temporal_nr retime exposure world generated_regions extrapolate', 'text':'text size color font tracking',
            'adjustment':'adjustment', 'comp':'comp', 'solid':'solid width height'}
BLENDS = ('normal','screen','add','multiply','overlay','difference')


def init_project(path,root):
    path = Path(path).resolve()
    rel = path.relative_to(Path(root).resolve()).as_posix()
    src = Source(path, Fraction(24))
    try:
        fps = src.fps
        length = src.frames if src.frames is not None else 72
        p = {'version':1,'width':src.width+(src.width%2),'height':src.height+(src.height%2),
             'frames':length,'fps':str(fps),'assets':{'src':rel},
             'layers':[{'id':'v1','source':'src','start':0,'duration':length}]}
        if path.suffix.lower() in media.VIDEO:
            info = media.probe(path)
            streams = info['streams']
            tags=[st.get('tags',{}) for st in streams]+[info.get('format',{}).get('tags',{})]
            for tag in tags:
                if 'timecode' in tag:
                    try:
                        timecode.parse(tag['timecode'],fps)
                    except ValueError:
                        continue
                    p['timecode']=tag['timecode']
                    break
            if any(s['codec_type']=='audio' for s in streams):
                p['audio'] = [{'id':'a1','source':'src','start':0,'duration':length}]
        return p
    finally:
        src.close()


def _time(c,local,rate):
    return motion.position(c,local,rate)//1


def _text(c, assets):
    ss = 4
    size = c.get('size',48)*ss
    f = assets[c['font']] if 'font' in c else None
    if not f:
        for name in ('/System/Library/Fonts/Avenir Next.ttc',
                     '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf','C:/Windows/Fonts/arial.ttf'):
            if Path(name).is_file():
                f = name
                break
    font = ImageFont.truetype(str(f),size) if f else ImageFont.load_default(size)
    pad = size
    lines = c['text'].split('\n')
    gap = c.get('tracking',0)*ss
    width = max(round(font.getlength(s)) + len(s)*gap for s in lines)+pad*2
    height = int(len(lines)*size*1.4)+pad*2
    if width*height > 120_000_000:
        raise ValueError('Title too large')
    im = Image.new('L',(width,height))
    draw = ImageDraw.Draw(im)
    for i,s in enumerate(lines):
        x,y = pad,pad+int(i*size*1.4)
        ink = 255
        if not gap:
            draw.text((x,y),s,font=font,fill=ink)
        else:
            for char in s:
                draw.text((x,y),char,font=font,fill=ink)
                x += font.getlength(char)+gap
    # Supersample coverage only. Glyph color never passes through a byte buffer.
    bounds=im.getbbox() or (0,0,1,1)
    w,h=[(bounds[i+2]-bounds[i]+ss-1)//ss for i in range(2)]
    x,y=bounds[:2]
    coverage=np.asarray(im.crop((x,y,x+w*ss,y+h*ss)),np.float32)
    rgba=np.empty((h,w,4),np.float32)
    rgba[:,:,:3]=color(c.get('color','#ffffff'))
    rgba[:,:,3]=coverage.reshape(h,ss,w,ss).mean(axis=(1,3))/255
    return rgba


class Timeline:
    def __init__(self, project, root):
        if 'model_pass' in project:
            from .registry import validate as check_model
            check_model(project,Path(root).resolve())
        self.p, self.root = timecode.normalize(project,root=root), Path(root).resolve()
        self.assets, self.sources, self.cached = {},{},{}

    def __enter__(self):
        try:
            self.check()
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        if hasattr(self, "management"):
            self.management.close()
        for source in self.sources.values():
            source.close()

    def __exit__(self,*_):
        self.close()

    def check(self):
        p,self.media_usage=proxies.resolve(self.p,self.root)
        self.p=p
        self.proxy_dimensions={u['resolved_source']:u['original_size'] for u in self.media_usage if u['proxy']}
        fields(p,'version width height fps frames assets background layers effects audio mix color scopes timecode delivery gallery groups tracks markers transitions assist render_queue dovi gamut_goal model_pass','project')
        if 'render_queue' in p:
            from . import jobs
            jobs.resolve(p)
        if 'assist' in p:
            from . import assist
            assist.validate(p['assist'])
        if type(p.get('scopes',False)) is not bool:
            raise ValueError('scopes must be a boolean')
        number(p.get('version'),1,1,'version',True)
        self.w,self.h = [number(p.get(k),2,8192,k,True) for k in ('width','height')]
        if self.w%2 or self.h%2 or self.w*self.h>35_389_440:
            raise ValueError('Expected even dimensions up to 8K DCI')
        try:
            self.fps = Fraction(str(p.get('fps')))
        except (ZeroDivisionError,ValueError):
            raise ValueError('Expected a rational frame rate') from None
        if not 1 <= self.fps <= 240 or max(self.fps.numerator,self.fps.denominator)>2**31-1:
            raise ValueError('Use a rational fps in [1,240], e.g. 30000/1001')
        self.frames = number(p.get('frames'),1,10_000_000,'frames',True)
        self.bg = np.array(color(p.get('background','#000000')),np.float32)
        self.management = Management(p.get('color'))
        self.bg = self.management.input(self.bg,GRAPHICS)
        self.management.output(self.bg)
        if not isinstance(p.get('assets'),dict):
            raise ValueError('assets must be an object')
        for key,name in p['assets'].items():
            path = media.local(self.root,name)
            if not key or (not path.is_dir() and path.suffix.lower() not in
                           media.VIDEO | media.IMAGE | media.EXTRA | media.AUDIO):
                raise ValueError('Unsupported asset '+key)
            self.assets[key] = path
        from . import tracks
        p,self.skipped=tracks.visible(p)
        self.comp_frames={c['id']:c['comp']['frames'] for c in p['layers'] if isinstance(c.get('comp'),dict)}
        p = self.p = nesting.flatten(p,self.assets,self.fps)
        from . import graph
        p=self.p=graph.expand(p,self.assets,self.management)
        check_nodes(p.get('effects',[]),self.assets)
        validate_audio(p.get('audio',[]),self.assets,self.fps,self.frames if p.get('audio') else 1,p.get('mix',{}))
        self.check_layers(p.get('layers'),self.frames,0)
        self.transition_handles=[]
        if p.get('transitions'):
            from . import transitions
            self.transition_handles=transitions.validate(self)
        delivery.validate(self)
        if 'dovi' in p:
            from . import dovi_plan
            dovi_plan.validate(p,self.root)
            dovi_plan.validate_master(p,self.hdr_metadata)

    def check_layers(self,layers,length,depth):
        if depth>8 or not isinstance(layers,list):
            raise ValueError('Expected layer array, nesting up to 8 levels')
        # Each composition owns its IDs. Split pieces can retain the same child IDs.
        ids = set() if depth else {clip['id'] for clip in self.p.get('audio', [])}
        for c in layers:
            if not isinstance(c,dict) or sum(k in c for k in CONTENT)!=1:
                raise ValueError('Each layer needs one source, text, solid or comp')
            kind = next(k for k in CONTENT if k in c)
            fields(c,COMMON+' '+SPECIFIC[kind],'layer')
            uid = c.get('id')
            if not isinstance(uid,str) or not uid.strip() or uid in ids:
                raise ValueError('Expected unique nonempty layer id')
            ids.add(uid)
            start = number(c.get('start',0),0,length-1,'start',True)
            n = number(c.get('duration'),1,length-start,'duration',True)
            if 'dolby_trims' in c:
                from . import trim_review
                if depth or self.p.get('color',{}).get('output')!='pq1000':
                    raise ValueError('Dolby trim notes require a top-level PQ shot')
                trim_review.validate(c['dolby_trims'])
            if 'xmp' in c:
                metadata.check(c['xmp'],self.fps,n)
            for key in ('offset','hold'):
                number(c.get(key,0),-2**31 if kind=='source' else 0,2**31,key,True)
            if c.get('ease','linear') not in ('linear','smooth','hold') or c.get('blend','normal') not in BLENDS:
                raise ValueError('Unknown interpolation or blend')
            for key,limits in ANIM.items():
                if key in c:
                    control(c[key],*limits,key)
            if 'mask' in c:
                check_mask(c['mask'])
            check_nodes(c.get('effects',[]),self.assets)
            if kind=='source':
                if 'input_space' in c and not self.management.active:
                    raise ValueError('input_space requires ACES color management')
                self.management.input(np.zeros(3,np.float32), c.get('input_space'))
                name = c['source']
                if name not in self.assets or c.get('fit','cover') not in ('contain','cover','native'):
                    raise ValueError('Unknown source or fit')
                if name not in self.sources:
                    self.sources[name] = Source(self.assets[name],self.fps)
                src = self.sources[name]
                number(c.get('in',0),0,2**31,'in',True)
                number(c.get('speed',1),-128,128,'speed')
                from . import ramp
                ramp.check(c)
                motion.check(c,src,self.fps)
                from . import synthesis
                if 'generated_regions' in c:synthesis.validate(c['generated_regions'])
                if 'extrapolate' in c and (c['extrapolate'] is not True or c.get('speed')!=0 or c['in']<1 or not src.frames):
                    raise ValueError('Extrapolation needs two observed frames and a fixed source index')
                if 'exposure' in c:
                    from . import continuous
                    continuous.validate(c['exposure'],src)
                    if any(k in c for k in ('retime','temporal_nr','hold','speed','speed_ramp','offset')):
                        raise ValueError('A continuous exposure has its own source clock')
                if src.frames is not None:
                    for t in (0,n-1):
                        idx = _time(c,t,src.fps/self.fps)
                        if not 0<=idx<src.frames:
                            raise ValueError(f'{uid}: source frame {idx} outside 0..{src.frames-1}')
                if 'key' in c:
                    k = c['key']
                    fields(k,'color tolerance softness','chroma key')
                    color(k.get('color','#00ff00'))
                    number(k.get('tolerance',.25),0,2,'tolerance')
                    number(k.get('softness',.15),.001,2,'softness')
            elif kind=='text':
                if not isinstance(c['text'],str) or not 1<=len(c['text'])<=2048:
                    raise ValueError('Expected title text of 1..2048 characters')
                number(c.get('size',48),1,1500,'size',True)
                number(c.get('tracking',0),0,500,'tracking')
                color(c.get('color','#ffffff'))
                if 'font' in c and (c['font'] not in self.assets or
                       self.assets[c['font']].suffix.lower() not in ('.ttf','.otf','.ttc')):
                    raise ValueError('Unknown font')
                self.cached[id(c)] = _text(c,self.assets)
            elif kind=='adjustment':
                if c['adjustment'] is not True or set(c)&{'blend','rotation','scale','x','y'}:
                    raise ValueError('Expected adjustment=true and effects, opacity or mask')
            elif kind=='solid':
                color(c['solid'])
                for k in ('width','height'):
                    number(c.get(k,1),1,8192,k,True)
            else:
                # A parent trim limits visibility, not its children's source ranges.
                self.check_layers(c['comp'],2**31,depth+1)

    def composite(self,layers,t,base):
        # Premultiplied RGBA for warps and Porter-Duff source-over.
        dst = np.zeros((self.h,self.w,4),np.float32)
        if base:
            dst[:,:,:3] = self.bg
            dst[:,:,3] = 1
        for c in layers:
            local = t-c.get('start',0)
            if not 0<=local<c['duration']:
                continue
            tick = c.get('hold',local+c.get('offset',0))
            ease = c.get('ease','linear')
            def v(k,d):
                return sample(c.get(k,d),tick,ease)
            opacity = v('opacity',1)
            if opacity<=0:
                continue
            if 'adjustment' in c:
                amount=opacity
                if 'mask' in c:
                    amount=amount*mask(c['mask'],self.w,self.h,tick,ease)
                alpha=dst[:,:,3:]
                rgb=dst[:,:,:3]/np.maximum(alpha,1e-7)
                adjusted=effects(rgb.copy(),c.get('effects',()),tick,self.assets,ease,
                                 linear=self.management.active,management=self.management)
                dst[:,:,:3]+=(adjusted-rgb)*alpha*amount
                continue
            if '_transition' in c:
                layer=c['_transition']
            elif 'source' in c:
                reader = self.sources[c['source']]
                idx = _time(c,local,reader.fps/self.fps) if reader.frames is not None else 0
                if 'exposure' in c:
                    from .continuous import sample as exposure_sample
                    layer=exposure_sample(reader,c,local,self.fps,self.management)
                elif 'temporal_nr' in c or c.get('retime')=='optical_flow':
                    layer=motion.read(reader,c,local,self.fps)
                else:
                    layer=reader.get(idx)
                from . import synthesis
                if c.get('extrapolate'):layer=synthesis.predict(reader,idx,local,reader.fps/self.fps)
                if 'generated_regions' in c:layer=synthesis.render(layer,c['generated_regions'])
                if 'world' in c:
                    from .world import render as render_world
                    layer=render_world(layer,c['world'])
                size=self.proxy_dimensions.get(c['source'])
                if size:
                    layer=proxies.restore_size(layer,size)
            elif 'text' in c:
                layer = self.cached[id(c)]
            elif 'solid' in c:
                layer = np.empty((c.get('height',self.h),c.get('width',self.w),4),np.float32)
                layer[:] = (*color(c['solid']),1)
            else:
                layer = self.composite(c['comp'],tick,False)
            h,w = layer.shape[:2]
            rgb,alpha = layer[:,:,:3],layer[:,:,3:]
            if 'key' in c:
                k = c['key']
                delta = rgb-np.array(color(k.get('color','#00ff00')),np.float32)
                distance = np.sqrt((delta**2).sum(axis=2,keepdims=True))
                alpha = alpha*((distance-k.get('tolerance',.25))/k.get('softness',.15)).clip(0,1)
            if 'comp' not in c and '_transition' not in c and 'exposure' not in c:
                rgb = self.management.input(rgb,c.get('input_space') if 'source' in c else GRAPHICS)
            rgb = effects(rgb,c.get('effects',()),max(0,tick),self.assets,ease,linear=self.management.active,management=self.management)
            scale = v('scale',1)
            if 'source' in c:
                fit = c.get('fit','cover')
                if fit!='native':
                    scale *= (min if fit=='contain' else max)(self.w/w,self.h/h)
            x,y,rot = v('x',.5),v('y',.5),v('rotation',0)
            src = np.concatenate((rgb*alpha,alpha),axis=2)
            if (w,h,scale,x,y,rot)!=(self.w,self.h,1,.5,.5,0):
                M = cv2.getRotationMatrix2D(((w-1)/2,(h-1)/2),-rot,scale)
                M[:,2] += [x*self.w-w/2,y*self.h-h/2]
                src = cv2.warpAffine(src,M,(self.w,self.h),flags=cv2.INTER_LINEAR)
            if 'mask' in c:
                src *= mask(c['mask'],self.w,self.h,tick,ease)
            if opacity!=1:
                src *= opacity
            blend = c.get('blend','normal')
            a = src[:,:,3:]
            if blend!='normal':
                s = src[:,:,:3]/np.maximum(a,1e-7)
                da = dst[:,:,3:]
                d = dst[:,:,:3]/np.maximum(da,1e-7)
                mixed = {'add':lambda:s+d,'multiply':lambda:s*d,'screen':lambda:1-(1-d)*(1-s),
                         'overlay':lambda:np.where(d<.5,2*s*d,1-2*(1-s)*(1-d)),
                         'difference':lambda:np.abs(s-d)}[blend]()
                src[:,:,:3] = ((1-da)*s+da*mixed)*a
            dst *= 1-a
            dst += src
        if not base:
            dst[:,:,:3] /= np.maximum(dst[:,:,3:],1e-7)
        return dst

    def working(self,t):
        number(t,0,self.frames-1,'at',True)
        layers=self.p['layers']
        if self.transition_handles:
            from . import transitions
            layers=transitions.layers(self,t)
        rgb = self.composite(layers,t,True)[:,:,:3]
        return effects(rgb,self.p.get('effects',()),t,self.assets,linear=self.management.active,management=self.management)

    def get(self,t):
        rgb=self.working(t)
        if 'model_pass' in self.p:
            from .registry import process
            rgb=process(rgb,self.p['model_pass'],self.assets)
        image=self.management.output(rgb)
        if self.p.get('gamut_goal'):
            from .goals import compress
            image=compress(image,self.p['gamut_goal']['margin'],self.management.view in ('pq1000','hlg1000') if self.management.active else False)
        if image.dtype!=np.float32 or not np.isfinite(image).all():
            raise ValueError('Invalid float frame')
        return image


def time_report(project,fps):
    origin=project.get('timecode')
    if not origin:
        return {}
    start=timecode.parse(origin,fps)
    fmt=lambda i:timecode.format_tc(start+i,fps,drop=';' in origin)
    return {'timecode':origin,'last_frame':fmt(project['frames']-1),'out_exclusive':fmt(project['frames'])}


def validate(project,root):
    with Timeline(project,root) as timeline:
        project=timeline.p
        return {**time_report(project,timeline.fps),'fps':str(timeline.fps),'width':timeline.w,'height':timeline.h,'frames':timeline.frames,
                **{k:[{'id':c['id'],'start':c.get('start',0),'duration':c['duration']}
                      for c in project.get(k,[])] for k in ('layers','audio')}}


def frame(project,root,at):
    with Timeline(project,root) as timeline:
        return np.rint(timeline.get(at).clip(0,1)*255).astype('uint8')


def render(project,root,out):
    out = Path(out)
    if out.exists() or out.is_symlink():
        raise ValueError('Expected a new output')
    out.parent.mkdir(parents=True,exist_ok=True)
    master = out.suffix.lower()=='.mov'
    with Timeline(project,root) as tl, tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        project=tl.p
        report = {'transitions':tl.transition_handles,'suppressed_clips':tl.skipped,'media_usage':tl.media_usage,**time_report(project,tl.fps),'frames':tl.frames,'fps':str(tl.fps),'width':tl.w,'height':tl.h}
        if project.get('delivery',{}).get('preset')=='dcp':
            from . import dcp
            stage=Path(scratch)/'sequence'
            stage.mkdir()
            report.update(dcp.export(tl,stage))
            if out.exists() or out.is_symlink():
                raise ValueError('Sequence destination exists')
            stage.rename(out)
            return report
        encoder=delivery.Movie(tl,out)
        movie = Path(scratch)/('render'+out.suffix)
        audio = Path(scratch)/'mix.wav'
        args = [media.ffmpeg(),'-nostdin','-v','error','-xerror','-f','rawvideo','-pix_fmt',encoder.fmt,
                '-s',f'{tl.w}x{tl.h}','-framerate',str(tl.fps),*encoder.tags_args,'-i','pipe:0']
        if project.get('audio'):
            report['mix'] = render_audio(project['audio'],tl.assets,tl.fps,tl.frames,project.get('mix',{}),audio)
            args += ['-i',str(audio),'-map','0:v:0','-map','1:a:0']
            args += ['-c:a','pcm_s24le'] if master else ['-c:a','aac','-b:a','224k']
        args += encoder.args
        if 'timecode' in project:
            args+=['-timecode',project['timecode']]
        with tempfile.TemporaryFile() as log, subprocess.Popen(args+[str(movie)],stdin=subprocess.PIPE,stderr=log) as proc:
            try:
                for t in range(tl.frames):
                    encoder.write(proc.stdin,tl.get(t))
                proc.stdin.close()
            except BrokenPipeError:
                pass
            except BaseException:
                proc.kill()
                raise
            if proc.wait():
                log.seek(0)
                raise ValueError('Encode failed: '+log.read().decode(errors='replace')[-1200:])
        encoder.finalize(movie)
        streams = media.probe(movie,count=True)['streams']
        video = next(s for s in streams if s['codec_type']=='video')
        if 'timecode' in project and not any(s.get('tags',{}).get('timecode')==project['timecode'] for s in streams):
            raise ValueError('Encoded timecode mismatch')
        if (int(video['nb_read_frames'])!=tl.frames or (video['width'],video['height'])!=(tl.w,tl.h)
            or Fraction(video['avg_frame_rate'])!=tl.fps):
            raise ValueError('Encoded picture verification failed')
        if project.get('audio'):
            stream = next((s for s in streams if s['codec_type']=='audio'),None)
            if not stream or abs(float(stream['duration'])-float(tl.frames/tl.fps))>.025:
                raise ValueError('Encoded audio duration mismatch')
            report['audio_check'] = measure_audio(movie,report['mix'])
        report.update(encoder.verify(video))
        if 'dovi' in project:
            from . import dovi
            dovi.deliver(project,root,movie,report)
        report.update(codec=video['codec_name'],pixel_format=video['pix_fmt'],bytes=movie.stat().st_size)
        os.link(movie,out)
        return report
