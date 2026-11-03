# Lyria musical brief and sampling settings

The maintainer approved the proposed controls with “ok do it” on 3 November 2026.
Retain the existing free-text prompt and add optional musical direction and lyrics,
with sampling controls in a collapsed Advanced panel. No new paid request is
authorized by this implementation task.

## Behavior and contracts

- `OpenRouterMusicBrief` contains optional direction: `style`, `mood`, `bpm`,
  `key`, `instruments`, `vocals`, `language`, `lyrics`, `structure`,
  `desired_length`. Empty fields mean Auto/no extra instruction.
- Text fields have bounded lengths; BPM is an optional strict integer 20–300.
  Desired length is text (for example “about 2 minutes”), not a native duration
  parameter. Every musical field is visibly described as prompt guidance.
- `OpenRouterMusicRequest` retains `model`, `prompt`, `seed`, adding optional
  `brief`, `temperature` (0–2), and `top_p` (0–1). All sampling defaults are null;
  null values are omitted from the provider POST. Old requests/jobs still load.
- Catalog music models expose `supports_temperature` and `supports_top_p`,
  derived from advertised supported parameters. Unadvertised controls are not
  sent and explicit unsupported backend requests fail before submission.
- One backend formatter composes the effective prompt from the free text and
  filled brief fields. The combined prompt must fit the model input limit.
  Quotes contain a music-only `prompt_preview`, and quote identity includes the
  composed prompt and sampling parameters. Changing any sent setting requires
  a fresh estimate and transfer approval.
- Generation persists the complete typed request and sends exactly the composed
  prompt and non-null supported sampling values. No automatic paid retries.

## Interface

Keep the existing Cloud Music form, model selector, title, history, failure and
charge messages. Add a labeled musical direction fieldset, separate lyrics and
structure inputs, and an Advanced disclosure for temperature, Top-P and seed.
Inputs start empty with Auto placeholders; a Reset to Auto action clears only
sampling overrides. The estimate card allows reviewing the exact provider prompt.
Use existing styles, labels and i18n; preserve drafts on model/catalog refresh.

## Verification and exclusions

Regression coverage checks field bounds, combined prompt limits, capability
gating, quote mismatch after edits, exact provider payload, null omission, saved
request persistence, UI approval invalidation and legacy free-text behavior.
Run isolated backend tests, frontend tests/build, contract drift checks and the
CI strict platform type loop. Browser verification stops at a free estimate.
Do not add token/quality sliders, image upload, presets, new models or paid tests.
Audible effects of sampling parameters remain unmeasured.
