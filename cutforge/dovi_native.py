"""Narrow local bridge to the pinned libdovi ABI and upstream CLI."""
import ctypes
from functools import lru_cache
import json
from pathlib import Path
import shutil
import subprocess

from . import media, trust

BIN=Path(__file__).resolve().parent/'_native'
LIB=BIN/'libcutforge_dovi.so'
CLI_VERSION='dovi_tool 2.3.5'
VERIFIER='dovi_tool (open source)'
STREAM={'.hevc','.265','.h265','.mp4','.mov','.mkv'}
BINARIES={'.bin','.rpu'}


def check(condition,op,message,code='DOVI_INVALID',**details):
    if not condition:
        raise trust.Failure(code,op,message,**details)


def run(args,op,*,cwd=None):
    try:
        proc=subprocess.run([str(v) for v in args],capture_output=True,stdin=subprocess.DEVNULL,
                            timeout=7200,cwd=cwd)
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise trust.Failure('DOVI_DEPENDENCY',op,str(exc),tool=Path(args[0]).name) from exc
    err=proc.stderr.decode(errors='replace').strip()
    text=proc.stdout.decode(errors='replace').strip()
    check(not proc.returncode,op,err or text or 'Tool failed','DOVI_TOOL_FAILED',
          tool=Path(args[0]).name,exit_code=proc.returncode,stdout=text[-2048:])
    check(not any(term in (err+'\n'+text).casefold() for term in
                  ('warning','failed writing invalid rpu','failed parsing','error:')),
          op,err or text,'DOVI_TOOL_WARNING')
    return text


@lru_cache(maxsize=1)
def library():
    try:
        lib=ctypes.CDLL(str(LIB))
        lib.cutforge_dovi_call.argtypes=[ctypes.c_char_p]
        lib.cutforge_dovi_call.restype=ctypes.c_void_p
        lib.cutforge_dovi_free.argtypes=[ctypes.c_void_p]
        lib.cutforge_dovi_free.restype=None
        return lib
    except (AttributeError,OSError) as exc:
        raise trust.Failure('DOVI_DEPENDENCY','libdovi',f'{exc}. Run tools/build_dovi.py') from exc


def native(action,op,**kwargs):
    lib=library()
    ptr=lib.cutforge_dovi_call(trust.encode(dict(action=action,**kwargs)))
    check(ptr,op,'No libdovi result','LIBDOVI_ERROR')
    try:
        result=json.loads(ctypes.string_at(ptr))
    finally:
        lib.cutforge_dovi_free(ptr)
    check('result' in result,op,result.get('error'),'LIBDOVI_ERROR',tool='libdovi')
    return result['result']


def cli():
    path=BIN/'dovi_tool'
    if not path.is_file():
        found=shutil.which('dovi_tool')
        check(found,'dovi_tool','Run tools/build_dovi.py','DOVI_DEPENDENCY')
        path=Path(found)
    return path


def versions():
    path=cli()
    version=run([path,'--version'],'dovi_tool')
    check(version==CLI_VERSION,'dovi_tool',f'Expected {CLI_VERSION}, got {version}','DOVI_VERSION')
    return dict(**native('version','libdovi'),dovi_tool=version.split()[-1],
                cli_sha256=trust.content(path),library_sha256=trust.content(LIB))


def parse(path,op,expected=None):
    path=Path(path)
    check(path.is_file() and path.stat().st_size>4,op,'Missing or empty RPU','DOVI_EMPTY')
    raw=path.read_bytes()
    check(raw.startswith(b'\x00\x00\x00\x01'),op,'Invalid RPU prefix','DOVI_PREFIX')
    count=raw.count(b'\x00\x00\x00\x01')
    if expected is not None:
        check(count==expected,op,'Expected one RPU per picture','DOVI_FRAME_COUNT',expected=expected,found=count)
    frames=native('parse',op,path=str(path))
    check(len(frames)==count,op,'libdovi returned incomplete metadata','DOVI_FRAME_COUNT')
    return frames


def verify(path,folder,op,expected=None):
    frames=parse(path,op,expected)
    out=folder/'rpu-readback.json'
    out.unlink(missing_ok=True)
    # The CLI splits --data on commas. Keep directory names out of that option.
    run([cli().resolve(),'export','-i',Path(path).resolve(),'-d','all='+out.name],op,cwd=folder)
    check(json.loads(out.read_bytes())==frames,op,'dovi_tool JSON differs from libdovi','DOVI_VERIFY')
    return frames


def generate(spec,out,op='dovi_generate'):
    """Generate through embedded libdovi and independently invoke the upstream build."""
    config=native('generate',op,**spec,output=str(out))
    reference=out.with_suffix('.check.bin')
    argv=[cli(),'generate','-o',reference]
    if 'xml' in spec:
        argv+=['-x',spec['xml'],'--canvas-width',spec['width'],'--canvas-height',spec['height']]
    else:
        src=out.with_suffix('.config.json')
        src.write_bytes(trust.encode(spec['config']))
        argv+=['-j',src]
        if 'hdr10plus' in spec:
            argv+=['--hdr10plus-json',spec['hdr10plus'],'--hdr10plus-peak-source',spec['peak']]
    run(argv,op)
    check(out.read_bytes()==reference.read_bytes(),op,'Native generation and dovi_tool differ','DOVI_GENERATOR_MISMATCH')
    return config


def elementary(src,out,op):
    if src.suffix.lower() in ('.hevc','.h265','.265'):
        if src.suffix!=src.suffix.lower():
            # dovi_tool recognizes lower-case extensions only. Use a private copy.
            shutil.copyfile(src,out)
            return out
        return src
    run([media.ffmpeg(),'-nostdin','-v','error','-xerror','-protocol_whitelist','file',
         '-format_whitelist','mov,matroska,webm','-i',src,'-map','0:v:0','-c:v','copy',
         '-bsf:v','hevc_mp4toannexb','-f','hevc',out],op)
    return out


def extract(src,out):
    video=elementary(src,out.with_suffix('.hevc'),'dovi_extract')
    run([cli(),'extract-rpu','-i',video,'-o',out],'dovi_extract')
    check(out.exists() and out.stat().st_size,'dovi_extract','No RPU in stream','DOVI_EMPTY')


def inject(src,rpu,out,folder,expected):
    op='dovi_inject'
    stream=elementary(src,folder/'base.hevc',op)
    count=run([media.ffprobe(),'-v','error','-f','hevc','-count_frames','-select_streams','v:0',
               '-show_entries','stream=nb_read_frames','-of','csv=p=0',stream],op)
    check(count==str(expected),op,'HEVC and RPU frame counts differ','DOVI_FRAME_COUNT',
          expected=expected,found=count)
    parse(rpu,op,expected)
    run([cli(),'inject-rpu','--no-add-aud','-i',stream,'-r',rpu,'-o',out],op)
    return verify_stream(out,rpu,folder/'check-inject.bin',expected)


def verify_stream(src,rpu,back,expected):
    extract(src,back)
    frames=verify(back,back.parent,'dovi_extract',expected)
    check(rpu.read_bytes()==back.read_bytes(),'dovi_extract','Extracted RPU bytes differ','DOVI_VERIFY')
    return dict(verifier=VERIFIER,frames=len(frames),rpu_sha256=trust.content(back),bytes_identical=True)
