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

---

# Corrective execution run v3.0 (2026-12-13)

This section is the authoritative ledger for the corrective execution plan v3.0
(`.superpowers/plans/ace-music-corrective-v3.md`, branch `fix/ace-music-corrective`).
The P0–P8 report above is the historical implementation record and is preserved
unchanged; it is not evidence for this run.

## T00 — Baseline and source authority

```text
Task: T00
Status: PASS
Files changed: none (inspection only); docs ledger append
Defect reproduced: n/a (baseline task)
Implementation: baseline recorded; pinned upstream checkout obtained; existing
  tests re-run; reference searches recorded; upstream source contracts verified.
Commands actually executed and exit codes:
  git status --short / branch / rev-parse / diff --stat / remote -v — clean tree,
    branch fix/ace-music-corrective, HEAD a46fa7778d03666f4009a9967a744bab7a54a72e
    (reviewed commit == HEAD), origin = OpenFabric-Studio fork only. Exit 0.
  git fetch --depth 1 origin bcd16f8... into .superpowers/upstream-pinned/
    (git-ignored) — checkout at exact pin, 15 MB, exit 0.
  backend: .venv/bin/python -m unittest app.ace_music_contracts_test
    app.ace_music_runtime_test app.ace_music_jobs_test — Ran 67 tests, OK, exit 0
    (this run's baseline; historical 3364-test figure is from the prior run).
Tests passed / failed / skipped: 67 / 0 / 0
Remaining limitations: none for T00.
Next task: T01
```

### T00 findings (upstream pinned source, commit bcd16f8)

- `args.rs`: `service_options()` (serve) has NO `--concurrency`; `run` defines
  `--concurrency` (u8, 1..=4), `--seed` (i64, negative allowed = random),
  `--duration` (f64, "capped at 600, model decides when omitted"),
  `--lyrics-file` ('-' reads stdin), `-o/--output`, `--format` (flac/mp3/wav),
  `--backend`, `--lm-backend`, `--bits` (string "4"/"8"/"16"), `--models`, `--out`,
  `--port` (u16). `service stop` is a client subcommand (no autostart).
- Golden fixtures (`Compatibility.test_run_modes.json`, `Compatibility.test_controls.json`):
  run result = `{id: 32-hex, title: str, seconds: float, file: path, format, plan:
  {bpm:int, keyscale:str, timesignature:int, duration:int}, seed:int, score_file, score_format}`;
  ps running form = `{running:true, host, readiness, language_model, precision:number,
  audio, device, sheetsage2:bool, busy:bool, generating:[{id,title,status}]}`.
- `address.rs`: `announce(port)` atomically writes `{"url","port","pid"}` to
  `$XDG_CONFIG_HOME/acemusic/service.json`; `withdraw()` on stop removes only its own.
- `daemon/mod.rs` (~L621-670): explicit `--port` binds that exact port; port 0 binds
  127.0.0.1:0 (OS ephemeral), then `listener.local_addr().port()` is announced. Plan's
  `--port 0` approach is source-confirmed.
- `daemon/engine.rs`: executor spawned with `process_group(0)` (own Unix group,
  pgid=executor pid) and `ACEMUSIC_SUPERVISOR_PID` env; `Engine::shutdown()` sends
  stdin shutdown op, waits ≤30 s, then SIGTERM group, kill, SIGKILL group after 200 ms.
- `acemusic/engine.py` (~L785-816): executor holds `flock(<out>/engine.lock)` for its
  whole life (kernel liveness evidence); watchdog thread SIGTERMs its own process group
  when the Rust supervisor dies (reparent detection).
- OpenFabric helpers inspected in full: `video_process.py` (spawn_owned supervisor +
  receipt/token identity, read_owned_output, run_owned_command, drain_receipt,
  terminate_verified with ps-token verification and group kill), `job_lifecycle.py`
  (await_cleanup, cancel_and_wait, kill_process_tree, run_owned_thread),
  `local_music.py` (submit/recover/cancel/shutdown + durable publication template),
  `resource_admission.py` (admission_lock, require_setup_idle, reserve_native,
  NativeLease), `gpu_lease.py` (owner labels; lock released on exit even after error).
- Reference sites recorded: gpu_lock holders (stable_lora, ace_music_jobs, video
  character training, reference_imports, midi private lock); require_setup_idle
  callers (yue_jobs, stable_lora, yue_upload, video comparison/training, music_training,
  resource_admission.reserve_idle_native); reserve_native callers (yue_jobs);
  environment_verified (local_music_runtime, ace_music_runtime, music_queue_plan,
  module_evidence); queue child recovery (music_queue.recover_child →
  music_queue_engines.inspect_child/retry_save).

## T01 — CLI arguments and upstream response contracts

```text
Task: T01
Status: PASS
Files changed: backend/app/ace_music_contracts.py, backend/app/ace_music_runtime.py,
  backend/app/ace_music_contracts_test.py, backend/app/ace_music_runtime_test.py
Defect reproduced (test name and failure):
  BuildServeCommandTest.test_constructs_correct_argv — FAIL: '--concurrency'
    unexpectedly found in serve argv (upstream service_options() has no such flag).
  ace_music_contracts_test import — ERROR: AceMusicGeneratingSong missing.
  ParseUpstreamResultTest.test_parses_upstream_style_result — ERROR: 5 validation
    errors (numeric plan bpm/timesignature/duration rejected by dict[str,str];
    score_file/score_format unknown under extra='forbid').
  ParseUpstreamStatusTest golden shapes — ERROR/FAIL (readiness required, invented
    field names, string precision); malformed/oversize returned None instead of
    raising.
Implementation:
  - build_serve_command: removed --concurrency (run-only flag; appears exactly once
    in build_run_command, value 1).
  - AceMusicPlan typed model (bpm/keyscale/timesignature/duration, extra='forbid');
    AceMusicUpstreamResult: seconds gt=0 le=600.25 (documented 0.25 s rounding
    tolerance; hard bound enforced at audio validation), strict integer seed in
    0..2^31-1, absolute-path file validator, optional score_file/score_format
    (Literal abc/midi/musicxml; never opened/served).
  - AceMusicGeneratingSong + AceMusicUpstreamStatus rewritten to the pinned ps
    contract: not-running {running,host}; running adds readiness/language_model/
    precision(number|null)/audio/device/sheetsage2/busy/generating; extra='forbid'
    rejects invented lm_backend/backend fields.
  - parse_upstream_result: expected output must be a confined regular non-symlink
    file; reported path must resolve to it; seed must match stored effective seed;
    256 KiB cap kept; all failures → ace_music_invalid_result.
  - parse_upstream_status: invalid/oversize now raises ace_music_invalid_status so
    a broken probe is never confused with legitimate not-running state.
  - Pre-existing strict-mypy complaints in two negative tests converted to
    model_validate dict inputs (the real untrusted-boundary path).
Commands actually executed and exit codes:
  unittest app.ace_music_contracts_test app.ace_music_runtime_test
    app.ace_music_jobs_test — Ran 90 tests, OK, exit 0.
  mypy --strict --follow-imports=silent (4 files) × linux/darwin/win32 —
    Success, exit 0 each.
  generate_contracts.py --check — exit 0 (client models unchanged).
  git diff --check — exit 0.
Tests passed / failed / skipped: 90 / 0 / 0
Remaining limitations: built pinned CLI `serve --help`/`run --help` confirmation
  BLOCKED — no binary in this session (Rust build is T07/T12 scope); flags verified
  against pinned args.rs source instead.
Next task: T02
```

