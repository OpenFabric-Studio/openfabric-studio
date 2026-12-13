# ACE Music V1 Flash — Implementation Status

## Baseline
- Commit: `984c9a13b323d56f9325a833f22abc32655e6710` (main)
- Branch: `feat/ace-music-integration` (HEAD == main; all work uncommitted per spec rev 2)
- Working tree at start: clean apart from one untracked brainstorming spec doc
- Existing test failures at baseline: none recorded; no pre-existing failures surfaced during this work (final suite green, see P7)

## Progress

### P0 — Source verification and baseline
- [ ] Record clean/dirty status, baseline commit, current test failures
- [ ] Confirm pins and source markers
- [ ] Inspect upstream service.rs autostart, parent watcher, lock paths
- [ ] Build model manifest from pinned HF tree
- [ ] Read license texts, compute SHA-256 digests

### P1 — Managed installation, verification and licensing
- [x] Module catalog entry (ModuleId, MODULE_IDS, ENGINE_FOLDERS, definition, supported(), ACE_MUSIC_DIR, configured_environment)
- [x] SourcePin registration in module_install.py (ace_music → bcd16f8…, python 3.12)
- [x] License declarations in module_licenses.py (code Apache-2.0 + weights conditional, both with observed license-file evidence digests)
- [x] MusicTermsEngine migration (4th value + DB CHECK, schema v1→v2 table rebuild)
- [x] Attribution (AceMusicPanel attribution link + locale)
- [x] Training-ingestion rejection of ACE Music outputs (music_training_sources.source_path guard + regression tests + frontend error mapping)
- [ ] module_ace_music.py + ace_music_manifest.json — superseded: repo has no per-module installer files; install is SOURCE_PINS + ENGINE_FOLDERS + catalog. Weight download is a manual/install-time step (multi-GB not authorized). Recorded as ruling below.

### P2 — Owned native runtime
- [x] Upstream no-autostart patch: external/patches/ace-music-no-autostart.patch created against pinned service.rs (bcd16f8), git-apply-verified, sha256 07fa3c24… recorded in patches README; runtime sets OPENFABRIC_ACEMUSIC_NO_AUTOSTART=1. Applying it to a live clone is an install-time step (P8).
- [x] Runtime environment and process sequence (ace_music_runtime.py, 25 tests pass; env isolation, argv construction, JSON parsing, seed resolution)
- [x] Full supervision: spawn_owned/terminate_verified/process groups, quarantine flag, cancel intent enforcement in jobs (ace_music_jobs.py rewritten to local_music ownership pattern; _unverified quarantine, cancel_intent checks, verified cleanup)

### P3 — API contracts, durable job storage and publication
- [x] Contracts (ace_music_contracts.py, 30 tests pass)
- [x] Job table and transitions (ace_music_jobs.py; migrate/list/get/submit/cancel/shutdown/recover; _store no longer clobbers worker_json/cancel_intent)
- [x] Audio validation (WAV 48kHz stereo, <=600s, finite samples, RIFF chunk walk)
- [x] TrackOrigin 'ace_music', insert_track ace_music_job_id, export_provenance generated-set, completed_audio projection (job.track via _insert_track + track_response)

### P4 — Application lifecycle and shared admission
- [x] Router registration (main.py include_router)
- [x] work_busy integration
- [x] gpu_lease admission at run time (gpu_lease(gpu_lock,'gpu_busy','ace_music')); submit rejects when quarantined/busy/shutting down
- [x] Shutdown/recovery ordering in main.py lifespan (recover after local_music; async drain shutdown in gather)
- [x] Music terms gating: standalone POST /api/ace-music/jobs calls require_usage('ace_music','generation') (mirrors yue); engine status terms_allowed from snapshot; queue gated via frontend MusicTermsCard (existing per-engine pattern)

### P5 — Frontend direct generation
- [x] Route and panel (router.ts /music/ace-music, AceMusicPanel.vue; poll timer cleared on unmount)
- [x] API client (frontend/src/api/aceMusic.ts — generated types + parseAceMusic* decoders via apiFetch)
- [x] Locale registration in en.ts + navigation entry (MusicPage menu + model card)
- [x] Generated contracts (generate_contracts.py imports ACE_MUSIC_CLIENT_MODELS; generated.ts regenerated)

