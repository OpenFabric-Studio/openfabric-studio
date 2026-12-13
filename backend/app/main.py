from __future__ import annotations

from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
import asyncio
import logging

from pathlib import Path, PureWindowsPath

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from .api.routes_ace_jobs import router as ace_jobs_router
from .api.routes_generation_library import router as generation_library_router
from .api.routes_yue_jobs import router as yue_jobs_router
from .api.routes_audio_exports import router as audio_exports_router
from .api.routes_audio_settings import router as audio_settings_router
from .api.routes_audio_versions import router as audio_versions_router
from .api.routes_lora_dataset import router as lora_dataset_router
from .api.routes_lora_library import router as lora_library_router
from .api.routes_lora_export import router as lora_export_router, shutdown as shutdown_lora_export
from .api.routes_midi import router as midi_router
from .api.routes_orchestrator import router as orchestrator_router
from .api.routes_projects import router as projects_router
from .api.routes_proxy import router as proxy_router
from .api.routes_settings import router as settings_router
from .api.routes_stems import router as stems_router
from .api.routes_stem_exports import router as stem_exports_router
from .api.routes_references import router as references_router
from .api.routes_tracks import router as tracks_router
from .api.routes_videos import router as videos_router
from .api.routes_character_swaps import router as character_swaps_router
from .api.routes_video_scenes import router as video_scenes_router
from .api.routes_voices import router as voices_router
from .api.routes_voice_trials import router as voice_trials_router
from .api.routes_voice_profiles import router as voice_profiles_router
from .api.routes_speech_clone import router as speech_clone_router
from .api.routes_audiobooks import router as audiobooks_router
from .api.routes_audiobook_review import router as audiobook_review_router
from .api.routes_speaker_review import router as speaker_review_router
from .api.routes_reading_media import router as reading_media_router
from .api.routes_support import router as support_router
from .api.routes_modules import router as modules_router
from .api.routes_optional_engines import router as optional_engines_router
from .api.routes_yue2_upload import router as yue2_upload_router
from .api.routes_openrouter import router as openrouter_router
from .api.routes_clip_host import router as clip_host_router
from .api.routes_cloud_music import router as cloud_music_router
from .api.routes_local_music import router as local_music_router
from .api.routes_ace_music import router as ace_music_router
from .api.routes_music_lora import router as music_lora_router
from .api.routes_stable_lora import router as stable_lora_router
from .api.routes_music_training import router as music_training_router
from .api.routes_training_captions import router as training_captions_router
from .api.routes_music_queue import router as music_queue_router
from .api.routes_music_terms import router as music_terms_router
from .api.routes_music_analysis import router as music_analysis_router
from .api.routes_music_artifacts import router as music_artifacts_router
from .api.routes_beats import router as beats_router
from .api.routes_music_conditioning import router as music_conditioning_router
from .api.routes_song_from_beat import router as song_from_beat_router
from .api.routes_replacement import router as replacement_router
from .api.routes_mashups import router as mashups_router
from .api.routes_beat_song_mixes import router as beat_song_mixes_router
from .api.routes_regional_datasets import router as regional_datasets_router
from .api.routes_artist_production import router as artist_production_router
from .desktop_runtime import router as desktop_runtime_router
from .module_security import LocalAccessMiddleware
from .config import DATA_DIR, FRONTEND_DIST_DIR, LOG_DIR, SEED_VC_DIR, _LEGACY_LOG_DIR
from .data_root import ensure_layout, place_seed_models
from .orchestrator.manager import manager
from . import ace_jobs, audio_exports, audio_versions, audiobooks, audiobook_publish, audiobook_workflows, audiobook_review, ebook_import, midi, module_jobs, native_yue, optional_engines, speech_clone, reference_imports, stems, tagging, video_character_training, video_character_comparison, video_jobs, voice_build, voice_comparisons, yue_jobs, yue_upload
from .job_lifecycle import await_cleanup
from . import cloud_music, local_music, ace_music_jobs, stable_lora, music_training, training_captions, music_queue, openrouter_client, speaker_review, reading_media, character_swaps, video_scenes, clip_hosting
from . import music_analysis, music_artifacts, beat_jobs, beat_prompt, replacement_jobs, mashups, regional_datasets, beat_song_mix, song_sources
from .api.routes_beat_prompt import router as beat_prompt_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        # Recovery can launch owned work before a later subsystem fails. The
        # same teardown must run for failed startup and normal application exit.
        legacy_logs = _LEGACY_LOG_DIR if LOG_DIR.resolve() == (DATA_DIR / "logs").resolve() else None
        ensure_layout(DATA_DIR, legacy_logs)
        place_seed_models(DATA_DIR, SEED_VC_DIR)
        openrouter_client.start()
        await song_sources.recover()
        await cloud_music.recover()
        await local_music.recover()
        await ace_music_jobs.recover()
        await stable_lora.recover()
        await music_training.recover()
        await training_captions.recover()
        await music_analysis.recover()
        await music_artifacts.recover()
        await beat_jobs.recover()
        await beat_prompt.recover()
        await replacement_jobs.recover()
        await mashups.recover()
        await beat_song_mix.recover()
        await regional_datasets.recover()
        yue_upload.start()
        await audio_versions.recover()
        await audio_exports.recover_exports()
        from . import production_render, voice_retention
        production_render.recover()
        voice_retention.reconcile_deletions()
        ace_jobs.recover()
        yue_jobs.recover()
        await music_queue.recover()
        await reference_imports.start()
        await video_jobs.recover()
        await clip_hosting.recover()
        await character_swaps.recover()
        await video_scenes.recover()
        await optional_engines.recover()
        await video_character_training.recover()
        await video_character_comparison.recover()
        speech_clone.start()
        ebook_import.start()
        await audiobook_publish.start()
        await reading_media.start()
        await audiobooks.start()
        await audiobook_workflows.start()
        await audiobook_review.start()
        await speaker_review.start()
        await module_jobs.recover()
        manager.start_watchdog()
        yield
    finally:
        speech_clone.begin_shutdown()
        # Drain one-shot jobs before stopping the engines they depend on.
        try:
            try:
                await music_queue.shutdown()
            finally:
                try:
                    await yue_jobs.shutdown()
                finally:
                    await ace_jobs.shutdown()
        finally:
            try:
                try:
                    outcomes = await asyncio.gather(
                        shutdown_lora_export(),
                        music_analysis.shutdown(),
                        music_artifacts.shutdown(),
                        beat_jobs.shutdown(),
                        beat_prompt.shutdown(),
                        replacement_jobs.shutdown(),
                        mashups.shutdown(),
                        beat_song_mix.shutdown(),
                        regional_datasets.shutdown(),
                        cloud_music.shutdown(), local_music.shutdown(), ace_music_jobs.shutdown(), stable_lora.shutdown(), music_training.shutdown(), training_captions.shutdown(), openrouter_client.shutdown(), voice_build.shutdown(), audio_exports.shutdown_exports(), voice_comparisons.shutdown(), video_jobs.shutdown(), character_swaps.shutdown(), video_scenes.shutdown(),
                        stems.shutdown(), midi.shutdown(), tagging.shutdown(), reference_imports.shutdown(),
                        audiobooks.shutdown(), audiobook_workflows.shutdown(), audiobook_review.shutdown(), speaker_review.shutdown(), reading_media.shutdown(), ebook_import.shutdown(), module_jobs.shutdown(), speech_clone.shutdown(),
                        optional_engines.shutdown(), video_character_training.shutdown(), video_character_comparison.shutdown(), yue_upload.shutdown(), return_exceptions=True,
                    )
                finally:
                    try:
                        await await_cleanup(song_sources.shutdown())
                    finally:
                        try:
                            await await_cleanup(clip_hosting.shutdown())
                        finally:
                            # A narration worker can quarantine an encoder while its
                            # sibling repair registry is already shutting down.
                            await await_cleanup(audiobook_publish.shutdown())
                for outcome in outcomes:
                    if isinstance(outcome, BaseException):
                        logging.getLogger(__name__).error("Job cleanup failed", exc_info=outcome)
            finally:
                try:
                    await native_yue.shutdown()
                finally:
                    await manager.stop_all()