## T02 — Durable ownership envelope and verified recovery

```text
Task: T02
Status: PASS
Files changed: backend/app/ace_music_runtime.py, backend/app/ace_music_jobs.py,
  backend/app/ace_music_jobs_test.py, backend/app/main.py,
  backend/app/music_queue_engines.py
Defect reproduced (test name and failure):
  OwnershipEnvelopeTest.test_service_and_client_records_are_independent — FAIL
    (pre-envelope code stored one identity per job; last writer won, clears
    deleted the other role's record).
  RecoverWorkerTest suite — ImportError: AceMusicWorkerEnvelope missing; sync
    recover() could not verify or terminate retained workers; queued/running
    rows were only relabelled, terminal rows with stale identities were never
    examined, and the spawn→persist crash window was invisible.
  ScratchConfinementTest — FAIL (scratch lived in the system temp dir, outside
    DATA_DIR confinement, with default permissions).
Implementation:
  - AceMusicWorkerEnvelope (version 2, extra='forbid'): independent nullable
    WorkerIdentity per role (service/client/control) plus a typed
    AceMusicExecutorProof field reserved for T03's nested-executor proof. No
    Process objects are serialized.
  - _store_identity(identifier, role, identity): synchronous read-modify-write
    updates exactly one role; other roles and cancel_intent are never touched;
    unknown roles rejected. Legacy bare-identity rows are superseded here;
    their receipt files remain as the durable proof recovery verifies.
  - Fixed job-relative receipt files per role (service/client/control-worker.json).
  - Async recover(): examines EVERY row (including done/failed/cancelled/
    interrupted), skips live in-process tasks, and for each row proves worker
    exit via terminate_verified on recorded identities, legacy receipt matching,
    and drain_receipt for the spawn→persist crash window. Malformed evidence
    fails closed into _unverified with evidence intact. Successful re-recovery
    clears a resolved quarantine; a restart alone never does. Queued/running
    rows become interrupted; terminal rows keep their status. _closing is set
    during recovery and reset after, so admissions stay closed until it ends.
  - Scratch is deterministic under DATA_DIR/ace-music/<job>/scratch with
    0o700 directories; cleanup removes only the scratch tree, never the job
    directory holding ownership receipts.
  - main.py lifespan and music_queue_engines.retry_save now await recover()
    before any admissions or retries.
Commands actually executed and exit codes:
  unittest app.ace_music_jobs_test — Ran 27 tests, OK, exit 0 (includes real
    process fixtures: owned sleeper verified+terminated on recovery, legacy
    identity proven by receipt, tampered-token identity left the real process
    alive and quarantined, PID-reuse identity refused, terminal-row verification,
    double recovery safe).
  unittest contracts+runtime+jobs combined — Ran 105 tests, OK, exit 0.
  unittest app.music_queue_engines_test — Ran 29 tests, OK, exit 0.
  mypy --strict --follow-imports=silent (runtime+jobs) × linux/darwin/win32 —
    Success, exit 0 each.
  generate_contracts.py --check — exit 0. git diff --check — exit 0.
Tests passed / failed / skipped: 27 / 0 / 0 (jobs module)
Remaining limitations:
  - _store_identity's failed-commit path can leave the UPDATE inside an open
    transaction on the shared connection (pre-existing db-layer behavior,
    covered by the rollback-durability test); a later successful commit would
    persist it. Out of T02 scope; noted for T06 publication hardening.
  - Nested executor proof field exists but is unpopulated until T03.
Next task: T03
```

### T03 — cancellation-safe lifecycle + nested executor proof (PASS)

Defect reproduced: `_run_job` slept in a `returncode is None` loop before
reading the client's stdout, so a full 64 KB pipe could deadlock the job;
service stderr went to DEVNULL; `service.log` grew without bound; cleanup ran
outside the GPU lease; cancellation raced worker termination; the nested model
executor had no ownership proof at all.

Fix (uncommitted, branch `fix/ace-music-corrective`):

- Pinned upstream `engine.py` patched (`.superpowers/upstream-pinned/patches/
  openfabric-ownership-receipt.patch`, digest
  `607e5db2c23d3cf88b31502b4c05d53815b4adcd1dd7add97832fa9decb81166`; patched
  engine digest
  `137dd29b7ef0ac58b3c3e2595d9d4d45c2625aef1cf641ef7a7778b4d6c9fb97`). The
  executor writes a bounded (≤512 B) receipt `{pid, pgid, supervisor_pid,
  token}` before inference is admitted and withdraws it on clean exit. T07
  verifies both digests before any managed install.
- Runtime: `AceMusicExecutorProof` (strict positive ints + 32-hex job-bound
  token), `build_stop_command` (pinned `service stop --json --quiet`),
  `build_service_env` now injects `ACEMUSIC_OWNERSHIP_RECEIPT`/`ACEMUSIC_OWNERSHIP_TOKEN`
  (job id is the token; invalid token raises), `parse_executor_receipt` fails
  closed on mismatch, `drain_bounded_log` caps file growth while draining to
  EOF.
- Job lifecycle rewritten: client stdout is read concurrently with execution
  (bounded by the result contract); service and client stderr drain to capped
  logs (8 MiB / 1 MiB); worker termination and proof happen inside the GPU
  lease `finally`; the executor's process-group identity is captured while the
  verified service is still alive (`pgrep -P` + receipt validation against the
  job token and the Rust service pid); the service is stopped through the
  pinned command (60 s bound, job-scoped `ACEMUSIC_HOST`, never autostart)
  with verified owned-process-termination fallback; publication runs only
  after cleanup is proven and a final cancel-intent check with no await before
  the atomic track commit; `CancelledError` persists `cancelled` (intent set)
  or `interrupted` (not set).
- `cancel()` is now async and idempotent: intent persisted before yielding to
  the owned task, cleanup awaited via `cancel_and_wait`, and a job is only
  reported cancelled when durable evidence proves no worker can remain;
  otherwise it stays as-is or quarantines. `shutdown()` logs cleanup failures
  instead of swallowing them. Route and queue-engine callers await cancel.
- New real-process test harness `app/ace_music_fake_engine.py` (fake serve /
  run / service-stop / nested executor with upstream-like process group and
  supervisor-death watchdog) plus 13 lifecycle tests covering success, nonzero
  exit, 16 MB stdout overflow without hanging, startup crash, generation
  timeout, cancel during generation, cancel before task start, backend
  shutdown drain, executor group proof with quarantine→recovery after forced
  supervisor death, and unrelated-process survival.

Real defects found and fixed by these tests:

1. `kill_process_tree`'s `communicate()` raced the diagnostic drain tasks on
   the same pipes (`RuntimeError: read() called while another coroutine is
   already waiting`); the owner-side reap now signals the group, drains the
   pipes to EOF, and awaits exit directly.
2. A full unread pipe made `Process.wait()` hang even after SIGKILL (classic
   asyncio trap); draining stdout/stderr concurrently with `wait()` resolves
   it.

Commands actually executed and exit codes:
  unittest contracts+runtime+jobs+lifecycle+queue-engines+queue-plan+
    module_runtime — Ran 183 tests, OK, exit 0.
  mypy --strict --follow-imports=silent × linux/darwin/win32 (contracts,
    runtime, jobs, fake engine + all four test modules) — Success, exit 0.
  git diff --check — exit 0.
