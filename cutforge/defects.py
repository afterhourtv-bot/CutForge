"""Persistent isolated-sample screen. A defect in the delivered raster is a review candidate."""
from __future__ import annotations

import math

import cv2
import numpy as np


# The center must stand clear of every neighbor. This rejects straight edges,
# corners, subtitles with connected strokes and regular checkerboard detail.
_RING = np.ones((3, 3), np.uint8)
_RING[1, 1] = 0
_GAP = 128
_DRIFT = 16
_CAP = 4096


class PersistentPixels:
    """Track bounded sparse runs, including runs starting late in a programme.

    Check luma at picture resolution plus the *native* chroma sample grid so a
    single damaged 4:2:0 sample is reported once, with its 2x2 display footprint.
    """
    def __init__(self, fps):
        self.minimum = max(5, math.ceil(fps / 4))
        self.current = {}
        self.results = []
        self.frames = self.total = self.skipped = 0

    def _finish(self, key, run):
        if self.frames - run[0] < self.minimum:
            return
        self.total += 1
        if len(self.results) >= _CAP:
            return
        plane, y, x = key
        first, low, high, sign, gap, near_min, near_max, sx, sy = run
        kind = ("stuck_chroma" if plane != "Y" else
                "dead" if sign < 0 and high <= 108 else
                "hot" if sign > 0 and low >= 896 else "stuck")
        self.results.append(dict(x=x*sx, y=y*sy, width=sx, height=sy, plane=plane,
                                 start=first, end=self.frames, kind=kind, code_min=low,
                                 code_max=high, minimum_separation=gap,
                                 nearest_neighbour_change=near_max-near_min))

    def update(self, y, chroma=None, step=(1, 1)):
        planes = [("Y", y, 1, 1)]
        if chroma is not None:
            planes.extend((name, a, *step) for name, a in zip(("Cb", "Cr"), chroma))
        new = {}
        for name, values, sx, sy in planes:
            if values.size < 2:
                continue
            data = values.astype(np.float32, copy=False)
            high = data - cv2.dilate(data, _RING, borderType=cv2.BORDER_CONSTANT)
            low = cv2.erode(data, _RING, borderType=cv2.BORDER_CONSTANT) - data
            points = np.flatnonzero((high >= _GAP) | (low >= _GAP))
            self.skipped += max(0, len(points) - _CAP)
            for point in points[:_CAP]:
                row, col = divmod(int(point), data.shape[1])
                key = name, row, col
                code = int(data[row, col])
                sign = 1 if high[row, col] >= _GAP else -1
                gap = int(high[row, col] if sign == 1 else low[row, col])
                near = code - sign*gap
                prior = self.current.pop(key, None)
                if prior:
                    start, lo, hi, old_sign, minimum, a, b, _, _ = prior
                    lo, hi = min(lo, code), max(hi, code)
                    if old_sign == sign and hi-lo <= _DRIFT:
                        new[key] = (start, lo, hi, sign, min(gap, minimum),
                                    min(near, a), max(near, b), sx, sy)
                        continue
                    self._finish(key, prior)
                new[key] = (self.frames, code, code, sign, gap, near, near, sx, sy)
        for key, run in self.current.items():
            self._finish(key, run)
        self.current = new
        self.frames += 1

    def report(self):
        for key, run in self.current.items():
            self._finish(key, run)
        self.current.clear()
        status = ("incomplete" if self.skipped else "insufficient_frames" if self.frames < self.minimum
                  else "candidates" if self.total else "none_detected")
        return dict(status=status, warning=status != "none_detected", count=self.total,
                    frames_screened=self.frames,
                    candidates=self.results, truncated_runs=self.total-len(self.results),
                    skipped_sample_observations=self.skipped,
                    thresholds=dict(minimum_run_frames=self.minimum, minimum_gap_codes=_GAP,
                                    maximum_drift_codes=_DRIFT, max_points_per_plane_per_frame=_CAP,
                                    dead_max_y=108, hot_min_y=896),
                    method="Isolated 10-bit sample separated from all available 8-neighbours "
                           "at fixed top-left pixel coordinates over a consecutive frame run.",
                    limitations="Review candidates, including intentional single-pixel graphics. "
                                "Clusters or moving defects may be missed. Count is runs, not sensors.")
