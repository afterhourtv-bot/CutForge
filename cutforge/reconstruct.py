"""Calibrated two-view geometry for rigid, textured, rectilinear footage."""
from pathlib import Path

import cv2
import numpy as np

from .trust import Failure


def _require(ok,message,code='DEGENERATE_GEOMETRY',**details):
    if not ok:
        raise Failure(code,'reconstruct',message,**details)


def _views(path,first,second):
    _require(Path(path).is_file(),'Missing source','MISSING_MEDIA')
    cap=cv2.VideoCapture(str(path),cv2.CAP_FFMPEG)
    try:
        _require(cap.isOpened(),'Could not open source','DECODE_ERROR')
        images=[]
        for i in range(second+1):
            _require(cap.grab(),'Requested picture unavailable','FRAME_RANGE',frame=i)
            if i in (first,second):
                ok,image=cap.retrieve()
                _require(ok,'Could not decode picture','DECODE_ERROR',frame=i)
                images.append(cv2.cvtColor(image,cv2.COLOR_BGR2GRAY))
        _require(images[0].shape==images[1].shape,'Resolution changed','DECODE_ERROR')
        return images
    finally:
        cap.release()


def _matches(a,b):
    sift=cv2.SIFT_create(nfeatures=4000)
    ka,da=sift.detectAndCompute(a,None)
    kb,db=sift.detectAndCompute(b,None)
    _require(min(len(ka),len(kb))>=16,'Too few textured features')
    matcher=cv2.BFMatcher(cv2.NORM_L2)
    reverse={m.queryIdx:m.trainIdx for m in matcher.match(db,da)}
    pairs={}
    for x,y in matcher.knnMatch(da,db,k=2):
        if x.distance<.75*y.distance and reverse[x.trainIdx]==x.queryIdx:
            # Multiple SIFT orientations at the same site count only once.
            pairs[ka[x.queryIdx].pt]=kb[x.trainIdx].pt
    _require(len(pairs)>=16,'Too few distinct matching sites',matches=len(pairs))
    return np.array(list(pairs)),np.array(list(pairs.values()))


def solve(path, first, second, focal_px):
    """Reconstruct sparse points in camera-one coordinates, baseline length 1."""
    _require(type(first) is type(second) is int and 0<=first<second,
             'Expected increasing frame numbers','FRAME_RANGE')
    _require(type(focal_px) in (int,float) and 0<focal_px<1e7,
             'Expected a positive finite focal length in pixels','INVALID_CALIBRATION')
    try:
        a,b=_views(path,first,second)
        h,w=a.shape
        K=np.array([[focal_px,0,w/2],[0,focal_px,h/2],[0,0,1]],np.float64)
        u,v=_matches(a,b)
        params=cv2.UsacParams()
        params.randomGeneratorState=42
        params.isParallel=False
        params.confidence=.999
        params.threshold=1.2
        params.maxIterations=5000
        E,inliers=cv2.findEssentialMat(u,v,K,K,None,None,params)
        _require(E is not None and E.shape==(3,3),'No unique essential matrix')
        n,R,t,mask=cv2.recoverPose(E,u,v,K,mask=inliers)
        _require(n>=16 and n>=.35*len(u),'Inadequate positive-depth pose support',inliers=n,matches=len(u))
        i=mask.ravel()!=0
        x,y=u[i],v[i]
        _,plane=cv2.findHomography(x,y,cv2.RANSAC,2.)
        _require(plane is not None and plane.mean()<.93,
                 'A single plane or pure rotation explains the matches')
        P=K@np.column_stack((np.eye(3),np.zeros(3)))
        Q=K@np.column_stack((R,t))
        q=cv2.triangulatePoints(P,Q,x.T,y.T).T
        valid=np.abs(q[:,3])>1e-10
        xyz=q[valid,:3]/q[valid,3:]
        x,y=x[valid],y[valid]
        other=xyz@R.T+t.ravel()
        def project(pts):
            uv=pts@K.T
            return uv[:,:2]/uv[:,2:]
        px,py=project(xyz),project(other)
        e1=np.linalg.norm(x-px,axis=1)
        e2=np.linalg.norm(y-py,axis=1)
        ray2=other@R
        cosine=np.sum(xyz*ray2,axis=1)/(np.linalg.norm(xyz,axis=1)*np.linalg.norm(ray2,axis=1))
        angles=np.degrees(np.arccos(np.clip(cosine,-1,1)))
        keep=(xyz[:,2]>0)&(other[:,2]>0)&(angles>.5)&(np.maximum(e1,e2)<1.5)
        _require(keep.sum()>=16 and keep.sum()>=.5*n,
                 'Insufficient parallax or high reprojection error',valid_points=int(keep.sum()))
        _require(cv2.contourArea(cv2.convexHull(x[keep].astype('f4')))>.025*h*w,
                 'Matched points are too spatially concentrated')
        return dict(width=w,height=h,first=first,second=second,focal_px=focal_px,
                    K=K.tolist(),rotation=R.tolist(),translation=t.ravel().tolist(),
                    points=xyz[keep].tolist(),uv1=x[keep].tolist(),uv2=y[keep].tolist(),
                    projected1=px[keep].tolist(),projected2=py[keep].tolist(),
                    rms_pixels=float(np.sqrt(np.mean((e1[keep]**2+e2[keep]**2)/2))),
                    median_parallax_degrees=float(np.median(angles[keep])),
                    matches=len(u),pose_inliers=n,point_count=int(keep.sum()),
                    algorithm='SIFT, calibrated essential matrix, cheirality, triangulation',
                    assumptions=['static scene','centered principal point','square pixels','no lens distortion'],
                    units='camera baseline',origin='first camera',synthetic=False,
                    geometry='estimated from observed correspondences',
                    unknown=['metric scale','occluded geometry','lights','actor identities'])
    except cv2.error as exc:
        raise Failure('RECONSTRUCTION_FAILED','reconstruct',str(exc)) from exc