Tests passed / failed / skipped: 183 / 0 / 0
Remaining limitations:
  - Readiness is still TCP-only; structured port-0 `service.json` announce
    and the no-autostart proof land in T04.
  - The executor receipt depends on the patched engine.py; T07 must verify
    the recorded digests before a managed installer may place it.
  - Windows has no POSIX process groups; ownership proof falls back to PID
    accounting (the engine itself is darwin-arm64 only).
Next task: T04

### Corrective execution run v3.0 — T04: port-0 announcement readiness + no-autostart proof (PASS)
- `serve` now uses `--port 0`; the service announces its real loopback address
  atomically at `$XDG_CONFIG_HOME/acemusic/service.json`, and the launch env
  deliberately omits `ACEMUSIC_HOST` so upstream cannot pin a guessed port.
- The orchestrator reads that announcement under a 600 s deadline, requires a
  bounded regular non-symlink file, and verifies the announced pid is the
  single child of the owned supervisor wrapper; anything else fails closed
  (`ace_music_worker_unverified` / `ace_music_start_failed`).
- Readiness is proven with bounded `acemusic ps --json --quiet` probes pinned
  to the announced host: warming/cold states keep waiting; failed state,
  wrong backend/precision, not-running, host mismatch, or unexpected
  generating work fail before any client launch. Validated runtime settings
  are persisted on the job. Ownership is rechecked immediately before run,
  and a service death in that window never triggers autostart.
- Executor receipts are now provable even when readiness failed before the
  identity capture: the token-bound receipt on disk is validated and the
  group-exit proof still runs, so no unproven leftovers survive failures.
- Tests: 14 new lifecycle tests plus runtime announcement/readiness tests;
  full backend suite 3457 OK; mypy strict ×3 clean; contracts regenerated
  and `--check` OK; frontend 2152 tests + build clean.

### Corrective execution run v3.0 — T05: shared resource admission + persistent quarantine (PASS)
- ACE Music submission now goes through the shared admission lock with the
  same conflict checks as local music: setup/queue reservations, GPU lock,
  native inference, video work, and other engines all reject a conflicting
  ACE Music job, and an active ACE Music job rejects competing native work.
- Disk budgeting uses the real worst case (48 kHz, 2 channels, largest
  accepted sample width, two PCM copies) plus an explicit scratch allowance,
  checked separately against the scratch and library volumes.
- Quarantine is now durable: a failed cleanup writes a persistent quarantine
  record that survives restarts, blocks new submissions and other engines'
  accelerator access (including the three raw GPU-lock entry points found in
  the audit), and is cleared only by verified recovery — never by a timer.
- Status reads, cancellation, shutdown, and recovery remain available while a
  quarantine is unresolved.
- Tests: 23 new admission tests; full backend suite green; mypy strict ×3
  clean; contracts unchanged and `--check` OK.

### Corrective execution run v3.0 — T06: recoverable publication (PASS)
- The validated checksum and a typed publication-evidence record are now
  written durably before the final audio file is published and before the
  track is attached, so a crash between any two steps is recoverable.
- Recovery reconciles from durable evidence: it attaches exactly one track,
  never regenerates music, never overwrites conflicting files, preserves
  failed-publication audio for retry, and never recreates a deliberately
  deleted track.
- Queue retry-save now runs targeted recovery of the existing job instead of
  the global recovery sweep.
- 13 new acceptance tests cover every crash boundary; full suite green.

### Corrective execution run v3.0 — T07: managed installation and immutable model manifest (PASS)
- ACE Music is now a genuine managed install/verify action on supported Apple
  Silicon hardware: pinned source (exact reviewed commit), two pinned-digest
  mandatory patches, locked Python 3.12 MLX environment, locked native build,
  and CLI/environment verification — all through the shared installer, with
  external or modified checkouts preserved and reported instead of touched.
- The model set is defined by a checked-in immutable manifest (22 files,
  exact Hugging Face revision, per-file SHA-256, 10.87 GB total). Downloads
  use exact revision-pinned URLs, are resumable, checksum-verified, and never
  overwrite unreviewed files (mismatches are quarantined).
- Status, inventory, and admission share one weight-readiness path: a cheap
  receipt identity check, with a forced full rehash whenever identity cannot
  be established. Missing, truncated, corrupt, or symlink-escaped weights are
  never reported ready.
- The compiled no-autostart guard is verified at install time by running the
  built binary against an absent service in an isolated config and requiring
  a bounded failure with no daemon, listener, or output. The real compiled run
  is blocked in this environment (no Rust toolchain) and deferred to the
  maintainer-authorized hardware gate (T12); the verification function and
  its failure handling are implemented and unit-tested.
- Setup approval scope now binds the model-manifest and patch digests; the
  setup terms gate covers ACE Music; generated-track training sources remain
  license-restricted, now including one level of provable editor-derived
  ancestry.
- 23 new acceptance tests; affected suites green; mypy strict ×3 clean on all
  touched files; contracts unchanged and `--check` OK.

### Corrective execution run v3.0 — T08: queue and terms consistency (PASS)
- The queue's ACE Music payload carries only the ACE Music request; Stable
  Audio variants, adapters, and conditioning are explicitly rejected for this
  engine at the contract layer.
- The queue owns the seed: model-led plan payloads are normalized to the
  persisted resolved seed before submission, mismatches are rejected, and the
  child's effective seed is verified (never a second random seed).
- Generation terms are enforced for direct and internal callers at admission
  and re-checked before execution, so work prepared before a policy change
  fails closed without starting any process.
- Quarantine is now visible to the queue even for terminal jobs and after
  restarts; the queue wait covers the full bounded job deadline (startup +
  generation + cleanup) plus margin.
- Retry-save reconciles retained audio through targeted recovery and never
  resubmits inference. Engine transitions keep verified cleanup before the
  next engine starts.
- 15 new tests; all ACE Music and queue suites green; mypy strict ×3 clean;
  contracts unchanged and `--check` OK.

### Corrective execution run v3.0 — T09: frontend lifecycle UI (PASS)
- The ACE Music panel now uses the repository's owned-request lifecycle:
  one in-flight request at a time, abortable, teardown-safe, with stale
  responses ignored after navigation or unmount.
- Generation is gated on platform support, installation, weights, accepted
  usage terms, quarantine state, and active jobs; every gate explains itself
  with an actionable, translated message.
- Blank optional fields send null (never a fabricated seed or duration); an
  explicit seed of 0 is honored; contract bounds are enforced client-side.
- Jobs show truthful stages, indeterminate progress when unknown, the
  effective seed, and actual duration; cancellation stays visibly in
  progress until the backend confirms a terminal state; quarantined jobs
  render a distinct cleanup-required state and block new generation.
- Exposed the durable quarantine flag on job responses (read from the
  database, never from stored payloads) and regenerated contracts.
- Fixed a latent double-nested locale namespace that made all ACE Music
  strings resolve to raw keys.
- 12 new frontend tests; full frontend suite (2164 tests) and strict build
  passed.

### Corrective execution run v3.0 — T10: fake-executable integration tests (PASS)
- The full job runner now has end-to-end integration coverage against a
  fake executable that honors the documented ACE Music CLI contract: real
  owned processes, real process groups, real receipts, no model weights, no
  ML imports, loopback only.
- Covered: successful direct and queue jobs (one saved track, matching
  SHA-256, persisted seed, verified service removal), invalid flags and
  malformed/wrong-seed/nonzero results (stable failure codes, no tracks,
  cleanup proven), oversize stdout (bounded, no deadlock), missing or
  foreign readiness (never contacted, never autostarted, foreign processes
  survive), service death before run, delayed shutdown on cancellation
  (verified dead group), repeated recovery idempotence, and shutdown drain.
