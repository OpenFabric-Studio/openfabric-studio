"""Durable ACE Music jobs: persistence, admission, publication, cancellation, recovery."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf

from pydantic import ValidationError

from . import ace_music_runtime, db
from .ace_music_contracts import (
    AceMusicError,
    AceMusicJob,
    AceMusicJobs,
    AceMusicRequest,
    AceMusicServiceAnnouncement,
    AceMusicStage,
    AceMusicUpstreamResult,
)
from .contracts import JsonObject
from .track_view import track_response
from .gpu_lease import gpu_lease
from .job_lifecycle import await_cleanup, cancel_and_wait, kill_process_tree
from .stems import gpu_lock
from .video_process import (
    WorkerIdentity,
    WorkerOutputError,
    WorkerReceipt,
    drain_receipt,
    run_owned_command,
    spawn_owned,
    terminate_verified,
)
from .module_catalog import available_bytes, configured_environment

logger = logging.getLogger(__name__)

_tasks: dict[str, asyncio.Task[None]] = {}
_unverified: set[str] = set()
_closing = False
_MAX_AUDIO_BYTES = 600 * 1024 * 1024  # 600 MiB
_DISK_RESERVE_BYTES = 64 * 1024 ** 2

# Fixed job-relative receipt files, one per ownership role.
_OWNERSHIP_ROLES: tuple[Literal['service', 'client', 'control'], ...] = ('service', 'client', 'control')
_ROLE_RECEIPTS: dict[str, str] = {
    'service': 'service-worker.json',
    'client': 'client-worker.json',
    'control': 'control-worker.json',
}


def migrate(connection: sqlite3.Connection) -> None:
    """Create the ace_music_jobs table. Called from db.py startup migrations."""
    connection.execute('''CREATE TABLE IF NOT EXISTS ace_music_jobs (
        id TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        track_id INTEGER UNIQUE REFERENCES tracks(id) ON DELETE SET NULL,
        worker_json TEXT,
        output_sha256 TEXT,
        cancel_intent INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )''')
    columns = {row['name'] for row in connection.execute('PRAGMA table_info(ace_music_jobs)')}
    if 'quarantined' not in columns:
        # Durable quarantine: survives restarts until verified recovery clears
        # it; the in-memory _unverified set alone is not persistent evidence.
        connection.execute(
            'ALTER TABLE ace_music_jobs ADD COLUMN quarantined INTEGER NOT NULL DEFAULT 0')
    if 'publication_json' not in columns:
        # Durable publication intent/evidence, written before the final file
        # is published and before the track is attached (T06).
        connection.execute('ALTER TABLE ace_music_jobs ADD COLUMN publication_json TEXT')
    connection.execute('CREATE INDEX IF NOT EXISTS idx_ace_music_created ON ace_music_jobs(created_at DESC)')
    connection.commit()


def ensure_schema() -> None:
    db.get_db()


def _store(job: AceMusicJob, *, sha256: str | None = None) -> None:
    """Persist job state. Never touches worker_json or cancel_intent, which are
    owned by _store_identity and cancel() respectively."""
    connection = db.get_db()
    if sha256 is not None:
        connection.execute(
            'UPDATE ace_music_jobs SET payload_json=?, output_sha256=? WHERE id=?',
            (job.model_dump_json(), sha256, job.id),
        )
    else:
        connection.execute(
            'UPDATE ace_music_jobs SET payload_json=? WHERE id=?',
            (job.model_dump_json(), job.id),
        )
    connection.commit()


def record_job(job: AceMusicJob) -> None:
    ensure_schema()
    connection = db.get_db()
    connection.execute(
        'INSERT INTO ace_music_jobs(id, payload_json, created_at) VALUES (?, ?, ?)',
        (job.id, job.model_dump_json(), job.created_at),
    )
    connection.commit()


def get(identifier: str) -> AceMusicJob:
    if re.fullmatch(r'[0-9a-f]{32}', identifier) is None:
        raise AceMusicError('ace_music_job_not_found', 404)
    row = db.get_db().execute(
        'SELECT payload_json, track_id, quarantined FROM ace_music_jobs WHERE id=?', (identifier,)
    ).fetchone()
    if row is None:
        raise AceMusicError('ace_music_job_not_found', 404)
    try:
        job = AceMusicJob.model_validate_json(row['payload_json'])
        if job.id != identifier:
            raise ValueError('mismatched_job_identity')
        job.quarantined = bool(row['quarantined'])
        if row['track_id'] is not None:
            track = db.get_track(row['track_id'])
            if track is not None:
                job.track = track_response(track)
        return job
    except (ValidationError, ValueError) as error:
        raise AceMusicError('ace_music_storage_unavailable', 503) from error


def list_jobs() -> AceMusicJobs:
    jobs: list[AceMusicJob] = []
    incomplete = False
    rows = db.get_db().execute('SELECT id FROM ace_music_jobs ORDER BY created_at DESC, rowid DESC')
    for row in rows:
        try:
            jobs.append(get(row['id']))
            if len(jobs) >= 1000:
                break
        except AceMusicError:
            incomplete = True
            logger.warning('ACE Music record retained but unavailable')
    return AceMusicJobs(jobs=jobs, history_incomplete=incomplete)


def _quarantine(identifier: str) -> None:
    """Record unresolved ownership durably and in memory."""
    _unverified.add(identifier)
    db.get_db().execute('UPDATE ace_music_jobs SET quarantined=1 WHERE id=?', (identifier,))
    db.get_db().commit()


def _clear_quarantine(identifier: str) -> None:
    """Clear quarantine only after verified proof; never by timer or navigation."""
    _unverified.discard(identifier)
    db.get_db().execute('UPDATE ace_music_jobs SET quarantined=0 WHERE id=?', (identifier,))
    db.get_db().commit()


def _quarantined(identifier: str) -> bool:
    """Whether this one job carries unresolved durable quarantine."""
    row = db.get_db().execute(
        'SELECT quarantined FROM ace_music_jobs WHERE id=?', (identifier,)).fetchone()
    return row is not None and int(row['quarantined']) == 1


def quarantine_active(exclude: str | None = None) -> bool:
    """Whether any unresolved durable quarantine exists (shared admission check)."""
    ensure_schema()
    sql = 'SELECT 1 FROM ace_music_jobs WHERE quarantined=1'
    params: tuple[object, ...] = ()
    if exclude is not None:
        sql += ' AND id != ?'
        params = (exclude,)
    return db.get_db().execute(sql + ' LIMIT 1', params).fetchone() is not None


def work_busy() -> bool:
    """Whether ACE Music owns accelerator work now.

    Covers live tasks, unresolved durable quarantine, and pending recovery
    (queued/running rows). The SQL check is bounded, never scans full history
    for status alone, and fails closed on malformed ownership evidence.
    """
    return _work_busy()


def _work_busy(exclude: str | None = None) -> bool:
    ensure_schema()
    if _unverified - ({exclude} if exclude is not None else set()):
        return True
    for job_id, task in _tasks.items():
        if job_id != exclude and not task.done():
            return True
    sql = ('SELECT 1 FROM ace_music_jobs WHERE quarantined=1 OR json_valid(payload_json)=0 '
           "OR json_extract(payload_json, '$.status') IN ('queued', 'running')")
    params: tuple[object, ...] = ()
    if exclude is not None:
        sql += ' AND id != ?'
        params = (exclude,)
    try:
        return db.get_db().execute(sql + ' LIMIT 1', params).fetchone() is not None
    except sqlite3.Error:
        # Malformed ownership evidence must never crash status endpoints.
        logger.warning('ACE Music ownership evidence unreadable; failing closed')
        return True


def _checked_child(path: Path, parent: Path) -> Path:
    if path.is_symlink() or path.resolve().parent != parent.resolve():
        raise AceMusicError('ace_music_storage_unavailable', 503)
    return path


def _artifact(identifier: str, name: str, *, create: bool = False) -> Path:
    if re.fullmatch(r'[0-9a-f]{32}', identifier) is None:
        raise AceMusicError('ace_music_job_not_found', 404)
    root = _checked_child(db.DATA_DIR / 'ace-music', db.DATA_DIR)
    directory = _checked_child(root / identifier, root)
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return _checked_child(directory / name, directory)


def _pending(job: AceMusicJob) -> Path:
    return _artifact(job.id, 'output.wav', create=True)


def _output(job: AceMusicJob) -> Path:
    files = _checked_child(db.FILES_DIR, db.DATA_DIR)
    directory = _checked_child(files / 'ace_music', files)
    directory.mkdir(parents=True, exist_ok=True)
    return _checked_child(directory / f'{job.id}.wav', directory)


def _require_disk_space(path: Path, required: int) -> None:
    free = available_bytes(path)
    if free is None or free < required:
        raise AceMusicError('insufficient_disk', 503)


_PCM_SAMPLE_RATE = 48000
_PCM_CHANNELS = 2
_PCM_MAX_BYTES_PER_SAMPLE = 4  # validation accepts PCM_16/24/32 and FLOAT
_SCRATCH_ALLOWANCE_BYTES = 64 * 1024 ** 2  # vendor scratch: bounded logs, announcement, JSON


def _require_generation_space(request: AceMusicRequest) -> None:
    """Budget the real worst case: two max PCM copies plus explicit scratch.

    The pending WAV and the published library copy each cost one full PCM
    stream at 48,000 Hz, 2 channels, and the largest accepted bytes per
    sample. The private vendor scratch directory gets a conservative explicit
    allowance; it is an estimate, not a guarantee, and is never counted
    against the library volume.
    """
    duration = request.duration_seconds or 600
    pcm_copy = duration * _PCM_SAMPLE_RATE * _PCM_CHANNELS * _PCM_MAX_BYTES_PER_SAMPLE
    _require_disk_space(db.DATA_DIR / 'ace-music', pcm_copy + _SCRATCH_ALLOWANCE_BYTES + _DISK_RESERVE_BYTES)
    _require_disk_space(db.FILES_DIR, pcm_copy + _DISK_RESERVE_BYTES)


def _validate_audio(path: Path) -> float:
    """Validate WAV structure, format, and content. Returns duration in seconds."""
    size = path.stat().st_size
    if not 0 < size <= _MAX_AUDIO_BYTES:
        raise AceMusicError('ace_music_invalid_audio', 502)
    try:
        with path.open('rb') as handle:
            header = handle.read(12)
            if header[:4] != b'RIFF' or header[8:] != b'WAVE':
                raise AceMusicError('ace_music_invalid_audio', 502)
            riff_size = int.from_bytes(header[4:8], 'little')
            if riff_size + 8 != size:
                raise AceMusicError('ace_music_invalid_audio', 502)
            position = 12
            chunks = 0
            while position < size:
                chunks += 1
                if chunks > 1024:
                    raise AceMusicError('ace_music_invalid_audio', 502)
                handle.seek(position)
                chunk = handle.read(8)
                if len(chunk) != 8:
                    raise AceMusicError('ace_music_invalid_audio', 502)
                position += 8 + int.from_bytes(chunk[4:], 'little')
                position += position % 2
                if position > size:
                    raise AceMusicError('ace_music_invalid_audio', 502)
        info = sf.info(path)
        # ACE Music requirements: 48kHz, 2 channels, PCM/float, duration <= 600s.
        if (info.format not in ('WAV', 'WAVEX') or info.channels != 2
                or info.subtype not in ('PCM_16', 'PCM_24', 'PCM_32', 'FLOAT')
                or info.samplerate != 48000
                or not 0 < info.frames / info.samplerate <= 600):
            raise AceMusicError('ace_music_invalid_audio', 502)
        count = 0
        with sf.SoundFile(path) as audio:
            while len(block := audio.read(65536, dtype='float32', always_2d=True)):
                count += len(block)
                if count > info.frames or not np.all(np.isfinite(block)):
                    raise AceMusicError('ace_music_invalid_audio', 502)
        if count != info.frames:
            raise AceMusicError('ace_music_invalid_audio', 502)
        return info.frames / info.samplerate
    except AceMusicError:
        raise
    except (RuntimeError, ValueError, EOFError) as error:
        logger.warning('ACE Music audio validation failed', exc_info=True)
        raise AceMusicError('ace_music_invalid_audio', 502) from error


def _publish_audio(pending: Path, output: Path) -> None:
    """Collision-safe atomic publication: never overwrite an existing file.

    ``os.link`` is atomic and fails when the destination exists, so another
    track or an unexpected file can never be clobbered. A cross-volume move
    (EXDEV) fails with a recoverable storage error instead of silently
    downgrading to a non-atomic copy.
    """
    _require_disk_space(output.parent, _DISK_RESERVE_BYTES)
    try:
        os.link(pending, output, follow_symlinks=False)
    except FileExistsError as error:
        raise AceMusicError('ace_music_save_failed', 502) from error
    except OSError as error:
        if error.errno == 28:  # ENOSPC
            raise AceMusicError('insufficient_disk', 503) from error
        if error.errno == 18:  # EXDEV: different volumes; recoverable failure.
            raise AceMusicError('ace_music_save_failed', 502) from error
        raise


def _store_checksum(identifier: str, sha256: str) -> None:
    """Persist the validated checksum durably before any final publication."""
    db.get_db().execute('UPDATE ace_music_jobs SET output_sha256=? WHERE id=?', (sha256, identifier))
    db.get_db().commit()


def _compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _require_terms() -> None:
    """Enforce generation terms for direct, queued and internal callers.

    The route layer already gates HTTP submissions; this keeps the shared
    submit()/execution path honest for internal callers and re-checked at
    execution time so work prepared before a policy change cannot start.
    """
    from . import music_terms
    try:
        music_terms.require('ace_music', 'generation')
    except music_terms.MusicTermsError as error:
        raise AceMusicError(error.code, error.status) from error
    except (OSError, ValueError, sqlite3.Error) as error:
        raise AceMusicError('ace_music_terms_unavailable', 503) from error


async def submit(request: AceMusicRequest, *, title: str = '') -> AceMusicJob:
    """Admit, persist, and schedule one generation job under shared admission.

    Admission follows the local_music pattern: one holder of the accelerator
    at a time, setup and queue reservations respected, platform/runtime/
    weights verified, and disk budgeted for the real PCM format.

    Readiness is split into two categories so the shared admission lock is
    never held across expensive work. Shutting-down and quarantine states
    fail fast before any expensive work and are rechecked authoritatively
    inside the lock:

    1. Expensive verification (source pin, patch application, native binary
       rehash, weights rehash when identity drifts) runs off the event loop
       and outside the admission lock.
    2. Fast admission checks (shutting down, durable quarantine, terms,
       setup/queue ownership, shared-resource busy state, the bounded
       runtime-identity recheck, disk budget) run inside the lock. Between
       the final admission decision and task registration nothing yields,
       so a queued row can never exist without its scheduled task.

    If verification evidence changed between the expensive pass and the
    lock, the bounded identity recheck rejects the submission; managed
    verification (setup) is required again, never a bypass.
    """
    from .resource_admission import admission_lock, native_work_inflight, require_setup_idle
    from .music_queue_ownership import require_access
    from .video_jobs import work_busy as video_busy
    from .work_busy import other_work_busy
    from . import module_ace_music

    # Fail-fast states first: a shutting-down server or an active durable
    # quarantine must not trigger expensive verification. Both are rechecked
    # inside the lock below, where they are authoritative for races.
    if _closing:
        raise AceMusicError('ace_music_shutting_down', 503)
    if quarantine_active():
        raise AceMusicError('ace_music_worker_unverified', 503)

    # Expensive verification first: off the event loop, outside the lock.
    # The strict pass returns the bounded identity evidence the in-lock
    # recheck below compares the current installation against.
    readiness, evidence = await asyncio.to_thread(
        module_ace_music.evaluate_readiness_with_evidence, configured_environment())
    if not readiness.generation_permitted:
        raise AceMusicError(readiness.error_code, 502)

    async with admission_lock:
        if _closing:
            raise AceMusicError('ace_music_shutting_down', 503)
        if quarantine_active():
            raise AceMusicError('ace_music_worker_unverified', 503)
        _require_terms()
        # Setup and queue reservations first; a legitimate coordinator child
        # runs inside owner.context() and is not external interference.
        require_setup_idle()
        require_access()
        if work_busy() or gpu_lock.locked() or native_work_inflight() or video_busy() or await other_work_busy():
            raise AceMusicError('ace_music_busy', 409)
        # Bounded identity recheck inside the lock: compare the current
        # installation against the evidence the expensive pass proved.
        # Bounded means no subprocesses and no large hashing, so this cannot
        # stall admission or create lock waiters.
        identity = module_ace_music.evaluate_readiness_identity(configured_environment(), evidence)
        if not identity.generation_permitted:
            raise AceMusicError(identity.error_code, 502)
        _require_generation_space(request)

        job_id = secrets.token_hex(16)
        resolved_seed = ace_music_runtime.resolve_seed(request)
        job = AceMusicJob(
            id=job_id,
            status='queued',
            created_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            request=request,
            effective_seed=resolved_seed,
            stage='queued',
        )
        record_job(job)
        try:
            _schedule(job)
        except BaseException:
            # No scheduled task exists: never leave a queued row behind.
            job.status = 'interrupted'
            job.error_code = 'ace_music_interrupted'
            _store(job)
            raise
        return job


def _schedule(job: AceMusicJob) -> None:
    task = asyncio.create_task(_run_job(job))
    _tasks[job.id] = task


_SERVICE_LOG_CAP_BYTES = 8 * 1024 * 1024
_CLIENT_LOG_CAP_BYTES = 1 * 1024 * 1024
_STOP_COMMAND_TIMEOUT_SECONDS = 60.0
_EXECUTOR_PROOF_TIMEOUT_SECONDS = 10.0


async def _run_job(job: AceMusicJob) -> None:
    """Execute one generation job under GPU lease with verified cleanup."""
    from .ace_music_runtime import (
        AceMusicJobScratch, build_run_command, build_serve_command,
        build_service_env, resolve_paths, write_lyrics_file,
    )
    from .video_process import WorkerOutputError, read_owned_output

    scratch: AceMusicJobScratch | None = None
    service_proc: asyncio.subprocess.Process | None = None
    client_proc: asyncio.subprocess.Process | None = None
    service_log_task: asyncio.Task[None] | None = None
    client_log_task: asyncio.Task[None] | None = None
    try:
        if _cancel_intent(job.id):
            raise AceMusicError('ace_music_cancelled', 409)
        job.status = 'running'
        job.stage = 'starting'
        _store(job)

        async with gpu_lease(gpu_lock, 'gpu_busy', 'ace_music', engine='ace_music'):
            try:
                if _cancel_intent(job.id):
                    raise AceMusicError('ace_music_cancelled', 409)
                # Recheck admission immediately before launch. The GPU lease is
                # already held, so only plain checks run here — never the
                # admission lock, which would deadlock this very job.
                if quarantine_active(exclude=job.id):
                    raise AceMusicError('ace_music_busy', 409)
                if _work_busy(exclude=job.id):
                    raise AceMusicError('ace_music_busy', 409)
                from .resource_admission import native_work_inflight
                from .video_jobs import work_busy as video_busy
                if native_work_inflight() or video_busy():
                    raise AceMusicError('ace_music_busy', 409)
                # Terms are re-checked at execution: queued work prepared
                # before a policy change must not start any process.
                _require_terms()
                paths = resolve_paths()
                if paths is None:
                    raise AceMusicError('ace_music_engine_not_installed', 502)
                # Strict recheck immediately before launch: readiness may
                # have changed after submission (replaced binary, altered
                # weights, removed receipt). No process starts on failure.
                # Heavy hashing runs off the event loop.
                from . import module_ace_music
                readiness = await asyncio.to_thread(
                    module_ace_music.evaluate_readiness, configured_environment(), strict=True)
                if not readiness.generation_permitted:
                    raise AceMusicError(readiness.error_code, 502)

                scratch = AceMusicJobScratch.create_under(_scratch_root(job.id))
                write_lyrics_file(scratch, job.request.lyrics)
                serve_cmd = build_serve_command(paths, scratch)
                pending_path = _pending(job)
                if pending_path.exists() or pending_path.is_symlink():
                    raise AceMusicError('ace_music_save_failed', 502)
                run_cmd = build_run_command(paths, scratch, job.request, job.effective_seed, pending_path)
                executor_receipt = _artifact(job.id, 'executor-worker.json')
                # Service launch omits ACEMUSIC_HOST: --port 0 plus the private
                # announcement decide the address.
                env = build_service_env(paths, scratch, job.id, executor_receipt)

                # Start the private foreground service with bounded diagnostics.
                service_proc = await spawn_owned(
                    serve_cmd,
                    receipt_path=_artifact(job.id, 'service-worker.json', create=True),
                    cwd=paths.engine_root,
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    on_identity=lambda identity: _store_identity(job.id, 'service', identity),
                )
                service_log_task = asyncio.create_task(ace_music_runtime.drain_bounded_log(
                    service_proc.stdout, _artifact(job.id, 'service.log'), _SERVICE_LOG_CAP_BYTES))
                announced = await _wait_for_ready(job, paths, scratch, service_proc, env)

                # Establish nested-executor ownership while the verified
                # service is still alive and its child relationship holds.
                await _capture_executor_proof(job.id, service_proc)

                if _cancel_intent(job.id):
                    raise AceMusicError('ace_music_cancelled', 409)

                # Client/control commands talk only to the verified announced
                # address of the owned service.
                command_env = ace_music_runtime.build_command_env(env, announced.url)
                # Recheck service ownership immediately before generation: the
                # owned service must still be running, and the final bounded
                # probe must confirm the announced service is READY. A race
                # can kill or stall the service after readiness; a warming or
                # unavailable probe never launches the client.
                if service_proc.returncode is not None:
                    raise AceMusicError('ace_music_worker_unverified', 503)
                if await _probe_service(paths, command_env, announced) != 'ready':
                    raise AceMusicError('ace_music_start_failed', 502)

                # Run the generation client. stdout is read concurrently with
                # execution, so a full pipe can never prevent the exit.
                job.stage = 'generating'
                _store(job)
                client_proc = await spawn_owned(
                    run_cmd,
                    receipt_path=_artifact(job.id, 'client-worker.json', create=True),
                    cwd=paths.engine_root,
                    env=command_env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    on_identity=lambda identity: _store_identity(job.id, 'client', identity),
                )
                client_log_task = asyncio.create_task(ace_music_runtime.drain_bounded_log(
                    client_proc.stderr, _artifact(job.id, 'client-error.log'), _CLIENT_LOG_CAP_BYTES))
                try:
                    async with asyncio.timeout(ace_music_runtime.GENERATION_DEADLINE_SECONDS):
                        result_json = await read_owned_output(
                            client_proc, max_bytes=ace_music_runtime.JSON_MAX_BYTES,
                            timeout=ace_music_runtime.GENERATION_DEADLINE_SECONDS)
                except WorkerOutputError as error:
                    # Overflow is the owner's responsibility: terminate the worker.
                    raise AceMusicError('ace_music_generation_failed', 502) from error
                finally:
                    # One owner handled stdout; the client is done or being
                    # terminated. Prove its group exited before anything else.
                    # A failed cleanup keeps the identity as durable evidence;
                    # it is never released behind an "unverified" marker.
                    # Unproven cleanup quarantines the job, and a quarantined
                    # job never publishes: track creation is unreachable.
                    reaped = await _reap_owned(client_proc, job.id, 'client', client_log_task)
                    if reaped == 'quarantined':
                        raise AceMusicError('ace_music_worker_unverified', 503)
                    _store_identity(job.id, 'client', None)

                if client_proc.returncode != 0:
                    raise AceMusicError('ace_music_generation_failed', 502)

                result = ace_music_runtime.parse_upstream_result(result_json, pending_path, job.effective_seed)

                # Stop the private service through the pinned command, then
                # prove the service and the nested executor group are gone.
                job.stage = 'stopping'
                _store(job)
                await _stop_service_verified(
                    job.id, paths, service_proc, command_env, service_log_task,
                    announced_port=announced.port)
                service_proc = None
                await _join_drain(service_log_task)
                service_log_task = None

                # Publication runs only after cleanup is proven and no
                # cancellation is pending.
                if _cancel_intent(job.id):
                    raise AceMusicError('ace_music_cancelled', 409)
                job.stage = 'validating'
                _store(job)
                duration_s = _validate_audio(pending_path)
                if abs(duration_s - result.seconds) > 0.25:
                    raise AceMusicError('ace_music_invalid_result', 502)
                # The validated checksum and typed publication intent become
                # durable BEFORE the final file is published or the track is
                # attached, so a crash in between is fully recoverable.
                with pending_path.open('rb') as handle:
                    os.fsync(handle.fileno())
                sha256 = _compute_sha256(pending_path)
                _store_checksum(job.id, sha256)
                evidence = ace_music_runtime.AceMusicPublicationEvidence(
                    validated=True,
                    engine_verified=True,
                    published=False,
                    song_id=result.id,
                    title=result.title,
                    sha256=sha256,
                    duration_seconds=duration_s,
                    seed=job.effective_seed,
                    source_commit=ace_music_runtime.ACE_MUSIC_SOURCE_COMMIT,
                    model_revision=ace_music_runtime.ACE_MUSIC_MODEL_REVISION,
                    runtime_backend=ace_music_runtime.RUNTIME_BACKEND,
                    runtime_lm_backend=ace_music_runtime.RUNTIME_LM_BACKEND,
                    runtime_bits=int(ace_music_runtime.RUNTIME_BITS),
                )
                _store_publication(job.id, evidence)
                job.actual_duration_seconds = duration_s
                _store(job)

                job.stage = 'publishing'
                _store(job)
                output = _output(job)
                if _cancel_intent(job.id):
                    # Final check; nothing awaits between it and the commit.
                    raise AceMusicError('ace_music_cancelled', 409)
                _publish_audio(pending_path, output)
                evidence.published = True
                _store_publication(job.id, evidence)
                track_id = _insert_track(job, output, sha256, duration_s, result.title)
                saved = db.get_track(track_id)
                if saved is None:
                    raise AceMusicError('ace_music_save_failed', 502)
                evidence.attached_track_id = track_id
                _store_publication(job.id, evidence)
                job.status = 'done'
                job.stage = 'finished'
                job.progress = 100
                # The checksum was already persisted before publication; the
                # job payload never carries a second authoritative track copy.
                _store(job)
                pending_path.unlink(missing_ok=True)
            finally:
                # Inside the GPU lease: every owned worker must be proven
                # exited, or the job is quarantined before admission releases.
                # The whole cleanup is shielded so repeated cancellation can
                # never interrupt it and leave an unproven worker behind.
                await await_cleanup(_cleanup_unproven(
                    job.id, service_proc, client_proc, service_log_task, client_log_task))
    except AceMusicError as error:
        logger.warning('ACE Music job %s failed: %s', job.id, error.code)
        job.status = 'cancelled' if error.code == 'ace_music_cancelled' else 'failed'
        job.error_code = error.code
        _store(job)
    except asyncio.TimeoutError:
        logger.warning('ACE Music job %s timed out', job.id)
        job.status = 'failed'
        job.error_code = 'ace_music_generation_timeout'
        _store(job)
    except asyncio.CancelledError:
        # Cleanup already ran in the lease's finally; the terminal status
        # reflects whether cancellation was actually requested.
        if _cancel_intent(job.id):
            job.status = 'cancelled'
            job.error_code = None
        else:
            job.status = 'interrupted'
            job.error_code = 'ace_music_interrupted'
        _store(job)
        raise
    except Exception:
        logger.exception('ACE Music job %s unexpected error', job.id)
        job.status = 'failed'
        job.error_code = 'ace_music_generation_failed'
        _store(job)
    finally:
        await _join_drain(service_log_task)
        # Scratch files and ownership evidence survive while quarantine is
        # unresolved: a later verified recovery needs them as evidence.
        if scratch is not None and not _quarantined(job.id):
            scratch.cleanup()
        _tasks.pop(job.id, None)


def _cancel_intent(identifier: str) -> bool:
    row = db.get_db().execute('SELECT cancel_intent FROM ace_music_jobs WHERE id=?', (identifier,)).fetchone()
    return row is not None and int(row['cancel_intent']) == 1


def _load_envelope(identifier: str) -> tuple[ace_music_runtime.AceMusicWorkerEnvelope | None, WorkerIdentity | None]:
    """Return ``(versioned envelope, legacy bare identity)`` for a job.

    Raises ``json.JSONDecodeError`` or ``ValidationError`` when the stored
    ownership data is malformed; callers fail closed on that.
    """
    row = db.get_db().execute(
        'SELECT worker_json FROM ace_music_jobs WHERE id=?', (identifier,)).fetchone()
    if row is None or row['worker_json'] is None:
        return None, None
    data: object = json.loads(row['worker_json'])
    try:
        return ace_music_runtime.AceMusicWorkerEnvelope.model_validate(data), None
    except ValidationError:
        pass
    # Older rows stored a bare WorkerIdentity for whichever role wrote last.
    return None, WorkerIdentity.model_validate(data)


def _store_identity(identifier: str, role: str, identity: WorkerIdentity | None) -> None:
    """Persist ownership proof for exactly one role.

    The read-modify-write runs synchronously on the event loop thread, so no
    other coroutine can interleave between reading and writing the envelope.
    Starting or clearing one role never touches the other roles, and this
    function never touches ``cancel_intent``. A legacy bare-identity row is
    superseded here; its receipt files remain on disk as the durable proof
    recovery verifies against.
    """
    if role not in _ROLE_RECEIPTS:
        raise ValueError('ace_music_unknown_ownership_role')
    try:
        envelope, _legacy = _load_envelope(identifier)
    except (ValidationError, json.JSONDecodeError, sqlite3.Error):
        # A malformed row is superseded by a clean envelope; its receipt
        # files remain on disk as the durable proof recovery verifies.
        envelope = None
    if envelope is None:
        envelope = ace_music_runtime.AceMusicWorkerEnvelope()
    setattr(envelope, role, identity)
    db.get_db().execute(
        'UPDATE ace_music_jobs SET worker_json=? WHERE id=?',
        (envelope.model_dump_json(), identifier),
    )
    db.get_db().commit()


def _store_publication(identifier: str, evidence: ace_music_runtime.AceMusicPublicationEvidence) -> None:
    """Persist typed publication evidence durably. Never touches other columns."""
    db.get_db().execute(
        'UPDATE ace_music_jobs SET publication_json=? WHERE id=?',
        (evidence.model_dump_json(), identifier),
    )
    db.get_db().commit()


def _load_publication(identifier: str) -> ace_music_runtime.AceMusicPublicationEvidence | None:
    """Return the durable publication record, or ``None`` when absent.

    Malformed evidence raises ``ace_music_storage_unavailable``; callers fail
    closed instead of guessing whether publication may proceed.
    """
    row = db.get_db().execute(
        'SELECT publication_json FROM ace_music_jobs WHERE id=?', (identifier,)).fetchone()
    if row is None or row['publication_json'] is None:
        return None
    try:
        return ace_music_runtime.AceMusicPublicationEvidence.model_validate_json(row['publication_json'])
    except ValidationError as error:
        raise AceMusicError('ace_music_storage_unavailable', 503) from error


def _scratch_root(job_id: str) -> Path:
    """Deterministic private scratch directory for one job under the data dir."""
    root = _artifact(job_id, 'scratch')
    if root.is_symlink():
        raise AceMusicError('ace_music_storage_unavailable', 503)
    return root


def _process_group_exited(pgid: int) -> bool:
    """True when no process remains in the owned process group."""
    if sys.platform == 'win32':
        # Windows has no POSIX process groups; fall back to PID accounting.
        return not _pid_alive(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _drain_to_eof(stream: asyncio.StreamReader | None) -> None:
    """Read a stream to EOF so the subprocess transport can close.

    After SIGKILL a full pipe buffer can make ``Process.wait()`` hang; the
    buffered remainder is bounded because the writer is already dead.
    """
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            return


async def _reap_owned(
    proc: asyncio.subprocess.Process | None,
    job_id: str,
    role: str = 'worker',
    drain_task: asyncio.Task[None] | None = None,
) -> Literal['exited', 'reaped', 'quarantined']:
    """Terminate an owned process if needed and prove its group exited.

    The bounded diagnostic drain task (if any) is joined first so no reader
    races this function; afterwards the pipes are drained to EOF and the
    exit awaited. Returns a typed result: ``'exited'`` when the process was
    already gone (or never supplied), ``'reaped'`` when this call proved the
    group exited, and ``'quarantined'`` when cleanup could not be proven —
    in which case the job is quarantined and callers must never release the
    ownership identity.
    """
    if proc is None:
        return 'exited'
    await _join_drain(drain_task)
    already_exited = proc.returncode is not None
    if not already_exited:
        try:
            if sys.platform == 'win32':
                await await_cleanup(kill_process_tree(proc))
            else:
                # The diagnostic drains own these pipes; communicate() would
                # race them, so signal the group, drain, and await exit.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                async with asyncio.timeout(10.0):
                    await asyncio.gather(
                        proc.wait(),
                        _drain_to_eof(proc.stdout),
                        _drain_to_eof(proc.stderr),
                    )
        except (OSError, TimeoutError, RuntimeError, ValueError) as error:
            _quarantine(job_id)
            logger.warning('ACE Music job %s could not reap owned %s process %s: %r', job_id, role, proc.pid, error)
            return 'quarantined'
    else:
        # Exited on its own: close any unread pipe so transports can finish.
        await _drain_to_eof(proc.stdout)
        await _drain_to_eof(proc.stderr)
    if not _process_group_exited(proc.pid):
        _quarantine(job_id)
        logger.warning('ACE Music job %s owned %s process group %s still exists', job_id, role, proc.pid)
        return 'quarantined'
    return 'exited' if already_exited else 'reaped'


async def _join_drain(task: asyncio.Task[None] | None) -> None:
    """Join one bounded diagnostic drain task without leaking it."""
    if task is None:
        return
    if not task.done():
        task.cancel()
    try:
        await asyncio.shield(task)
    except (asyncio.CancelledError, OSError):
        pass


def _single_child_pid(parent_pid: int) -> int | None:
    """Return the sole direct child PID, or None when it is not exactly one."""
    if sys.platform == 'win32':
        return None
    try:
        result = subprocess.run(
            ['pgrep', '-P', str(parent_pid)], capture_output=True, timeout=5, check=False)
    except (OSError, TimeoutError):
        return None
    pids = [int(line) for line in result.stdout.decode('utf-8', 'replace').split() if line.isdigit()]
    if len(pids) != 1:
        return None
    return pids[0]


async def _capture_executor_proof(job_id: str, service_proc: asyncio.subprocess.Process) -> None:
    """Record the nested executor's process-group identity while it is provable.

    The patched executor writes a bounded receipt naming its PID, process
    group, and the Rust service that supervises it. Without that relationship
    no group can be safely identified, so the job fails closed.
    """
    service_pid = _single_child_pid(service_proc.pid)
    if service_pid is None:
        raise AceMusicError('ace_music_worker_unverified', 503)
    receipt_path = _artifact(job_id, 'executor-worker.json')
    deadline = time.monotonic() + _EXECUTOR_PROOF_TIMEOUT_SECONDS
    while True:
        try:
            raw = receipt_path.read_bytes()
        except FileNotFoundError:
            if time.monotonic() >= deadline:
                raise AceMusicError('ace_music_worker_unverified', 503)
            await asyncio.sleep(0.1)
            continue
        except OSError:
            raise AceMusicError('ace_music_worker_unverified', 503)
        try:
            proof = ace_music_runtime.parse_executor_receipt(raw, job_id, service_pid)
        except AceMusicError:
            raise
        envelope, _legacy = _load_envelope(job_id)
        if envelope is None:
            envelope = ace_music_runtime.AceMusicWorkerEnvelope()
        envelope.executor = proof
        db.get_db().execute(
            'UPDATE ace_music_jobs SET worker_json=? WHERE id=?',
            (envelope.model_dump_json(), job_id),
        )
        db.get_db().commit()
        return


async def _prove_executor_exit(job_id: str) -> bool:
    """Prove the recorded executor group exited; False when unprovable.

    The receipt is cleared only after the group is gone or a clean withdrawal
    is observed; a stale receipt with a live group keeps the evidence.
    """
    try:
        envelope, _legacy = _load_envelope(job_id)
    except (ValidationError, json.JSONDecodeError, sqlite3.Error):
        # A malformed DB envelope must never hide the on-disk receipt
        # evidence: fall through to the receipt-only fallback below.
        envelope = None
    receipt_path = _artifact(job_id, 'executor-worker.json')
    proof = envelope.executor if envelope is not None else None
    if proof is None:
        # No persisted record: fall back to the receipt on disk. Only the
        # job-bound token can identify it as ours; without it, leftovers
        # quarantine instead of being guessed away.
        try:
            raw = receipt_path.read_bytes()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        try:
            proof = ace_music_runtime.parse_executor_receipt(raw, job_id, None)
        except AceMusicError:
            return False
    deadline = time.monotonic() + _EXECUTOR_PROOF_TIMEOUT_SECONDS
    while True:
        if not _pid_alive(proof.pid) and _process_group_exited(proof.pgid):
            try:
                receipt_path.unlink(missing_ok=True)
            except OSError:
                pass
            if envelope is not None and envelope.executor is not None:
                envelope.executor = None
                db.get_db().execute(
                    'UPDATE ace_music_jobs SET worker_json=? WHERE id=?',
                    (envelope.model_dump_json(), job_id),
                )
                db.get_db().commit()
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.2)


async def _verify_stop_port_owner(
    service_proc: asyncio.subprocess.Process | None,
    port: int,
) -> bool:
    """Whether the sole TCP listener on the private port is provably ours.

    The pinned stop command may only target a port whose listener is the
    owned service child of the owned supervisor. A foreign listener, an
    unreadable port table, a dead service or a missing tool all fail closed
    to the verified kill fallback instead of sending the stop command.
    """
    if sys.platform == 'win32' or service_proc is None:
        return False
    lsof = shutil.which('lsof')
    if lsof is None:
        return False
    try:
        result = await run_owned_command(
            [lsof, '-nP', f'-iTCP:{port}', '-sTCP:LISTEN', '-t'],
            timeout=10.0, max_bytes=4096,
        )
    except (OSError, TimeoutError, WorkerOutputError):
        return False
    if result.returncode != 0:
        return False
    lines = [line for line in result.stdout.decode('utf-8', 'replace').split() if line.isdigit()]
    if len(lines) != 1:
        return False
    owned = _single_child_pid(service_proc.pid)
    return owned is not None and owned == int(lines[0]) and _pid_alive(owned)


async def _stop_service_verified(
    job_id: str,
    paths: ace_music_runtime.AceMusicRuntimePaths,
    service_proc: asyncio.subprocess.Process | None,
    env: dict[str, str],
    service_log_task: asyncio.Task[None] | None = None,
    *,
    announced_port: int | None = None,
) -> None:
    """Stop the private service with the pinned command; fall back to verified kill.

    The stop command never autostarts and targets only this job's private
    host via ACEMUSIC_HOST. F05: before it is sent, the port ownership is
    verified — the sole TCP listener on the announced port must be the owned
    service child of the owned supervisor — so a foreign listener can never
    receive the stop command. After the command returns, the owned wrapper
    and its group are verified separately, and the nested executor group
    proof must hold before ownership records are cleared.
    """
    envelope, _legacy = _load_envelope(job_id)
    stopped = False
    if (envelope is not None and envelope.service is not None and service_proc is not None
            and announced_port is not None
            and await _verify_stop_port_owner(service_proc, announced_port)):
        try:
            result = await run_owned_command(
                ace_music_runtime.build_stop_command(paths),
                timeout=_STOP_COMMAND_TIMEOUT_SECONDS,
                max_bytes=ace_music_runtime.JSON_MAX_BYTES,
                env=env,
            )
            stopped = result.returncode == 0
        except (OSError, TimeoutError, WorkerOutputError):
            stopped = False
        if stopped:
            try:
                await asyncio.wait_for(service_proc.wait(), timeout=10.0)
            except (TimeoutError, OSError):
                stopped = False
    if not stopped:
        # Verified owned-process termination fallback.
        await _reap_owned(service_proc, job_id, 'service', service_log_task)
        if job_id in _unverified:
            raise AceMusicError('ace_music_worker_unverified', 503)
    if not await _prove_executor_exit(job_id):
        _quarantine(job_id)
        raise AceMusicError('ace_music_worker_unverified', 503)
    _store_identity(job_id, 'service', None)


async def _cleanup_unproven(
    job_id: str,
    service_proc: asyncio.subprocess.Process | None,
    client_proc: asyncio.subprocess.Process | None,
    service_log_task: asyncio.Task[None] | None = None,
    client_log_task: asyncio.Task[None] | None = None,
) -> None:
    """Prove every still-owned worker exited inside the GPU lease.

    Anything unprovable stays quarantined with its evidence; no live worker
    is left running behind an "unverified" marker.
    """
    for proc, role, drain in (
        (client_proc, 'client', client_log_task),
        (service_proc, 'service', service_log_task),
    ):
        if proc is not None:
            try:
                await _reap_owned(proc, job_id, role, drain)
            except Exception:
                # One worker's cleanup failure must never skip the others;
                # every owned worker is attempted and its evidence retained.
                logger.exception('ACE Music job %s cleanup of owned %s raised', job_id, role)
    # The executor watchdog terminates the nested group shortly after the
    # service dies; give that proof a bounded window before quarantining.
    if await _prove_executor_exit(job_id):
        return
    # Unresolved executor ownership is durable evidence whether or not a
    # receipt file survived: quarantine instead of guessing it away.
    _quarantine(job_id)
    logger.warning('ACE Music job %s retained unproven executor ownership', job_id)


_PS_PROBE_TIMEOUT_SECONDS = 15.0
_PROBE_INTERVAL_SECONDS = 0.5


async def _probe_service(
    paths: ace_music_runtime.AceMusicRuntimePaths,
    command_env: dict[str, str],
    announced: AceMusicServiceAnnouncement,
) -> Literal['ready', 'warming']:
    """Run one bounded, owned ``ps`` probe against the verified announced host."""
    result = await run_owned_command(
        [str(paths.binary), 'ps', '--json', '--quiet'],
        timeout=_PS_PROBE_TIMEOUT_SECONDS,
        max_bytes=ace_music_runtime.JSON_MAX_BYTES,
        env=command_env,
    )
    if result.returncode != 0:
        raise AceMusicError('ace_music_start_failed', 502)
    status = ace_music_runtime.parse_upstream_status(result.stdout)
    return ace_music_runtime.classify_readiness(status, announced)


async def _wait_for_ready(
    job: AceMusicJob,
    paths: ace_music_runtime.AceMusicRuntimePaths,
    scratch: ace_music_runtime.AceMusicJobScratch,
    service_proc: asyncio.subprocess.Process,
    env: dict[str, str],
) -> AceMusicServiceAnnouncement:
    """Wait for the private port-0 announcement and a verified ready state.

    The announcement must be a bounded regular non-symlink file under the
    job's private config directory, and its pid must match the native service
    child of the owned supervisor; a valid-looking file alone is never enough.
    Bounded ``ps`` probes then wait out legitimate warming and fail on failed
    readiness, invalid ownership, a dead service, or the startup deadline.
    Every wait is cancellation-safe.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ace_music_runtime.STARTUP_TIMEOUT_SECONDS
    announced: AceMusicServiceAnnouncement | None = None
    while True:
        if _cancel_intent(job.id):
            raise AceMusicError('ace_music_cancelled', 409)
        # Typed state machine: exited and deadline failures raise; without a
        # verified announcement the stage stays 'awaiting_announcement' and
        # no probe result may advance it (announcement-before-listener).
        stage = ace_music_runtime.startup_stage(
            service_exited=service_proc.returncode is not None,
            deadline_passed=loop.time() >= deadline,
            announced=announced)
        if stage == 'awaiting_announcement':
            candidate = ace_music_runtime.read_service_announcement(scratch.config_dir)
            if candidate is None:
                await asyncio.sleep(0.2)
                continue
            service_pid = _single_child_pid(service_proc.pid)
            if service_pid is None or candidate.pid != service_pid:
                # The announcement does not belong to the owned supervisor.
                raise AceMusicError('ace_music_worker_unverified', 503)
            announced = candidate
            continue
        if announced is None:
            # Unreachable while the state machine holds; fail closed.
            raise AceMusicError('ace_music_worker_unverified', 503)
        command_env = ace_music_runtime.build_command_env(env, announced.url)
        try:
            classification = await _probe_service(paths, command_env, announced)
        except AceMusicError:
            raise
        except (OSError, TimeoutError, WorkerOutputError):
            # A probe that cannot reach the service is not an answer; the
            # deadline and liveness checks bound the wait.
            if service_proc.returncode is not None:
                raise AceMusicError('ace_music_start_failed', 502)
            await asyncio.sleep(_PROBE_INTERVAL_SECONDS)
            continue
        stage = ace_music_runtime.startup_stage(
            service_exited=service_proc.returncode is not None,
            deadline_passed=loop.time() >= deadline,
            announced=announced,
            classification=classification)
        if stage == 'ready':
            job.runtime_settings = ace_music_runtime.validated_runtime_settings()
            _store(job)
            return announced
        await asyncio.sleep(_PROBE_INTERVAL_SECONDS)





