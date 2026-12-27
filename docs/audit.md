# Cinema audit · baseline v0.1.0

The comparison uses the original CutForge engine, including the agent commands, mobile app and native renderer. The reference source was a four-frame 1024 × 64 FFV1 file at 24 fps. Each scanline carried Y codes 0 through 1023 and neutral Cb/Cr 512 with limited-range BT.709 tags.

| Area | Observation before changes | Required evidence |
| --- | --- | --- |
| Image | 256 unique values among 877 legal steps. Maximum normalized error 0.0019742784. The decoder produced BGR8, get() clipped to [0,1] and the browser read canvas bytes. No named ACES processors or CDL. | Compare legal and extended values to the analytic ramp, check an EXR and frozen Academy transforms, exercise external grades. |
| Grading | Serial effects existed but offered scalar controls, a generic glow and independent pixel noise. No grade identity, bypass, log ranges, qualifiers, halation or channel curves. | Neutrality, isolated channel response, operation order and spatial response of film effects. |
| Monitoring | OpenCV analysis decoded again. No delivery scopes from the frame used by render. | Compare bins, positions and clipping counts to known float patches and a gray ramp. |
| Edit and mix | Rational frame clock and independent audio edits already worked. Compositions nested video only. No timecode drop rules, embedded start, explicit delivery profiles or per-clip meter report. | Timecode roundtrips across skip points, distinct audio boundaries, nested trim, measured post-encode loudness. |
| Delivery | MP4 meant 8-bit H.264 and MOV meant ProRes HQ. Both were always tagged Rec.709. No DNxHR, HEVC, HDR metadata verification or cinema sequence. | Decode real exports, check profiles, pixel formats, tags, frame count, static metadata and XYZ reference samples. |
| Proof | 43 passing Python tests, 1 sandbox-restricted listener test, Rust and WebAssembly frame tests. No common end-to-end reference clip. | Generate reference source, retain numerical tolerances and fail closed on mismatches. |

The term browser refers to the portable app. The cinema renderer runs on the machine selected by an agent with command execution. It may run independently of the user's computer. Codec support, host memory and mobile permissions are distinct from numerical equivalence. A preview, a container check and a final master measure different things.

## Local release 0.2.0

The initial revision was 8503c43. The reference ramp now retains 877 legal values. On the four-frame control, maximum absolute RGB error including the two out-of-range tails measured 5.934 × 10⁻⁸ or less. Every histogram, waveform, vectorscope and false-color comparison passed, including the two negative controls. See [proof](proof.md) for reproduction.

The release run completed 136 Python tests and skipped one live loopback test because TCP bind was unavailable. Five Rust tests and the WASM fixture suite passed. Package checks used a simulated DOM and real WASM and MP4 tables. These checks do not establish physical-device compatibility. The tool contract remains one MCP tool, 14 commands, and 11 edit operations. The portable browser recipe is separate.

The 240-frame Umbra review render used the original PNG scene plates. Its broadcast mix measured −22.99 LUFS in PCM and −23.03 LUFS after AAC. Before video clipping, 15 frames had sub-black components in the fades (minimum −0.000831), with no over-white components (maximum 0.929162). The review copy is 8-bit H.264. The 10-bit masters, 12-bit TIFF output, static metadata, and 32-bit linear 3D EXR path were tested independently. The review render began before the final muxer changes. Setting its missing color metadata to Rec.709 after muxing left both decoded stream hashes unchanged.
