# Graph editing in CutForge 0.8.0.dev1

The native agent engine accepts the same JSON through CLI, MCP and HTTP. Start with [the graph examples](graph-start.md). A graph project contains sources, intent, nodes, edges, rules and optional settings. Its source remains plain JSON. Only the compiled plan has delivery timing and dimensions. Existing frame-based plans still use the original commands.

Each numbered movie in the proof bundle has a matching report. Read the report's `requests` list for the exact AUI calls, `qc.story.choices` for the resolved settings and `qc.synthetic` for declared synthetic work. Each edit writes a new file and a companion inverse log. Keep both. Existing files are never overwritten. A matching render submission resolves to the previous verified job. Changing the media or runtime changes that identity.

## Review and collaboration

Use `edit` twice from one parent with different `out` paths to fork. Give each operation an author. A `film_lock` operation takes a moment ID in `moment` and optionally `release: true`. Locks cover the moment node and its direct edges in that branch. They are cooperative, local to the project files and based on declared authors. Direct file modifications, global rules or a separate branch may still affect the result. Use `film_diff` with `project`, `base` and `incoming` to compare verified ancestry, changes by author and conflicts. Pass the three returned hashes to `film_merge`. Arrays are atomic. A conflict must be resolved before merging. Step 13 includes two compatible edits and an incompatible branch.

## Delivery variants

`film_variants` maps view names to dimensions, optional length in selected moments, language, supplied performance beats, localized title, framing, mix and delivery overrides. Select a view with `output.variant`. Leaving it out renders the underlying cut. Reframing uses contrast, gradient and motion centroids, smoothed across neighboring frames. Normalized centers are rounded to five decimal places for repeatability. Check the resulting keyframes before finishing. No automatic localization service is involved. Step 14 uses a real English test take and separately supplied Spanish title.

## Local recall

Graph writes return a `state` ID. Keep the hidden `.film-history` directory with the project. Each state commits the master, inverse log and source hashes. Source bytes are stored once per unique content hash. This costs disk space and retains personal material, including opted-in notes. Keep this local vault private, back it up and apply a retention policy appropriate to the material. Saving a branch does not publish it. A dry run alone creates no archived master.

Use `film_history` with a project to list saved states in its folder. `film_recall` is an author-attributed edit that loads one of those states when the local assets still match. `film_restore` with `project`, `state` and a new directory in `out` recovers independent copies of the sources, graph and log. Render the recovered project using the output choices in the original manifest. The supplied demo compares full file bytes on one build. Codecs, models, fonts and a matching runtime remain dependencies. A repeat submission can reuse a job, so the test also calls a fresh render from the restored folder. Frame-plan users should retain the original plan, inverse log, sources and receipts. The new history archive applies to saved graph revisions.

## Local extensions and governance

**Tool registry**. A tool is a versioned ONNX file declared in the master sources. A descriptor names the model source, ID, version, input and output `RGB float32 NCHW`, estimated milliseconds per frame and USD per frame. Use `tool_quote` with `project`, `output` and `tool` before choosing that ID in `film_tools`. Put the descriptor in `registry`, its ID in `run` and the quote token in `token`. The operation records the declared cost. Quoted times are estimates supplied by the tool author. Changed plan or media requires a new quote. Only zero-price local CPU execution is enabled. Use trusted models only. The restricted operator list and schema checks do not sandbox third-party code. Models run on the compositor's working RGB before its output transform. Their output must have the original shape, type and finite values. Step 16 uses a three-channel multiply network.

**Review evidence**. A graph undo writes a local observation. `report_section` requires a graph project, an export manifest and a section name such as `audio_check`. The section request is recorded locally, without assuming a reader understood it. `propose_defaults` reads the history folder and reports reversals, requested sections and explicit goal overrides. `film_defaults` stores a versioned proposal and a review, reject or recommend decision. No engine default changes automatically. Examples that deliberately undo each change for verification also generate observations. Keep test runs separate from real editing sessions.

**Rights gate**. `film_rights` takes a use identifier, an explicit as-of date, a policy of `block` or `flag`, and the declared inventory keyed by asset ID. Each row must match the asset hash, include a review declaration and list asset and relevant subject entries. Each entry has a kind, ID, license state, reference and allowed uses. Include consent for each voice, face and likeness and expiry when applicable. Check the issues in the compile trace. Blocking is enforced on graph submission before rendering. The fixture includes a test-only assertion and a deliberate revoked entry. A reviewer is responsible for inventory completeness, accuracy, applicable permissions and the release decision. This local mechanism does not authenticate users, prevent direct file modification or control unrelated exports.

**Migration**. `film_migrate` uses an existing project as the parent revision. Supply an existing frame-plan path in `source`, the expected canonical hash, intent and an optional `relink` map. Supported frame-plan v1 material consists of contiguous picture edits, matching synchronous sound, declared transforms and static delivery options. New source paths must hash identically to available originals. The result preserves the original delivery request in its trace. Other timeline structures can fail with `MIGRATION_LOSS`. Compare the actual delivery bytes again after any migration.

## Credentials

Step 20 uses H.264 MP4, a host-controlled test certificate and a separate private key. `film_notary` takes the pinned public certificate SHA-256. When enabled this signs a record of the source digests, the logged edit events and a delivery record. The C2PA assertion embeds the resulting chain, plan and master digests, media hashes, signed step references and the synthetic map. The SDK validates the active signature and MP4 binding. Decoded frames and PCM are compared before and after embedding. `verify_credentials` reads the project and manifest without the private key. The checker also independently verifies the signed steps.

A signature covers the editor's statements about the listed assets. This test has no signed camera capture, public signer trust or timestamp authority. Edit records are signed together at export, so author strings do not independently authenticate each editor. The private key stays outside the release. Signing is opt-in and limited to this MP4 route. A fresh signing may create different container bytes. Preserve the original signed movie for exact recovery. Repeating the same submission reuses the verified job. Never distribute the private key.

## Reproduction

Start with the agent engine and FFmpeg setup in [elite.md](elite.md) and [dovi.md](dovi.md). The proof run also uses ONNX with its reference evaluator, cryptography, the C2PA Python SDK, FFmpeg with the flite test source, and an installed DejaVu Sans font. The commands below assume an extracted source tree, Linux and new destination paths. Keep the generated identity outside the source directory. Use a fresh isolated environment.

```sh
python -m pip install -e '.[frontier]'
export PYTHONPATH=.
python tools/dev_signer.py ../test-identity
export CUTFORGE_SIGN_CERT="$PWD/../test-identity/chain.pem"
export CUTFORGE_SIGN_KEY="$PWD/../test-identity/key.pem"
python -u tools/replay_frontier.py ../proof-new
python tools/check_frontier.py ../proof-new --through 20
```

To check a supplied proof, only run the last command with the extracted folder containing `Step-01.mp4` as its first argument. Include the hidden `.cutforge` and `.film-history` directories. Keep the archive's filenames unchanged. Step 20 verification uses the embedded certificate and needs no signing key. Each run accepts a different development signer. The generated movies are small numerical test fixtures and should be inspected at native size.
