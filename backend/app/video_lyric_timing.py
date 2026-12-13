"""Time reviewed lyric lines with the local whisper.cpp binary.

No transcription model is downloaded. A missing binary or model is reported
and the project captions stay unchanged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from .video_contracts import VideoProject, VideoRevisionRequest
from .video_lyric_align import LyricAlignError, TimedWord, lyric_lines, propose_lyric_overlays, words_from_whisper_json
from .video_media import VideoMediaError, tool
from .video_process import WorkerOutputError, run_owned_command
from . import db
from .video_projects import VideoProjectError
from . import video_projects as store

logger = logging.getLogger(__name__)


def whisper_tools() -> tuple[str | None, Path | None]:
    configured = os.environ.get("REFERENCE_WHISPER_BIN", "whisper-cli")
    binary = shutil.which(configured)
    model_value = os.environ.get("REFERENCE_WHISPER_MODEL", "")
    model = Path(model_value).resolve() if model_value and Path(model_value).is_file() else None
    return binary, model


def whisper_command(binary: str, model: Path, wav: Path, output_base: Path) -> list[str]:
    return [
        binary, "-m", str(model), "-f", str(wav), "-oj", "-of", str(output_base),
        "-ml", "1", "-sow", "-l", "auto", "-np",
    ]


def timing_audio(track: sqlite3.Row | Mapping[str, object]) -> tuple[Path, Literal["vocal", "mix"]]:
    keys = track.keys()
    audio_path: object = track["audio_path"] if "audio_path" in keys else None
    if not isinstance(audio_path, str) or not audio_path:
        raise VideoProjectError("track_missing")
    try:
        mix = Path(audio_path).resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise VideoProjectError("track_missing") from exc
    raw: object = track["stems_json"] if "stems_json" in keys else None
    if isinstance(raw, str) and raw:
        try:
            stems: object = json.loads(raw)
        except json.JSONDecodeError:
            stems = None
        vocal: object = stems.get("vocals") if isinstance(stems, dict) else None
        if isinstance(vocal, str) and vocal:
            try:
                path = Path(vocal).resolve()
                if path.is_file():
                    return path, "vocal"
            except (OSError, ValueError, RuntimeError):
                pass
    return mix, "mix"


async def _run(command: list[str], timeout: float) -> None:
    try:
        result = await run_owned_command(
            command, timeout=timeout, stderr=asyncio.subprocess.STDOUT,
        )
    except TimeoutError as exc:
        raise VideoProjectError("lyric_timing_timeout") from exc
    except (OSError, WorkerOutputError) as exc:
        raise VideoProjectError("lyric_timing_failed") from exc
    if result.returncode != 0:
        logger.warning("Lyric timing command failed: %s", result.stdout[-400:])
        raise VideoProjectError("lyric_timing_failed")


async def transcribe_words(audio: Path, *, timeout: float) -> list[TimedWord]:
    binary, model = whisper_tools()
    if binary is None:
        raise VideoProjectError("whisper_missing")
    if model is None:
        raise VideoProjectError("whisper_model_missing")
    try:
        ffmpeg = tool("ffmpeg")
    except VideoMediaError as exc:
        raise VideoProjectError(exc.code) from exc
    with tempfile.TemporaryDirectory(prefix="lyric-timing-") as temporary:
        root = Path(temporary)
        wav = root / "input.wav"
        await _run([
            ffmpeg, "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
            "-i", str(audio), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "pcm_s16le", str(wav),
        ], 120)
        base = root / "whisper"
        await _run(whisper_command(binary, model, wav, base), timeout)
        path = base.with_suffix(".json")
        try:
            if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                raise VideoProjectError("lyric_timing_failed")
            payload: object = json.loads(path.read_text(encoding="utf-8"))
            return words_from_whisper_json(payload)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise VideoProjectError("lyric_timing_failed") from exc


async def time_lyrics(project_id: str, body: VideoRevisionRequest) -> VideoProject:
    store.ensure_open(project_id)
    document = store.load(project_id)
    project = document.project
    if project.revision != body.revision:
        raise VideoProjectError("revision_conflict")
    if document.worker is not None or (project.job is not None and project.job.status in {"queued", "running"}):
        raise VideoProjectError("busy")
    if project.track_id is None:
        raise VideoProjectError("no_song")
    if store.source_changed(document):
        raise VideoProjectError("source_changed")
    track = db.get_track(project.track_id)
    if track is None:
        raise VideoProjectError("no_track")
    lyrics = str(track["lyrics"] or "")
    if not lyric_lines(lyrics):
        raise VideoProjectError("no_lyrics")
    audio, source = timing_audio(track)
    if not audio.is_file():
        raise VideoProjectError("track_missing")
    from .stems import gpu_lock
    from .resource_admission import require_accelerator_available
    require_accelerator_available()
    async with gpu_lock:
        words = await transcribe_words(audio, timeout=min(900, max(60, project.duration_sec * 3)))
    try:
        overlays, report = propose_lyric_overlays(
            list(project.overlays), lyrics, words, project.duration_sec, source, lambda: uuid.uuid4().hex,
        )
    except LyricAlignError as exc:
        raise VideoProjectError(exc.code) from exc

    def change(stored: store.StoredVideoProject) -> None:
        from .video_motion import sync_motion_approval
        before = stored.project.model_copy(deep=True)
        stored.project.overlays = overlays
        stored.project.lyric_timing = report
        if stored.project.overlays != before.overlays:
            stored.project.file_url = ''
            stored.project.poster_url = ''
        sync_motion_approval(stored, before)

    return store.mutate(project_id, change, revision=body.revision)
