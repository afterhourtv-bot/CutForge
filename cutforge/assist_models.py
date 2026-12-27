"""File-backed, offline source enhancement. A revision references immutable results."""
import ctypes
from fractions import Fraction
import hashlib
import importlib.util
from importlib.metadata import version
import os
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from . import audio, media, trust
from .source import Source


def _rnnoise():
    # Use the pinned binary's float API. The package convenience method would
    # quantize both the input and output samples to signed 16 bit.
    names={'Linux':'librnnoise.so','Darwin':'librnnoise.dylib','Windows':'rnnoise.dll'}
    try:
        spec=importlib.util.find_spec('pyrnnoise')
        if not spec or version('pyrnnoise')!='0.4.6':
            raise ImportError('Expected pyrnnoise==0.4.6')
        binary=Path(spec.origin).parent/names[platform.system()]
        lib=ctypes.CDLL(str(binary))
        fp=ctypes.POINTER(ctypes.c_float)
        lib.rnnoise_create.argtypes=[ctypes.c_void_p]
        lib.rnnoise_create.restype=ctypes.c_void_p
        lib.rnnoise_destroy.argtypes=[ctypes.c_void_p]
        lib.rnnoise_destroy.restype=None
        lib.rnnoise_process_frame.argtypes=[ctypes.c_void_p,fp,fp]
        lib.rnnoise_process_frame.restype=ctypes.c_float
        if lib.rnnoise_get_frame_size()!=480:
            raise ImportError('Incompatible RNNoise frame size')
    except (ImportError,AttributeError,OSError,KeyError) as exc:
        raise trust.Failure('MODEL_UNAVAILABLE','isolate',f'Install pyrnnoise==0.4.6 for this host: {exc}') from exc
    return lib,fp,trust.content(binary)


def _isolate(path,dst):
    from .assist import _pcm
    lib,fp,fingerprint=_rnnoise()
    pcm=_pcm(path,48000,2)
    offset=audio._stream_offset(path)
    if offset>48000*600 or -offset>=len(pcm):
        raise ValueError('Unsupported audio start offset')
    pcm=np.pad(pcm,((offset,0),(0,0))) if offset>0 else pcm[-offset:]
    # The 0.4.6 binary has two 10 ms frames of lookahead and overlap-add
    # latency. Flush both frames and realign to the picture origin.
    latency=960
    padded=np.zeros((2,len(pcm)+latency+(-len(pcm))%480),np.float32)
    padded[:,:len(pcm)]=pcm.T*32768
    probability=0.
    for channel in padded:
        state=lib.rnnoise_create(None)
        if not state:
            raise trust.Failure('MODEL_INIT','isolate','RNNoise state allocation failed')
        try:
            for frame in channel.reshape(-1,480):
                ptr=frame.ctypes.data_as(fp)
                probability+=lib.rnnoise_process_frame(state,ptr,ptr)
        finally:
            lib.rnnoise_destroy(state)
    result=np.ascontiguousarray(padded[:,latency:latency+len(pcm)].T/32768,dtype='<f4')
    if not np.isfinite(result).all():
        raise ValueError('Non-finite enhanced samples')
    subprocess.run([media.ffmpeg(),'-v','error','-f','f32le','-ar','48000','-ac','2','-i','pipe:0',
                    '-c:a','pcm_f32le','-fflags','+bitexact',str(dst)],check=True,input=result.tobytes())
    if not np.array_equal(_pcm(dst,48000,2),result):
        raise trust.Failure('VERIFY_FAILED','isolate','Enhanced WAV differs from processed samples')
    return dict(model_sha256=fingerprint,samples=len(result),sample_rate=48000,channels=2,
                latency_compensation_samples=latency,stream_offset_samples=offset,
                mean_speech_probability=probability*480/padded.size,
                warnings=['RNNoise suppresses background noise. Overlapping speakers may remain audible.'])


def _patches(gray):
    return np.lib.stride_tricks.sliding_window_view(np.pad(gray,1,mode='reflect'),(3,3))


def _hidden(patches,weights):
    x=patches.reshape(-1,9)
    x=x-x[:,4:5]
    return np.maximum(np.einsum('ij,jk->ik',x,weights),0)


