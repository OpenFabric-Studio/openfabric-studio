# Lyria Settings Implementation Plan

> **For agentic workers:** Use superpowers:subagent-driven-development or superpowers:executing-plans task by task. Preserve existing uncommitted work; do not commit or push without a new maintainer request.

**Goal:** Add the approved musical brief and optional native sampling controls to Cloud Music without weakening cost approval or recovery.

**Architecture:** Extend the existing Pydantic provider contracts and catalog. Compose musical guidance once on the backend, bind it and sampling values to the existing quote, and forward it through the existing durable cloud job. Extend the current Vue form using generated types and existing styling.

**Tech Stack:** FastAPI/Pydantic, Vue 3, generated TypeScript contracts, unittest and Vitest.

## Task 1 — Backend contracts, formatting and paid boundaries

Files: `backend/app/openrouter_contracts.py`, `openrouter_catalog.py`,
`openrouter_client.py`, `cloud_music.py`, their existing tests, and generated
`frontend/src/api/generated.ts` (generator only).

- [x] Write and run failing tests for brief-only input and composition, finite
  strict sampling bounds, unsupported settings, combined length and quote mismatch.
  Example: quote `temperature=0`, then validate the same quote with
  `temperature=1`; require `quote_mismatch` before a provider POST.
- [x] Add the fields named in the approved spec and the backend formatter.
  Bind `temperature` and `top_p` in `OpenRouterQuoteRequest`; only music may use
  these values. Return `prompt_preview` for music quotes only.
- [x] Test provider transport with a synthetic SSE response: the exact preview
  becomes `messages[0].content`; explicit zero survives; null fields are absent.
- [x] Update cloud submit to preserve every base request field, including the
  brief and sampling settings, rather than reconstructing only three fields.
- [x] Run focused isolated provider/cloud tests; generate client types using
  `backend/.venv/bin/python backend/scripts/generate_contracts.py` with temporary
  `OPENFABRIC_CONFIG`, `OPENFABRIC_DATA_DIR`, `SEED_VC_DIR`, module paths.

## Task 2 — Accessible musical direction and Advanced controls

Files: `frontend/src/views/music/CloudMusicPanel.vue`,
`CloudMusicPanel.test.ts`, `frontend/src/locales/cloudMusic.ts`.

- [x] Add failing UI tests: structured brief reaches quote/submit; all defaults
  stay Auto; manual zero is retained; editing any setting clears approval;
  unavailable controls are not forwarded; legacy prompt still works.
- [x] Add optional direction, lyrics and structure inputs. Use generated request
  types/parsers and finite native numeric input values, without unchecked casts.
- [x] Move sampling overrides into a collapsed Advanced disclosure. Gate controls
  by catalog capability, keep numeric blanks null, and add Reset to Auto.
- [x] Deep-watch the brief plus all sampling fields for quote invalidation.
  Show the exact backend preview in the estimate card. Keep raw errors private.
- [x] Run `npx vitest run src/views/music/CloudMusicPanel.test.ts` from frontend,
  then `npm test` and `npm run build`.

## Task 3 — Integrated verification and documentation

Files: `docs/openrouter-media.md` and the spec/plan above.

- [x] Document Auto, prompt guidance, sampling uncertainty and quote binding.
- [x] Run isolated full backend discovery, contract `--check`, and all CI mypy
  platform commands. Distinguish existing Windows beat-render typing failure.
- [x] Review the scoped final diff and request an independent read-only review.
- [x] Check runtime idle state, restart the owned development app safely, refresh
  the free catalog and exercise brief/advanced inputs through a free estimate.
  Verify final prompt preview and edit invalidation; do not generate paid music.
- [x] Save browser evidence, report actual checks and limitations, leave the app
  running and all changes uncommitted.

## Verification — 3 November 2026

- Full backend discovery: 3,224 tests, passed with 11 existing skips.
- Full frontend: 2,113 tests passed; focused Cloud Music: 29 passed.
- Strict frontend build and generated contract drift check passed.
- CI platform typing: 62 of 63 groups passed. The existing Windows
  `app/beat_render.py:170` use of `os.getuid` remains the only failure; no new
  cloud setting type errors were reported.
- Independent read-only feature review found no important issues.
- Real loopback browser: catalog refresh exposed temperature/Top-P/seed; a
  structured Spanish brief produced the exact quoted prompt; an edit removed
  the quote/approval; Reset to Auto preserved direction and cleared overrides.
  Generation consent stayed unchecked and no paid generation was submitted.
- The development app remains at http://127.0.0.1:5173/music/openrouter.
- Audible sampling effects remain unmeasured; changes are uncommitted.
