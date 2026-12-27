"""Portable, content-checked picture proxies. The project holds only relative paths."""
from copy import deepcopy
from fractions import Fraction
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile

import cv2
import numpy as np

from . import media
from .source import Source, _Planes
from .trust import content, Failure


def _ratio(d):
    if type(d) is not int or d not in (2, 4, 8, 16):
        raise Failure('INVALID_PROXY_RATIO', 'proxy', 'Expected divisor 2, 4, 8 or 16')
    return d


def _clips(seq, prefix='', depth=0):
    if depth > 8:
        raise ValueError('Too many nested timelines')
    if isinstance(seq, list):
        seq = {'layers': seq}
    for key, kind in [('layers', 'video'), ('audio', 'audio')]:
        for clip in seq.get(key, []):
            name = prefix + str(clip.get('id', ''))
            if 'source' in clip:
                yield name, kind, clip
            if 'comp' in clip:
                yield from _clips(clip['comp'], name+'/', depth+1)


def _info(path, fps):
    src = Source(path, fps)
    try:
        return [src.width, src.height], src.frames, src.fps, src.stream
    finally:
        src.close()


def _size(size, d):
    return [max(1, (n+d//2)//d) for n in size]


def _encode(path, out, d, info):
    size, count, rate, stream = info
    width, height = _size(size, d)
    sequence = path.is_dir()
    movie = not sequence and path.suffix.lower() in media.VIDEO
    if sequence:
        ext = 'png' if (path/'000000.png').exists() else 'exr'
        out.mkdir()
        dest = out/('%06d.'+ext)
    else:
        dest = out
    args = [media.ffmpeg(), '-hide_banner', '-nostdin', '-v', 'error', '-xerror',
            '-protocol_whitelist', 'file' if movie else 'pipe',
            '-format_whitelist', media._FORMATS if movie else 'rawvideo',
            '-threads', '1', '-filter_threads', '1']
    if movie:
        args += ['-i', str(path), '-vf',
                 f'scale={width}:{height}:flags=area+accurate_rnd+bitexact,setsar=1']
    else:
        fmt = 'gbrapf32le' if dest.suffix == '.exr' else 'rgba64be'
        args += ['-f','rawvideo','-video_size',f'{width}x{height}','-pix_fmt',fmt,
                 '-framerate',str(rate),'-i','pipe:0']
    args += ['-map', '0:v:0', '-an', '-dn', '-sn', '-map_metadata', '-1', '-map_chapters', '-1',
             '-flags:v', '+bitexact', '-fflags', '+bitexact', '-threads', '1','-fps_mode','passthrough']
    if movie:
        planes = _Planes(stream)
        if planes.yuv:
            fmt = ('yuva' if planes.alpha else 'yuv') + '444p'
            fmt += '16le' if planes.bits > 10 else '10le'
            args += ['-colorspace', planes.matrix, '-color_range', 'tv' if planes.limited else 'pc']
        else:
            fmt = 'gbrap16le' if planes.alpha else 'gbrp16le'
        args += ['-c:v','ffv1','-pix_fmt',fmt,'-level','3','-slicecrc','1']
    else:
        if sequence:
            args += ['-start_number','0']
        else:
            args += ['-frames:v','1','-update','1']
        if dest.suffix == '.exr':
            args += ['-c:v','exr','-pix_fmt','gbrapf32le','-compression','zip16']
        else:
            args += ['-c:v','png','-pix_fmt','rgba64be']
    if movie:
        result = subprocess.run([*args,str(dest)], capture_output=True, timeout=7200)
        if result.returncode:
            raise Failure('PROXY_ENCODE_FAILED','proxy',result.stderr.decode(errors='replace')[-800:])
    else:
        # Reduce straight-alpha images in premultiplied float. This prevents
        # transparent fringes and avoids subsampling odd raster edges via YUV.
        src = Source(path, rate)
        try:
            with TemporaryFile() as log, subprocess.Popen([*args,str(dest)], stdin=subprocess.PIPE,
                                                          stderr=log) as encoder:
                try:
                    for i in range(count or 1):
                        rgba = src.get(i)
                        rgba[..., :3] *= rgba[..., 3:]
                        small = cv2.resize(rgba, (width,height), interpolation=cv2.INTER_AREA)
                        small[..., :3] /= np.maximum(small[..., 3:], 1e-7)
                        if fmt == 'rgba64be':
                            data = np.rint(small.clip(0,1)*65535).astype('>u2')
                        else:
                            data = small.transpose(2,0,1)[[1,2,0,3]].astype('<f4')
                        encoder.stdin.write(data.tobytes())
                    encoder.stdin.close()
                except BrokenPipeError:
                    pass
                if encoder.wait(timeout=120):
                    log.seek(0)
                    raise Failure('PROXY_ENCODE_FAILED','proxy',log.read().decode(errors='replace')[-800:])
        finally:
            src.close()
    if _info(out, rate)[:3] != ([width, height], count, rate):
        raise Failure('PROXY_CONFORM_MISMATCH', 'proxy', 'Proxy raster, rate or frame count differs')


def create(project, root, divisor):
    """Create portable FFV1, PNG or EXR representations of referenced picture assets."""
    d = _ratio(divisor)
    root = Path(root).resolve(strict=True)
    folder = root/'Proxies'
    if folder.is_symlink():
        raise Failure('UNSAFE_PATH','proxy','Proxy folder cannot be a symlink')
    names = sorted({c['source'] for _, kind, c in _clips(project) if kind=='video'})
    if not names:
        raise Failure('NO_PICTURE_ASSETS','proxy','No picture assets referenced in this project')
    fps = Fraction(str(project['fps']))
    folder.mkdir(exist_ok=True)
    mapping = {}
    for key in names:
        src = media.local(root, project['assets'][key])
        if folder.is_relative_to(src):
            raise Failure('UNSAFE_PATH','proxy','Proxy destination is inside the original sequence')
        digest = content(src)
        ext = ('' if src.is_dir() else '.mkv' if src.suffix.lower() in media.VIDEO else
               '.exr' if src.suffix.lower()=='.exr' else '.png')
        with TemporaryDirectory(dir=folder, prefix='.work-') as tmp:
            candidate = Path(tmp)/('proxy'+ext)
            _encode(src, candidate, d, _info(src, fps))
            if content(src) != digest:
                raise Failure('SOURCE_CHANGED','proxy','Original changed during proxy creation',asset=key)
            sha = content(candidate)
            destination = folder/f'cf-{d}-{sha}{ext}'
            if destination.is_symlink():
                raise Failure('UNSAFE_PATH','proxy','Proxy cannot be a symlink')
            if not destination.exists():
                if candidate.is_dir():
                    candidate.rename(destination)
                else:
                    os.link(candidate,destination)
            if content(destination) != sha:
                raise Failure('PROXY_CORRUPT','proxy','Existing proxy failed checksum',asset=key)
            mapping[key] = dict(path=destination.relative_to(root).as_posix(), divisor=d,
                                source_sha256=digest, sha256=sha)
    return mapping


def _validated(root, name, source, row, fps):
    if not isinstance(row, dict) or set(row) != {'path','divisor','source_sha256','sha256'}:
        raise Failure('INVALID_PROXY','proxy','Expected proxy path, divisor and hashes',asset=name)
    d = _ratio(row['divisor'])
    original = media.local(root, source)
    proxy = media.local(root, row['path'])
    if (root/row['path']).is_symlink() or proxy == original:
        raise Failure('UNSAFE_PATH','proxy','Expected an independent proxy asset',asset=name)
    if content(original) != row['source_sha256']:
        raise Failure('PROXY_STALE','proxy','Original content has changed',asset=name)
    if content(proxy) != row['sha256']:
        raise Failure('PROXY_CORRUPT','proxy','Proxy checksum mismatch',asset=name)
    size, count, rate, _ = _info(original, fps)
    if _info(proxy, fps)[:3] != (_size(size, d), count, rate):
        raise Failure('PROXY_CONFORM_MISMATCH','proxy','Proxy dimensions or timing differ',asset=name)
    return size


def resolve(project, root):
    """Bind only picture reads to proxies. Embedded sound retains the original timing."""
    p = deepcopy(project)
    mode = p.pop('proxy_mode', False)
    rows = p.pop('proxies', {})
    if type(mode) is not bool or not isinstance(rows, dict):
        raise Failure('INVALID_PROXY','proxy','Expected proxy_mode boolean and proxies object')
    if mode and 'hdr' in p.get('delivery', {}):
        raise Failure('PROXY_HDR','proxy','Static HDR passthrough requires the original source')
    assets = p.get('assets', {})
    root = Path(root)
    usage, bound = [], {}
    for uid, kind, clip in _clips(p):
        key = clip['source']
        active = mode and kind == 'video'
        row = dict(id=uid, kind=kind, source=key, resolved_source=key, proxy=active,
                   path=assets.get(key), divisor=1)
        if active:
            if key not in rows:
                raise Failure('PROXY_MISSING','proxy','No proxy registered for asset',asset=key)
            if key not in bound:
                size = _validated(root,key,assets[key],rows[key],Fraction(str(p['fps'])))
                alias = 'proxy_' + key
                while alias in assets:
                    alias = '_' + alias
                assets[alias] = rows[key]['path']
                bound[key] = alias, size
            alias, size = bound[key]
            clip['source'] = alias
            row.update(resolved_source=alias, path=assets[alias],
                       divisor=rows[key]['divisor'], original_size=size)
        usage.append(row)
    return p, usage


def restore_size(layer, dimensions):
    """Maintain native placement and framing for odd rasters, alpha and animated scale."""
    if not dimensions or tuple(dimensions) == layer.shape[1::-1]:
        return layer
    premul = layer.copy()
    premul[..., :3] *= premul[..., 3:]
    resized = cv2.resize(premul, tuple(dimensions), interpolation=cv2.INTER_LINEAR)
    resized[..., :3] /= np.maximum(resized[..., 3:],1e-7)
    return resized
