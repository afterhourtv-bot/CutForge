"""Build an offline inspection page from measured release proof files."""
from pathlib import Path
import base64,hashlib,html,json,sys

CASES=[
('Graph master','Changing a meaning weight reversed the two shots. Undo restored the original master hash.','Existing timeline projects retain their original editing model. The graph compiler uses explicit weights, exclusions and precedence.'),
('Continuous sampling','A 180° shutter and a zero-width shutter produced different movie hashes at 30000/1001 fps.','Flow estimates between observations. The renderer cannot recover unobserved movement or unlimited detail.'),
('World reconstruction','Two calibrated views of a rendered 3D fixture yielded 1,430 reconstructed points and 0.0144 px RMS reprojection error.','The fixture tests sparse geometry. Relighting and camera moves are estimates. Hidden surfaces and arbitrary actor movement remain unresolved.'),
('Semantic search','Measured ten seconds of media. The reviewed object and place annotation matched second 2.','Faces, motion, speech and quality are estimates. Identity, emotion, action and other semantic labels need annotations.'),
('Intent solver','A 30-frame cut hit −16.038 LUFS and passed the decoded legal-range test after a margin correction.','Specific duration, framing, loudness and gamut constraints are supported. Safe midtones are protected without an automatic skin classifier.'),
('Performance audio','The supplied test voice starts at sample 24,000. The original bed drops 18 dB and an 85 Hz high-pass filter processes the take.','Timing and priority drive the mix. Translation, breath labels and alternate performances must be supplied. No voice cloning.'),
('Continuity','A candidate jump cut, a source audio change and four authored mismatches were identified. An exception keeps the reviewer’s reason.','Compares source endpoints and supplied continuity observations. It cannot inspect a costume or actor’s gaze automatically.'),
('Synthetic regions','The cut added three motion-extrapolated frames. The report locates an inpainted rectangle, a softened region and a gradient sky.','Masks are supplied. Simple reconstruction and image processing do not infer scene semantics.'),
('Candidate selection','A fixed seed produced four ranked generations of six candidates. The winner matched the independent A → B export.','The director supplies fitness weights, an arc and assumptions. Scores are simulated. No audience study was conducted.'),
('Viewer versions','The missing-consent case was rejected. The opted-in version kept one moment for nine frames.','Depends on explicit consent and human-supplied knowledge and intensity ratings. No verification of identity or legal scope.'),
('Reaction notes','Rewind, speech, pause and shared facial notes landed on four specified frames. The media stayed byte-identical.','The agent supplies the reaction and latency. No camera or microphone is activated. The link cannot establish causation.'),
('Taste profile','Two verified exports yielded four shot decisions. Approval applied the proposed ordering.','Uses duration and relative position by meaning. The small sample does not establish a director’s style.'),
('Agent branches','A locked edit failed. A conflicting edit returned the field path. Compatible edits merged with individual author logs.','Moment locks are cooperative and local. No remote lock server or independent identity check.'),
('Delivery variants','A 12-frame vertical view and a 24-frame widescreen view share one master hash. The phone mix reached its target.','The engine uses supplied titles and dub takes, plus a motion and contrast crop. This test covers two views.'),
('Recall','A rejected state restored in a separate folder reproduced the original movie byte for byte.','Requires the local vault, original runtime, dependencies and compatible environment. Preserve signed originals separately.'),
('Tool registry','A local ONNX color transform changed the picture. A quote for another resolution failed validation.','Supports a restricted set of local, zero-price image models. Estimated time is supplied by the author. External paid and music providers remain outside the tested path.'),
('Learning from undo','A reversal, explicit override and audio-section request produced a versioned review proposal. The movie was unchanged.','The system counts local observations and recommends previewing changes. It cannot establish that a user read a report or that a proposal improves future results.'),
('Rights gate','A revoked likeness entry blocked the movie before a file was written. A separate internal-use fixture passed its inventory check.','Applies project declarations to graph submissions. The engine cannot establish ownership, locate undisclosed rights or grant legal clearance.'),
('Migration','A frame-plan v1 sequence was converted to a graph and relinked by media hash. It reproduced the original movie bytes.','Works for supported contiguous cuts and synchronous sound. Other structures may be rejected. Future codec availability remains uncertain.'),
('Signed provenance','Four linked records, a C2PA signature and an MP4 media binding verified. Changing one media byte invalidated verification.','Development signer is untrusted. Capture is unattested. Records are signed together during export. Only opt-in H.264 MP4 is covered. Re-signing can change the file hash.')]
def load(path):
    return json.loads(path.read_text())