- The fake is evidence of integration correctness against the CLI contract;
  it is not evidence that the real ACE Music binary or MLX inference works.
- 13 new integration tests; affected existing suites re-verified.

### Corrective execution run v3.0 — T11: full local verification (PASS)
- Backend suite: 3544 tests passed (11 skipped) with temporary config/data.
- Frontend: 2164 tests passed; strict type-policy build passed.
- Contract check passed; generated client types are in sync.
- Full strict-mypy platform loop (linux/darwin/win32) from CI passed
  unchanged, including the ACE Music module groups.
- Desktop tests passed. Diff reviewed: only in-scope ACE Music corrective
  changes, patches, tests, and documentation; nothing committed or pushed.
- Hardware qualification (T12) is a separate maintainer-authorized gate and
  was not run; all claims about real Apple Silicon behavior remain pending
  that gate.

## Continuation state audit (post-T11)

Branch `fix/ace-music-corrective` at baseline `a46fa7778d03666f4009a9967a744bab7a54a72e`
(reviewed commit is HEAD; no commits, pushes, or branch switches were made).
Working tree: 26 modified files + 11 new files, all in ACE Music corrective
scope; `git diff --check` clean; nothing staged. Note: the referenced
`docs/ace-music-corrective-execution-plan.md` does not exist in the repo;
the executed plan is `.superpowers/plans/ace-music-corrective-v3.md`
(git-ignored), matching the plan text supplied in the continuation request.

Per-task status (a task is VERIFIED only with passing regression tests):

```text
Task: T00 baseline + source authority          Status: VERIFIED
Task: T01 CLI args + upstream contracts        Status: VERIFIED
Task: T02 durable ownership + verified recovery Status: VERIFIED
Task: T03 cancellation-safe lifecycle + nested executor proof Status: VERIFIED
Task: T04 port-0 private readiness + no-autostart Status: VERIFIED
Task: T05 shared admission + durable quarantine Status: VERIFIED
Task: T06 recoverable publication + track attachment Status: VERIFIED
Task: T07 managed installer + model manifest    Status: VERIFIED (compiled no-autostart binary check BLOCKED: no Rust toolchain; deferred to T12)
Task: T08 queue + terms consistency             Status: VERIFIED
Task: T09 frontend lifecycle UI                 Status: VERIFIED
Task: T10 fake-executable integration tests     Status: VERIFIED
Task: T11 full local verification               Status: VERIFIED
Task: T12 hardware qualification                Status: NOT RUN (separate maintainer-authorized gate)
```

Commands and results from the verification run (all with temporary
config/data/library paths; exit codes 0 unless noted):

```text
backend/.venv/bin/python -m unittest discover -s app -p '*_test.py'
  -> Ran 3544 tests, OK (11 skipped), exit 0
frontend npm test -> 2164 passed; npm run build -> success
backend/scripts/generate_contracts.py --check -> exit 0
desktop npm test -> 87 passed, 1 skipped
CI strict-mypy loop (linux/darwin/win32, 21 groups each) -> all clean
post-audit re-run of 9 ACE Music modules -> Ran 247 tests, OK, exit 0
git diff --check -> clean; git status -> only in-scope changes
```

Remaining limitations: T12 hardware qualification not run (no real binary
build, no real inference, no real model download); installer compiled
no-autostart behavior test blocked on Rust toolchain (fake-executable
equivalent verified instead); individual authoritative model-file hashes
require maintainer-authorized verified acquisition per manifest policy.

Next task: T12 (maintainer-authorized hardware qualification gate).

### Final corrective pass v4.0 — F01: fresh installation repair (PASS)
Task: F01 repair fresh installation
Status: PASS
Files changed: backend/app/module_ace_music.py, backend/app/module_ace_music_test.py
Defect corrected: is_managed() verifies the configured path, not an existing
installation; a fresh managed directory reported True, so setup() took the
"existing checkout" branch and returned a manual outcome — the pinned source
was never cloned and fresh installs were impossible.
Implementation: setup() now gates on is_managed() (external/symlinked targets
are preserved unchanged), clones the pinned source via _clone() into a missing
managed target, records ownership immediately after cloning so interrupted
installs resume safely, requires existing targets to be owned checkouts
(_owned), then verifies the source pin, unexpected modifications, applies both
mandatory patches and re-verifies them before any build. No git reset --hard.
Regression test added: FreshInstallTest (7 tests) using a real local fixture
git repository with insteadOf URL rewriting — fresh clone + ownership record +
both patches applied, existing valid install preserved, interrupted install
resumes without re-cloning/re-applying, external checkout unchanged,
symlinked path rejected, wrong source commit and unexpected modifications
block the build. is_managed is never mocked in the fresh-install test.
Commands executed: python -m unittest app.module_ace_music_test (30 tests);
mypy --strict ×3 platforms on module_ace_music.py.
Actual results: 30 tests OK (exit 0); mypy clean on darwin/linux/win32.
Remaining blockers: none for F01.
Next task: F02 compiled no-autostart verification repair.

### Final corrective pass v4.0 — F02: compiled no-autostart verification repair (PASS)
Task: F02 repair compiled no-autostart verification
Status: PASS
Files changed: backend/app/module_ace_music.py, backend/app/module_ace_music_test.py
Defect corrected: the probe used an invalid bare host:port ACEMUSIC_HOST, a
1-second request duration, raw os.environ without clearing inherited service
addresses or enabling offline mode, and accepted any nonzero exit as proof —
a malformed argument, missing lyrics file or unrelated CLI error would count
as successful safety verification.
Implementation: verify_no_autostart now builds a valid http://127.0.0.1 URL,
omits duration, writes the mandatory empty UTF-8 lyrics file through the
existing runtime helper, builds the environment through the existing isolated
service-env builder plus the verified command-env host pin (clears inherited
ACEMUSIC_*/proxies/Python overrides, offline flags, no-autostart guard,
isolated XDG dirs), captures bounded stdout+stderr diagnostics, requires the
exact guard failure signature, checks for output file, service announcement,
unexpected listener and unexpected download artifacts, bounds the probe via
a patchable timeout constant, and cleans the probe workspace in finally;
owned probe processes are terminated by the existing owned-process helper.
Regression test added: NoAutostartVerificationTest (8 tests) executing the
real verification function against fake executables: patched fake passes;
unpatched success, missing-lyrics error, unrelated CLI error, unexpected
listener (surviving detached listener), unexpected download and probe
timeout (process termination proven) all fail verification correctly.
Commands executed: python -m unittest app.module_ace_music_test (38 tests);
mypy --strict ×3 platforms.
Actual results: 38 tests OK (exit 0); mypy clean on darwin/linux/win32.
Remaining blockers: none for F02; the real compiled-binary proof still
requires T12 hardware qualification.
Next task: F03 authoritative runtime readiness.

