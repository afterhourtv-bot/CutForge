"""Local media discovery. Environment overrides are set by the host, never by a timeline."""
import functools
import json
import os
from pathlib import Path
import shutil
import subprocess

VIDEO = {'.mov','.mp4','.m4v','.mkv','.avi','.webm','.mxf'}
IMAGE = {'.png','.jpg','.jpeg','.tif','.tiff','.webp','.bmp','.exr'}
AUDIO = {'.wav','.flac','.aiff','.aif','.aac','.mp3','.m4a','.ogg','.opus'}
EXTRA = {'.onnx','.cube','.cc','.ccc','.cdl','.ttf','.ttc','.otf'}


@functools.lru_cache
def binary(name):
    override = os.environ.get('CUTFORGE_' + name.upper())
    candidates = [override] if override else [shutil.which(name),
        Path.home() / 'pinokio/bin/miniconda/bin' / name, Path('/opt/homebrew/bin') / name]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return str(Path(candidate).resolve())
    raise ValueError(f'Missing executable {name}. Set CUTFORGE_{name.upper()}.')


def ffmpeg():
    return binary('ffmpeg')


def ffprobe():
    return binary('ffprobe')


def local(root, name, *, exists=True):
    if not isinstance(name,str) or not name or '://' in name or Path(name).is_absolute():
        raise ValueError('Use a nonempty project-relative path')
    root = Path(root).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f'Path outside project: {name}')
    if exists and not path.exists():
        raise ValueError(f'File not found: {name}')
    return path


_FORMATS = ("mov,matroska,webm,avi,mxf,mp3,mp4,m4a,3gp,3g2,mj2,wav,flac,aiff,aac,ogg,"
            "png_pipe,jpeg_pipe,tiff_pipe,bmp_pipe,webp_pipe,exr_pipe,image2")
_INFO = ("stream=index,codec_type,codec_name,profile,codec_tag_string,width,height,pix_fmt,color_space,color_range,"
         "color_transfer,color_primaries,chroma_location,bits_per_raw_sample,bits_per_sample,"
         "sample_rate,channels,start_time,duration,avg_frame_rate,r_frame_rate,nb_frames,"
         "nb_read_frames,time_base,sample_aspect_ratio,field_order:stream_side_data:"
         "stream_tags=timecode:format=duration,size,format_name:format_tags=timecode")
_FRAME_INFO = ("frame=stream_index:frame_side_data=side_data_type,red_x,red_y,blue_x,blue_y,"
               "green_x,green_y,white_point_x,white_point_y,min_luminance,max_luminance,"
               "max_content,max_average")
_STATIC_HDR = {"Mastering display metadata", "Content light level metadata"}


def _probe(path, *options):
    args = [ffprobe(), '-v', 'error', '-protocol_whitelist', 'file',
            '-format_whitelist', _FORMATS, '-of', 'json', *options, str(path)]
    result = subprocess.run(args, capture_output=True, timeout=900)
    if result.returncode:
        raise ValueError('Cannot read media: '+result.stderr.decode(errors='replace')[-600:])
    return json.loads(result.stdout)


@functools.lru_cache(maxsize=48)
def _small_probe(path, count, digest, binary_path):
    # Separate entries for different bytes, even if size and timestamps agree.
    return _read_streams(path,count)

def probe(path, count=False):
    from copy import deepcopy
    from hashlib import sha256
    path=Path(path).resolve()
    if path.is_file() and path.suffix.lower() in VIDEO and path.stat().st_size<=16*1024**2:
        fingerprint=sha256(path.read_bytes()).digest()
        return deepcopy(_small_probe(path,count,fingerprint,ffprobe()))
    return _read_streams(path,count)

def _read_streams(path, count=False):
    """Keep original stream tags and side data; never infer a transfer or primaries."""
    path = Path(path).resolve()
    if not path.is_file() or path.suffix.lower() not in VIDEO | IMAGE | AUDIO:
        raise ValueError(f'Unsupported media: {path.name}')
    options = ['-show_entries', _INFO]
    if count:
        options.append('-count_frames')
    result = _probe(path, *options)
    # HEVC, AV1 and related formats may only expose mastering metadata on pictures.
    # Query the first decoded picture rather than returning per-frame data for a movie.
    for stream in result.get('streams', []):
        if stream.get('codec_type') != 'video' or path.suffix.lower() not in VIDEO:
            continue
        if (stream.get('codec_name') not in ('hevc', 'av1', 'vp9', 'h264', 'vvc')
                and stream.get('color_transfer') not in ('smpte2084', 'arib-std-b67')):
            continue
        first = _probe(path, '-select_streams', str(stream['index']), '-read_intervals', '%+#1',
                       '-show_entries', _FRAME_INFO)
        for frame in first.get('frames', []):
            for entry in frame.get('side_data_list', []):
                kind=entry.get('side_data_type','')
                if kind in _STATIC_HDR or any(s in kind.lower() for s in ('hdr','dovi','dolby vision','2094')):
                    if entry not in stream.get('side_data_list', []):
                        stream.setdefault('side_data_list', []).append(entry)
    return result
