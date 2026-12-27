# Dolby Vision metadata in CutForge 0.7.0.dev1

This development build extends the 0.6.0.dev1 agent engine. The same JSON requests work through the CLI, the single MCP tool and the existing HTTP bridge. The native library runs on the agent's Linux host. The standalone browser/WASM editor has no native runtime. Media and metadata stay on that host.

| Report field | Meaning |
| --- | --- |
| `dolby_vision.open_source.status` | **RPU built and verified with dovi_tool (open source)** only after native generation matches the CLI and every RPU parses. Imported streams use a readback label. |
| `dolby_vision.open_source.embedded` | True after HEVC injection, ffprobe and MP4 packet checks, extraction from the actual MP4 and binary comparison. |
| `dolby_vision.official_label` | **OFFICIAL DOLBY VERIFICATION: PENDING**. The legacy `verified` field remains false. |
| `dolby_vision.artistic_trims` | **PENDING LICENSE**. Notes survive in the project. Artistic trim execution is disabled. |

## Run locally

The bundled build targets x86-64 Linux with glibc 2.34 or newer. Use FFmpeg and ffprobe with libx265 Main 10 and Dolby Vision side data support. The reference run used Python 3.12, FFmpeg 7.1.6 and OCIO 2.6.0. From the extracted source root, use a virtual environment.

```sh
python -m pip install -c tools/verified-constraints.txt -e '.[cinema]'
chmod +x cutforge/_native/dovi_tool
python -m cutforge run --root . '{"command":"dovi_tools"}'
```

To rebuild from source, install a current stable Rust toolchain, run `python tools/build_dovi.py`, then install the Python package. The bootstrap checks the archive SHA-256 and executable SHA-256 of the Linux x86-64 musl CLI. An offline rebuild can use `CARGO_NET_OFFLINE=true python tools/build_dovi.py --archive /path/to/archive.tar.gz` with a populated Cargo cache. The included source has a locked dependency tree and third-party notices under `native/dovi`. The Linux package includes the executable and shared library. No network access is needed during RPU processing.

## Reproduce and inspect

The proof archive contains the full one-second PQ test movie, two independently rendered CM variants, XML, original and reimported binary RPUs, extracted RPUs, source clip, project revisions, command log and JSON manifests. The included project uses an original CutForge demo and two excerpts of source footage. The detector should find the single internal shot change at frame 12.

```sh
# Re-extract streams and regenerate XML-derived RPUs on the supplied proof.
PYTHONPATH=. python tools/verify_dovi.py /path/to/extracted-proof
# Re-render the whole proof from scratch into a new directory.
PYTHONPATH=. python tools/prove_dovi.py /path/to/fresh-directory
python -m unittest discover -s tests -p 'test_dovi*.py' -v
```

For the following requests use the proof directory as the project root. Use new output names. Each line is a complete request. Only the edit writes a new plan and revision log. Undo restores the previous project through inverse operations. Exports are immutable files and stay available for review.

```jsonl
{"command":"dovi_analyze","path":"base.mp4","cm_version":"4.0","threshold":0.3}
{"command":"dry_run","project":"base.json","operations":[{"op":"dovi_generate","source":"analysis","cm_version":"4.0"},{"op":"dovi_xml"},{"op":"dovi_inject"}]}
{"command":"edit","project":"base.json","operations":[{"op":"dovi_generate","source":"analysis","cm_version":"4.0"},{"op":"dovi_xml"},{"op":"dovi_inject"}],"out":"review.json"}
{"command":"read","project":"review.json"}
{"command":"submit","project":"review.json","out":"review.mp4"}
{"command":"qc","path":"review.mp4.manifest.json"}
{"command":"dovi_artifact","path":"review.mp4.manifest.json","kind":"xml","out":"review.xml"}
{"command":"dovi_inspect","path":"review.mp4","start":11,"count":2}
{"command":"undo","project":"review.json","count":3,"out":"previous.json"}
```

Use the manifest and output names returned by `submit`. A repeat submit of an existing job returns its original receipt. `render` requests a fresh export. `dovi_artifact` accepts `xml`, `rpu`, `reimported`, `config` and `effective` when available. The rpu and reimported outputs use extension .bin. Generator settings are JSON. The effective version includes resolved defaults, shots and bounded L1 values. The original input, edits and file references are also readable through `read`. External input hashes and native executable hashes enter the render job identity.

## Plan operations

The optional top-level `dovi` array is serialized in execution order. A new source starts a fresh chain. Each operation remains individually reversible. All timing is in zero-based presentation frames.