### Final corrective pass v4.0 — F03: authoritative typed runtime readiness (PASS)
Task: F03 authoritative typed runtime readiness
Status: PASS
Files changed: backend/app/module_ace_music.py, backend/app/ace_music_runtime.py,
backend/app/ace_music_jobs.py, backend/app/music_queue_plan.py,
backend/app/module_catalog.py + six test files
Defect corrected: admission relied on an untyped (supported, installed, detail)
tuple that only checked the verification receipt; a replaced binary, removed
install receipt, altered patches or changed model files could pass submission
and launch anyway, and status/inventory/queue preview used different partial
checks with no shared truth.
Implementation: new typed AceMusicReadiness model and evaluate_readiness()
evaluator in module_ace_music covering platform, pinned source, mandatory
patches, install receipt identity, environment fingerprint, native binary
identity (strict rehash for admission/execution, bounded identity for status)
and pinned model weights, with stable error codes and human details. submit()
and the pre-launch recheck inside _run_job both call the strict evaluator and
refuse with the stable code; engine_status, module inventory and queue
preview delegate to the same evaluator in bounded mode.
Regression test added: ReadinessTest (9 unit tests over a fully verified
real-git fixture with sparse model files) covering ready, missing weights,
missing receipt, replaced binary (strict blocks, bounded passes), wrong model
revision, tampered file, wrong source commit, removed patch and unsupported
platform; ReadinessAdmissionTest (5 tests) proving submit rejects and _run_job
launches no subprocess (spawn mocked) when evidence is missing or changed
between submission and execution; admission/lifecycle/publication/integration
harnesses now build the verified fixture and the two platform/not-installed
boundary tests drive the real evaluator.
Commands executed: unittest app.module_ace_music_test, app.ace_music_jobs_test,
app.ace_music_runtime_test, app.music_queue_plan_test, app.module_catalog_test,
app.ace_music_admission_test, app.ace_music_lifecycle_test,
app.ace_music_publication_test, app.ace_music_integration_test; mypy --strict ×3
platforms on all five changed modules.
Actual results: every suite OK (integration 13 OK; readiness 14 OK); mypy clean.
Remaining blockers: none for F03.
Next task: F04 GPU admission race.

### Final corrective pass v4.0 — F04: GPU admission race closed (PASS)
Task: F04 Close GPU admission race
Status: PASS
Files changed: backend/app/gpu_lease.py, backend/app/gpu_lease_test.py
Defect corrected: require_accelerator_available() ran only before acquiring
the outer lock and admission lock; an ACE Music quarantine raised in between
(that window) was missed and the lease was granted anyway.
Implementation: the protected section (inside both locks) now rechecks
accelerator admission after require_access(), so a quarantine or access block
raised after the pre-check blocks the lease before any owner is registered.
ACE Music's own lease stays exempt (its machinery is what the quarantine
tracks).
Regression test added: QuarantineRaceTest — event-driven interleaving with no
sleeps: the test holds the outer lock, waits until the pre-check has passed,
raises a durable quarantine (real DB row), releases the lock, and asserts the
lease is rejected with no owner registered; the ACE Music exemption and the
unblocked-lease control also covered. Verified the test fails on the pre-fix
code and passes with the fix.
Commands executed: unittest app.gpu_lease_test, app.ace_music_integration_test,
app.resource_admission_test; mypy --strict ×3 platforms on gpu_lease.py.
Actual results: all suites OK; mypy clean.
Remaining blockers: none for F04.
Next task: F05 process cleanup + recovery completion.

### Final corrective pass v4.0 — F05: process cleanup + recovery completion (PASS)
Task: F05 Process cleanup + recovery completion
Status: PASS
Files changed: backend/app/ace_music_jobs.py, backend/app/ace_music_jobs_test.py,
backend/app/ace_music_lifecycle_test.py
Defect corrected: _reap_owned() returned None, so callers could not tell a
proven cleanup from a quarantined failure and unconditionally released the
client ownership identity after a failed reap; unproven executor ownership
escaped quarantine whenever the receipt file happened to be absent; and the
pinned `service stop` command was sent on confinement trust ("whichever
service answers that port is ours") without verifying the port listener.
Implementation: _reap_owned() now returns the typed result
'exited'|'reaped'|'quarantined'; the client identity is released only when
the result is not 'quarantined'; _cleanup_unproven() quarantines on any
unproven executor ownership whether or not a receipt file survives;
new _verify_stop_port_owner() requires the sole TCP listener on the announced
port to be the owned service child of the owned supervisor (bounded lsof
query, fails closed to the verified kill fallback) before the stop command is
sent; _stop_service_verified() takes the announced port and gates on the
verification.
Regression test added: ProcessCleanupTest (4 tests, real subprocesses):
injected killpg failure proves the typed 'quarantined' result keeps the
identity and quarantines durably; unproven executor identity with no receipt
file quarantines; port verification accepts only the owned listener and
rejects a foreign one; the stop command spy proves a foreign port listener
never receives it and the fallback verified kill runs. The lifecycle reap
test now asserts the typed result. Supervisor teardown kills the process
group so an orphaned listener cannot stall pipe waits.
Commands executed: unittest app.ace_music_jobs_test, app.ace_music_lifecycle_test,
app.ace_music_integration_test, app.ace_music_publication_test,
app.ace_music_admission_test; mypy --strict ×3 platforms on ace_music_jobs.py.
Actual results: all suites OK on a repeated run; mypy clean.
Remaining blockers: none for F05.
Next task: F06 startup readiness state machine.

### Final corrective pass v4.0 — F06: startup readiness state machine (PASS)
Task: F06 Startup readiness state machine
Status: PASS
Files changed: backend/app/ace_music_runtime.py, backend/app/ace_music_jobs.py,
backend/app/ace_music_runtime_test.py, backend/app/ace_music_lifecycle_test.py
Defect corrected: a ps probe reporting running:false hard-failed startup with
ace_music_start_failed even though the owned supervisor was still alive; the
announcement-before-listener ordering and the stage transitions lived only as
inline loop logic with no typed, directly testable state machine.
Implementation: new typed startup_stage() state machine
(awaiting_announcement -> warming -> ready) in ace_music_runtime.py; the only
failures are deadline (ace_music_start_timeout), service exit
(ace_music_start_failed), and - inside classify_readiness - failed readiness,
a foreign answer, or an unsupported backend. classify_readiness now treats a
matching-host running:false answer as the transient pre-listener state
(warming) and keeps rejecting a mismatched host as worker_unverified.
_wait_for_ready() drives the loop through startup_stage(); a ready
classification cannot advance the stage before a verified announcement.
Regression tests: StartupStageTest (5 tests) covers awaiting, the
announcement gate on probe results, warming->ready, exit, and deadline;
classify_readiness running:false now asserts warming plus a foreign-host
variant; the lifecycle not_running fake now expects ace_music_start_timeout
under a shortened deadline, proving the deadline-bounded warming path.
Commands executed: unittest app.ace_music_runtime_test,
app.ace_music_lifecycle_test, app.ace_music_integration_test;
mypy --strict ×3 platforms on ace_music_runtime.py + ace_music_jobs.py.
Actual results: all suites OK; mypy clean on all three platforms.
Remaining blockers: none for F06.
Next task: F07 installer/model-integrity verification completion.

### Final corrective pass v4.0 — F07: installer/model-integrity verification completion (PASS)
Task: F07 Installer/model-integrity verification completion
Status: PASS
Files changed: backend/app/module_ace_music.py, backend/app/ace_music_jobs.py,
backend/app/module_catalog.py, backend/app/api/routes_ace_music.py,
backend/app/module_ace_music_test.py
Defects corrected: (1) the cheap size/mtime identity accepted symlinked
weight files, so a link whose target matched the receipt identity could make
bounded status report ready without any content verification; (2) the
download path trusted a symlinked destination with matching size and receipt
identity instead of quarantining it; (3) quarantining overwrote any existing
.quarantine file, destroying earlier evidence; (4) the strict readiness pass
(which rehashes up to ~10.8 GB on a receipt mismatch) ran synchronously on
the event loop from the ACE Music engine status route, the job submission
and pre-launch rechecks, the module plan estimate, and the final download
verification.
Implementation: model_files() rejects symlinks and escapes before building
the cheap identity; the download skip path requires a non-symlink regular
file; new _quarantine_path() never overwrites an existing quarantine (falls
back to .quarantine.1, .quarantine.2, ...); the strict evaluator calls in
submit/_run_job, the engine status route, _download_bytes in plan, and the
final _download_models verification now run through asyncio.to_thread.
Resumable, checksum-verified, atomically published downloads were already
implemented in the shared downloader and needed no change.
Regression tests (small fixtures only): ModelIntegrityF07Test (4 tests) —
symlinked weights excluded from the fast identity and fail closed through
the strict rehash; a linked destination with matching identity is quarantined
(link moved, target preserved) and replaced by the verified download; an
existing .quarantine survives with the new evidence at .quarantine.1; the
final strict rehash observes a non-event-loop thread.
Commands executed: unittest app.module_ace_music_test (51), app.ace_music_jobs_test,
app.ace_music_admission_test, app.ace_music_integration_test, app.module_catalog_test,
app.music_queue_plan_test; mypy --strict ×3 platforms on the four changed modules.
Actual results: all suites OK; mypy clean on darwin/linux/win32.
Remaining blockers: none for F07.
Next task: F08 integration + documentation review (including ci.yml restore).

### Final corrective pass v4.0 — F08: integration + documentation review (PASS, one flagged item)
Task: F08 Integration and documentation review
Status: PASS (with one flagged maintainer decision)
Files changed: docs/ace-music-implementation-status.md (this record only)
Review performed:
- Full uncommitted v4.0 diff inspected: 16 files, all inside the ACE Music
  domain plus the F04 gpu_lease recheck and the F07 off-loop evaluator calls.
  No unrelated features, no debug leftovers, no stray untracked artifacts.
- No shared Pydantic contract models changed; contracts --check exits 0.
- Strict typing kept local: mypy --strict ×3 platforms run after every task
  against the changed modules (see each task record above).
Flagged item (no action taken, per the v4.0 rule against GitHub Actions
edits): the T07 mypy scope addition (app/module_ace_music.py and
app/music_training_sources.py added to the large ci.yml mypy invocation,
+1/-1) is committed inside c8c3b84 and already present on origin/main.
Reverting it would require a new commit, which v4.0 does not authorize;
the working tree itself has no uncommitted ci.yml change. The maintainer
decides whether to keep the committed scope addition or land a revert.
Remaining blockers: none for F08.
Next task: F09 final software verification.

### Final corrective pass v4.0 — F09 regression fix: admission-lock suspension (PASS)
Task: F09 full-suite verification found one v4.0-introduced regression
Status: PASS (fixed and re-verified)
Files changed: backend/app/ace_music_jobs.py (submit readiness call), this record
Defect found: the full backend suite failed
reading_media_test.test_two_resumes_queued_behind_admission_start_only_one_worker
(0 != 1) on both full runs, while the HEAD worktree baseline passed (3544 OK).
Root cause (traced, not guessed): the F07 edit wrapped submit's strict
readiness evaluation in asyncio.to_thread *inside* `async with admission_lock`.
That real suspension let ace_music_admission_test's competing-submits case
create a genuine lock waiter, which binds the module-global admission lock to
that test's event loop (_LoopBoundMixin). Every later test loop that then
blocked on the lock (reading_media's resume behind the test's own hold)
raised "bound to a different event loop [locked]". HEAD had no such
suspension, so no waiter and no binding.
Fix: submit's strict readiness evaluation is synchronous again (rare strict
rehash under the lock is acceptable; the hot status/preview paths — engine
route, catalog inventory/plan — keep their off-loop evaluations and never
take the admission lock). _run_job's to_thread recheck was verified to run
outside the admission lock (gpu_lease releases it before yield) and stays.
Verification: repro pair (admission+reading) 41 OK; mypy --strict ×3 platforms
clean; focused ACE suite incl. reading_media_test 380 OK; full backend suite
re-run recorded below.
Remaining blockers: none known.

