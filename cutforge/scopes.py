"""Full spatial resolution float measurements after the output transform, before encoding."""
import numpy as np

# Y' here is a signal-weighted channel sum, not scene luminance or nits.
MATRICES={'bt709':(.2126,.0722),'bt2020':(.2627,.0593),
          'p3dci':(.20949168,.06891307),'p3d65':(.22897456,.07928691),
          'smpte170m':(.299,.114),'bt470bg':(.299,.114)}
VIEWS={'rec709':'bt709','srgb':'bt709','p3-dci':'p3dci',
       'p3-d65':'p3d65','pq1000':'bt2020','hlg1000':'bt2020'}
BANDS=np.float32([0,.05,.18,.40,.55,.75,.95])
COLORS=np.array([list(bytes.fromhex(s)) for s in
    ('8036ED','2147D9','29B1CA','65727F','47C489','EBADAD','F4CE60','F38341','EF4054')],np.float32)/255


def measure(image,matrix='bt709'):
    if (image.dtype!=np.float32 or image.ndim!=3 or image.shape[2]!=3 or not image.size
            or not np.isfinite(image).all() or matrix not in MATRICES):
        raise ValueError('Scopes need finite, display-referred float32 RGB and a known matrix')
    height,width=image.shape[:2]
    kr,kb=MATRICES[matrix]
    wave=np.zeros((1024,width),np.uint32)
    hist=np.zeros((4,1024),np.uint64)
    vector=np.zeros((513,513),np.uint64)
    fc=np.empty((height,width),np.uint8)
    lo,hi=np.inf,-np.inf
    below=above=0
    xs=np.arange(width)
    for row in range(0,height,128):
        rgb=image[row:row+128].astype(np.float64)
        r,g,b=rgb.transpose(2,0,1)
        y=g+kr*(r-g)+kb*(b-g)
        cb=(b-y)/(2*(1-kb))
        cr=(r-y)/(2*(1-kr))
        lo=min(lo,y.min().item())
        hi=max(hi,y.max().item())
        below+=int((y<0).sum())
        above+=int((y>1).sum())
        for channel,signal in enumerate((r,g,b,y)):
            codes=np.rint(signal.clip(0,1)*1023).astype(np.int32)
            hist[channel]+=np.bincount(codes.ravel(),minlength=1024).astype(np.uint64)
        np.add.at(wave,(codes,xs[None,:]),1)
        x=np.rint((cb+.5).clip(0,1)*512).astype(np.int32)
        z=np.rint((cr+.5).clip(0,1)*512).astype(np.int32)
        vector+=np.bincount((z*513+x).ravel(),minlength=513**2).reshape(513,513).astype(np.uint64)
        bands=np.searchsorted(BANDS,y.astype(np.float32),side='right')
        bands[y>1]=8
        fc[row:row+len(rgb)]=bands
    return {'matrix':matrix,'y_min':lo,'y_max':hi,'above':above,'below':below,
            'rgb_below':(image<0).sum(axis=(0,1)).tolist(),'rgb_above':(image>1).sum(axis=(0,1)).tolist(),
            'pixels':height*width,'false_bands':np.bincount(fc.ravel(),minlength=9).tolist(),
            'waveform':wave,'vectorscope':vector,'histogram':hist},COLORS[fc]


def summary(data):
    return {k:v for k,v in data.items() if not isinstance(v,np.ndarray)}


def timeline_matrix(timeline):
    if timeline.management.active:
        return VIEWS[timeline.management.view]
    # Match the export matrix. No inference from the look of a picture.
    return 'bt2020' if timeline.p.get('delivery',{}).get('hdr') else 'bt709'