def _insert_track(job: AceMusicJob, output: Path, sha256: str, duration_s: float, title: str) -> int:
    """Insert the generated audio into the track library and attach it to the job.

    The attachment runs inside ``db.insert_track``'s transaction and fails
    unless the job has no track yet, so a job can never own two tracks.
    """
    params: JsonObject = {
        'prompt': job.request.prompt,
        'seed': job.effective_seed,
        'duration_seconds': duration_s,
        'source': 'ace_music',
        'origin': 'generated',
        'model_revision': ace_music_runtime.ACE_MUSIC_MODEL_REVISION,
        'source_commit': ace_music_runtime.ACE_MUSIC_SOURCE_COMMIT,
        'sha256': sha256,
        'runtime_backend': ace_music_runtime.RUNTIME_BACKEND,
        'runtime_lm_backend': ace_music_runtime.RUNTIME_LM_BACKEND,
        'runtime_bits': ace_music_runtime.RUNTIME_BITS,
    }
    return db.insert_track(
        model='ace_music',
        title=job.request.title or title or 'ACE Music',
        lyrics=job.request.lyrics,
        seed=job.effective_seed,
        duration_ms=duration_s * 1000,
        wall_ms=None,
        params=params,
        audio_path=output,
        abc_path=None,
        ace_music_job_id=job.id,
    )


