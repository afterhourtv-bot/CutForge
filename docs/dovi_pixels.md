# Open pixel analysis for Dolby Vision L1

CutForge open pixel analysis v1 measures the decoded HEVC base layer. It supplies shot boundaries and 12-bit L1 estimates for RPU generation. Its measurements are independent of Dolby CM Analyze. Official Dolby verification remains **PENDING** and artistic trims remain **PENDING LICENSE**. A separate RPU check uses dovi_tool.

## Reproduce a measurement

```python
from pathlib import Path
from cutforge.dovi_pixels import analyze

report = analyze(Path("master.mp4"), cuts=None, threshold=0.30, cm_version="4.0")
print(report["source_sha256"], report["cuts"], report["shots"])
```

Use one progressive, limited-range, 10-bit HEVC base layer with BT.2020 primaries, BT.2020 non-constant luminance matrix and ST 2084 transfer tags. The decoder accepts 4:2:0, 4:2:2 and 4:4:4 in MP4, MOV, Matroska or Annex B. HLG and untagged inputs fail the PQ check. Annex B lacks container timestamps, so its reported rate is a nominal estimate. Counts, cut positions and durations always use presentation-order frame numbers.

CutForge hashes the source file before and after reading. Each frame also carries SHA-256 of the decoded planar 10-bit YCbCr bytes in little-endian order. Compare these to the delivery QC frame hashes for the same pixel format. The analysis reads the full encoded raster including letterboxing. It neither applies dynamic metadata nor changes the master.

## From pixels to L1

1. Decode with FFmpeg at source precision. Reconstruct nonlinear float RGB using the source chroma location, bilinear upsampling and the BT.2020 matrix. Count RGB components outside nominal signal range on each side. Bound components to 0–1 for measurement only.
2. Measure the maximum RGB component per pixel in PQ signal space. Keep the minimum, arithmetic mean and maximum across all pixels for every frame. Separately, apply the ST 2084 EOTF per component and compute linear luminance using weights 0.2627, 0.6780 and 0.0593. Report luminance in cd/m². Peak luminance and peak MaxRGB are different measurements.
3. Take the extrema across all frames in a shot and the mean of the frame means. Quantize each unrounded PQ statistic by multiplying by 4095 and rounding to nearest, ties to even. The resulting codes appear in `raw_l1`.
4. Apply [libdovi's L1 bounds](https://github.com/quietvoid/dovi_tool/blob/main/dolby_vision/src/rpu/extension_metadata/blocks/level1.rs) to the RPU input. Minimum PQ lies in 0–12 and maximum PQ in 2081–4095. Average PQ lies between 819 for CMv2.9 or 1229 for CMv4.0 and one below the bounded maximum. Each shot names the affected fields in `clamped`. Dark material can hit both lower bounds. Read `raw_l1` and the nits measurements when evaluating source brightness.

## Scene boundaries

The detector reduces each frame by area to at most 64 × 36 pixels. It compares consecutive images and normalizes their RGB histograms with 64 bins per channel. With absolute differences taken elementwise, the score is

```text
S = min(1, mean(abs(B - A)) / max(0.05, mean(A), mean(B)))
H = sum(abs(histogram(B) - histogram(A))) / 2
score = min(1, 0.6 * S + 0.4 * H * min(1, 4 * S))
```

A score at or above the threshold begins a new shot. The spatial gate limits the effect of small changes crossing histogram bin edges. Flashes or fast pans may trigger cuts, while fades and visually similar cuts may be missed. The engine retains every frame score and `detected_cuts` for review. Set `cuts` to an explicit sorted list of zero-based shot starts to override detection. Frame zero is implicit. An empty list forces a single shot.

## Checks

Run `python -m unittest discover -s tests -p test_dovi_pixels.py -v` with FFmpeg, FFprobe and a 10-bit libx265 encoder available. The suite encodes a lossless test master from known 10-bit planes, checks decoded bytes, PQ and luminance values, rejects HLG, and compares results after repackaging as Annex B.
