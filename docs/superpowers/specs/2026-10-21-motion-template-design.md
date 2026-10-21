# Motion template video

Create video gains a fourth local approach, Motion template, beside Generated scenes, Animated cover, and Audio visualizer. One template describes a whole song: a cover image, storyboard sections that choose the cover motion, beat bars from the analysis the project already stores, and the title and lyric cues the project already stores. While editing, the page shows a layout. Preview and export call one CPU compositor. One approval covers the template. Export renders the whole song.

This is a studio feature on the existing FFmpeg and Pillow path. It does not add Remotion, a React runtime, headless Chrome, or a browser pixel renderer.

## Mode

`VideoMode` gains `motion`. A motion project needs a library song and one cover image. The first reference image is the cover for every section. Section `reference_id` is stored and ignored by this renderer.

Silent videos, reels, and OpenRouter stay on generated scenes. The existing reel and `cloud_mode_unsupported` guards reject this mode there. Cover, visualizer, and generated projects keep per-shot variants and per-shot approval. Their routes and frame tests stay as they are.

Readiness lists `motion` whenever FFmpeg is available.

## Template

The saved project is the template.

- Sections are the existing storyboard shots. Each section has a frame-aligned start, a length of 2, 4, 6, 8, 10, or 12 seconds, and a seed. The seed picks the cover motion. An even seed uses one direction and an odd seed the other, matching cover mode. Shot prompt text does not change the picture.
- Title and lyric cues are the existing overlays. Timing stays manual. There is no word alignment.
- Beat bars read markers whose kind is `beat`. Bar height comes from the nearest analysis energy sample. Onset and manual markers stay on the timeline and do not draw bars.

Sections tile the song from time zero. The first section starts at 0. Each following section starts where the previous one ends. An interior hole or an overlap is `motion_gap`. Time after the last section, including the uncovered tail of a song longer than the 40-section planner can fill, holds the last frame of the last section.

Song analysis is unchanged. Its first run still lays sections from the start and stores energy and markers. A later analysis that changes beats, energy, or section motion inputs clears the proof and the approval.

## Compositor

`backend/app/video_motion.py` owns the renderer. Preview and export both call it. Cover mode keeps its own FFmpeg filter string.

The output frame size is `aspect_size(export_settings, settings.width, settings.height)` at 24 fps. A portrait or square export is the frame the proof shows.

For a requested start and duration the compositor:

1. Walks the sections that overlap that span. For each slice it runs the cover zoompan with the section seed. At the first frame of a section the zoom expression matches cover mode. A window that begins inside a section uses that section's frame offset, so the frame matches a render that started at the beginning of the section.
2. Draws the beat-bar layer for those frames with Pillow.
3. Draws each cue whose interval contains the frame with the existing `render_text` path. Both boundary frames are included when a cue starts or ends on a frame.
4. When export settings request the visible AI label and the existing provenance rule would draw one, the same label is drawn on the proof and on the full export.
5. Muxes the matching slice of the song for a proof. Full export muxes the song through the existing soundtrack, loudness, provenance, and metadata steps.

The hold tail repeats the last frame of the last section. It does not keep zooming.

### Cover motion

Cover mode's per-section filter, which motion must match at frame 0, is:

```text
frames = seconds * 24
direction = 1 if seed % 2 else -1
x = (iw-iw/zoom) * ((0.2+0.6) if direction > 0 else (0.8-0.6)) * on / frames
zoompan z = min(1+on*0.0008, 1.08), y = (ih-ih/zoom)/2, fps 24
```

Inside a section, `on` is the section-local frame index. A proof that starts later substitutes `on+offset`.

### Beat bars

The bar band is the bottom quarter of the frame and spans the full width. With no beat markers the band is empty.

For each beat in the current section:

