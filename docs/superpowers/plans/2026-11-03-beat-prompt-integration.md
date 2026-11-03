# Easy beat prompts with OpenRouter

The maintainer approved OpenRouter with an estimate and explicit cost/transfer
approval before every paid plan. Preserve all existing work; no commits or paid
test calls are authorized. Reuse the current provider credentials, receipt ledger,
quote admission, compiler, beat storage, renderer and editor.

## Scope and interfaces

1. Provider plumbing: one reviewed structured-output text model, live prices,
   conservative text/schema/output token estimate, exact input identity and one
   bounded POST without retries. Receipts distinguish rejection from ambiguity.
   Existing media behavior and all prior uncommitted Lyria work remain intact.
2. Domain: strict request/job/publish contracts, deterministic input built from
   prompt and exact installed kit, persisted task/input/output/manifest snapshots,
   raw paid response retained before parsing, no automatic resubmission after
   restart. Validate the actual score through `score_document`; reject silent,
   incomplete, refused or invalid scores. One idempotent local publication per
   plan creates 1–10 variations atomically. First variation preserves exact notes;
   additional variations adjust timing/dynamics, preserving pitches and structure.
3. API/integration: local-origin routes under `/api/beats/prompt`, additive SQLite
   migration, startup recovery, shutdown draining, busy reporting, generated client
   contracts and CI type checks. Existing manual Easy mode remains available.
4. UI: reusable Easy-mode prompt panel, installed-kit sound limits, free model
   refresh/estimate, visible model/estimate/transfers, explicit approval, honest
   job states and saved plan history/reload recovery. Review summary/tempo/parts,
   create variations locally, render existing beats and open Advanced editing.
   Editing the request or refreshing capabilities invalidates approval.
5. Verification: failing focused regressions before code, mocked provider and
   temporary storage, quote identity/duplicates/reload/cancellation/transaction
   failure coverage, frontend tests/build, backend suite/contracts, strict Python
   platform loop, independent spec and quality review. Restart only when idle;
   browser-check free estimate and editing without sending a paid request.

## Ownership

- Provider agent: `openrouter_contracts.py`, `openrouter_catalog.py`,
  `openrouter_client.py`, new `beat_prompt_provider_test.py`.
- Root: public prompt contracts, domain/storage/API/startup/busy/generator/CI,
  domain tests and integration review.
- UI agent: new panel/API/tests, BeatMaker integration and beat locale strings.

No model installation, new dependency, automatic provider retry, file deletion,
unrelated refactor or publication is part of this change.

## Completion evidence — 3 November 2026

- Implemented provider admission, retained jobs/scores, atomic local publication,
  Easy prompt/review controls, reload recovery and existing render/editor handoff.
- Full isolated backend discovery: 3,261 tests, 11 environment/platform skips,
  successful exit. After the boundary/review refinements, 70 focused prompt,
  provider, score, store, renderer and soundbank tests passed against final code.
- Final frontend suite: 2,143 tests across 213 files passed. Strict policy,
  TypeScript and Vite build passed. Desktop: 87 passed, one platform skip.
- All 63 configured CI mypy groups passed across Linux, macOS and Windows.
  The Mac-only binary ownership helper now returns before using POSIX identity
  APIs on other platforms; a regression proves the guard.
- Generated contracts and whitespace diff checks passed. Independent spec and
  quality review found no remaining important issues after fixing saved-revision
  rendering, failed-write rollback, unusable kit admission, unsupported pricing,
  initial history gating and paid-response retention before receipt finalization.
- The real temporary-kit CPU render test confirms planned drum/bass stems are
  audible, unused lanes stay silent, and stems sum exactly to the mix without
  the styled renderer replacing the score.
- Chrome on the live loopback app: refreshed public capabilities, obtained a free
  estimate, verified editing clears it, and left approval unchecked. The displayed
  conservative estimate for the final sample brief was USD 0.029132; this is not
  a fixed price or billing cap. No paid request was made. Screenshot:
  `/tmp/openfabric-beat-prompt-2026-11-03.png`.
- Development app was restarted only after confirming idle, using `./dev.sh`;
  it is running at `http://127.0.0.1:5173/music/beats`.

Validation limits: real paid model output and subjective musical quality remain
unverified. An exploratory strict check explicitly including legacy `db.py`
reported seven existing typing errors outside CI's declared checked scope;
that file changed only to register the additive migration. No commit/push or
platform packaging was performed. Existing unrelated working changes were kept.