async def cancel(identifier: str) -> AceMusicJob:
    """Request cancellation of a running or queued job, then await cleanup.

    The intent is persisted before yielding to the owned task. Repeated
    cancellation is idempotent and never interrupts in-flight cleanup. A job
    is only reported cancelled once no worker can remain; otherwise the
    current state is returned, or the job is quarantined if cleanup cannot be
    proven.
    """
    job = get(identifier)
    if job.status in ('queued', 'running'):
        connection = db.get_db()
        connection.execute(
            'UPDATE ace_music_jobs SET cancel_intent=1 WHERE id=?', (identifier,)
        )
        connection.commit()
        task = _tasks.get(identifier)
        await cancel_and_wait(task)
        _tasks.pop(identifier, None)
        job = get(identifier)
        if job.status in ('queued', 'running'):
            # The task ended without persisting a terminal state (cancelled
            # before its first step). Prove from durable evidence that no
            # worker exists before claiming cancellation.
            if await _recover_worker(identifier):
                job.status = 'cancelled'
                job.error_code = None
                _store(job)
            else:
                _quarantine(identifier)
                raise AceMusicError('ace_music_worker_unverified', 503)
    return get(identifier)


async def shutdown() -> None:
    """Close admissions, request cancellation, and drain every owned task.

    Cleanup errors are logged, never silently swallowed; verified recovery on
    restart handles anything retained.
    """
    global _closing
    _closing = True
    tasks = [task for task in _tasks.values() if not task.done()]
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception('ACE Music shutdown cleanup failed for an owned task')