| Source operation | Accepted input |
| --- | --- |
| `{"op":"dovi_generate","source":"analysis","cm_version":"2.9","cuts":[12]}` | Measured master pixels. Omit cuts for automatic detection. An empty array forces one shot. Requires a PQ HEVC Main 10 delivery, original media, a supported ST 2086 display and MaxCLL/MaxFALL. |
| `{"op":"dovi_generate","source":"xml","path":"CutForge-Dovi-CM40.xml"}` | Local DolbyLabsMDF XML, one output and one video track. |
| `{"op":"dovi_generate","source":"json","config":{"length":24,"cm_version":"V40","profile":"8.1"}}` | Inline [generator config](https://github.com/quietvoid/dovi_tool/blob/2.3.5/docs/generator.md). This minimal example creates a sidecar. For measured L1 use the supplied .config.json contents. |
| `{"op":"dovi_generate","source":"hdr10plus","path":"hdr10plus.json","config":{"cm_version":"V40"},"peak":"max-scl"}` | Single-window HDR10+ JSON with scene summary, one record per frame. The summary supplies length and shots. Use `max-scl`, `histogram`, `histogram99` or `max-scl-luminance`. |
| `{"op":"dovi_import","path":"CutForge-Dovi-CM40.bin"}` | Existing RPU stream. |
| `{"op":"dovi_extract","path":"CutForge-Dovi-CM40.mp4"}` | RPU extracted from an existing HEVC source. |

After the source, append zero or more `dovi_edit` operations, optional `dovi_xml` and finally optional `dovi_inject`. The clear operation `{"op":"dovi_clear"}` removes the chain. A plan without injection saves its RPU in the manifest and leaves video samples untouched. For a standalone edit from the proof, use

```json
{"command":"edit","project":"base.json","out":"bars.json","operations":[
  {"op":"dovi_import","path":"CutForge-Dovi-CM40.bin"},
  {"op":"dovi_edit","config":{"active_area":{"presets":[{"id":1,"left":0,"right":0,"top":4,"bottom":4}],"edits":{"12-23":1}}}},
  {"op":"dovi_xml"},
  {"op":"dovi_inject"}
]}
```

The [binary editor](https://github.com/quietvoid/dovi_tool/blob/2.3.5/docs/editor.md) uses inclusive frame ranges. CutForge accepts mode, remove_cmv4, remove_mapping, min_pq, max_pq, level6, level9, level11, active_area, scene_cuts and balanced remove/duplicate operations. Overlapping ranges, external source_rpu paths, dropping L5, unsafe CM transfers, level255 edits and length changes are rejected. These are host constraints. Existing RPU inspection and extraction can read supplied L2 and L8 data. Generation, edits and embedding of those artistic controls are blocked.

Standalone operations work on immutable media. These produce new sidecars or raw Annex B HEVC, without audio or MP4 timing in the raw stream. The MP4 render path retains both.

```jsonl
{"command":"dovi_extract","path":"CutForge-Dovi-CM40.mp4","out":"check.bin"}
{"command":"dovi_inspect","path":"check.bin","start":12,"count":1}
{"command":"dovi_inject","path":"base.mp4","rpu":"check.bin","out":"check.hevc"}
```

## What each check establishes

* A Rust cdylib directly links [libdovi 3.5.0](https://crates.io/crates/dolby_vision/3.5.0) for parsing and generation. HDR10+ input uses the hdr10plus 2.1.5 crate. Generation independently runs the pinned [dovi_tool 2.3.5](https://github.com/quietvoid/dovi_tool/releases/tag/2.3.5) executable on the same input, checks the bytes and compares every exported JSON record to native parsing. These builds share upstream algorithms. Agreement cannot certify Dolby conformance.
* [Open pixel analysis](dovi_pixels.md) records per-frame brightness, cut scores, raw shot PQ statistics and clamped L1 codes. HDR10+ conversion is a different path. It takes the first frame of each scene, rounds nits to whole values, then applies the selected CM bounds. It does not translate HDR10+ tone curves into artistic trims.
* dovi_tool outputs JSON and CSV metadata. CutForge supplies the RPU-to-DVMD writer. The engine reimports the exact XML and compares all display fields, mapping, header, block order and CRC. Reordered blocks alone may change CRC. The comparison reports that difference separately. Metadata or mapping loss stops delivery.
* The XML writer covers Profile 8.1 identity mapping with L1, L5 and L6 for CMv2.9, plus L3, L9, L11 and L254 for CMv4.0. Output versions are 2.0.5 and 5.1.0 respectively. Input also accepts 4.0.2 and 5.0.0. This is a bounded interchange subset. Custom reshaping, external L10 targets, arbitrary extension blocks, asymmetric crops, changing global L6/L11/L254 and reference-mode L11 cannot round-trip here. Original XML packaging, titles and source IDs are outside the binary RPU comparison.
* dovi_tool can operate on existing dual-layer streams. Its generation profiles are 5, 8.1 and 8.4. It cannot synthesize a Profile 7 full enhancement layer from a single-layer master. CutForge delivery checks the pinned upstream single-layer 8.1 PQ or 8.4 HLG mapping and a clean Main 10 base. Inline HEVC editing restrictions in dovi_tool include range-specific active areas, RPU removal or duplication, scene flags and level transfer from a second RPU. CutForge uses the binary editor before injection.
* The muxer handles unfragmented constant-rate MP4 with one video track, four-byte HEVC NAL lengths and variable sample sizes. It preserves existing payloads and sample timing, adds the configuration record and checks every decoded RPU with ffprobe. Video samples, timing and all other tracks are hashed before and after muxing. The engine re-extracts the RPU after muxing and compares all bytes. Final QC decodes the delivered file. A mismatch stops the export.
* The official `dolby_analysis` operation stays isolated. An installed Metafier can consume the exact exported XML via `{"command":"dovi_metafier","path":"review.xml"}`. When discovered on PATH or via the host's absolute `CUTFORGE_METAFIER`, XML delivery attempts `--version` and `--validate`, captures the result and checks XML integrity. Real execution remains untested in this environment. The manual review decision and official status remain separate. [Dolby validation guidance](https://professionalsupport.dolby.com/s/article/Dolby-Vision-Quality-Control-Metadata-Master-Mezzanine).
* The verification fixture is short. The native bridge materializes full RPU metadata in memory and the manifest stores artifacts inline. The XML import limit is 16 MB. Benchmark longer programs and playback devices separately.
