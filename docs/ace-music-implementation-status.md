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
