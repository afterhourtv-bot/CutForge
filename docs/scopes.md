# Reading the delivery scopes

Set `"scopes":true` on a project and run the existing `review` command with an `at` frame. The response includes the panel and numerical excursion counts. Without this setting, review retains its five-frame comparison. The monitor samples the same display-referred float32 RGB as the master, after the output transform and before delivery clipping. The separate cut detector's downsampled source histogram is a navigation aid.

- The waveform accumulates all pixels by source column and nearest normalized 10-bit signal bin. Bin 0 is black and bin 1023 is reference white, even for legal-range sources. A legal-range Y code is 64 + 876 Y′. Counts outside [0,1] appear at the edge and are reported separately.
- Histogram rows are R′, G′, B′ and Y′, each 1,024 bins. Per-channel excursions include saturated RGB that luma can miss.
- The vectorscope uses normalized Cb = (B′−Y′)/(2−2 Kb) and Cr = (R′−Y′)/(2−2 Kr). Bins run from −0.5 to +0.5, with neutral at 256,256. The panel displays Cr increasing upward. P3 uses the indicated white point's luma coefficients, not a broadcast transport matrix.
- False color maps output signal levels. Boundaries are 0, 5, 18, 40, 55, 75, 95 and 100 percent. Black and white are legal. Purple and red flag excursions. This is a named signal scale. A camera-specific skin target or linear 18% exposure chart needs its own transfer function.
- PQ and HLG scope values represent nonlinear signal, not display luminance in nits. Monitor values describe the frame entering the encoder. Inspect decoded masters for quantization and codec overshoots.

Use `cutforge.scopes.measure(image, matrix)` in regression tests for exact count arrays. Float64 accumulation arithmetic avoids bin shifts from intermediate rounding. The source buffer stays float32. The tests use known primary chroma positions, a neutral ramp and boundary excursions. The flattened dashboard uses display pixels only after accumulating the numerical arrays.
