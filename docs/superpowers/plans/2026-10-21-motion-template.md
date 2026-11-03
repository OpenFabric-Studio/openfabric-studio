# Motion template implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a local Motion template video mode whose 4-second proof and full-song export share one CPU compositor.

**Architecture:** `video_motion.py` owns the fingerprint, section rules, and streaming CPU compositor. Preview and export invoke it through the existing owned process supervisor; soundtrack normalization, metadata and recoverable publication remain in `video_render.py`. The Create video screens show a layout while editing and play the proof file.

**Tech Stack:** FastAPI, Pydantic, FFmpeg, Pillow, Vue, Vitest.

**Spec:** `docs/superpowers/specs/2026-10-21-motion-template-design.md`

## Files

- Create `backend/app/video_motion.py` — fingerprint, section checks, raw frames, MP4 encode.
- Create `backend/app/video_motion_test.py` — CPU frame and approval regressions.
- Modify `backend/app/video_contracts.py` — `motion` mode, proof and approval records, preview request, job operation.
- Modify `backend/app/video_projects.py` — clear proof and approval when the fingerprint changes; drop them on duplicate.
- Modify `backend/app/video_render.py` — motion preview, approve, export, resume, readiness.
- Modify `backend/app/api/routes_videos.py` — the three motion routes and `stale_preview` status.
- Modify `frontend/src/api/videos.ts`, `useVideoWorkspace.ts`, `VideoDirectionPanel.vue`, `VideoPage.vue`, locales, and the direction test.
- Create `frontend/src/views/video/VideoMotionLayout.vue` and its test.
- Regenerate `frontend/src/api/generated.ts`. Do not hand-edit it.

- [x] Add failing compositor tests, then `video_motion.py`, and run `backend/.venv/bin/python -m unittest app.video_motion_test`.
- [x] Add the contracts, invalidation, jobs, and routes. Extend the same test module for approval, gaps, cancel, and resume. Run that unittest module.
- [x] Regenerate contracts. Add the fourth approach, layout, proof, and export gate. Run the direction and layout Vitest files.
- [x] Run `generate_contracts.py --check` and the video frontend tests that cover direction and the workspace.

## Integration review

- Render at most 24 cover frames at a time and stream them to the encoder; never retain a full song in memory.
- Use the existing worker receipt, cancellation and descendant-draining path, with verified source snapshots and per-run scratch cleanup.
- Reject changed picture settings before reserving an export. Preserve source metadata, apply requested loudness, measure the encoded result, and persist pending exports for recovery.
- Verified 19 motion regressions, including raw-frame parity, bounded production, actual POSIX descendant cancellation, measured loudness, retained credits and interrupted publication recovery. Frontend tests/build, generated contract drift and the relevant strict Python scope passed; integration runs the combined suite.
