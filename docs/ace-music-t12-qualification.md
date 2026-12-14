# ACE Music T12 — hardware qualification procedure

Status: **NOT RUN** — reproducible procedure only. No compiled-binary build,
model download, or GPU inference has been executed in development sessions;
this pass deliberately performs none of them. T12 is a separate
maintainer-authorized gate and must not be claimed as complete from this
document alone.

Platform gate: Apple Silicon macOS (`darwin-arm64`) only. The integration
rejects every other platform at setup and admission
(`unsupported_platform`).

## 0. Authorization and safety gate

- Obtain explicit maintainer authorization before any step that downloads
  model weights or executes inference. Weight downloads and GPU inference are
  the only two actions this document authorizes; nothing else.
- Verify licensing terms for the ACE Music source and model weights before
  downloading. Licensing review is an outstanding blocker; an unreviewed term
  is a stop condition, not a warning.
- Record the machine identity (model, chip, macOS version, memory) in the
  evidence log. Results are not portable between machines.
- Never run T12 against a library that holds irreplaceable user data without
  a verified backup; use a temporary `OPENFABRIC_CONFIG`/`OPENFABRIC_DATA_DIR`
  pair for the qualification run itself.

## 1. Toolchain prerequisites

Required, all installed through the system package manager (never through the
installer):

- `git`, Xcode Command Line Tools.
- Rust toolchain ≥ 1.89 (`cargo --version`); the pinned build uses
  `--locked`, so the toolchain must satisfy `rust-toolchain`/`Cargo.lock`.
- `uv` (Python version manager/installer; ≥ the version the repo pins).
- Free disk: build output + full model manifest size (see
  `backend/app/ace_music_model_manifest.json`, `total_bytes`) + headroom.

Verify: `cargo --version`, `uv --version`, `git --version` all succeed and
are recorded in the evidence log.

## 2. Managed source install

Run the managed ACE Music setup (UI module install or the equivalent
`module_install` entry) with `download_models` **off** for this step.

Expected behavior, each step evidence-worthy:

1. Platform check passes (`darwin-arm64`).
2. Prerequisite gaps empty (else setup returns a `manual` outcome naming the
   missing tools; install them and rerun).
3. Managed target cloned from the pinned source at
   `bcd16f844619e1e64dbceabc0e8018a17cb61d8d`; ownership recorded immediately
   so interrupted installs resume safely.
4. `verify_pinned_source` passes; no unexpected source modifications outside
   the two patched files.
5. Both mandatory patches verified against checked-in digests before apply
   and re-verified after apply:
   - `ace-music-no-autostart.patch`
     (`07fa3c240b1ad2b87f0c7c3296e55d7e595f9a98bccd8e679dd3a0ab633a1ace`)
   - `ace-music-ownership-receipt.patch`
     (`607e5db2c23d3cf88b31502b4c05d53815b4adcd1dd7add97832fa9decb81166`)
6. Locked Python environment: `uv sync --locked --extra mlx --python 3.12`.
7. Native build: `cargo build --release --locked`; binary at
   `target/release/acemusic`.
8. Compiled no-autostart guard verification (`verify_no_autostart`) passes.
9. CLI reports version `0.1.1`; `serve --help` and `run --help` succeed.
10. Install receipt `.openfabric-ace-music-install.json` written with
    `runtime_profile: mlx-4bit`, source commit, patch digests, binary
    sha256, `Cargo.lock`/`uv.lock` digests, environment fingerprint.

Evidence: setup outcome string, receipt contents (redact nothing; the
receipt holds no secrets), `cargo`/`uv` command exit codes.

## 3. Locked environment verification

- Every package in `REQUIRED_PACKAGES` (numpy, scipy, pyyaml, soundfile,
  tinytag, loguru, transformers, safetensors, py3langid, mlx, mlx-lm,
  mlx-dspark) importable from the engine venv at the locked versions.
