"""Motion-template frames come from one compositor for the proof and the export."""

from __future__ import annotations

import asyncio
import io
import shutil
import sys
from unittest.mock import patch
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from app.video_contracts import VideoEnergyPoint, VideoOverlay, VideoProject, VideoProjectShot
from app.video_projects import StoredVideoProject
from app import video_motion as motion
from app.video_motion import motion_filter, ordered_sections, proof_span, render_frames
from app.video_projects import VideoProjectError


def _shot(identifier: str, start: float, seconds: int, seed: int) -> VideoProjectShot:
    return VideoProjectShot(
        id=identifier,
        start_sec=start,
        seconds=seconds,
        prompt="section",
        seed=seed,
    )


def _white_band(frame: Image.Image) -> int:
    width, height = frame.size
    band = frame.crop((0, height - height // 4, width, height))
    return sum(1 for pixel in band.getdata() if pixel[0] > 250 and pixel[1] > 250 and pixel[2] > 250)


def _magenta(frame: Image.Image) -> int:
    return sum(1 for pixel in frame.getdata() if pixel[0] > 200 and pixel[2] > 200 and pixel[1] < 80)


class MotionFrameTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.cover = self.root / "cover.png"
        image = Image.new("RGB", (320, 180), (10, 20, 80))
        draw = ImageDraw.Draw(image)
        for x in range(320):
            draw.line((x, 0, x, 179), fill=(x % 255, 20, 80))
        image.save(self.cover)
        self.sections = [
            _shot("a" * 32, 0, 2, 0),
            _shot("b" * 32, 2, 2, 1),
        ]
        self.beats = [2.5]
        self.energy = [VideoEnergyPoint(time_sec=2.5, value=1)]
        self.cue = VideoOverlay(
            id="c" * 32,
            kind="lyric",
            text="Hi",
            start_sec=0,
            end_sec=1,
            position="center",
            font_size=28,
            color="#ff00ff",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _frames(
        self, start: float, count: int, *, energy: list[VideoEnergyPoint] | None = None,
        beats: list[float] | None = None, overlays: list[VideoOverlay] | None = None,
        include_overlays: bool = True, width: int = 160, height: int = 90,
    ) -> list[Image.Image]:
        return list(render_frames(
            cover=self.cover, sections=self.sections,
            beats=self.beats if beats is None else beats,
            energy=self.energy if energy is None else energy,
            overlays=[self.cue] if overlays is None else overlays,
            include_overlays=include_overlays, label="", width=width, height=height,
            start_sec=start, frame_count=count,
        ))

    def test_proof_frames_match_the_full_song_at_the_window(self) -> None:
        full = self._frames(0, 96)
        proof = self._frames(2, 48)
        self.assertEqual(proof[0].tobytes(), full[48].tobytes())
        self.assertEqual(proof[12].tobytes(), full[60].tobytes())
        self.assertEqual(proof[-1].tobytes(), full[-1].tobytes())

    def test_section_cut_uses_the_new_motion_and_the_tail_holds(self) -> None:
        full = self._frames(0, 97)
        opening = self._frames(2, 1)
        self.assertEqual(full[48].tobytes(), opening[0].tobytes())
        self.assertNotEqual(full[47].tobytes(), full[48].tobytes())
        self.assertEqual(full[96].tobytes(), full[95].tobytes())

    def test_beat_bar_changes_against_a_neighbor_and_missing_energy_still_draws(self) -> None:
        full = self._frames(0, 96)
        self.assertGreater(_white_band(full[60]), _white_band(full[59]))
        missing = self._frames(2.5, 1, energy=[])
        self.assertGreater(_white_band(missing[0]), 0)
        empty = self._frames(0, 1, beats=[], energy=[])
        self.assertEqual(_white_band(empty[0]), 0)

    def test_cue_outside_the_proof_is_absent_and_boundary_frames_include_it(self) -> None:
        full = self._frames(0, 48)
        proof = self._frames(2, 4)
        self.assertGreater(_magenta(full[12]), 0)
        self.assertEqual(_magenta(proof[0]), 0)
        silent = self._frames(0, 24, include_overlays=False)
        self.assertEqual(_magenta(silent[12]), 0)
        boundary = VideoOverlay(
            id="d" * 32, kind="lyric", text="Edge", start_sec=1, end_sec=1 + 1 / 24,
            position="center", font_size=28, color="#ff00ff",
        )
        edged = self._frames(0, 28, overlays=[boundary])
        self.assertGreater(_magenta(edged[24]), 0)
        self.assertGreater(_magenta(edged[25]), 0)
        self.assertEqual(_magenta(edged[26]), 0)

    def test_oversized_cue_raises_before_a_file_exists(self) -> None:
        huge = VideoOverlay(
            id="e" * 32, kind="title", text="W" * 400, start_sec=0, end_sec=1,
            position="center", font_size=96, color="#ffffff",
        )
        with self.assertRaises(VideoProjectError) as caught:
            self._frames(0, 1, overlays=[huge], width=64, height=36)
        self.assertEqual(caught.exception.code, "overlay_text_too_large")
        self.assertFalse(any(self.root.glob("*.mp4")))

    def test_frames_are_streamed_in_bounded_batches(self) -> None:
        from unittest.mock import patch

        with patch("app.video_motion._slice_frames", wraps=motion._slice_frames) as slices:
            frames = render_frames(
                cover=self.cover, sections=self.sections, beats=[], energy=[], overlays=[],
                include_overlays=False, label="", width=160, height=90, start_sec=0, frame_count=96,
            )
            self.assertNotIsInstance(frames, list)
            iterator = iter(frames)
            next(iterator)
            self.assertEqual(slices.call_count, 1)
            self.assertLessEqual(slices.call_args.args[-1], 24)
            frames.close()

    def test_cover_motion_expression_matches_at_the_first_frame(self) -> None:
        self.assertIn("(0.8-0.6*on/48)", motion_filter(160, 90, 48, 0, 0))
        self.assertIn("(0.2+0.6*(on+12)/48)", motion_filter(160, 90, 48, 1, 12))

    def test_window_and_gap_rules(self) -> None:
        self.assertEqual(proof_span(0, 5), (0, 96))
        self.assertEqual(proof_span(2, 4), (2, 48))
        with self.assertRaises(VideoProjectError) as early:
            proof_span(4, 4.01)
        self.assertEqual(early.exception.code, "motion_window")
        with self.assertRaises(VideoProjectError) as off:
            proof_span(0.01, 4)
        self.assertEqual(off.exception.code, "motion_window")
        project = VideoProject(id="f" * 32, revision=1, name="Sections", track_title="Song", source_fingerprint="", created_at="now", updated_at="now", duration_sec=4, shots=self.sections)
        self.assertEqual(len(ordered_sections(project)), 2)
        gapped = [_shot("a" * 32, 0, 2, 0), _shot("b" * 32, 3, 2, 1)]
        with self.assertRaises(VideoProjectError) as gap:
            ordered_sections(project.model_copy(update={"shots": gapped}))
        self.assertEqual(gap.exception.code, "motion_gap")


class MotionEncodeTests(unittest.TestCase):
    def test_encoded_proof_has_duration_size_and_audio(self) -> None:
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        if ffmpeg is None or ffprobe is None:
            self.skipTest("ffmpeg is required")
        from app.video_motion import encode_frames

        root = Path(tempfile.mkdtemp())
        try:
            cover = root / "cover.png"
            Image.new("RGB", (160, 90), (10, 20, 80)).save(cover)
            song = root / "song.wav"
            subprocess.run(
                [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(song)],
                check=True,
            )
            section = _shot("a" * 32, 0, 2, 1)
            frames = render_frames(
                cover=cover, sections=[section], beats=[0.5], energy=[VideoEnergyPoint(time_sec=0.5, value=1)],
                overlays=[], include_overlays=False, label="", width=160, height=90, start_sec=0, frame_count=48,
            )
            dest = root / "proof.mp4"
            encode_frames(frames, song, 0, dest, crf=28)
            probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,avg_frame_rate",
                 "-of", "default=nw=1", str(dest)],
                check=True, capture_output=True, text=True,
            ).stdout
            self.assertIn("width=160", probe)
            self.assertIn("height=90", probe)
            self.assertIn("codec_type=audio", probe)
            self.assertIn("avg_frame_rate=24/1", probe)
        finally:
            shutil.rmtree(root, ignore_errors=True)



class MotionProjectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import io
        from unittest.mock import patch
        from fastapi import UploadFile
        from app import video_projects as store
        from app import video_render as renders
        from app.video_contracts import (
            CreateVideoProjectRequest,
            UpdateVideoProjectRequest,
            VideoShotDraft,
        )

        if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
            self.skipTest("ffmpeg is required")
        self.store = store
        self.renders = renders
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.audio = self.root / "song.wav"
        subprocess.run(
            [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=5", "-metadata", "title=Original title", "-metadata", "comment=Original credit", str(self.audio)],
            check=True,
        )
        self.enterContext(patch.object(store, "DATA_DIR", self.root))
        self.enterContext(patch.object(renders, "DATA_DIR", self.root))
        self.enterContext(patch.object(renders, "LOG_DIR", self.root / "logs"))
        self.enterContext(patch("app.resource_admission.require_setup_idle"))
        self.enterContext(patch("app.video_jobs.workers_unverified", return_value=False))
        self.enterContext(patch("app.video_motion.output_size", return_value=(160, 90)))
        self.track = {
            "id": 1,
            "title": "Song",
            "audio_path": str(self.audio),
            "duration_ms": 5000,
        }
        self.enterContext(patch.object(store.db, "get_track", return_value=self.track))
        self.project = await store.create(CreateVideoProjectRequest(track_id=1, mode="motion", seed=7))
        cover = io.BytesIO()
        Image.new("RGB", (80, 60), (20, 40, 90)).save(cover, "PNG")
        self.project = await store.upload_reference(
            self.project.id,
            self.project.revision,
            UploadFile(io.BytesIO(cover.getvalue()), filename="cover.png"),
        )
        reference = self.project.references[0].id
        self.project = store.update(
            self.project.id,
            UpdateVideoProjectRequest(
                revision=self.project.revision,
                shots=[
                    VideoShotDraft(id="a" * 32, start_sec=0, seconds=2, prompt="one", seed=2, reference_id=reference),
                    VideoShotDraft(id="b" * 32, start_sec=2, seconds=2, prompt="two", seed=3, reference_id=reference),
                ],
            ),
        )

    async def asyncTearDown(self) -> None:
        tasks = list(self.renders._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            import asyncio
            await asyncio.gather(*tasks, return_exceptions=True)
        self.renders._tasks.clear()
        self.renders._cancelling.clear()

    async def _settle(self, project_id: str) -> VideoProject:
        task = self.renders._tasks.get(project_id)
        if task is not None:
            await task
        return self.store.get(project_id)

    def _plant(self, project: VideoProject, *, preview: bool = True, approval: bool = True) -> VideoProject:
        from app.video_contracts import MotionApproval, MotionPreviewRecord
        from app.video_motion import template_fingerprint

        document = self.store.load(project.id)
        digest = template_fingerprint(document)

        def change(saved: StoredVideoProject) -> None:
            saved.project.file_url = f"/api/videos/projects/{project.id}/file"
            saved.project.poster_url = f"/api/videos/projects/{project.id}/poster"
            if preview:
                saved.project.motion_preview = MotionPreviewRecord(
                    fingerprint=digest,
                    start_sec=0,
                    duration_sec=4,
                    sha256="ab" * 32,
                    file_url=f"/api/videos/projects/{project.id}/motion-preview",
                )
            if approval:
                saved.project.motion_approval = MotionApproval(
                    fingerprint=digest,
                    preview_start_sec=0,
                    preview_duration_sec=4,
                    approved_at=self.store.now(),
                )

        return self.store.mutate(project.id, change, revision=project.revision)

    async def test_fingerprint_ignores_ids_prompts_and_manual_markers(self) -> None:
        from unittest.mock import patch
        from app.video_contracts import UpdateVideoProjectRequest, VideoMarker, VideoOverlay, VideoShotDraft
        from app.video_motion import template_fingerprint

        cue = VideoOverlay(id="c" * 32, kind="lyric", text="Same line", start_sec=0, end_sec=1, position="center")
        prepared = self.store.update(
            self.project.id,
            UpdateVideoProjectRequest(revision=self.project.revision, overlays=[cue]),
        )
        planted = self._plant(prepared)
        digest = planted.motion_approval.fingerprint if planted.motion_approval else ""
        reference = planted.references[0].id
        retimed = self.store.update(
            planted.id,
            UpdateVideoProjectRequest(
                revision=planted.revision,
                direction="A different prompt does not change the picture",
                export_settings=planted.export_settings.model_copy(update={"quality": "fast", "loudness": planted.export_settings.loudness.model_copy(update={"profile": "music"})}),
                shots=[
                    VideoShotDraft(id="a" * 32, start_sec=0, seconds=2, prompt="rewritten", seed=2, reference_id=reference),
                    VideoShotDraft(id="b" * 32, start_sec=2, seconds=2, prompt="also rewritten", seed=3, reference_id=reference),
                ],
                overlays=[cue.model_copy(update={"id": "e" * 32})],
                markers=[VideoMarker(id="d" * 32, time_sec=1, kind="manual", label="mark")],
            ),
        )
        self.assertIsNotNone(retimed.motion_approval)
        self.assertEqual(retimed.motion_approval.fingerprint if retimed.motion_approval else "", digest)
        self.assertEqual(retimed.file_url, planted.file_url)
        self.assertEqual(template_fingerprint(self.store.load(retimed.id)), digest)
        with patch("app.video_text.font_identity", return_value="font-a"):
            first_font = template_fingerprint(self.store.load(retimed.id))
        with patch("app.video_text.font_identity", return_value="font-b"):
            second_font = template_fingerprint(self.store.load(retimed.id))
        self.assertNotEqual(first_font, second_font)

    async def test_picture_inputs_clear_approval(self) -> None:
        from unittest.mock import patch
        from app.video_contracts import UpdateVideoProjectRequest, VideoEnergyPoint, VideoMarker, VideoSongAnalysis
        from app.video_motion import template_fingerprint

        planted = self._plant(self.project)
        digest = template_fingerprint(self.store.load(planted.id))
        document = self.store.load(planted.id)
        retitled = document.model_copy(deep=True)
        assert retitled.source is not None
        retitled.source.sha256 = "cd" * 32
        self.assertNotEqual(template_fingerprint(retitled), digest)
        with patch("app.video_text.font_identity", return_value="font-a"):
            with_font = template_fingerprint(self.store.load(planted.id))
        with patch("app.video_text.font_identity", return_value="font-b"):
            # No cues yet, so the font is not part of the picture.
            self.assertEqual(template_fingerprint(self.store.load(planted.id)), with_font)
        generated = {**self.track, "model": "ace_step"}
        with patch.object(self.store.db, "get_track", return_value=generated):
            labeled = self.store.update(
                planted.id,
                UpdateVideoProjectRequest(
                    revision=planted.revision,
                    export_settings=planted.export_settings.model_copy(update={"visible_ai_label": True}),
                ),
            )
        self.assertIsNone(labeled.motion_approval)
        self.assertEqual(labeled.file_url, "")
        again = self._plant(labeled, preview=True, approval=True)
        beaten = self.store.update(
            again.id,
            UpdateVideoProjectRequest(
                revision=again.revision,
                markers=[VideoMarker(id="f" * 32, time_sec=1, kind="beat", label="beat")],
            ),
        )
        self.assertIsNone(beaten.motion_approval)

        def add_energy(saved: StoredVideoProject) -> None:
            saved.project.analysis = VideoSongAnalysis(
                duration_sec=saved.project.duration_sec,
                sample_rate=44100,
                energy=[VideoEnergyPoint(time_sec=1, value=0.25)],
            )

        before = template_fingerprint(self.store.load(beaten.id))
        self.store.mutate(beaten.id, add_energy, revision=beaten.revision)
        self.assertNotEqual(template_fingerprint(self.store.load(beaten.id)), before)
        cover = self.store.reference_file(beaten.id, beaten.references[0].id)
        Image.new("RGB", (80, 60), "red").save(cover)
        self.assertNotEqual(template_fingerprint(self.store.load(beaten.id)), before)

    async def test_export_requires_the_current_proof(self) -> None:
        from app.video_contracts import (
            MotionPreviewRequest,
            UpdateVideoProjectRequest,
            VideoExportRequest,
            VideoOverlay,
            VideoRevisionRequest,
        )
        from app.video_projects import VideoProjectError

        with self.assertRaises(VideoProjectError) as missing:
            await self.renders.motion_export(
                self.project.id,
                VideoExportRequest(revision=self.project.revision, settings=self.project.export_settings),
            )
        self.assertEqual(missing.exception.code, "motion_approval_required")
        started = await self.renders.motion_preview(
            self.project.id, MotionPreviewRequest(revision=self.project.revision, start_sec=0)
        )
        proved = await self._settle(started.id)
        self.assertEqual(proved.job.status if proved.job else "", "ready", proved.job.error_code if proved.job else "")
        self.assertIsNotNone(proved.motion_preview)
        approved = await self.renders.motion_approve(
            proved.id, VideoRevisionRequest(revision=proved.revision)
        )
        exporting = await self.renders.motion_export(
            approved.id,
            VideoExportRequest(revision=approved.revision, settings=approved.export_settings.model_copy(update={
                "loudness": approved.export_settings.loudness.model_copy(update={"profile": "music"}),
            })),
        )
        exported = await self._settle(exporting.id)
        self.assertEqual(exported.job.status if exported.job else "", "ready", exported.job.error_code if exported.job else "")
        self.assertTrue(exported.file_url)
        self.assertIsNotNone(exported.motion_approval)
        provenance = exported.export_provenance
        assert provenance is not None
        self.assertEqual(provenance.audio_target_result, "met")
        assert provenance.measured_audio is not None
        assert provenance.measured_audio.integrated_lufs is not None
        self.assertAlmostEqual(provenance.measured_audio.integrated_lufs, -14, delta=1)
        output = self.store.artifact(exported.id, self.store.load(exported.id).published_file)
        tags = subprocess.run([
            shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format_tags",
            "-of", "default=nw=1", str(output),
        ], check=True, capture_output=True, text=True).stdout
        self.assertIn("Original title", tags)
        self.assertIn("Original credit", tags)
        self.assertIn("openfabric_export_id", tags.casefold())
        self.assertIsNone(self.store.load(exported.id).pending_export)
        edited = self.store.update(
            exported.id,
            UpdateVideoProjectRequest(
                revision=exported.revision,
                overlays=[VideoOverlay(id="c" * 32, kind="title", text="Changed", start_sec=0, end_sec=1, position="top")],
            ),
        )
        self.assertIsNone(edited.motion_approval)
        self.assertIsNone(edited.motion_preview)
        with self.assertRaises(VideoProjectError) as refused:
            await self.renders.motion_export(
                edited.id, VideoExportRequest(revision=edited.revision, settings=edited.export_settings)
            )
        self.assertEqual(refused.exception.code, "motion_approval_required")
        restored = self.store.undo(edited.id, VideoRevisionRequest(revision=edited.revision))
        with self.assertRaises(VideoProjectError) as stale:
            await self.renders.motion_approve(restored.id, VideoRevisionRequest(revision=restored.revision))
        self.assertEqual(stale.exception.code, "stale_preview")
        self.assertIsNotNone(restored.motion_approval)

    async def test_export_rejects_changed_picture_settings_without_mutation(self) -> None:
        from app.video_contracts import VideoExportRequest

        approved = self._plant(self.project)
        before = self.store.load(approved.id)
        with self.assertRaises(VideoProjectError) as refused:
            await self.renders.motion_export(approved.id, VideoExportRequest(
                revision=approved.revision,
                settings=approved.export_settings.model_copy(update={"aspect": "portrait"}),
            ))
        self.assertEqual(refused.exception.code, "motion_approval_required")
        self.assertEqual(self.store.load(approved.id), before)

    async def test_gaps_window_and_other_modes_are_rejected(self) -> None:
        from app.video_contracts import (
            CreateVideoProjectRequest,
            MotionPreviewRequest,
            UpdateVideoProjectRequest,
            VideoRevisionRequest,
            VideoShotDraft,
        )
        from app.video_projects import VideoProjectError

        with self.assertRaises(VideoProjectError) as window:
            await self.renders.motion_preview(
                self.project.id, MotionPreviewRequest(revision=self.project.revision, start_sec=0.01)
            )
        self.assertEqual(window.exception.code, "motion_window")
        gapped = self.store.update(
            self.project.id,
            UpdateVideoProjectRequest(
                revision=self.project.revision,
                shots=[VideoShotDraft(id="a" * 32, start_sec=2, seconds=2, prompt="late", seed=2)],
            ),
        )
        with self.assertRaises(VideoProjectError) as gap:
            await self.renders.motion_preview(
                gapped.id, MotionPreviewRequest(revision=gapped.revision, start_sec=0)
            )
        self.assertEqual(gap.exception.code, "motion_gap")
        with self.assertRaises(VideoProjectError) as early:
            await self.renders.motion_approve(gapped.id, VideoRevisionRequest(revision=gapped.revision))
        self.assertEqual(early.exception.code, "preview_required")
        cover = await self.store.create(CreateVideoProjectRequest(track_id=1, mode="cover"))
        with self.assertRaises(VideoProjectError) as wrong_mode:
            await self.renders.motion_preview(
                cover.id, MotionPreviewRequest(revision=cover.revision, start_sec=0)
            )
        self.assertEqual(wrong_mode.exception.code, "motion_mode_required")

    async def test_cancel_does_not_approve_and_resume_repeats_the_window(self) -> None:
        import asyncio
        from unittest.mock import patch
        from app.video_contracts import MotionPreviewRequest, UpdateVideoProjectRequest, VideoOverlay, VideoRevisionRequest
        from app.video_motion import proof_path
        from app.video_projects import VideoProjectError

        started = asyncio.Event()
        drained = asyncio.Event()
        command = self.renders._command

        async def blocked(project_id: str, argv: list[str], phase: str, *, timeout: float = 300) -> bytes:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                drained.set()
            return b""

        with patch.object(self.renders, "_command", side_effect=blocked):
            queued = await self.renders.motion_preview(
                self.project.id, MotionPreviewRequest(revision=self.project.revision, start_sec=2)
            )
            await asyncio.wait_for(started.wait(), 5)
            cancelled = await self.renders.cancel(queued.id)
        self.assertTrue(drained.is_set())
        self.assertEqual(cancelled.job.status if cancelled.job else "", "cancelled")
        self.assertIsNone(cancelled.motion_approval)
        self.assertIsNone(cancelled.motion_preview)
        self.assertFalse(proof_path(queued.id).exists())
        self.assertFalse(proof_path(queued.id).with_name("motion-preview.partial.mp4").exists())

        calls: list[float] = []

        async def flaky(project_id: str, argv: list[str], phase: str, *, timeout: float = 300) -> bytes:
            if phase == "motion_render":
                calls.append(float(motion.MotionRenderInput.model_validate_json(Path(argv[-1]).read_bytes()).start_sec))
                if len(calls) == 1:
                    raise VideoProjectError("processing_failed")
            return await command(project_id, argv, phase, timeout=timeout)

        with patch.object(self.renders, "_command", side_effect=flaky):
            failed = await self.renders.motion_preview(
                cancelled.id, MotionPreviewRequest(revision=cancelled.revision, start_sec=2)
            )
            failed = await self._settle(failed.id)
            self.assertEqual(failed.job.status if failed.job else "", "failed")
            resumed = await self.renders.resume(failed.id, VideoRevisionRequest(revision=failed.revision))
            self.assertEqual(resumed.job.window_start_sec if resumed.job else -1, 2)
            resumed = await self._settle(resumed.id)
        self.assertEqual(calls, [2, 2])
        self.assertEqual(resumed.job.status if resumed.job else "", "ready", resumed.job.error_code if resumed.job else "")
        edited = self.store.update(
            resumed.id,
            UpdateVideoProjectRequest(
                revision=resumed.revision,
                overlays=[VideoOverlay(id="c" * 32, kind="title", text="After", start_sec=0, end_sec=1, position="bottom")],
            ),
        )
        failed_job = self.store.mutate(
            edited.id,
            lambda saved: setattr(saved.project, "job", resumed.job.model_copy(update={"status": "failed"})) if resumed.job else None,
            revision=edited.revision,
        )
        with self.assertRaises(VideoProjectError) as stale:
            await self.renders.resume(failed_job.id, VideoRevisionRequest(revision=failed_job.revision))
        self.assertEqual(stale.exception.code, "stale_preview")

    async def test_cancel_drains_the_owned_worker_and_its_descendant(self) -> None:
        import os
        from app.video_contracts import MotionPreviewRequest

        if sys.platform == "win32":
            self.skipTest("POSIX PID existence assertion; Windows ownership has a dedicated suite")
        pid_file = self.root / "child.pid"
        helper = self.root / "blocked_worker.py"
        helper.write_text(
            "import pathlib, subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
            "time.sleep(60)\n"
        )
        command = self.renders._command

        async def blocked(project_id: str, argv: list[str], phase: str, *, timeout: float = 300) -> bytes:
            return await command(project_id, [sys.executable, str(helper), str(pid_file)], phase, timeout=timeout)

        with patch.object(self.renders, "_command", side_effect=blocked):
            queued = await self.renders.motion_preview(
                self.project.id, MotionPreviewRequest(revision=self.project.revision, start_sec=0)
            )
            async with asyncio.timeout(5):
                while not pid_file.is_file():
                    await asyncio.sleep(0.01)
            child_pid = int(pid_file.read_text())
            cancelled = await self.renders.cancel(queued.id)
        self.assertEqual(cancelled.job.status if cancelled.job else "", "cancelled")
        async with asyncio.timeout(5):
            while True:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    break
                await asyncio.sleep(0.01)
        self.assertNotIn(queued.id, self.renders._tasks)
        self.assertIsNone(self.store.load(queued.id).worker)
        self.assertFalse(list(self.store.project_dir(queued.id).glob("runs/*/motion")))

    async def _interrupted_export(self) -> VideoProject:
        from app.video_contracts import VideoExportRequest

        approved = self._plant(self.project)
        document = self.store.load(approved.id)
        document.project.file_url = ''
        document.project.poster_url = ''
        self.store.save(document)
        with patch("app.export_provenance.write", side_effect=OSError("interrupted manifest write")):
            queued = await self.renders.motion_export(approved.id, VideoExportRequest(
                revision=approved.revision, settings=approved.export_settings,
            ))
            interrupted = await self._settle(queued.id)
        self.assertEqual(interrupted.job.status if interrupted.job else "", "failed")
        self.assertIsNotNone(self.store.load(queued.id).pending_export)
        return interrupted

    async def test_recovery_adopts_a_verified_motion_export_after_publication_is_interrupted(self) -> None:
        queued = await self._interrupted_export()
        await self.renders.recover()
        restored = self.store.get(queued.id)
        self.assertEqual(restored.job.status if restored.job else "", "ready")
        self.assertTrue(restored.file_url)
        self.assertIsNotNone(restored.export_provenance)
        self.assertIsNone(self.store.load(queued.id).pending_export)

    async def test_recovery_preserves_but_does_not_publish_motion_export_after_source_changes(self) -> None:
        queued = await self._interrupted_export()
        self.audio.write_bytes(b'changed source song')
        await self.renders.recover()
        restored = self.store.get(queued.id)
        self.assertEqual(restored.job.status if restored.job else '', 'failed')
        self.assertEqual(restored.job.error_code if restored.job else '', 'source_changed')
        self.assertFalse(restored.file_url)
        self.assertIsNotNone(self.store.load(queued.id).pending_export)

    async def test_recovery_preserves_but_does_not_publish_motion_export_after_cover_changes(self) -> None:
        queued = await self._interrupted_export()
        cover = self.store.reference_file(queued.id, queued.references[0].id)
        Image.new('RGB', (80, 60), (90, 40, 20)).save(cover, 'PNG')
        await self.renders.recover()
        restored = self.store.get(queued.id)
        self.assertEqual(restored.job.status if restored.job else '', 'failed')
        self.assertEqual(restored.job.error_code if restored.job else '', 'stale_preview')
        self.assertFalse(restored.file_url)
        self.assertIsNotNone(self.store.load(queued.id).pending_export)

    async def test_duplicate_drops_records_and_a_missing_proof_is_not_found(self) -> None:
        from app.video_contracts import VideoRevisionRequest
        from app.video_motion import proof_path
        from app.video_projects import VideoProjectError

        planted = self._plant(self.project)
        proof = proof_path(planted.id)
        proof.write_bytes(b"proof-bytes")
        digest = self.store.file_hash(proof)

        def remember(saved: StoredVideoProject) -> None:
            assert saved.project.motion_preview is not None
            saved.project.motion_preview.sha256 = digest

        remembered = self.store.mutate(planted.id, remember, revision=planted.revision)
        proof.unlink()
        with self.assertRaises(VideoProjectError) as missing:
            self.renders.motion_preview_file(remembered.id)
        self.assertEqual(missing.exception.code, "not_found")
        cloned = self.store.duplicate(remembered.id, VideoRevisionRequest(revision=remembered.revision))
        self.assertIsNone(cloned.motion_preview)
        self.assertIsNone(cloned.motion_approval)
        self.assertFalse(proof_path(cloned.id).exists())


class MotionRouteTests(unittest.TestCase):
    def test_cover_route_and_stale_preview_status(self) -> None:
        from unittest.mock import AsyncMock, patch
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app import video_projects as store
        from app.api import routes_videos
        from app.video_projects import VideoProjectError

        if shutil.which("ffmpeg") is None:
            self.skipTest("ffmpeg is required")
        root = Path(tempfile.mkdtemp())
        try:
            audio = root / "song.wav"
            subprocess.run(
                [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=4", str(audio)],
                check=True,
            )
            application = FastAPI()
            application.include_router(routes_videos.router)
            with (
                patch.object(store, "DATA_DIR", root),
                patch.object(store.db, "get_track", return_value={"id": 1, "title": "Song", "audio_path": str(audio), "duration_ms": 4000}),
                TestClient(application) as client,
            ):
                created = client.post("/api/videos/projects", json={"track_id": 1, "mode": "cover"})
                self.assertEqual(created.status_code, 200, created.text)
                project = created.json()
                denied = client.post(
                    f"/api/videos/projects/{project['id']}/motion-preview",
                    json={"revision": project["revision"], "start_sec": 0},
                )
                self.assertEqual(denied.status_code, 400, denied.text)
                self.assertEqual(denied.json()["detail"], "motion_mode_required")
                with patch.object(
                    routes_videos.renders,
                    "motion_approve",
                    new=AsyncMock(side_effect=VideoProjectError("stale_preview")),
                ):
                    stale = client.post(
                        f"/api/videos/projects/{project['id']}/motion-approve",
                        json={"revision": project["revision"]},
                    )
                self.assertEqual(stale.status_code, 409, stale.text)
                self.assertEqual(stale.json()["detail"], "stale_preview")
        finally:
            shutil.rmtree(root, ignore_errors=True)
