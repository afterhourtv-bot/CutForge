#!/usr/bin/env python3
"""Build the pinned Linux x86-64 CutForge bridge and install the upstream CLI.

    python tools/build_dovi.py
    CARGO_NET_OFFLINE=true python tools/build_dovi.py --archive /path/to/dovi_tool.tar.gz

The second form requires an already populated Cargo dependency cache.
"""
import argparse
import ctypes
import hashlib
import io
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CRATE = ROOT / 'native' / 'dovi'
DEST = ROOT / 'cutforge' / '_native'
VERSION = '2.3.5'
URL = (f'https://github.com/quietvoid/dovi_tool/releases/download/{VERSION}/'
       f'dovi_tool-{VERSION}-x86_64-unknown-linux-musl.tar.gz')
ARCHIVE_SHA256 = '4b4aec111b84c2784a39468d5c23261a54c3acd33dd6a46bcc1572bc46318f87'
CLI_SHA256 = '232fca987e020a12780b9950162c895ca318fc96f44f40c1fa2f61acee22f0d2'


def install(archive):
    if sys.platform != 'linux' or platform.machine() != 'x86_64':
        raise ValueError('This bootstrap targets Linux x86_64 only')
    with (archive.open('rb') if archive else urllib.request.urlopen(URL,timeout=90)) as src:
        data = src.read(8*1024*1024)
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
        raise ValueError(f'Archive SHA-256 mismatch, expected {ARCHIVE_SHA256}')
    with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as bundle:
        member = bundle.getmember('./dovi_tool')
        if not member.isfile():
            raise ValueError('Expected regular dovi_tool executable')
        binary = bundle.extractfile(member).read()
    if hashlib.sha256(binary).hexdigest() != CLI_SHA256:
        raise ValueError('Extracted executable SHA-256 mismatch')
    DEST.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEST) as tmp:
        cli = Path(tmp) / 'dovi_tool'
        cli.write_bytes(binary)
        cli.chmod(0o755)
        version = subprocess.check_output([cli,'--version'],text=True).strip()
        if version != f'dovi_tool {VERSION}':
            raise ValueError(f'Unexpected CLI version {version!r}')
        target = CRATE / 'target'
        subprocess.run(['cargo','build','--release','--locked','--target-dir',target],
                       cwd=CRATE,check=True)
        library = Path(tmp) / 'libcutforge_dovi.so'
        shutil.copyfile(target/'release'/library.name,library)
        library.chmod(0o755)
        bridge = ctypes.CDLL(str(library))
        for name in ('cutforge_dovi_call','cutforge_dovi_free'):
            getattr(bridge,name)
        built = hashlib.sha256(library.read_bytes()).hexdigest()
        for src in (cli,library):
            src.replace(DEST / src.name)
    return dict(operation='build_dovi',directory=str(DEST),tool=version,archive_sha256=ARCHIVE_SHA256,
                executable_sha256=CLI_SHA256,bridge_sha256=built)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--archive',type=Path,help='Local copy of '+URL)
    try:
        print(json.dumps(install(parser.parse_args().archive),indent=2))
    except (ValueError,OSError,subprocess.SubprocessError,tarfile.TarError,KeyError,AttributeError) as exc:
        print(json.dumps(dict(operation='build_dovi',code='DOVI_BUILD_FAILED',message=str(exc))),file=sys.stderr)
        sys.exit(1)
