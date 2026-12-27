"""Progressive-frame, decoded-output flash screening. See docs/flash.md."""
from collections import deque
from fractions import Fraction

import numpy as np

from .trust import Failure


def _matrix(name):
    # Solve RGB -> XYZ for the tagged primary chromaticities and reference white.
    coords={
        'bt709':((.640,.330),(.300,.600),(.150,.060)),
        'bt2020':((.708,.292),(.170,.797),(.131,.046)),
        'smpte170m':((.630,.340),(.310,.595),(.155,.070)),
        'bt470bg':((.640,.330),(.290,.600),(.150,.060)),
        'p3d65':((.680,.320),(.265,.690),(.150,.060)),
        'p3dci':((.680,.320),(.265,.690),(.150,.060)),
    }
    x,y=(.314,.351) if name=='p3dci' else (.3127,.329)
    white=np.array([x/y,1,(1-x-y)/y])
    base=np.array([(r,g,1-r-g) for r,g in coords[name]]).T
    return (base*np.linalg.solve(base,white)).astype(np.float32)


def _linear(code,mode):
    # Display simulation only. No modification of the engine or the export.
    v=np.clip(code,0,1)
    if mode=='pq':
        t=v**(32/2523)
        return (np.maximum(t-3424/4096,0)/(2413/128-2392/128*t))**(16384/2610)
    if mode=='hlg':
        a=.17883277
        return np.where(v<=.5,v*v/3,(np.exp((v-.55991073)/a)+.28466892)/12)
    return v**(2.6 if mode=='cinema' else 2.4)


def _display(rgb,mode,xyz,peak):
    r,g,b=(_linear(c,mode) for c in rgb)
    def channel(row):
        return row[0]*r+row[1]*g+row[2]*b
    y=channel(xyz[1])
    # HLG has a scene-to-display system gamma of 1.2 at 1000 cd/m².
    luminance=peak*(y**1.2 if mode=='hlg' else y)
    saturated=(r>0)&(r>=4*(g+b))
    x=channel(xyz[0])
    denominator=x+15*y+3*channel(xyz[2])
    # Black has no defined chromaticity. Use the display white point.
    white=xyz.sum(axis=1)
    d=white[0]+15*white[1]+3*white[2]
    positive=denominator>0
    u=np.divide(4*x,denominator,out=np.full_like(x,4*white[0]/d),where=positive)
    v=np.divide(9*y,denominator,out=np.full_like(y,9*white[1]/d),where=positive)
    return luminance,saturated,u,v


def _contrast(low,high,hdr):
    # For high HDR backgrounds, Michelson contrast >1/17 reduces to high>9*low/8.
    return np.where(low<160,high-low>=20,high>1.125*low) if hdr else high-low>=20


class _Window:
    def __init__(self,name,fps):
        self.name=name
        self.fps=fps
        self.windows=[deque(),deque()]
        self.counts=[0,0]
        self.max_counts=[0,0]
        self.max_fractions=[0.,0.]
        self.flags=[]
        self.last=None
        self.start=None

    def push(self,index,areas,pixels):
        for i,count in enumerate(areas):
            self.max_fractions[i]=max(self.max_fractions[i],float(count)/pixels)
            if 4*count<=pixels:
                continue
            q=self.windows[i]
            while q and (index-q[0])*self.fps.denominator>=self.fps.numerator:
                q.popleft()
            q.append(index)
            self.counts[i]+=1
            self.max_counts[i]=max(self.max_counts[i],len(q))
            if i==1:
                if self.last is None or (index-self.last)>=self.fps:
                    self.start=index
                self.last=index
                if index-self.start>5*self.fps:
                    self._flag(self.start,index,'prolonged_activity')
                if len(q)>3:
                    self._flag(q[0],index,'flash_rate')
            elif len(q)>6:
                # A seventh transition warrants review even if the last pair is incomplete.
                self._flag(q[0],index,'transition_rate')

    def _flag(self,start,index,reason):
        for span in reversed(self.flags):
            if span['reason']==reason:
                if span['end']>=start:
                    span['end']=index+1
                    return
                break
        self.flags.append(dict(kind=self.name,reason=reason,start=start,end=index+1))

    def report(self):
        return dict(transitions=self.counts[0],flashes=self.counts[1],
                    max_transitions_1s=self.max_counts[0],max_flashes_1s=self.max_counts[1],
                    max_transition_fraction=self.max_fractions[0],max_flash_fraction=self.max_fractions[1])


