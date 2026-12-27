# Editorial decisions · steps 6–12

Start with `master.json` from [Graph masters](graph-start.md). Try each operation independently. Send the operation inside `operations` as in this request.

```json
{"command":"dry_run","project":"master.json","output":{"width":192,"height":108,"fps":24,"delivery":{"preset":"h264"}},"operations":[{"op":"film_continuity","author":"Dani","values":{"observations":{"b":{"prop":"glass"},"a":{"prop":"empty"}}}}]}
```

Inspect `trace.choices` and `trace.synthetic`. Change `command` to `edit` and add a fresh `out` such as `review.json` to save a revision. Use `read` for values and history, `undo` to reverse an edit and `submit` followed by `qc` for delivery checks. Viewer preferences, reactions and notes are plain text in the project and its history. Share these files accordingly.

## 6. Dialogue and mix

```json
{"op":"film_performance","author":"Dani","values":{"beats":{"a":{"speaker":"Guide","language":"en","emotion":"urgent","priority":1,"take":"voice","synthetic":false,"repair":true,"words":[{"at":0,"end":"2/5","text":"Go"}],"breath":[{"at":"2/5","end":"49/100"}]}}}}
```

For this example add `"voice":"Take.wav"` to the master's sources before creation. Supply a recorded take covering the cues. Declare `synthetic:true` for a synthesized recording. Omit `take` to use the original sound. Cue times are local seconds. The trace gives absolute 48 kHz samples. Priority ranges from 0 to 1 and changes dialogue gain and attenuation of the original bed. `replace:true` removes the bed. Repair applies an 85 Hz high-pass filter. Translation and revoicing require supplied takes. Cue text and emotion are annotations.

## 7. Continuity review

```json
{"op":"film_continuity","author":"Dani","values":{"observations":{"b":{"prop":"glass","eyeline":"left"},"a":{"prop":"empty","eyeline":"left"}},"accept":{"b/a/prop":"Deliberate disappearance"}}}
```

Inspect each cut's source frame difference, pre-mix level over up to 100 ms, issues and unknowns. The jump test looks for visually similar, discontinuous edits from the same source. Wardrobe, prop, direction and eyeline checks compare supplied labels. Eyelines assume a reverse shot. Acknowledgments must match a reported issue and include a reason.

## 8. Synthetic regions and extensions

```json
{"op":"film_synthesis","author":"Dani","values":{"moments":{"b":{"extend":"1/8","regions":[{"kind":"remove","box":[0.45,0.39,0.52,0.55]},{"kind":"clean","box":[0,0.8,0.2,0.9]},{"kind":"sky","box":[0,0,1,0.18],"top":[0.07,0.15,0.24],"bottom":[0.78,0.44,0.2]}]}}}}
```

Supply normalized source rectangles as `[left,top,right,bottom]`. Removal uses local inpainting. Cleanup blurs the rectangle. Sky fills it with an RGB gradient. The engine extrapolates motion from the final observed pair for up to two seconds with silent audio. This needs discrete exposures and does not combine with world reprojection. Review synthetic intervals and regions in QC. Check occlusion edges by eye.

## 9. Compare hypothetical cuts

```json
{"op":"film_evolve","author":"Dani","values":{"seed":723,"population":6,"generations":4,"fitness":{"comprehension":2,"retention":1,"emotion":1},"moments":{"a":{"drop":0.05,"emotion":0.2},"b":{"drop":0.3,"emotion":0.9,"requires":["a"]}},"arc":[0.2,0.9]}}
```

Retention compounds the supplied drop probabilities. Comprehension counts moments whose prerequisites already appeared. Emotion scores closeness to the requested arc. The director provides these assumptions and fitness weights. Results describe a simulation only. Inspect `generations` and choose any recorded candidate with zero-based `select:[generation,rank]`. The default selects the highest score in the last generation.

## 10. Opt-in viewer version

```json
{"op":"film_viewer","author":"Dani","values":{"consent":true,"master_hash":"REPLACE_WITH_READ_PLAN_HASH","attention_seconds":"3/8","knowledge":0.1,"maximum_intensity":0.55,"moments":{"a":{"intensity":0.4,"explanation_until":0.6},"b":{"intensity":0.8}}}}
```

Use the `plan_hash` from `{"command":"read","project":"master.json"}` for the approved master. Collect consent separately. Rate every moment. This example excludes `b` and caps `a` at nine frames at 24 fps. Attention caps each moment, including generated extensions. A contradictory duration constraint fails compilation. Consent is an explicit assertion tied to the graph version.

## 11. Shared reactions

```json
{"op":"film_reactions","author":"Dani","values":{"consent":true,"events":[{"kind":"rewind","moment":"a","offset":"1/4","target":0},{"kind":"spoken","moment":"b","offset":"1/3","lag":"1/12","text":"This drags"}]}}
```

The application supplies voluntary pause, rewind, spoken or facial observations. No camera or microphone is activated. The engine subtracts the declared lag from the moment-relative position and records the corresponding presentation frame. This example maps to frames 18 and 6. Rewinds also report their destination. A note records timing only. It cannot establish what caused a reaction.

## 12. Learn and review a portable profile

These manifest names come from [the sequential proof](../tools/prove_frontier.py). Use existing graph exports and their QC files.

```json
{"command":"learn_taste","project":"master.json","manifests":["Step-01.mp4.manifest.json","Step-05.mp4.manifest.json"],"out":"Taste.json"}
```

Insert the returned `profile` object and `sha256` into this operation.

```json
{"op":"film_taste","author":"Dani","values":{"profile":{},"sha256":"REPLACE_WITH_LEARNED_DIGEST","approve":false}}
```

Inspect `trace.choices.film_taste.proposal` before changing `approve` to `true`. The model learns median displayed duration and relative position by meaning label. It caps proposed holds at available spans. Graph precedence still applies, and explicit minimum durations can extend the proposed holds. The digest checks profile integrity. Learning requires graph decisions, so a flattened video alone is insufficient.
