# CutForge agent engine

This branch builds on the saved Python and Rust source release 0.2.0. The standalone browser app in the source archive is that baseline. The changes below are in the Python engine accessed through the same single MCP tool, CLI and local bridge. The JSON examples use the CLI request body. Wrap it in the existing `data` argument for MCP. Media stays local. Use a separate project directory and relative paths.

## 1. Trust

```json
{"command":"init","path":"shot.mp4","out":"edit.json"}
{"command":"dry_run","project":"edit.json","operations":[{"op":"split","id":"v1","at":24,"right_id":"v2"}]}
{"command":"edit","project":"edit.json","out":"next.json","operations":[{"op":"split","id":"v1","at":24,"right_id":"v2"},{"op":"set","id":"v2","values":{"effects":[{"op":"grain","seed":723,"amount":0.014}]}},{"op":"configure","values":{"delivery":{"preset":"prores_422_hq"}}}]}
{"command":"read","project":"next.json"}
{"command":"undo","project":"next.json","count":2,"out":"earlier.json"}
{"command":"scopes","project":"next.json","at":"00:00:01:00"}
{"command":"frame","project":"next.json","at":24,"out":"grab.png"}
{"command":"submit","project":"next.json","out":"proof.mov"}
{"command":"feedback","path":"proof.mov"}
```

`dry_run` returns indexed errors, warnings and source handles. Check `valid` before proceeding. Subsequent checks use the last valid state. For a transition, the dry run reports its required and available handles. A failed command has a legacy message in `error` and a structured `failure` with code, operation, message and applicable index. The Python API raises `trust.Failure` with the same detail.

`configure` updates named top-level fields. Use `set` for clip fields. Both accept nested values as complete replacements. Every revision is plain JSON. Commit its adjacent `.ops.json` too. Undo replays inverse field edits and list splices, verifying before and after hashes. A stale log is rejected. Read returns the resolved seed settings and the forward log. Default grain and scene seeds are zero.

`submit` is idempotent within a project root. The identity includes the canonical SHA-256 of the normalized plan, content hashes of inputs and the container. A repeat returns the first verified destination. Output names do not create new job identities. A missing or changed delivery is an error. The legacy `render` command still requires a fresh path, so it can independently reproduce the same job. Both inspect decoded samples before returning. Keep the hidden local job receipts out of version control. The manifests include per-shot hashes of the final composite during each shot, including overlaps. Determinism is measured with the same codec builds, CPU, dependencies and fonts. Specify font assets for portable title layout.

Waveform and RGB parade return column statistics. Vectorscope includes chroma and radius statistics. The nominal 10-bit luma range is 64–940. Frame ranges are half-open. A black frame has at least 99% of its luma samples at or below 73. Freeze detection uses bounded adjacent code differences. Silence means both channels remain within −60 dBFS for at least 100 ms. These are observations for agent review.

## 2. Media and time

```json
{"command":"ingest","path":"capture.mov","rate":"30000/1001"}
{"command":"proxies","project":"edit.json","divisor":4}
{"command":"edit","project":"next.json","out":"online.json","operations":[{"op":"configure","values":{"proxy_mode":false}}]}
{"command":"edit","project":"mix.json","out":"faded.json","operations":[{"op":"crossfade","left":"a1","right":"a2","samples":960,"alignment":"center"}]}
```

Ingest checks decoded timestamps, returns the original for constant cadence and a verified lossless intermediate with a warning for VFR. Use the returned path in assets. Init ingests automatically. Preserve relative paths when moving a project, including its originals and proxy files. Execute the operations returned by `proxies` with `edit` to register and enable them. Divisors are 2, 4, 8 or 16. Original media is required for checksum validation and audio. Each exported clip is labelled in `media_usage`. HDR metadata passthrough requires originals.

Rates are rational strings. Use `00:01:00;02` for the first label of minute one at 30000/1001 drop frame. Sample offsets `start_samples`, `end_samples` and `in_samples` adjust frame boundaries at 48 kHz. A crossfade uses actual media handles and complementary sine and cosine envelopes. Alignment defaults to auto and can be center, start or end.