- The bar is centered at `(beat_time - section_start) / section_seconds * width`.
- Its width is `max(2, width / max(beat_count, 1) * 0.5)`, and it stays inside the frame.
- On a frame within half a frame of the beat (`abs(t - beat_time) <= 1/48`), the bar height is `energy * band_height`. Energy is the nearest `analysis.energy` point to that beat. An equal distance uses the earlier `time_sec`. A missing energy sample uses height `0.5 * band_height`. A stored energy value of 0 draws a 2px bar.
- On other frames in that section the same bar is drawn at `0.15 * band_height`, so the beat positions stay visible and the beat frame is taller.

### Frame identity

H.264 CRF makes a short file and a slice of a long file differ after decoding. Identity is defined on the raw frames the compositor produces before encode. The proof file and the export file are encoded from those frames at the export quality. Quality, loudness, and cue ids are not part of the template fingerprint. Changing quality or loudness does not require a new approval. The picture inputs do.

## Fingerprint and records

The template fingerprint is the SHA-256 of one JSON object encoded with `separators=(',', ':')` and the keys in the order below. The encoder does not sort keys.

- cover file SHA-256
- sections in start order: `start_sec`, `seconds`, `seed`
- cues in list order: `kind`, `text`, `start_sec`, `end_sec`, `position`, `font_size`, `color`
- beat-marker times in time order
- energy points in list order: `time_sec`, `value`
- `settings.width`, `settings.height`, `export_settings.aspect`, `export_settings.include_overlays`
- font identity when cues are included or the visible AI label is drawn, otherwise an empty string
- whether the visible AI label is drawn, and its text
- song SHA-256

Section ids, cue ids, prompts, the project seed, the direction string, onset markers, and manual markers are omitted. Editing a manual marker keeps the approval. Replacing the cover, editing a cue, moving a beat, or changing a section seed clears it.

`VideoProject` gains:

```text
motion_preview: { fingerprint, start_sec, duration_sec, sha256, file_url } | null
motion_approval: { fingerprint, preview_start_sec, preview_duration_sec, approved_at } | null
```

`VideoProjectJob.operation` gains `motion_preview`. The preview file is `motion-preview.mp4` under the project directory and is replaced on each successful proof. A fingerprint change deletes that file and clears both records and the published export (`file_url`, `poster_url`). Undo can restore the records. A restored proof URL whose file is gone returns `not_found`. A restored approval can still export, because export renders again from the template.

Reference upload, reference removal, and song analysis clear the records when the fingerprint changes. Duplicating a project clears both records and does not copy the proof file. Deleting a project removes the proof with the rest of that project's files.

## API

On the existing video router:

- `POST /api/videos/projects/{id}/motion-preview` with `MotionPreviewRequest { revision, start_sec }`
- `POST /api/videos/projects/{id}/motion-approve` with the existing revision body
- `GET /api/videos/projects/{id}/motion-preview`

Generated, cover, and visualizer projects receive `motion_mode_required` from these routes. The existing export route renders a motion project after checking the approval. Client contracts are regenerated from the Pydantic models.

The proof job uses the current CPU video slot, cancellation, and project polling. It does not create shot variants and it does not take the generation accelerator. The job records the fingerprint it started with. When it finishes, a changed fingerprint or a changed source discards the partial file and does not store a proof.

Preview start is frame-aligned. Duration is 4 seconds, or the time remaining in the song when that is shorter. Less than one frame remaining is `motion_window`.

Approve recomputes the fingerprint. It must match the stored proof, and the proof file hash must match. Export recomputes the fingerprint and requires `motion_approval` to match. Export then calls the compositor from time zero for the full song duration.

## Screens

Direction shows Motion template as a fourth approach on a song project, with the same CPU explanation cover and visualizer use. Model, diffusion, prompt, and reference-strength controls stay hidden. The cover upload stays.

The storyboard keeps the section list and the section seed as the motion-direction control. A layout panel shows the export aspect, the top, center, and bottom text slots, the cue active at the playhead, and the beat ticks already on the timeline. The panel places cues. It does not rasterize glyphs and it does not claim to be the rendered frame.