async def _drain_receipt_files(identifier: str) -> bool:
    """Terminate and verify any worker still holding a known receipt path.

    Covers the crash window between process spawn and identity persistence:
    ``spawn_owned`` writes the receipt before the worker runs, so the receipt
    alone can prove and terminate an unrecorded worker. Returns False when a
    receipt is missing, malformed, or its worker cannot be verified.
    """
    for filename in _ROLE_RECEIPTS.values():
        path = _artifact(identifier, filename)
        if not path.exists():
            continue
        if path.is_symlink():
            return False
        try:
            await await_cleanup(drain_receipt(path))
        except (OSError, ValidationError, ValueError):
            logger.warning('ACE Music job %s receipt %s could not be drained', identifier, filename)
            return False
    return True


async def _recover_worker(identifier: str) -> bool:
    """Prove every possibly-owned worker for a job has exited.

    Returns True only when all recorded/legacy identities and any leftover
    receipts were verified terminated. Evidence is never deleted here: an
    unproven record keeps its receipts so a later recovery can still prove it.
    """
    try:
        envelope, legacy = _load_envelope(identifier)
    except (ValidationError, json.JSONDecodeError, sqlite3.Error):
        logger.warning('ACE Music job %s has malformed ownership evidence', identifier)
        # The envelope is unusable, but disk evidence still decides: the
        # executor receipt and worker receipts are checked below, and a
        # proven-empty job supersedes the malformed row instead of being
        # blocked by it.
        envelope, legacy = None, None
    identities: list[WorkerIdentity] = []
    if envelope is not None:
        for role in _OWNERSHIP_ROLES:
            identity = getattr(envelope, role)
            if identity is not None:
                identities.append(identity)
    elif legacy is not None:
        # Legacy single-identity row: the role is proven only when one of the
        # expected receipt files carries exactly this identity.
        proven = False
        for filename in _ROLE_RECEIPTS.values():
            path = _artifact(identifier, filename)
            try:
                recorded = WorkerReceipt.model_validate_json(path.read_bytes())
            except (OSError, ValidationError, ValueError):
                continue
            if recorded.pid == legacy.pid and recorded.token == legacy.token:
                if proven:
                    return False  # ambiguous: two roles claim the same identity
                identities.append(legacy)
                proven = True
        if not proven:
            logger.warning('ACE Music job %s legacy identity matches no receipt', identifier)
            return False
    for identity in identities:
        receipt = _artifact(identifier, os.path.basename(identity.receipt))
        if identity.receipt != str(receipt):
            # A vendor- or crash-modified receipt path is not authorization.
            logger.warning('ACE Music job %s identity receipt path escaped confinement', identity.pid)
            return False
        try:
            terminated = await await_cleanup(terminate_verified(identity))
        except (OSError, ValidationError, ValueError):
            logger.warning('ACE Music job %s worker %s verification raised', identifier, identity.pid)
            return False
        if not terminated:
            logger.warning('ACE Music job %s worker %s could not be verified', identifier, identity.pid)
            return False
    # Terminate verified owned clients/services FIRST: the nested executor
    # group's exit depends on the supervised service dying, so proving it
    # before termination would wait out the deadline against a live service.
    # This also covers a malformed DB envelope: the on-disk executor receipt
    # is checked as evidence even when the envelope is incomplete.
    if not await _prove_executor_exit(identifier):
        logger.warning('ACE Music job %s has unproven nested executor evidence', identifier)
        return False
    if not await _drain_receipt_files(identifier):
        return False
    # Everything proven: persist the cleared envelope, keeping no stale proof.
    _store_identity(identifier, 'service', None)
    _store_identity(identifier, 'client', None)
    _store_identity(identifier, 'control', None)
    return True