def build(root,audit,dest):
    summary=load(audit)
    assert summary['through']==20 and summary['integrity']=='verified'
    def embed(b):return base64.b64encode(b).decode()
    cards=[];links=[]
    for n,(title,measured,limit) in enumerate(CASES,1):
        if n==20:limit+=" The test credential expires "+summary["signature_validation"]["expires_utc"][:10]+"."
        stem=f'Step-{n:02d}'
        file=root/(stem+'-report.json')
        r=load(file)
        qc=r['qc']
        assert qc['same_runtime'] and qc['story']['master_hash']==r['master_hash']
        blob=(root/r['file']).read_bytes()
        assert r['sha256']==hashlib.sha256(blob).hexdigest()
        links.append(f'<a href="#s{n}"><b>{n:02}</b>{title}</a>')
        a=qc['audio']
        def e(x):return html.escape(str(x))
        short=json.dumps(r['checks'],ensure_ascii=False,indent=2)
        cards.append(f'''<section id="s{n}">
        <small>CASE {n:02} &nbsp; / &nbsp; {qc["frames"]} FRAMES &nbsp; / &nbsp; {qc["width"]} × {qc["height"]}</small>
        <h2>{title}</h2><div class="pair">
        <div><video preload="metadata" playsinline controls loop muted src="data:video/mp4;base64,{embed(blob)}"></video>
        <p class="caption">Audio starts muted. Use the player controls to listen.</p></div>
        <div><p>{measured}</p><p class="limit"><b>Scope</b> &nbsp; {limit}</p></div></div>
        <div class="numbers"><span>{e(qc['fps'])} fps</span><span>{e(a.get('lufs'))} LUFS</span><span>{e(a.get('true_peak_dbtp'))} dBTP</span>
        <span>{len(qc['synthetic'])} synthetic entries</span></div>
        <details><summary>Inspect the measurements</summary><code>SHA-256 &nbsp; {r['sha256']}</code><pre>{e(short)}</pre></details>
        <div class="files"><a download="{file.name}" href="data:application/json;base64,{embed(file.read_bytes())}">Save JSON report</a>
        <a href="#top">Back to index ↑</a></div></section>''')
    total=summary['decoded_frames']
    content='''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CutForge • Release audit</title><style>
*{box-sizing:border-box}body{margin:0 auto;max-width:1010px;padding:4vw 5vw;background:#101315;color:#f0f4f6;font:16px/1.55 system-ui,sans-serif}a{color:#ffcb81;text-decoration:none}a:hover{text-decoration:underline}small,b{color:#ffbe65}small,.numbers,code{font:13px/1.5 ui-monospace,monospace;letter-spacing:.02em}h1,h2{margin:.2em 0 .55em;line-height:1.08;letter-spacing:-.04em}h1{font-size:clamp(36px,6vw,64px)}h2{font-size:clamp(26px,4vw,38px)}p{margin:0 0 12px}header p{max-width:74ch;color:#c5ced3}.limit,.caption{color:#abb9c1;font-size:14px}.caption{margin-top:5px;font-size:12px}nav,.pair{display:grid;grid-template-columns:1fr 1fr;gap:5px 26px}nav{margin:32px 0 42px}nav a{border-bottom:1px solid #374045;padding:6px 0;color:#e6ebed}nav b{font:14px monospace;display:inline-block;width:38px}section{border-top:1px solid #596369;padding:36px 0;scroll-margin-top:4px}video{display:block;width:100%;aspect-ratio:16/9;max-height:280px;background:black;border-radius:6px}details{background:#1d2326;padding:12px 14px;border-radius:6px}summary{cursor:pointer}pre,code{overflow-wrap:anywhere;white-space:pre-wrap;font-size:12px;display:block;margin:12px 0;color:#c5d2da}pre{max-height:340px;overflow:auto}.numbers,.files{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin:15px 0;color:#c6dbde}.files{font-size:14px}aside{margin:18px 0;padding:14px 18px;border-left:3px solid #ffbe65;background:#1a2023;color:#d9e2e6}@media(max-width:680px){body{padding:24px 18px}nav,.pair{grid-template-columns:1fr}.numbers{justify-content:start;gap:10px 20px}} </style>
<header id="top"><small>CUTFORGE &nbsp; / &nbsp; 0.8.0.dev1 &nbsp; / &nbsp; AGENT ENGINE</small>
<h1>20 tests, frame by frame</h1>
<p>Each case includes a short real export, measured results and the remaining limits. The checker independently decoded TOTAL frames across the twenty test movies and their controls. Some tests change only the plan, policy or provenance. Those pictures may look identical by design.</p>
<aside><b>Release status</b> &nbsp; Experimental. The development certificate signs the edit history. Camera origin remains unknown. Official Dolby verification is pending and artistic trims require a license. This run covers the agent host. It does not certify a phone or browser release.</aside>
<a href="#s20">Open the signed export ↓</a></header>
<details style="margin-top:22px"><summary>Earlier roadmap and release gaps</summary>
<h3>Baseline 9365c73 → agent engine 0.8.0.dev1</h3>
<p><b>Trust and timing</b> &nbsp; Prior tests covered repeated ProRes renders, rational and drop-frame clocks, audio boundaries, VFR conversion and proxy flags. Proxy projects still require original media for audio and validation.</p>
<p><b>Interchange</b> &nbsp; OTIO, CMX3600, AAF and FCPXML conversions report losses. The verified picture comparison does not establish complete audio or effects interchange.</p>
<p><b>Finishing</b> &nbsp; Reference color ramps passed with zero scope-bin errors. The raw image pipeline supports float32 and selectable ACES 2.0. Preview images and text masks still have 8-bit paths. Some curves and qualifier thresholds are static.</p>
<p><b>Editing and sound</b> &nbsp; Trims, timing, buses and stereo loudness tests ran on the agent host. The speech fixture had 37.5% word error before correction. Speaker labels are approximate. Noise suppression does not isolate overlapping speakers.</p>
<p><b>Delivery</b> &nbsp; Earlier files include ProRes 422 HQ, DNxHR HQX, 10-bit HEVC, a DCP-ready sequence and a tested IMF profile. QC requires review. Flash screening is limited. The image sequence is not a complete theatrical package.</p>
<p><b>Dolby Vision</b> &nbsp; RPU built and verified with dovi_tool (open source). Six short files were checked. CMv2.9 and CMv4.0 XML reimports reproduced the RPU bytes for the tested profiles. The XML writer supports a bounded subset. Profile 7 full enhancement layer generation from a single-layer master is unavailable.</p>
<p><b>OFFICIAL DOLBY VERIFICATION: PENDING</b> &nbsp; Artistic trims remain <b>PENDING LICENSE</b>.</p>
<p><b>Web and distribution</b> &nbsp; The original Rust and JavaScript browser editor is a separate build. It still uses WebM. The agent engine uses Python, FFmpeg and native components including Rust. No new public repository or Pages deployment was verified. There was no physical phone test.</p></details>'''.replace('TOTAL',str(total))
    dest.write_text(content+'<nav>'+''.join(links)+'</nav>'+''.join(cards)+'</html>')
if __name__=='__main__':build(*map(Path,sys.argv[1:]))
