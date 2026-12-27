"""Render textured 3-D cards at four depths using a calibrated moving camera."""
from pathlib import Path
import subprocess

import cv2
import numpy as np

from cutforge import media


def make(path, *, planar=False):
    """Write an RGB FFV1 test with known rotation, translation and focal length."""
    path = Path(path)
    width,height,focal = 640,360,540.
    rng = np.random.default_rng(4381)
    cards = []
    for row in range(6):
        for col in range(10):
            z = 4.5 if planar else (3.,4.5,6.,9.)[(row+col)%4]
            ray = np.array([43+62*col-width/2,30+60*row-height/2])/focal
            center = np.array([*(ray*z),z])
            tex = rng.integers(10,246,(26,26,3),dtype=np.uint8)
            tex = cv2.resize(tex,(52,52),interpolation=cv2.INTER_NEAREST)
            cards.append((center,tex))
    args=[media.ffmpeg(),'-v','error','-nostdin','-f','rawvideo','-pix_fmt','rgb24',
          '-s','640x360','-r','24','-i','pipe:0','-c:v','ffv1','-threads','1',
          '-fflags','+bitexact','-flags:v','+bitexact','-pix_fmt','gbrp10le','-color_primaries','bt709','-color_trc','bt709',str(path)]
    frames = []
    for i in range(24):
        frame = np.zeros((height,width,3),dtype=np.uint8)
        camera = np.array([.2*i/23,0.,0.])
        for center,tex in sorted(cards,key=lambda a:-a[0][2]):
            x,y,z = center-camera
            left,top = np.rint([focal*x/z+width/2-26,focal*y/z+height/2-26]).astype(int)
            x0,x1 = max(0,left),min(width,left+52)
            frame[top:top+52,x0:x1] = tex[:,x0-left:x1-left]
        frames.append(frame.tobytes())
    subprocess.run(args,input=b''.join(frames),check=True)
    return dict(first=0,second=23,focal_px=focal,baseline=.2,translation=[-1.,0.,0.],
                depths=[4.5] if planar else [3.,4.5,6.,9.])


if __name__=='__main__':
    import sys
    print(make(sys.argv[1]))