def _reconcile_publication(job: AceMusicJob, identifier: str) -> None:
    """Reconcile durable publication state for one proven job.

    Called only after worker termination is proven. Publication is
    idempotent: at most one track is ever attached, files are never
    overwritten, conflicting evidence is preserved with a stable error, and
    a deliberately deleted track of a completed job is never recreated.
    """
    row = db.get_db().execute(
        'SELECT track_id, cancel_intent FROM ace_music_jobs WHERE id=?', (identifier,)).fetchone()
    if row is None:
        return
    evidence = _load_publication(identifier)
    if job.status == 'done':
        # Completed generation; a later track deletion is not an interrupted
        # generation and must not recreate the track.
        return
    if row['track_id'] is not None:
        # A track is already attached: reconcile to done only when the
        # publication evidence confirms completed generation AND the
        # attached audio still exists with the validated checksum. Corrupted
        # or missing attached audio is never a successful publication, and
        # the track is never inserted again. An already-done job returned
        # above: a deleted track is never recreated.
        if evidence is not None and evidence.validated and job.status != 'cancelled':
            track = db.get_track(row['track_id'])
            audio = Path(track['audio_path']) if track is not None else None
            if (audio is None or audio.is_symlink() or not audio.is_file()
                    or not evidence.sha256 or _compute_sha256(audio) != evidence.sha256):
                raise AceMusicError('ace_music_save_failed', 502)
            job.status = 'done'
            job.error_code = None
            job.stage = 'finished'
            job.progress = 100
            evidence.attached_track_id = row['track_id']
            _store_publication(identifier, evidence)
            _store(job)
        return
    if evidence is None or not evidence.validated or not evidence.sha256:
        if job.status in ('queued', 'running'):
            job.status = 'interrupted'
            job.error_code = 'ace_music_interrupted'
            _store(job)
        return
    if row['cancel_intent'] == 1:
        # Cancel intent won before commit: no new track, no partial publication.
        job.status = 'cancelled'
        job.error_code = None
        _store(job)
        return
    output = _output(job)
    pending = _artifact(identifier, 'output.wav')
    source: Path | None = None
    if output.is_file():
        if _compute_sha256(output) != evidence.sha256:
            # Wrong hash or unexpected content: preserve, never overwrite.
            raise AceMusicError('ace_music_save_failed', 502)
        source = output
    elif pending.is_file():
        if _compute_sha256(pending) != evidence.sha256:
            raise AceMusicError('ace_music_save_failed', 502)
        source = pending
    else:
        # Validated evidence but no file: never regenerate automatically.
        raise AceMusicError('ace_music_save_failed', 502)
    if source != output:
        duration_s = _validate_audio(source)
        _publish_audio(source, output)
        evidence.published = True
        _store_publication(identifier, evidence)
    duration_s = _validate_audio(output)
    track_id = _insert_track(job, output, evidence.sha256, duration_s, evidence.title)
    evidence.attached_track_id = track_id
    _store_publication(identifier, evidence)
    job.status = 'done'
    job.error_code = None
    job.stage = 'finished'
    job.progress = 100
    job.actual_duration_seconds = duration_s
    _store(job)
    pending.unlink(missing_ok=True)