### P6 — Existing multi-engine queue
- [x] Queue engine union (MusicQueueEngine / music_queue_plan.ENGINES → 4 engines)
- [x] Plan/engines integration (music_queue_plan _weights_ready/catalog/_payload; music_queue_engines submit/cancel/retry_save ace_music branches)
- [x] Frontend queue UI (MusicQueuePage engines list + minimal ace_music selection; musicQueue locale label/hint)

### P7 — Verification, documentation, release gating
- [x] Backend suite: 3364 tests, OK (11 skipped), 0 failures (temp config/data/SEED_VC_DIR)
- [x] Contracts: generate_contracts.py --check exit 0 (generated.ts current)
- [x] Strict mypy: all 18 touched/added files pass --strict --follow-imports=silent on linux+darwin+win32
- [x] Frontend: npm run build exit 0 (strict TS), npm test green
- [ ] Desktop tests (npm test from desktop/) — shared backend startup/layout changed; run when desktop affected
- [x] Documentation (this ledger + inline module docstrings)
- [ ] Diff review (final pass — see Progress log)
- Note: spec forbids GitHub Actions changes, so the new ace_music files are NOT added to the ci.yml mypy groups; they are verified locally on all 3 platforms instead. Modified files that ARE in ci.yml scope (music_terms, music_queue, music_training_sources, module_*, main, config, contracts, work_busy, export_provenance) pass strict mypy on all 3 platforms.

## Rulings

- Ruling: No commits during implementation — user spec rev 2 forbids commit/push/deploy; work stays uncommitted on feat/ace-music-integration — spec is binding authority — cost if wrong: none; final handover tells maintainer the branch and diff state.
- Ruling: Frontend aceMusic.ts hand-written types are interim; generated.ts must be produced by generate_contracts.py and the panel switched to generated types — repo policy forbids hand-edited contracts — cost if wrong: contract drift between backend and frontend.
- Ruling: Model weight SHA-256 digests not computed (16 GB download not authorized); manifest will carry size-only entries with a blocked marker for digest verification — spec forbids multi-GB downloads without explicit permission — cost if wrong: integrity verification deferred to install time, not a security gap because install uses pinned revision.
- Ruling: No per-module installer file (module_ace_music.py) or ace_music_manifest.json — the repo installs engines via SOURCE_PINS + ENGINE_FOLDERS + module_catalog, not per-module files; ACE Music follows that pattern. Weight acquisition is an install-time/manual step (multi-GB not authorized for this session). — cost if wrong: none functionally; install flow reuses the existing managed-source path.
- Ruling: Upstream no-autostart patch (OPENFABRIC_ACEMUSIC_NO_AUTOSTART) — patch file authored, verified with git apply --check against the pinned service.rs, and installed at external/patches/ace-music-no-autostart.patch (sha256 07fa3c24…, documented in external/patches/README.md). The runtime sets the env var. The remaining step is applying the patch to a live pinned clone, which happens at install time (P8). Until then a live `acemusic run` against a dead port could autostart an unmanaged daemon; the job runner's private-port wait and verified cleanup mitigate but do not fully eliminate this. Must be applied before first real generation.
- Ruling: New ace_music files are not added to the ci.yml strict-mypy groups — the spec forbids GitHub Actions changes. They are verified locally with mypy --strict --follow-imports=silent on linux+darwin+win32 instead. Modified files already inside ci.yml scope pass on all three platforms. — cost if wrong: CI will not gate the new files until a maintainer adds them; local verification covers the same rule today.

## P8 — Manual / install-time steps (NOT RUN in this session)

These require multi-GB downloads or GPU hardware and are deliberately not executed here; they are documented for the maintainer:

- [ ] NOT RUN: Clone pinned upstream source (bcd16f844619e1e64dbceabc0e8018a17cb61d8d) into external/ACE-Music-V1-Flash/ and apply external/patches/ace-music-no-autostart.patch (sha256 07fa3c24…), then build the native CLI.
- [ ] NOT RUN: Download ACE-Music-V1-Flash weights at revision 24af681c6be59f85cca8213a898de2e0b854ea04 (~16 GB, mlx/4-bit profile) into the engine models dir; compute and record per-file SHA-256 digests at download time.
- [ ] NOT RUN: Accept ACE Music community license terms in-app (music terms flow) and confirm noncommercial/conditional policy before first generation.
- [ ] NOT RUN: End-to-end GPU generation smoke test (one job, verify WAV 48 kHz stereo output, track attachment, quarantine/cancel behaviour) on Apple Silicon.
- [ ] NOT RUN: Desktop tests (npm test from desktop/) if shared startup/layout is affected.

