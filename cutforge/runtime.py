"""Stable renderer fingerprint. Deliberately excludes paths, timestamps and hostnames."""
from functools import lru_cache
from hashlib import sha256
from importlib import metadata
from pathlib import Path
import platform
import subprocess

import cv2
import numpy as np
from PIL import __version__ as pillow
from . import media,__version__


@lru_cache(maxsize=1)
def describe():
    versions={'numpy':np.__version__,'opencv':cv2.__version__,'Pillow':pillow}
    for name in ('opencolorio','OpenEXR','opentimelineio','pyaaf2','pyrnnoise','pocketsphinx','onnx','c2pa-python','cryptography'):
        try:
            versions[name]=metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name]=None
    for name,path in [('ffmpeg',media.ffmpeg()),('ffprobe',media.ffprobe())]:
        output=subprocess.run([path,'-version'],capture_output=True,timeout=15,check=True).stdout
        versions[name]=output.splitlines()[0].decode(errors='replace')
        versions[name+'_build_sha256']=sha256(output).hexdigest()
    versions['opencv_build_sha256']=sha256(cv2.getBuildInformation().encode()).hexdigest()
    code=sha256()
    for path in sorted(Path(__file__).parent.glob('*.py')):
        code.update(path.name.encode()+b'\0'+sha256(path.read_bytes()).digest())
    return dict(engine=__version__,source_sha256=code.hexdigest(),python=platform.python_version(),
                architecture=platform.machine(),system=platform.system(),versions=versions)