class _Tile:
    """Track reversals per display position, including gradual luminance ramps."""
    def __init__(self,y,red,u,v):
        self.low,self.high=y.copy(),y.copy()
        self.direction=np.zeros(y.shape,np.int8)
        self.red,self.u,self.v=red,u,v
        self.pending=np.zeros(y.shape,bool)
        self.red_pending=np.zeros(y.shape,np.int8)

    def update(self,y,red,u,v,hdr):
        rise=(self.direction!=1)&_contrast(self.low,y,hdr)
        fall=(self.direction!=-1)&_contrast(y,self.high,hdr)
        edge=rise|fall
        np.minimum(self.low,y,out=self.low)
        np.maximum(self.high,y,out=self.high)
        np.copyto(self.low,y,where=fall)
        np.copyto(self.high,y,where=rise)
        self.direction[rise]=1
        self.direction[fall]=-1
        completed=edge&self.pending
        self.pending^=edge
        red_edge=(self.red!=red)&(((u-self.u)**2+(v-self.v)**2)>.04)
        # A low-chroma excursion may cross the ratio threshold without making
        # a qualifying edge. Only opposite qualifying directions form a pair.
        red_completed=red_edge&((red&(self.red_pending==-1))|(~red&(self.red_pending==1)))
        self.red_pending[red_edge&red]=1
        self.red_pending[red_edge&~red]=-1
        self.red_pending[red_completed]=0
        self.red,self.u,self.v=red,u,v
        masks=(edge,completed,red_edge,red_completed,edge|red_edge,completed|red_completed)
        return tuple(np.count_nonzero(mask) for mask in masks)


class FlashScreen:
    """update takes a normalized tuple of display R', G', B' planes per picture."""
    def __init__(self,fps,matrix,transfer=None,primaries=None):
        self.fps=Fraction(str(fps))
        if self.fps<=0:
            raise Failure('INVALID_RATE','photosensitivity','Expected positive frame rate')
        self.notes=[]
        matrix='bt2020' if matrix=='bt2020nc' else matrix
        if matrix in ('p3dci','p3d65'):
            self.mode,self.primaries='cinema',matrix
            self.notes.append('Cinema simulation at 48 cd/m² extrapolates television guidance.')
        else:
            self.mode={'smpte2084':'pq','arib-std-b67':'hlg'}.get(transfer,'sdr')
            if self.mode=='sdr' and transfer not in ('bt709','smpte170m','bt2020-10','bt2020-12'):
                self.notes.append('Unknown or missing transfer. Assumed SDR gamma 2.4.')
            self.primaries={'smpte431':'p3dci','smpte432':'p3d65'}.get(primaries,primaries)
            known=('bt709','bt2020','smpte170m','bt470bg','p3d65','p3dci')
            if self.primaries not in known:
                self.primaries=matrix if matrix in known else 'bt709'
                self.notes.append('Missing or unsupported primaries. Inferred '+self.primaries+'.')
        self.xyz=_matrix(self.primaries)
        self.peak={'pq':10000,'hlg':1000,'sdr':200,'cinema':48}[self.mode]
        self.series=[_Window(name,self.fps) for name in ('luminance','red','combined')]
        self.count=0
        self.shape=None
        self.tiles=[]
        self.range=[float('inf'),0.]

    def update(self,rgb):
        if (len(rgb)!=3 or any(not isinstance(c,np.ndarray) or c.ndim!=2 or c.dtype.kind!='f'
                              or not c.size or c.shape!=rgb[0].shape or not np.isfinite(c).all() for c in rgb)
                or self.shape and rgb[0].shape!=self.shape):
            raise Failure('INVALID_FRAME','photosensitivity','Expected three finite float planes of fixed dimensions',
                          frame=self.count)
        self.shape=rgb[0].shape
        h,w=self.shape
        # Bound scratch space even on large masters. No spatial or temporal subsampling.
        rows=max(1,262144//w)
        areas=[0]*6
        for i,y in enumerate(range(0,h,rows)):
            tile=tuple(c[y:y+rows].astype(np.float32,copy=False) for c in rgb)
            values=_display(tile,self.mode,self.xyz,self.peak)
            self.range[0]=min(self.range[0],float(values[0].min()))
            self.range[1]=max(self.range[1],float(values[0].max()))
            if not self.count:
                self.tiles.append(_Tile(*values))
            else:
                totals=self.tiles[i].update(*values,self.mode in ('hlg','pq'))
                areas=[a+b for a,b in zip(areas,totals)]
        for j,series in enumerate(self.series):
            series.push(self.count,areas[j*2:j*2+2],w*h)
        self.count+=1

    def report(self):
        if not self.count:
            raise Failure('NO_FRAMES','photosensitivity','No decoded frames to assess')
        flags=sorted((f for s in self.series for f in s.flags),key=lambda f:f['start'])
        return dict(reference='ITU-R BT.1702-3 (2023), Annex 1 Guideline 1',
                    status='review' if flags else 'limited' if self.notes else 'no_alerts',
                    warning=bool(flags or self.notes),certified=False,flags=flags,frames=self.count,
                    fps=str(self.fps),transfer=self.mode,primaries=self.primaries,
                    reference_peak_nits=self.peak,display_range_nits=self.range,
                    thresholds=dict(area_gt=.25,window_seconds=1,flashes_gt=3,transitions_gt=6,
                                    difference_nits_gte=20,hdr_crossover_nits=160,
                                    hdr_michelson_gt=1/17,red_ratio_gte=.8,red_uv_distance_gt=.2),
                    limitations=self.notes+[
                        'Screening only. No clearance or assurance of safety.',
                        'No regular pattern analysis, motion compensation, display tone mapping or overscan.',
                        'Red uses adjacent-frame saturation crossings with a CIE 1976 chromaticity threshold.',
                        'Spatially or temporally staggered events may be missed. Motion can trigger alerts.'],
                    **{s.name:s.report() for s in self.series})