Video layer `xmp` uses [XMP Dynamic Media](https://developer.adobe.com/xmp/docs/xmp-namespaces/xmp-dm/) names in JSON. Marker start and duration count frames from the shot start. Trims and splits rebase visible markers. Source timecode stays fixed. The mapping stores metadata in the project, without modifying original files.

```json
{"op":"set","id":"v1","values":{"xmp":{"xmpDM:scene":"1","xmpDM:shotName":"Entrance","xmpDM:startTimecode":{"xmpDM:timeValue":"01:00:00;00","xmpDM:timeFormat":"2997DropTimecode"},"xmpDM:markers":[{"xmpDM:startTime":7,"xmpDM:name":"Look","xmpDM:comment":"Check focus"}]}}}
```

## 3. Interchange

Install the `interchange` extra for OTIO and binary AAF. Keep the source, project, and sidecars together.

```json
{"command":"export_otio","project":"edit.json","out":"edit.otio"}
{"command":"import","path":"edit.otio","out":"return.json"}
{"command":"import","path":"cuts.edl","rate":"30000/1001","relink":{"AX":"capture.mov"},"out":"cuts.json"}
{"command":"import","path":"picture.aaf","relink":{"Picture":"capture.mov"},"out":"picture.json"}
{"command":"import","path":"edit.fcpxml","relink":{"r2":"capture.mov"},"out":"final.json"}
```

A successful import creates a candidate plan, even with offline sources. Inspect the adjacent `.conform.json` and run `dry_run` before delivery. Existing projects can apply the returned `adopt` operation and undo it through the log. OTIO carries standard timing and references plus an extension containing original CutForge settings. It restores that extension only when the standard timeline fingerprint is unchanged. External effects, nested structures, transitions and metadata have limited mappings. Conform notes identify locations, the unsupported features detected, and what was done. AAF requires a single unambiguous composition. The adapters never download linked media. Compare a reference export before relying on a conversion.

## 4. Finishing

See [Finishing](finishing.md) for tested ACES, LUT, CDL, grading and gallery examples. Video effects in a layer or the timeline are executed in array order. Clip temporal noise reduction reads neighboring source frames before the spatial grade. Optical flow synthesizes intermediate instants. A tracked power window uses calibrated XYZ landmarks, a supplied camera matrix and their observed 2D positions. The solver reports fit error. It requires observations from the operator or tracker. See tools/prove_finishing.py for exact values and an archive check against all float32 pixels.

```json
{"op":"set","id":"v1","values":{"retime":"optical_flow","speed":0.5,"temporal_nr":{"strength":0.55,"radius":1}}}
{"op":"configure","values":{"effects":[{"op":"print_stock","amount":0.25},{"op":"grain","amount":0.008,"seed":122},{"op":"halation","radius":4,"threshold":0.35,"amount":0.2},{"op":"bloom","radius":6,"threshold":0.4,"amount":0.08},{"op":"gate_weave","seed":808,"horizontal_px":0.5,"vertical_px":0.15}]}}
{"command":"archive","project":"edit.json","out":"AP0"}
```

The print response is a generic model. The archive stores RGB float32 OpenEXR frames in ACES2065-1 with AP0 chromaticities and a checksum manifest. External finishing facilities may require different packaging.

Use delivery preset hevc10 with a matching PQ output transform for single-window HDR10+ scenes. For mastering chromaticities, ST 2086 luminance and the MaxCLL/MaxFALL fields, follow tools/prove_hdrplus.py. A source asset ID in delivery.hdr requests passthrough. An explicit block authors new data. Only carry existing values across an edit if they still describe the resulting pictures. HLG uses hlg1000. The proof checks independently decoded tags on every picture. Display calibration and device interoperability require separate checks.

```json
{"op":"set","id":"v1","values":{"dolby_trims":[{"target_nits":100,"gain":0.1}]}}
{"command":"trim_review","project":"pq.json"}
{"command":"dolby_analysis","project":"pq.json"}
```

Per-shot trim notes record target luminance and normalized operator intentions from −1 to 1 for lift, gain, gamma, saturation, chroma_weight and tone_detail. Review returns absolute PQ composite measurements and the exact notes. These are planning controls only. No trims are embedded or applied. The optional Dolby command requires an installed CM Analyze executable or host wrapper at CUTFORGE_CM_ANALYZE accepting a source MP4 and output XML path. This integration remains unverified with the licensed tool. Missing dependencies return a typed error. No Dolby deliverable is certified.

Use configure with mix.preset. Targets are EBU R128 broadcast −23 ±1, ATSC A/85 −24 ±2, Netflix −27 ±2 with marked dialogue, streaming −14 and podcasts −16. Limits are −1 dBTP, except Netflix at −2 dBTP. The Netflix gate uses role=dialogue intervals or explicit mix.dialogue_intervals. Inspect whole-program loudness too. This test does not certify platform acceptance.

## 5. Editing

A video clip can declare a track name. It defaults to V1. Audio defaults to A1. Compositing follows the layers array. Project tracks specify switches by name. Lock protects the timeline edits on a track. An explicit unlock allows later edits. Nested timelines use comp with frames, layers and audio. A list of layers also works. Adjustment clips process all underlying layers for the duration, optionally with a mask or animated opacity. Use frame numbers relative to each clip for animation. The outgoing key may declare hold, linear, smooth or four cubic Bézier coordinates in [0,1]. Positive speed ramps integrate a piecewise speed curve with rational arithmetic. Constant negative speed is available separately for reverse.

```json
{"op":"configure","values":{"tracks":{"V1":{"kind":"video","lock":false},"DX":{"kind":"audio","solo":true}},"markers":[{"at":12,"note":"Review overlap"}]}}
{"op":"set","id":"v1","values":{"speed_ramp":[[0,0.5,"smooth"],[12,1.5],[24,1]],"opacity":[[0,0,[0.25,0.1,0.25,1]],[10,1]]}}
{"op":"transition","type":"cross_dissolve","left":"v1","right":"v2","duration":8,"alignment":"center"}
{"op":"transition","type":"fade_in","id":"v1","duration":6}
{"op":"add","track":"layers","clip":{"id":"tone","adjustment":true,"start":0,"duration":12,"effects":[{"op":"grade","gain":1.05}]}}
{"command":"trim_preview","project":"edit.json","at":24,"radius":2,"operations":[{"op":"roll","left":"v1","right":"v2","delta":1}]}
```

Pair transitions support cross_dissolve, dip_black, dip_white, wipe and smooth_cut. Wipe direction can be up, down, left or right. Start, center and end alignments use media handles reported in dry_run. Fade in and out operate on one clip at the respective edge. Trim preview returns two sets of numerical scopes and thumbnails around a playhead, without saving. See tools/prove_editing.py for roll, slip, slide, ripple, extend_to_playhead and verified undo examples. Slip uses source frames. The other trim deltas count timeline frames.

Mixer channel inserts support pan, gain_db, filters, EQ and dynamics. One dry route leads to a bus or master. Delay and stereo reverb sends are post-fader and return to master. Leave timeline space for tails. Dialogue ducking uses the post-clip dialogue signal before channel effects. Read the channel, bus and return meters in the export. The proof script contains a full routing example.

Offline assist uses the assist and cinema extras. Ingest returns candidate scene boundaries and a proposed list of splits. Speech recognition is US English with the bundled PocketSphinx model. Word times and spectral speaker clusters are estimates. Correct them before final captions. Provide a reviewed transcript as words to create subtitle edits and SRT. Smart reframe follows contrast, edges and motion. RNNoise reduces background noise on spoken material. It cannot isolate overlapping voices. The optional 2× model fits a seeded luminance residual network to a downsampled version of the first source frame. This is an estimated reconstruction. Inspect the returned diagnostics and verify the results. All generated media stays in the project directory.

```json
{"command":"transcribe","path":"speech.wav","model":"pocketsphinx","speakers":1}
{"command":"subtitles","project":"edit.json","out":"words.srt","words":[{"word":"Hello","speaker":"S1","start_ms":0,"end_ms":400}]}
{"command":"isolate","project":"edit.json","id":"a1","out":"voice.wav","model":"rnnoise"}
{"command":"upscale","project":"edit.json","id":"v1","out":"frames","model":"internal-2x","seed":19}
{"command":"reframe","project":"edit.json","id":"v1","width":1080,"height":1920,"smoothing":5}
```

Apply each proposed operations list using edit. Request subsequent operations against the resulting revision. Undo changes the asset reference and leaves written media intact. The two proofs in tools/prove_editing.py and tools/prove_assist.py use a local flite voice and the bundled sample, and require an FFmpeg build with flite.

Each assist proposal includes settings and settings_key. Read project.assist[settings_key] to check the source hash, model, seed and controls that apply. Changing these records alone does not rerun the model. Generate a new asset and apply the returned operations to change the treatment.

Paired transitions use the same video track and matching blend modes. A shot cannot have overlapping transition windows. Ripple changes the selected track. Extend refuses to overwrite another clip. Animated slips which cannot retain a nonnegative source origin fail explicitly. The optional signed picture offset preserves the source clock across head extensions.

## 6. Delivery and quality control

```json
{"command":"runtime"}
{"command":"presets"}
{"command":"edit","project":"edit.json","out":"queue.json","operations":[{"op":"configure","values":{"render_queue":[{"name":"Master","profile":"broadcast","out":"master.mov"},{"name":"Online","profile":"streaming","out":"stream.mp4"}]}}]}
{"command":"quote","project":"queue.json"}
{"command":"queue","project":"queue.json"}
{"command":"qc","path":"master.mov.manifest.json"}
{"command":"undo","project":"queue.json","out":"no-queue.json"}
```

Rows resolve in order against the same base edit. Inspect presets to see the codec, audio target and extension. The named platforms are editorial starting points. Explicit values override complete top-level delivery, color, width, height, mix or proxy_mode fields. Quoting validates each destination without encoding. Its time and size estimates are heuristics. Optional calibration.seconds_per_megapixel, calibration.bytes_per_pixel and calibration.startup_seconds let the agent provide measured coefficients. No paid service is contacted. CPU load, content complexity and encoder behavior affect accuracy.

Queue execution preflights every row and runs one job at a time. A job failure returns the row name, index, underlying cause and completed results. Retrying the same plan with unchanged inputs on the same runtime reuses those receipts. A later job with the same plan, media, runtime and container reuses the original path. Undo removes the queue operation from the project. It leaves output files untouched.

The runtime fingerprint includes Python source hashes, core dependency versions and FFmpeg, FFprobe and OpenCV build fingerprints. The plan hash itself is independent of the runtime. Inspect runtime and same_runtime when verifying a stored report. Reproduction depends on the same codecs, fonts, architecture and libraries. Preserve any external tools as well, especially the [IMF toolchain](imf.md). Reading a local checksum receipt does not authenticate provenance.

A verified delivery has a sibling .manifest.json file. Every render collects per-frame and per-shot hashes from decoded content, duration, audio measurements, HDR and color fields where applicable, proxy flags, black and freeze spans, silence, gamut excursions, persistent pixel candidates and a [photosensitivity screen](flash.md). The engine reports agent_review_required. A missing or incomplete QC measurement blocks delivery. The review decision belongs to the agent. Candidate detection cannot certify safety, monitor calibration or distributor acceptance.

The IMF preset supports a single SDR Application 2E profile, 1920×1080, 24 fps, BT.709, 10-bit 4:2:2 JPEG 2000 with 24-bit 48 kHz stereo. Verify a matching package with the following command.

```json
{"command":"imf_verify","path":"CutForge-IMF"}
```

The cinema preset produces a [DCP-ready image sequence](dcp.md), not a packaged DCP. The evidence uses 2048×858 Scope, 24 fps, 12-bit XYZ TIFF. The flash model flags the cinema projection assumption as limited. tools/prove_delivery.py renders three movie formats and the cinema sequence. tools/prove_review.py demonstrates reading a real gamut warning, testing an explicit grade and undoing it.

### Dolby Vision status

Version 0.7 adds [RPU delivery and separate verification evidence](dovi.md). The original `dolby_analysis` command still targets CM Analyze exclusively. Use `dovi_analyze` for the open pixel measurements.

**Artistic trims remain PENDING LICENSE.** Trim notes are retained for readback and undo. Execution is disabled. Unverified CM Analyze and Metafier checks are reported as NOT RUN, with null version fields. The analysis command has no substitute analyzer. Use Dolby's official Linux suite for validation. The editor does not sign into a Dolby account. See [Dolby Vision Professional Tools](https://professional.dolby.com/content-creation/dolby-vision-for-content-creators). No authorized XML or licensed trim session was available for these tests.

### Reproduction

The Python engine is the development build in this archive. The older standalone extension and Rust sources are unchanged. Use a fresh virtual environment with Python 3.12 and the documented FFmpeg build.

```bash
python -m pip install -c tools/verified-constraints.txt '.[cinema,interchange,assist,mcp]'
python -m cutforge run --root . '{"command":"health"}'
python -m unittest discover -s tests -v
node tests/native.mjs
python tools/prove_trust.py /tmp/cf-trust
python tools/prove_media.py /tmp/cf-time
python tools/prove_interchange.py /tmp/cf-conform
python tools/prove_finishing.py /tmp/cf-color
python tools/prove_hdrplus.py /tmp/cf-hdr
python tools/prove_trims.py /tmp/cf-hdr
python tools/prove_loudness.py /tmp/cf-sound
python tools/prove_editing.py /tmp/cf-trims
python tools/prove_assist.py /tmp/cf-assist
python tools/prove_delivery.py /tmp/cf-delivery
python tools/prove_review.py /tmp/cf-delivery
python tools/prove_imf.py /tmp/cf-imf
```

Start each proof with a new directory. The trim review uses the HDR proof folder and the delivery review uses the queue proof folder. Some tests require optional tools. Check any skips and install the dependencies in docs/imf.md for the complete integration test.
