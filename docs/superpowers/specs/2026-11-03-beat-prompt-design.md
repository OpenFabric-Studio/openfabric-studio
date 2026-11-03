# Prompt-based Easy beats

Approved user flow: describe a beat, review an editable AI-generated plan,
create local variations, render previews, and retain Advanced editing.

The maintainer chose the existing OpenRouter connection with an estimate and
explicit cost/transfer approval before each paid plan. No paid development test
or local model installation was authorized. The score foundation is independent
of the selected provider; the integrated workflow uses GPT-4.1 Mini's reviewed
structured-output endpoint and live token prices.

## Score foundation

Use a bounded typed score rather than natural-language keyword presets. The AI
chooses actual onset positions, velocities, pitches and durations, plus musical
sections. Backend validation resolves instrument IDs against the selected kit.
All document IDs, sample identities, roles and renderer versions are backend-owned.

Private score wire models live in `backend/app/beat_prompt_score.py`:

- Note: `index` 0–1023, `velocity` 1–127, nullable MIDI `note_midi` 0–127,
  `gate_steps` 0.05–8. Every property is required; null means unpitched.
- Part: `id`, `label`, `instrument_id`, `gain_db` -18–3, `pan` -1–1.
- Pattern part: `part_id`, `notes` (at most 64).
- Pattern: A–D `id`, 1–4 `bars`, part note lists.
- Score: `summary`, `warnings`, `bpm` 20–300, `swing` 0.5–0.75,
  existing `BeatMeter`, 8–16 parts, 1–4 patterns and a bounded section chain.
  IDs/references must be unique and resolvable; at most 512 note events.

Convert to the existing BeatDocument, BeatPattern, BeatLane and BeatStep models.
Each pattern gets all declared parts in the same order, including silent lanes.
Compile against the exact manifest before accepting the score. Unknown sounds,
duplicate grid positions, invalid pitch ranges, excessive duration/polyphony,
and unsupported swing are errors, not silent changes or preset fallbacks.

Prompt scores use `beat-render-v1`, so the renderer respects the planned notes
and preserves separate lane stems. The styled Easy renderer replaces the mix
with a fixed arrangement and is unsuitable for AI scores. Existing Easy controls
continue to work unchanged.

## Sound and provider limits

Only installed sounds are available. The current starter kit supplies drums and
a pitched tone; an AI cannot turn that sample into a recorded piano or flute.
Use the part's real kit role and note range, including pitched lanes labeled bass
or chord voices. Do not claim authentic instruments or measured musical quality.
Retain plan/request state independently of browser navigation, make provider
failures explicit and never automatically repeat a potentially paid request.