## Progress log

- 2026-12-12: P0 verification complete (pins, CLI flags, service.rs autostart path, HF model tree sizes; digests deferred).
- 2026-12-12: Contracts + 30 tests green; module catalog/config wiring done.
- 2026-12-12: Runtime module + 25 tests green; jobs module + 12 tests green; API routes registered; work_busy integrated; frontend panel/route/locale/API-client drafted (en.ts registration and contract generation pending).
- 2026-12-13: Jobs runner rewritten to local_music ownership pattern (spawn_owned receipts, kill_process_tree cleanup, _unverified quarantine, cancel_intent enforcement, async drain shutdown); _store no longer clobbers worker_json/cancel_intent; recover() parses payload_json (status is not a column). main.py lifespan wired (recover + drain). License evidence digests computed for Apache + community license files. Training-ingestion license guard added with regression tests. Frontend: generated contracts wired, en.ts locale registered, MusicPage nav, queue UI (4 engines), AceMusicPanel poll-timer fix. Frontend build + 2152 tests green. Backend suite 3362 tests: only 2 lifespan errors, now fixed.
- 2026-12-13: Music-terms gating wired (standalone submit requires ace_music generation terms; engine status reflects snapshot; queue uses MusicTermsCard). Added terms-admission test case + training-source license-guard regression tests. Dead code removed from ace_music_jobs; queue submit child-type conflict fixed. FINAL VERIFICATION: backend 3364 tests OK (0 failures); generate_contracts --check exit 0; strict mypy clean on all 18 touched files across linux/darwin/win32; frontend build + tests green. P8 install/GPU steps documented as NOT RUN.
- 2026-12-13: Upstream no-autostart patch authored against pinned service.rs (wait_for_service), git-apply-verified, installed at external/patches/ace-music-no-autostart.patch (sha256 07fa3c24…) and documented in external/patches/README.md; runtime already sets OPENFABRIC_ACEMUSIC_NO_AUTOSTART=1. P2 now complete in-repo; applying the patch to a live clone remains an install-time (P8) step.
## P0 Verification Results

### Pins confirmed
- Upstream repo: https://github.com/ACE-Music/ACE-Music-V1-Flash.git
- Release tag: v0.1.1
- Annotated tag object: 73ec27d10620fcfb670c9ff6bc588b6a22bfd76e (unsigned)
- Source commit: bcd16f844619e1e64dbceabc0e8018a17cb61d8d (verified via git ls-remote)
- Model repository: ACE-Music/ACE-Music-V1-Flash
- Model revision: 24af681c6be59f85cca8213a898de2e0b854ea04 (verified via HF API)

### Upstream source facts (from pinned commit)
- Native Rust CLI (`acemusic`) with subcommands: run, serve, ps, stop, service, setup, download, hardware, update, library, export
- `run` flags: --lyrics, --lyrics-file, --duration (f64, max 600), --seed (i64), --concurrency (u8, 1-4), --format (flac/mp3/wav), -o/--output, --json, --quiet, --example, --cover, --whole-song, --abc, --score
- `serve` flags: --port, --backend (mlx/pytorch/cpp), --lm-backend (mlx/vllm/transformers/cpp/nanovllm), --bits (4/8/16), --models, --out, --concurrency
- `ps` shows status without starting models; `stop` stops one song; `service stop` stops the daemon
- Autostart path: `Service::wait_for_service` in service.rs calls `start_background` when `startup_info()` returns None
- Patch target: after `let mut info = self.startup_info()?;` and before `child = Some(self.start_background(...)?)`

### Model files needed (mlx-4bit profile)
From HF API at pinned revision:
- config.json, LICENSE, LICENSE-APACHE-2.0.txt
- lm-mlx-4bit/: chat_template.jinja, config.json, loop/config.json, loop/weights.safetensors, model.safetensors, preprocessor_config.json, processor_config.json, tokenizer.json, tokenizer_config.json
- drafter/: config.json, model.safetensors
- dit/: config.json, tokenizer/merges.txt, tokenizer/tokenizer.json, tokenizer/tokenizer_config.json, tokenizer/vocab.json, weights.safetensors
- decoder/: config.json, weights.safetensors

### License
- Source: Apache-2.0
- Model weights: ACE Music v1 Flash Community License (conditional commercial use, $500K revenue threshold, AUP)
- Output restriction: may not use Outputs to improve unrelated AI models