- `Cargo.lock` and `uv.lock` digests in the receipt match the checkout.
- Bounded readiness (`evaluate_readiness(..., strict=False)`) reports the
  identity layer verified; the strict pass rehashes and is covered by step 5.

## 4. Pinned model manifest download + verification

Authorized download step. The manifest
(`backend/app/ace_music_model_manifest.json`) pins repository, revision
`24af681c6be59f85cca8213a898de2e0b854ea04`, per-file `path`/`bytes`/
`sha256`/`storage`.

1. Run managed model download (setup/verify with `download_models` on).
2. Each file is fetched from
   `https://huggingface.co/{repository}/resolve/{revision}/{path}` and
   verified against byte count and sha256 before it counts.
3. The receipt records per-file progress after each download, so an
   interrupted run resumes instead of restarting.
4. `verify_weights_strict` passes over the full manifest; readiness reports
   `models_verified` and `generation_permitted`.

Evidence: manifest `total_bytes` vs. downloaded bytes; strict verification
exit status; receipt `models` map digests.

## 5. Admission and real generation

1. Confirm strict readiness permits generation (identity evidence captured).
2. Submit one ACE Music job through the app API with a temporary library.
3. Observe the full owned lifecycle: foreground `acemusic serve` announcement
   on a real OS-assigned port, readiness probe, nested executor process
   group, ownership receipts, generation, exit-proof, publication.
4. Job reaches `done`; output WAV exists with a sha256 matching the
   publication evidence; exactly one track attached.

Evidence: job status transitions, announcement host/port, receipt files,
publication checksum.

## 6. Cancellation and cleanup

1. Submit a second job long enough to cancel mid-generation.
2. Cancel through the app; the owned service, client, and nested executor
   group must all be proven exited; no unproven worker may survive.
3. Job reaches `cancelled` (or `failed` if cleanup is unprovable — in which
   case quarantine is expected and must clear only after verified recovery).
4. No orphan processes: `pgrep -fl acemusic` shows nothing for the job; the
   unrelated-process guard holds (a foreign process is never signaled).

Evidence: process accounting before/after, job terminal state, quarantine
flags.

## 7. Publication and playback

1. The completed track appears in the library after browser reload
   (persistence is backend-owned).
2. The audio plays in the web UI from start to end without corruption.
3. Checksum shown/verified for the track matches the generation evidence.

Evidence: reload screenshot or session note, playback confirmation, checksum.

## 8. Engine switching

1. With an ACE Music job completed, switch the active engine away from
   `ace_music` and back.
2. No `acemusic serve` process may autostart on switch (the no-autostart
   patch under test); only job submission launches the service.
3. Jobs route to the selected engine; an ACE Music job after switching back
   completes normally.

Evidence: `pgrep` checks around switching, second job status.

## 9. Performance and memory (measured, never estimated)

Record actual values for this machine only:

- Wall-clock generation time vs. requested duration (one short job, one long
  job).
- Peak resident memory of the service and executor groups
  (`/usr/bin/time -l` or Activity Monitor sampling).
- Unified memory pressure during generation (no swap storm; thermal state
  noted).
- Repeated-run stability: run the same job three times; all three must reach
  `done`.

These numbers feed the voice-quality and performance labels only after
reviewed screening; they are not marketing claims by themselves.

## 10. Recording results

Append to `docs/ace-music-implementation-status.md`: date, machine identity,
each step's command and exit code, measured performance/memory values, and
any limitation observed. Update the T12 task status line only from recorded
evidence. If any gate fails, stop, preserve the checkout and receipts, and
report the failure honestly — a failed gate is a valid T12 result.

## Rollback notes

- The installer never resets user changes and never uses `git reset --hard`;
  a failed build leaves the checkout and build output preserved.
- Model weights live outside Git; removing them does not affect the source
  checkout.
- Quarantine, once set, clears only through verified recovery; do not clear
  it by hand or by timer.