app = FastAPI(title="OpenFabric Studio", lifespan=lifespan)
app.add_middleware(LocalAccessMiddleware)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # Pydantic error inputs can contain secrets, bytes, or non-finite numbers.
    # Return stable field/error information without echoing those raw inputs.
    errors = [{"path": [str(part) for part in error["loc"]], "code": error["type"]} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": "invalid_request", "errors": errors})

app.include_router(orchestrator_router)
app.include_router(desktop_runtime_router)
app.include_router(openrouter_router)
app.include_router(beat_prompt_router)
app.include_router(clip_host_router)
app.include_router(cloud_music_router)
app.include_router(local_music_router)
app.include_router(ace_music_router)
app.include_router(music_lora_router)
app.include_router(stable_lora_router)
app.include_router(music_training_router)
app.include_router(training_captions_router)
app.include_router(music_queue_router)
app.include_router(music_terms_router)
app.include_router(music_analysis_router)
app.include_router(music_artifacts_router)
app.include_router(beats_router)
app.include_router(music_conditioning_router)
app.include_router(song_from_beat_router)
app.include_router(replacement_router)
app.include_router(mashups_router)
app.include_router(beat_song_mixes_router)
app.include_router(regional_datasets_router)
app.include_router(artist_production_router)
app.include_router(ace_jobs_router)
app.include_router(yue_jobs_router)
app.include_router(stem_exports_router)
app.include_router(references_router)
app.include_router(generation_library_router)
app.include_router(audio_settings_router)
app.include_router(audio_versions_router)
app.include_router(audio_exports_router)
app.include_router(tracks_router)
app.include_router(stems_router)
app.include_router(midi_router)
app.include_router(projects_router)
app.include_router(lora_dataset_router)
app.include_router(lora_library_router)
app.include_router(lora_export_router)
app.include_router(settings_router)
app.include_router(voice_trials_router)
app.include_router(voices_router)
app.include_router(voice_profiles_router)
app.include_router(speech_clone_router)
app.include_router(audiobooks_router)
app.include_router(audiobook_review_router)
app.include_router(speaker_review_router)
app.include_router(reading_media_router)
app.include_router(support_router)
app.include_router(modules_router)
app.include_router(optional_engines_router)
app.include_router(character_swaps_router)
app.include_router(video_scenes_router)
app.include_router(videos_router)
# Registered before proxy_router's catch-all so this exact path wins.
app.include_router(yue2_upload_router)
app.include_router(proxy_router)

if FRONTEND_DIST_DIR.exists():
    # Registered last so the API routes above always win. Serves a real file
    # from dist/ when one exists at that path (hashed JS/CSS under /assets,
    # favicon, etc.), otherwise falls back to index.html for the Vue router
    # to handle client-side (so a hard refresh on /ace-step still works).
    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> FileResponse:
        root = FRONTEND_DIST_DIR.resolve()
        requested = Path(full_path)
        if requested.is_absolute() or PureWindowsPath(full_path).is_absolute() or ".." in requested.parts:
            raise HTTPException(status_code=404, detail="not_found")
        candidate = (root / requested).resolve()
        if not candidate.is_relative_to(root):
            raise HTTPException(status_code=404, detail="not_found")
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        index = (root / "index.html").resolve()
        if not index.is_relative_to(root) or not index.is_file():
            raise HTTPException(status_code=404, detail="not_found")
        return FileResponse(index, headers={'Cache-Control': 'no-store'})
