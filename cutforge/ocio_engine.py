"""ACES via the official built-in OCIO Studio config. Local F32-only IPC is optional."""
from pathlib import Path
import json
import os
import sys
import subprocess
import numpy as np

CONFIG = 'studio-config-v2.2.0_aces-v1.3_ocio-v2.4'
VIEWS = {
    'rec709': ('Rec.1886 Rec.709 - Display','ACES 1.0 - SDR Video'),
    'srgb': ('sRGB - Display','ACES 1.0 - SDR Video'),
    'p3-dci': ('P3-DCI - Display','ACES 1.0 - SDR Cinema (D60 sim on DCI)'),
    'p3-d65': ('P3-D65 - Display','ACES 1.0 - SDR Cinema'),
    'pq1000': ('Rec.2100-PQ - Display','ACES 1.1 - HDR Video (1000 nits & Rec.2020 lim)'),
    'hlg1000': ('Rec.2100-HLG - Display','ACES 1.1 - HDR Video (1000 nits & Rec.2020 lim)'),
}
CONFIG_2 = 'studio-config-v4.0.0_aces-v2.0_ocio-v2.5'
CONFIGS = {'1.3':CONFIG, '2.0':CONFIG_2}
VIEWS_2 = {
    'rec709': ('Rec.1886 Rec.709 - Display','ACES 2.0 - SDR 100 nits (Rec.709)'),
    'srgb': ('sRGB - Display','ACES 2.0 - SDR 100 nits (Rec.709)'),
    'p3-d65': ('P3-D65 - Display','ACES 2.0 - SDR 100 nits (P3 D65)'),
    'pq1000': ('Rec.2100-PQ - Display','ACES 2.0 - HDR 1000 nits (Rec.2020)'),
    'hlg1000': ('Rec.2100-HLG - Display','ACES 2.0 - HDR 1000 nits (P3 D65)'),
}
GRAPHICS='sRGB Encoded Rec.709 (sRGB)'


class _Studio:
    def __init__(self,version='1.3'):
        import PyOpenColorIO as ocio
        self.ocio = ocio
        self.views = VIEWS_2 if version=='2.0' else VIEWS
        try:
            self.config = ocio.Config.CreateFromBuiltinConfig(CONFIGS[version])
        except Exception as exc:
            raise ValueError(f'OCIO build does not provide {CONFIGS[version]}') from exc
        self.processors = {}

    def process(self, src, dest, array):
        key = (src,dest)
        if key not in self.processors:
            if src not in self.config.getColorSpaceNames() or src=='Raw' or src.endswith(' - Display'):
                raise ValueError(f'Expected scene input color space in OCIO Studio, got {src!r}')
            if dest in self.views:
                display,view = self.views[dest]
                cpu = self.config.getProcessor(src,display,view,self.ocio.TRANSFORM_DIR_FORWARD)
            elif dest in ('ACEScg','ACES2065-1','ACEScct'):
                cpu = self.config.getProcessor(src,dest)
            else:
                raise ValueError('Unknown color transform destination')
            self.processors[key] = cpu.getDefaultCPUProcessor()
        self.processors[key].applyRGB(array.reshape(-1,3))


def _worker():
    # Commands are restricted to known processors in a fixed, built-in OCIO config.
    studio = _Studio(sys.argv[1])
    r,w = sys.stdin.buffer,sys.stdout.buffer
    while raw:=r.readline():
        try:
            src,dest,size = json.loads(raw)
            data = r.read(size)
            if len(data)!=size:
                return
            img = np.frombuffer(data,dtype='<f4').copy()
            studio.process(src,dest,img)
            w.write(b'ok\n')
            w.write(img.tobytes())
        except Exception as exc:
            w.write(json.dumps(str(exc)).encode()+b'\n')
        w.flush()


class Management:
    def __init__(self, spec):
        self.active = spec is not None
        self.child = self.studio = None
        if not self.active:
            return
        if (not isinstance(spec,dict) or set(spec)-{'mode','input','output','version','config','grading'}
                or spec.get('mode')!='aces'):
            raise ValueError('Expected color mode aces')
        self.version = spec.get('version','2.0' if spec.get('config')==CONFIG_2 else '1.3')
        if self.version not in ('1.3','2.0'):
            raise ValueError('Use a supported ACES version: 1.3 or 2.0')
        self.config = CONFIGS[self.version]
        if spec.get('config',self.config)!=self.config:
            raise ValueError(f'Expected the pinned built-in OCIO config {self.config}')
        views = VIEWS_2 if self.version=='2.0' else VIEWS
        if spec.get('output','rec709') not in views:
            raise ValueError('Unsupported output view for this ACES version')
        self.grading = spec.get('grading','ACEScct' if self.version=='2.0' else 'ACEScg')
        if self.grading not in ('ACEScct','ACEScg'):
            raise ValueError('Grading must use ACEScct or ACEScg')
        self.default = spec.get('input')
        self.view = spec.get('output','rec709')
        if self.default is not None and not isinstance(self.default,str):
            raise ValueError('Input color space must be an OCIO name')
        try:
            self.studio = _Studio(self.version)
        except ImportError:
            binary = os.environ.get('CUTFORGE_OCIO_PYTHON')
            if not binary or not Path(binary).is_absolute() or not Path(binary).is_file():
                raise ValueError('ACES requires opencolorio 2.4+ (2.5+ for ACES 2.0) or CUTFORGE_OCIO_PYTHON') from None
            self.child = subprocess.Popen([binary,'-I','-u',str(Path(__file__).resolve()),self.version],
                                          stdin=subprocess.PIPE,stdout=subprocess.PIPE)

    def close(self):
        if self.child:
            self.child.stdin.close()
            self.child.stdout.close()
            try:
                self.child.wait(5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
            self.child = None

    def transform(self,img,src,dest):
        if not self.active:
            return img
        if not isinstance(src,str) or not src:
            raise ValueError('Specify each source input_space or set color.input explicitly')
        array = np.array(img,dtype='<f4',order='C',copy=True)
        if self.studio is not None:
            self.studio.process(src,dest,array)
        elif self.child:
            proc = self.child
            proc.stdin.write(json.dumps([src,dest,array.nbytes]).encode()+b'\n')
            proc.stdin.write(array.tobytes())
            proc.stdin.flush()
            status = proc.stdout.readline()
            if status!=b'ok\n':
                raise ValueError('OCIO: '+(json.loads(status) if status else 'worker unavailable'))
            if proc.stdout.readinto(memoryview(array).cast('B'))!=array.nbytes:
                raise ValueError('Incomplete OCIO frame')
        else:
            raise ValueError('OCIO process closed')
        if not np.isfinite(array).all():
            raise ValueError('Non-finite color transform')
        return array

    def input(self,img,src=None):
        return self.transform(img,src if src is not None else getattr(self,'default',None),'ACEScg')

    def archive(self,img):
        if not self.active:
            raise ValueError('ACES archive requires color management')
        return self.transform(img,'ACEScg','ACES2065-1')

    def output(self,img):
        return self.transform(img,'ACEScg',getattr(self,'view',None))


if __name__=='__main__':
    _worker()