Preview replaces the variant gallery for this mode. Preview from playhead starts the proof. The finished proof plays in the existing player. Approve template sends `motion-approve`. Export stays on the export step and stays disabled until `motion_approval` is present. One 4-second proof approves the whole template, including sections that were not in the window.

Copy for the new mode, the layout, the proof actions, and the new errors goes through the existing video locale catalogs.

## Errors

These existing codes keep their status and apply to motion projects: `song_required`, `reference_required`, `no_shots`, `ffmpeg_missing`, `source_changed`, `source_missing`, `busy`, `revision_conflict`, `worker_identity_unverified`, `image_tools_unavailable`, `caption_font_unavailable`, `caption_glyph_unavailable`, `overlay_text_too_large`, `processing_failed`, `invalid_media`, `storage_failed`, `nothing_to_resume`. The song and reference messages mention motion templates. `approval_required` remains the per-shot message for the other modes.

| Code | When | Status |
| --- | --- | --- |
| `motion_mode_required` | Preview or approve on a project that is not a motion template | 400 |
| `motion_gap` | Sections do not start at zero, overlap, or leave an interior gap | 400 |
| `motion_window` | The playhead is off a frame, outside the song, or leaves less than one frame | 400 |
| `preview_required` | Approve before a proof has finished | 400 |
| `stale_preview` | The template changed after the proof, or the proof file hash does not match | 409 |
| `motion_approval_required` | Export before the current template is approved | 400 |

No beat markers is an empty bar band. A beat with no energy draws the mid-height bar. Neither case is an error.

Cancel stops the worker and deletes the partial file. A cancelled proof does not approve. A cancelled export keeps the approval and the last published file. Resume repeats the saved window or the full export only while the fingerprint still matches. A changed template returns `stale_preview`.

On screen, Preview is disabled until there is a song, a cover, a gap-free section list, and FFmpeg. Approve is disabled until the proof job is ready. Export is disabled until `motion_approval` is present. The blocker text is the public error message.

## Tests

`backend/app/video_motion_test.py` uses real FFmpeg and Pillow on a synthetic song of a few seconds. It does not download models, and it does not claim perceptual quality or full-song runtime.

- Raw frames for a proof that starts at the second section match the full-song frames at the proof's first frame, at a beat inside the window, and at the proof's last frame.
- The encoded proof and export have the requested duration, dimensions, frame rate, and song audio. The beat frame's bar band differs from a neighboring frame. A cue outside the proof is absent there and present in the export at its own time.
- The frame at a section cut uses the new section's motion. A short tail repeats the last section's last raw frame.
- A cue that lands on a frame boundary is visible on both boundary frames. `include_overlays` false omits cues from the proof and the export. An oversized cue returns `overlay_text_too_large` and writes no file.
- A beat marker changes the bar band against a neighbor. A beat with no energy sample still draws the mid-height bar. No beat markers leaves the band empty.
- Export before approval returns `motion_approval_required`. Approving the current proof allows export. Editing a cue clears the approval and the next export is refused. Approving after an edit returns `stale_preview`.
- Gaps, a bad playhead, and motion routes on a cover project return `motion_gap`, `motion_window`, and `motion_mode_required`.
- Cancel removes the partial and does not approve. Resume after a template change returns `stale_preview`.
- Cover, visualizer, and generated projects still require a current preview for every shot. Their existing frame tests stay.

Frontend tests cover the fourth approach on a song and its absence for a silent video, a reel, and a cloud provider. The layout shows the active cue and does not present itself as the rendered frame. Preview, Approve, and Export follow the disabled rules. The other modes still show the shot gallery.

## Out of scope

Automatic lyric alignment, a live canvas of the rendered frame, per-shot motion approval, drag editing of layers, batch rendering, and any Remotion dependency. Cover and visualizer behavior stays on its current path.