### Final corrective pass v4.0 — F09: final software verification (PASS)
Focused ACE suite (incl. reading_media_test): 380 tests OK, exit 0.
Full backend suite: 3590 tests OK (11 skipped), exit 0 — matches the
post-fix expectation after the admission-lock regression fix above; the
HEAD worktree baseline (c8c3b84) passed 3544 OK for comparison.
Frontend: npm test 2164 tests / 215 files passed, exit 0; npm run build
exit 0 (strict TypeScript).
Desktop: npm test 88 tests — 87 passed, 1 skipped, 0 failed, exit 0.
Contracts: generate_contracts.py --check exit 0.
Strict mypy platform loop replayed exactly from ci.yml: 63/63 invocations
passed (darwin, linux, win32).
Working tree: 16 files changed (v4.0 corrective work), uncommitted by
design — v4.0 authorizes no commit or push. No GitHub Actions edits were
made; the T07 mypy-scope hunk inside the already-pushed c8c3b84 remains a
flagged maintainer decision (see F08).
Outstanding non-software items unchanged: native ACE Music binary/model
digests and GPU inference are unverified here (no downloads, no inference,
no hardware qualification — T12 not run); licensing review outstanding.

## Pre-hardware review v4.1 (2026-12-14)

Scope: narrowly scoped pre-hardware corrections only — no F01–F09 repeat, no
redesign of the ACE Music integration. Branch: `main`, base HEAD `c8c3b84`
(= origin/main before this pass). All work below is in this record's
uncommitted tree, committed and pushed together with the v4.0 corrective
work per the explicit authorization for v4.1.

### v4.1 Task 1 — asynchronous readiness admission (PASS)

Files: backend/app/module_ace_music.py (new `evaluate_readiness_identity`,
`_git_head_commit`, `_patch_identity_ok`), backend/app/ace_music_jobs.py
(`submit` restructured).

Readiness is now split into two categories so the shared admission lock is
never held across expensive work:

- **Expensive verification** — SHA-256 binary rehash, full model integrity
  rehash when identity drifts, blocking source `git` checks, patch
  application checks: runs off the event loop (`asyncio.to_thread`) and
  outside the admission lock, reusing the existing owned-thread helpers.
- **Fast admission checks** — receipt identity, bounded file metadata,
  install state, setup/queue reservations, GPU/queue ownership, license
  terms, durable quarantine, shutdown state: run inside the lock immediately
  before registration.

`submit` sequence: (0) fail-fast shutdown/quarantine pre-checks (preserve
v4.0 error priority; authoritative rechecks remain in the lock);
(1) strict verification off-loop, outside the lock; (2) acquire
`admission_lock`; (3) bounded runtime-identity recheck via
`evaluate_readiness_identity`; (4) reject when evidence changed — managed
verification (setup) required, no bypass; (5) shared resource restrictions;
(6) persist and register with no suspension between the final decision and
registration; (7) release lock; (8) `_run_job` revalidates with the strict
evaluation immediately before engine launch (unchanged; already off-lock —
`gpu_lease` releases the admission lock before its yield — and off-loop).

`evaluate_readiness_identity` is bounded by construction: no subprocesses
(bounded `.git/HEAD` read; detached HEADs store the raw sha, symbolic refs
resolve through tiny loose ref files; packed refs/symlinks fail closed), no
large hashing (patch files are digest-pinned and size-capped; models use the
receipt size/mtime identity; the binary is existence+size only, with content
identity enforced by the strict pre-launch recheck). Error priority mirrors
the strict evaluator (platform → source → patches → receipt → binary →
environment → models). Status/preview paths keep the non-strict fast
identity path — no repeated full-model hashing during polling. No second
GPU lock introduced.

