# Beat Prompt Score Foundation Implementation Plan

> Use test-driven implementation for this provider-independent layer. Integration follows the maintainer's provider decision. Preserve unrelated work and do not commit or push.

**Goal:** Validate an AI-written score and produce a genuinely editable/renderable beat document.

**Architecture:** Bounded Pydantic wire models feed a pure converter that owns
document metadata and validates against the existing beat compiler and kit.
There are no provider calls, filesystem writes, or automatic preset fallbacks.

**Tech Stack:** Python/Pydantic and existing beat contracts/compiler, unittest.

## Task 1 — Bounded score models

- [x] Add failing synthetic fixture tests in `backend/app/beat_prompt_score_test.py`
  for an actual drum/bass/chord score, strict finite bounds, duplicate and unknown
  references, invalid pitches and more than 512 events.
- [x] Implement the exact wire models specified in
  `docs/superpowers/specs/2026-11-03-beat-prompt-design.md` in
  `backend/app/beat_prompt_score.py`. All fields are required and extras forbidden.

## Task 2 — Existing document conversion

- [x] Implement `score_document(score, manifest, *, identifier, title, seed)`
  returning BeatDocument. Inject roles/manifest digest and generic renderer;
  expand omitted silent parts in consistent order; enforce existing compile limits.
- [x] Verify the resulting document uses the actual requested note events,
  supports multiple chord voices and sections, and never selects the styled
  replacement renderer. Invalid plans must fail with a stable BeatError code.
- [x] Run isolated focused unittest and strict mypy for the new module on Linux,
  macOS and Windows typing paths. Report actual results before provider integration.

## Verified foundation checkpoint

- 39 tests passed across score, beat contracts and compiler, with temporary
  configuration, library, module and Seed-VC paths.
- Strict mypy passed for the new module on Linux, macOS and Windows paths.
- Contract generation check and whitespace diff check passed.
- The new module is included in the existing CI beat type-check group.
- No live planner request, audio render, application restart or commit was made
  for this foundation. Frontend and provider integration are still outstanding.

## Resolved provider decision

The maintainer chose the existing OpenRouter connection with per-request
cost/transfer approval. The [integration plan](2026-11-03-beat-prompt-integration.md)
tracks provider admission, retained plans, Easy controls, local variation/render
handoff, integration checks and browser verification. No paid development test or
local model installation was authorized.