def _fit(rgb,seed):
    # Extreme learning machine. Train on downsampled and reconstructed pixels
    # from the first source frame, with a seeded, fixed ReLU hidden layer.
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    h,w=gray.shape
    tiny=cv2.resize(gray,(w//2,h//2),interpolation=cv2.INTER_AREA)
    low=cv2.resize(tiny,(w,h),interpolation=cv2.INTER_CUBIC)
    rng=np.random.default_rng(seed)
    weights=rng.standard_normal((9,24)).astype(np.float32)
    index=rng.choice(h*w,min(h*w,16384),replace=False)
    r,c=np.divmod(index,w)
    hidden=_hidden(_patches(low)[r,c],weights).astype(np.float64)
    target=(gray[r,c]-low[r,c]).astype(np.float64)
    gram=np.einsum('ij,ik->jk',hidden,hidden)
    coef=np.linalg.solve(gram+.02*np.eye(24),np.einsum('ij,i->j',hidden,target)).astype(np.float32)
    error=target-np.einsum('ij,j->i',hidden,coef)
    return weights,coef,dict(training_pixels=len(r),training_mse=float(np.mean(error**2)),
                             baseline_mse=float(np.mean(target**2)),
                             model_sha256=hashlib.sha256(weights.tobytes()+coef.tobytes()).hexdigest())


def _predict(rgba,weights,coef):
    result=cv2.resize(rgba,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
    gray=cv2.cvtColor(result[...,:3],cv2.COLOR_RGB2GRAY)
    patches=_patches(gray)
    rows=max(1,65536//result.shape[1])
    for first in range(0,len(result),rows):
        tile=patches[first:first+rows]
        residual=np.einsum('ij,j->i',_hidden(tile,weights),coef).reshape(tile.shape[:2])
        limit=.25*np.ptp(tile,axis=(2,3))
        result[first:first+rows,:,:3]+=np.clip(residual,-limit,limit)[...,None]
    np.clip(result[...,3],0,1,out=result[...,3])
    if not np.isfinite(result).all():
        raise ValueError('Non-finite enhanced pixels')
    return result


def _upscale(path,dst,plan,data):
    try:
        import OpenEXR
    except ImportError as exc:
        raise trust.Failure('MODEL_UNAVAILABLE','upscale','Install the cinema extra for float EXR') from exc
    seed=data.get('seed',0)
    if type(seed)!=int or not 0<=seed<2**32:
        raise ValueError('Expected an unsigned 32-bit seed')
    fps=Fraction(str(plan['fps']))
    reader=Source(path,fps)
    try:
        w,h=reader.width,reader.height
        if min(w,h)<8 or max(w,h)>4096:
            raise ValueError('Expected a source from 8 to 4096 pixels on each axis')
        if reader.fps!=fps:
            raise ValueError('Conform source to project rate before writing an image sequence')
        still=reader.frames is None
        if still and dst.suffix.lower()!='.exr':
            raise ValueError('Use an .exr output for a still source')
        if not still:
            dst.mkdir()
        weights,coef,stats=_fit(reader.get(0)[...,:3],seed)
        for i in range(reader.frames or 1):
            out=dst if still else dst/f'{i:06d}.exr'
            image=_predict(reader.get(i),weights,coef)
            OpenEXR.File({'compression':OpenEXR.ZIP_COMPRESSION},{'RGBA':image}).write(str(out))
            if not np.array_equal(image,OpenEXR.File(str(out)).channels()['RGBA'].pixels):
                raise trust.Failure('VERIFY_FAILED','upscale',f'Float EXR readback mismatch at frame {i}')
        return dict(**stats,seed=seed,width=2*w,height=2*h,frames=reader.frames or 1,
                    method='Self-supervised 3x3 luminance residual network trained on frame zero',
                    warnings=['Training errors measure the lower-resolution reconstruction only. Review detail at full size.'])
    finally:
        reader.close()


def generate(path,out,plan,data):
    cmd=data['command']
    model={'upscale':'internal-2x','isolate':'rnnoise'}[cmd]
    if data['model']!=model:
        raise trust.Failure('MODEL_UNAVAILABLE',cmd,f'Expected local model {model}')
    source_hash=trust.content(path)
    out.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=out.parent,prefix='.cutforge-assist-') as tmp:
        dst=Path(tmp)/out.name
        details=_isolate(path,dst) if cmd=='isolate' else _upscale(path,dst,plan,data)
        fingerprint=trust.content(dst)
        if source_hash!=trust.content(path):
            raise trust.Failure('SOURCE_CHANGED',cmd,'Source changed during analysis')
        if dst.is_dir():
            if out.exists():
                raise FileExistsError(str(out))
            dst.rename(out)
        else:
            os.link(dst,out)
    return dict(**details,model=model,source_sha256=source_hash,sha256=fingerprint)