### v4.1 Task 2 — test event-loop isolation (PASS)

File: backend/app/loop_isolation.py (new) + scoped setUp in seven test
classes.

Root cause (traced in the v4.0 F09 regression, fixed structurally here):
Python 3.12 `asyncio.Lock` unlocked acquire takes a fast path with no loop
check; a blocked acquire binds the lock's loop (`_LoopBoundMixin._get_loop`),
so any later event loop that blocks on the same object raises "bound to a
different event loop". Test infrastructure now scopes the module-global
admission lock per test: `scoped_admission_lock()` installs a fresh real
`asyncio.Lock` and restores the original object afterwards. The production
lock object, its semantics, and every consumer's call-time resolution are
untouched — nothing is stubbed or weakened. Scoped classes: AdmissionTest,
ReadinessAdmissionTest, LifecycleTest, IntegrationHarness, PublicationTest,
QuarantineRaceTest, ReadingMediaTests. The integration harness already
drains owned `_tasks` before loop close; new tests drain their own waiters.
No `_loop` private-internal hacks; no live production lock replaced; no
concurrency test removed.

New regression coverage (backend/app/ace_music_admission_test.py,
AsyncAdmissionIsolationTest — controlled events and deterministic yields,
never arbitrary sleeps):

- `test_expensive_verification_does_not_block_event_loop` — a loop spinner
  must advance while the verifier thread blocks (threading.Event barrier).
- `test_identity_change_during_verification_prevents_generation` — stale
  "permitted" result plus receipt corruption during the wait yields
  `ace_music_engine_not_installed` and no queued row.
- `test_quarantine_during_verification_prevents_generation` — quarantine
  appearing during the wait yields `ace_music_worker_unverified` and no
  queued row.
- `test_sequential_event_loops_do_not_poison_admission_lock` — two
  sequential loops, a real waiter on each, fresh scope per loop, original
  lock restoration asserted after each scope.

Existing concurrency tests kept: competing submits (one admitted, one 409)
and the reading-media two-resume regression. Affected modules run
sequentially without cross-loop lock errors: 192 tests OK (admission, jobs,
module_ace_music, lifecycle, integration, publication, gpu_lease,
reading_media), exit 0.

### v4.1 Task 3 — verification evidence boundaries (PASS)

`app.ace_music_integration_test` run standalone: 13 tests OK, exit 0.
Precise distinction between evidence layers:

- **Unit-mocked process boundaries** (ace_music_jobs_test Readiness/
  RecoverWorker spies, admission rejection tests): `spawn_owned` and process
  helpers replaced with mocks/event spies; no process ever starts. These
  prove admission/rejection logic and "no subprocess on failed
  verification" — they are not process-behavior evidence.
- **Real fake-engine subprocesses** (integration, lifecycle, publication
  tests, ProcessCleanup/ProcessHelper): a real executable — a shebang script
  wrapping `ace_music_fake_engine.py`, chmod 755 — is spawned via
  `spawn_owned`. The fake mimics the pinned CLI's observable behavior (port-0
  announcement, nested executor process group, ownership receipt, service
  stop, WAV + result JSON, configurable failure modes). The full job
  machinery (admission, GPU lease, launch stages, cancellation, cleanup,
  publication) runs for real against it.
- **Actual compiled ACE executable**: never built or executed in this
  environment; no cargo-build evidence exists. Binary identity checks only
  compare fixture digests.
- **Actual MLX inference**: never executed. Model files are sparse
  size-correct fixtures; no weights downloaded, no GPU inference, no
  hardware qualification (T12 not run).

### v4.1 Task 4 — final verification

Focused affected modules (sequential): 192 tests OK, exit 0 (82.5s).
Integration standalone: 13 OK, exit 0 (15.6s).
Full backend suite: 3594 tests OK (11 skipped), exit 0 (760.8s) — v4.0's
3590 plus the four new regression tests.
Strict mypy: `ace_music_jobs.py` + `loop_isolation.py` clean on darwin/
linux/win32; ci.yml mypy loop replay: 63/63 invocations passed (darwin,
linux, win32). A first loop run under concurrent suite load hit transient
mypy internal errors from shared-cache contention; the clean replay passed
fully.
`git diff --check`: clean.
Frontend/desktop/contracts untouched by v4.1 (no changed files or shared
contracts) — not re-run.

### v4.1 handover — files, blockers, sync

Modified (17, tracked): backend/app/ace_music_admission_test.py,
backend/app/ace_music_integration_test.py, backend/app/ace_music_jobs.py,
backend/app/ace_music_jobs_test.py, backend/app/ace_music_lifecycle_test.py,
backend/app/ace_music_publication_test.py, backend/app/ace_music_runtime.py,
backend/app/ace_music_runtime_test.py, backend/app/api/routes_ace_music.py,
backend/app/gpu_lease.py, backend/app/gpu_lease_test.py,
backend/app/module_ace_music.py, backend/app/module_ace_music_test.py,
backend/app/module_catalog.py, backend/app/music_queue_plan.py,
backend/app/reading_media_test.py, docs/ace-music-implementation-status.md.
Untracked (new): backend/app/loop_isolation.py.
The tree contains the v4.0 corrective work (F01–F09, uncommitted by the
v4.0 design) plus the v4.1 corrections above; one commit covers both.

Outstanding blockers (unchanged, non-software): native ACE Music binary and
model weights are unverified here — no compiled-binary build, no downloads,
no GPU qualification (T12 not run); licensing review outstanding. GitHub
commit SHA and remote-sync confirmation are recorded in the delivery report
for this pass.

## v4.2 — final runtime compatibility pass (R01–R06)

Scope: complete the remaining runtime compatibility and safety corrections
identified after the v4.1 handover (`21ba9298a15b79538f1026454c332df1382cc0d4`).
No integration redesign; narrow scope; no new features. All work on `main`.

### v4.2 R01 — real MLX precision compatibility (PASS)

The upstream worker reports precision in string form (`"4-bit"`); the earlier
contract accepted only the legacy integer form, so a real ready service would
have failed admission.

- `AceMusicPrecision` is now a bounded normalized integer: a `BeforeValidator`
  accepts the verified integer forms (1–64, strict) and the recognized string
  forms (`"4-bit"` → 4, `"BF16"` → 16); anything else raises
  `ace_music_precision_unrecognized`. Normalization is bounded by regex and
  range; validation is not weakened — wrong precision (`"8-bit"`) still fails
  the readiness gate.
- The only accepted ready runtime remains MLX 4-bit
  (`RUNTIME_PROFILE = 'mlx-4bit'`, recorded in receipts).
- The fake engine mirrors the real upstream string form by default; legacy
  integer fixtures remain accepted by the contract.
- Tests: precision normalization + wrong-precision rejection in
  `ace_music_runtime_test.py` / `ace_music_lifecycle_test.py`.

### v4.2 R02 — real generated metadata compatibility (PASS)

Real upstream run results carry generated-metadata plan fields the old strict
plan model rejected, and represent time signatures differently from the
legacy fixtures.

- `AceMusicPlan` now carries six accurately bounded typed OPTIONAL fields
  (`caption`, `bpm`, `keyscale`, `timesignature`, `duration`, `language`)
  with `extra='forbid'`; an empty plan object `{}` is valid.
- `_normalize_time_signature` accepts the actual upstream representation and
  the verified legacy fixture representation (integer 1–64 → string form;
  booleans rejected).