async def recover_job(identifier: str) -> None:
    """Targeted recovery for one job: prove workers, then reconcile publication.

    Used by retry-save so an existing job is reconciled from its durable
    evidence instead of submitting another inference job.
    """
    ensure_schema()
    row = db.get_db().execute(
        'SELECT payload_json FROM ace_music_jobs WHERE id=?', (identifier,)).fetchone()
    if row is None:
        raise AceMusicError('ace_music_job_not_found', 404)
    live = _tasks.get(identifier)
    if live is not None and not live.done():
        return
    try:
        job = AceMusicJob.model_validate_json(str(row['payload_json']))
    except ValidationError:
        # Unreadable job row: its ownership evidence still matters.
        logger.warning('ACE Music record %s is unreadable', identifier)
        _quarantine(identifier)
        return
    if not await _recover_worker(identifier):
        _quarantine(identifier)
        return
    _clear_quarantine(identifier)
    try:
        _reconcile_publication(job, identifier)
    except AceMusicError as error:
        # Recoverable publication failure: keep every file and the evidence so
        # a later retry can finish without regenerating music.
        logger.warning('ACE Music recovery for %s failed: %s', identifier, error.code)
        job.status = 'failed'
        job.error_code = error.code
        _store(job)


async def recover() -> None:
    """Verify retained workers and reconcile interrupted jobs after restart.

    Every row that could own a worker is examined, including terminal states;
    live tasks in this process are skipped. Rows whose workers cannot be
    proven stay quarantined with their evidence intact; a later successful
    recovery clears the quarantine, never a restart alone.
    """
    global _closing
    _closing = True
    try:
        ensure_schema()
        rows = db.get_db().execute('SELECT id FROM ace_music_jobs').fetchall()
        for row in rows:
            await recover_job(str(row['id']))
    finally:
        _closing = False