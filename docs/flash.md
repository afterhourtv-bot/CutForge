# Photosensitivity screening

CutForge scans every decoded progressive frame at its delivered resolution. For a new delivery inspect `qc.photosensitivity` in the render manifest. For an existing limited-range movie or CutForge cinema handoff, request a fresh measurement.

```json
{"command":"feedback","path":"delivery.mov"}
```

Read `photosensitivity.status` together with `flags` and `limitations`. A `review` status means the scan found a candidate interval. A `limited` status signals uncertainty about the display model even when the scan found no candidates. A `no_alerts` status means this screen found no candidates under its assumptions. **No result certifies safety.** Review the numerical evidence and use the distributor’s required professional testing process. Do not loop suspect footage to investigate a warning.

## Reading the measurements

Each flag records a zero-based, half-open frame interval from `start` through `end - 1`, a `kind` and a `reason`. For frame 300 at 30000/1001 fps, the time is 10.01 seconds. The `luminance`, `red` and `combined` objects report the following quantities.

| Field | Measurement |
| --- | --- |
| `transitions`, `flashes` | Number of candidate changes and completed opposing pairs above the area threshold |
| `max_transitions_1s`, `max_flashes_1s` | Highest counts in any sliding one-second interval, using the exact frame rate |
| `max_transition_fraction`, `max_flash_fraction` | Largest simultaneous fraction of the raster, even below the alert threshold |

The technical reference is [ITU-R BT.1702-3, Annex 1 Guideline 1 and Annex 2](https://www.itu.int/dms_pubrec/itu-r/rec/bt/R-REC-BT.1702-3-202311-I%21%21PDF-E.pdf). See also the [ITU edition record](https://www.itu.int/rec/R-REC-BT.1702-3-202311-I/en).

- A pixel must change by at least 20 cd/m² in the low-luminance range. For HDR with both levels at or above 160 cd/m², Michelson contrast must exceed 1/17. SDR uses the 20 cd/m² difference throughout as a conservative extension.
- The scan tracks increases and decreases at each pixel, retaining extrema across frames. Each opposing pair counts once on completion. Concurrent changes must cover more than a quarter of the raster. The combined detector takes the spatial union of the luminance and red masks.
- A fourth completed flash in a rolling second produces `flash_rate`. A seventh transition prompts an additional `transition_rate` review, even if its pair remains incomplete. A run of flashes extending beyond five seconds with inter-flash gaps under a second produces `prolonged_activity`. The latter two alerts are conservative implementation choices. There is no separate 50 or 60 Hz spacing exemption in this screen.
- The ITU recommendation leaves saturated-red detection open to interpretation. CutForge uses the [WCAG 2.2 working definition](https://www.w3.org/TR/WCAG22/#dfn-general-flash-and-red-flash-thresholds) as a numerical guide. It checks adjacent frames for entry into or exit from linear red share R/(R+G+B) ≥ 0.8 and a CIE 1976 u′v′ distance greater than 0.2. Black takes the display white point for this calculation.

## Display model and limits

The scan simulates emitted light from decoded RGB and the tagged primaries. It confines the display simulation to nominal signal limits. The separate gamut report retains illegal levels. For SDR it uses 200 cd/m² and gamma 2.4, for ST 2084 PQ it uses 10,000 cd/m², and for HLG it uses an inverse OETF and system gamma 1.2 at 1,000 cd/m². The cinema estimate uses projected P3 at 48 cd/m² with gamma 2.6. Cinema falls outside the television assumptions, so it always carries a limitation. Unknown tags also trigger a limitation.

Gradual colour changes and motion can defeat a threshold crossing or trigger unnecessary reviews. The implementation measures corresponding pixel positions without motion compensation, cropping for overscan or modelling viewing distance. It assumes constant-rate progressive pictures, nominal display behaviour and no viewing-device tone mapping. Repetitive pattern detection under Guideline 2 requires a separate review. Regional rules and an actual display chain may give different results.

Run `python -m unittest discover -s tests -p test_flash.py -v` for the in-memory numerical checks. These include Annex 2 Table 1 signal levels, opposing changes with constant frame mean, red at constant luminance, the strict area boundary, HDR contrast and fractional timing. The tests do not create or play a flashing video.