- Mandatory generation-integrity evidence (checksums, model revision, source
  commit, runtime profile) stays strictly validated; plan fields are advisory
  metadata only.
- Tests: plan shape acceptance/rejection in `ace_music_runtime_test.py`,
  lifecycle generation with a full plan in `ace_music_lifecycle_test.py`.

### v4.2 R03 — installation/integrity evidence (PASS)

Admission previously re-verified identity by re-reading and re-hashing large
state inside the admission lock, and the installer could report success
without validating every component.

- `weights_identity_matches()` now cross-checks manifest bytes and sha256
  against the verifier's own record, not just one side.
- New `AceMusicIdentityEvidence` contract: the strict verification pass
  captures what it actually proved (source commit, patch digests, binary
  sha256/size/mtime, `Cargo.lock`/`uv.lock` digests, receipt digest, every
  verified model file's size/mtime).
- `evaluate_readiness_with_evidence()` runs the strict pass and returns
  `(readiness, evidence)`; submit Phase 1 captures evidence off-lock
  (`asyncio.to_thread`), Phase 2 rechecks inside the lock with
  `evaluate_readiness_identity(environment, evidence)` — bounded by
  construction: git HEAD, per-patch state, receipt re-read + digest, binary
  stat, lock rehash, model stat identity. No large hashing in-lock. Evidence
  is required: `None` evidence yields a platform error or
  `READINESS_ERROR_RECEIPT`.
- `_run_job` keeps its strict recheck inside the GPU lease (never takes the
  admission lock there).
- Installer `verify()` validates every component before reporting success;
  a broken install returns a `manual` outcome with the failing error code and
  is preserved unchanged.
- Model downloads persist a per-file receipt after each verified file, so an
  interrupted download resumes instead of restarting.
- Tests: `module_ace_music_test.py` (IdentityEvidenceTest, download
  isolation, installer verify, bounded readiness) and
  `ace_music_admission_test.py` (mid-verification binary/lock tampering
  prevents generation).

### v4.2 R04 — cleanup/publication safeguards (PASS)

Ten corrections in `ace_music_jobs.py`, each with regression coverage using
real fake-engine subprocesses:

1. A quarantined client reap now fails the job closed
   (`ace_music_worker_unverified`): a successful CLI response never publishes
   a track while cleanup is unproven.
2. The affected process identity is kept until verified termination (the
   identity is released only on a proven reap).
3. The lease-internal cleanup is shielded (`await_cleanup`): repeated
   cancellation cannot interrupt owned cleanup and strand an unproven worker.
4. `_cleanup_unproven` isolates per-worker failures: one worker's cleanup
   error no longer skips the others; every owned worker is attempted.
5. Scratch files and ownership evidence survive while quarantine is
   unresolved (verified recovery needs them); cleanup happens only when the
   job is not quarantined.
6. Recovery terminates verified owned clients/services before proving the
   nested executor group exited: the executor's exit depends on the service
   dying, so the old order waited out the proof deadline against a live
   service and quarantined recoverable jobs.
7. Nested executor evidence is checked even when the DB envelope is
   incomplete or malformed: `_prove_executor_exit` falls back to the
   on-disk receipt; `_recover_worker` lets disk evidence decide; a
   proven-empty job supersedes the malformed row instead of being blocked by
   it. No unrelated process is ever signaled; quarantine is never cleared
   without verified evidence.
8. The final service probe must return `ready` before the client launches;
   a regressed/unavailable probe fails with `ace_music_start_failed`
   (and the existing pre-generation liveness recheck fails closed with
   `ace_music_worker_unverified`).
9. Service ownership is rechecked immediately before generation.
10. Recovery validates the existing attached audio and its checksum before
    reconciling an interrupted publication to `done`; corrupted or missing
    audio yields `ace_music_save_failed` and is preserved. An already-done
    job keeps its status (a deleted track is never recreated), and at most
    one track is ever attached across any number of recovery passes.

New tests: repeated cancellation, unproven-cleanup non-publication,
scratch/evidence survival, final-probe regression, corrupted attached audio,
no duplicate track, recovery drain ordering — in
`ace_music_lifecycle_test.py`, `ace_music_publication_test.py`,
`ace_music_jobs_test.py`. One pre-existing malformed-envelope test was
updated to the new disk-evidence contract (live executor evidence still
quarantines; proven-empty supersedes).

### v4.2 R05 — final verification

Focused ACE suites (sequential): jobs+admission 66 OK (131.3s);
lifecycle+publication+integration 56 OK (66.1s); seven new R04 tests OK
(29.6s); six-module focused run 206 OK (230.9s); contracts 44 OK.
R03 focused evidence: module tests 62 OK + admission 29 OK (91, 15.8s);
jobs+installer 84 OK (8.6s).
Full backend suite: 3625 tests OK (11 skipped), exit 0 (1186.9s) on the
final code — v4.1's 3594 plus the 31 regression tests added across R01–R04.
Strict mypy (solo, darwin/linux/win32): `ace_music_contracts.py` ×3 and
`ace_music_jobs.py` ×3 (re-verified after the final edit) clean, plus
`module_ace_music.py` ×3 and `module_install.py` ×3 from the R03 evidence
(unchanged since) — 18/18 "Success: no issues found".
Contracts: `generate_contracts.py --check` exit 0 — the ACE Music plan/status
schemas are internal integration contracts and are not part of the generated
frontend API schemas; no regeneration required.
Frontend/desktop: no changed frontend, desktop, or shared-contract files in
v4.2 — not re-run.
`git diff --check`: clean.

### v4.2 R06 — T12 hardware qualification procedure (documented, NOT RUN)

`docs/ace-music-t12-qualification.md` records the reproducible qualification
procedure for Apple Silicon macOS: toolchain prerequisites, managed source
install with both digest-pinned patches, locked environment verification,
compiled no-autostart check, pinned model manifest download + strict
verification, admission, real generation, cancellation + cleanup,
publication/playback, engine switching, and measured performance/memory.
No weight downloads, no GPU inference, and no compiled-binary build were
executed in this pass; T12 remains a maintainer-authorized gate. Production
readiness is NOT claimed.

### v4.2 handover — files, blockers, sync

Modified (12, tracked): backend/app/ace_music_admission_test.py,
backend/app/ace_music_contracts.py, backend/app/ace_music_contracts_test.py,
backend/app/ace_music_fake_engine.py, backend/app/ace_music_jobs.py,
backend/app/ace_music_jobs_test.py, backend/app/ace_music_lifecycle_test.py,
backend/app/ace_music_publication_test.py, backend/app/ace_music_runtime_test.py,
backend/app/module_ace_music.py, backend/app/module_ace_music_test.py,
backend/app/module_install.py.
New (1): docs/ace-music-t12-qualification.md.
This section plus the R05 record are updated in the same commit.

Outstanding blockers (unchanged, non-software): native ACE Music binary and
model weights are unverified here — no compiled-binary build, no downloads,
no GPU qualification (T12 not run); licensing review outstanding. One
intermediate suite run under heavy load reported two transient failures:
the optional-engine assertion `test_wan_and_rvc_happy_paths_check_local_files_only`
(a provably hash-dependent flake — the substring `14b` inside a random job
hash) and `test_deleted_track_of_done_job_is_not_recreated`. Neither
reproduced on the final code: both pass on isolated re-run and the final
full-suite run is clean. GitHub commit SHA and remote-sync confirmation are
recorded in the delivery report for this pass.
