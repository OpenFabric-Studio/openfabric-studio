"""Durable ACE Music jobs: persistence, admission, publication, cancellation, recovery."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from pydantic import ValidationError

from . import ace_music_runtime, db
from .ace_music_contracts import (
    AceMusicError,
    AceMusicJob,
    AceMusicJobs,
    AceMusicRequest,
    AceMusicStage,
    AceMusicUpstreamResult,
)
from .contracts import JsonObject
from .track_view import track_response
from .gpu_lease import gpu_lease
from .job_lifecycle import await_cleanup
from .stems import gpu_lock
from .video_process import WorkerIdentity, spawn_owned
from .module_catalog import available_bytes

logger = logging.getLogger(__name__)

_tasks: dict[str, asyncio.Task[None]] = {}
_unverified: set[str] = set()
_closing = False
_MAX_AUDIO_BYTES = 600 * 1024 * 1024  # 600 MiB
_DISK_RESERVE_BYTES = 64 * 1024 ** 2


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
        'SELECT payload_json, track_id FROM ace_music_jobs WHERE id=?', (identifier,)
    ).fetchone()
    if row is None:
        raise AceMusicError('ace_music_job_not_found', 404)
    try:
        job = AceMusicJob.model_validate_json(row['payload_json'])
        if job.id != identifier:
            raise ValueError('mismatched_job_identity')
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


def work_busy() -> bool:
    ensure_schema()
    if any(not task.done() for task in _tasks.values()):
        return True
    rows = db.get_db().execute('SELECT payload_json FROM ace_music_jobs').fetchall()
    return any(
        AceMusicJob.model_validate_json(row['payload_json']).status in ('queued', 'running')
        for row in rows
    )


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


def _require_generation_space(request: AceMusicRequest) -> None:
    # Budget: two max PCM copies (600s * 48000Hz * 2ch * 4 bytes * 2) + reserve.
    duration = request.duration_seconds or 600
    required = duration * 192000 * 2 * 4 * 2 + _DISK_RESERVE_BYTES
    for path in (db.DATA_DIR / 'ace-music', db.FILES_DIR):
        _require_disk_space(path, required)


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
    _require_disk_space(output.parent, _DISK_RESERVE_BYTES)
    try:
        os.link(pending, output, follow_symlinks=False)
    except FileExistsError as error:
        raise AceMusicError('ace_music_save_failed', 502) from error
    except OSError as error:
        if error.errno == 28:  # ENOSPC
            raise AceMusicError('insufficient_disk', 503) from error
        raise


def _compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def submit(request: AceMusicRequest, *, title: str = '') -> AceMusicJob:
    """Validate, persist and schedule a new generation job."""
    ensure_schema()
    if _closing:
        raise AceMusicError('ace_music_shutting_down', 503)
    if _unverified:
        raise AceMusicError('ace_music_worker_unverified', 503)
    if work_busy():
        raise AceMusicError('ace_music_busy', 409)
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
    _schedule(job)
    return job


def _schedule(job: AceMusicJob) -> None:
    task = asyncio.create_task(_run_job(job))
    _tasks[job.id] = task


async def _run_job(job: AceMusicJob) -> None:
    """Execute one generation job under GPU lease with verified cleanup."""
    from .ace_music_runtime import (
        AceMusicJobScratch, build_run_command, build_serve_command,
        build_service_env, engine_status, resolve_paths, write_lyrics_file,
    )
    from .job_lifecycle import kill_process_tree
    from .video_process import read_owned_output

    scratch: AceMusicJobScratch | None = None
    service_proc: asyncio.subprocess.Process | None = None
    client_proc: asyncio.subprocess.Process | None = None
    service_log = None
    try:
        if _cancel_intent(job.id):
            raise AceMusicError('ace_music_cancelled', 409)
        job.status = 'running'
        job.stage = 'starting'
        _store(job)

        async with gpu_lease(gpu_lock, 'gpu_busy', 'ace_music'):
            if _unverified:
                raise AceMusicError('ace_music_worker_unverified', 503)
            paths = resolve_paths()
            if paths is None:
                raise AceMusicError('ace_music_engine_not_installed', 502)
            supported, installed, _ = engine_status()
            if not supported:
                raise AceMusicError('ace_music_runtime_unsupported', 502)
            if not installed:
                raise AceMusicError('ace_music_engine_not_installed', 502)

            scratch = AceMusicJobScratch.create()
            write_lyrics_file(scratch, job.request.lyrics)
            port = _allocate_port()
            serve_cmd = build_serve_command(paths, port, scratch)
            pending_path = _pending(job)
            if pending_path.exists() or pending_path.is_symlink():
                raise AceMusicError('ace_music_save_failed', 502)
            run_cmd = build_run_command(paths, scratch, job.request, job.effective_seed, port, pending_path)
            env = build_service_env(paths, scratch, port)

            # Start the private foreground service.
            service_log = _artifact(job.id, 'service.log', create=True).open('ab')
            service_proc = await spawn_owned(
                serve_cmd,
                receipt_path=_artifact(job.id, 'service-worker.json', create=True),
                cwd=paths.engine_root,
                env=env,
                stdout=service_log.fileno(),
                stderr=asyncio.subprocess.DEVNULL,
                on_identity=lambda identity: _store_identity(job.id, 'service', identity),
            )
            await _wait_for_service(service_proc, port)

            if _cancel_intent(job.id):
                raise AceMusicError('ace_music_cancelled', 409)

            # Run the generation client against the private service.
            job.stage = 'generating'
            _store(job)
            client_proc = await spawn_owned(
                run_cmd,
                receipt_path=_artifact(job.id, 'client-worker.json', create=True),
                cwd=paths.engine_root,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                on_identity=lambda identity: _store_identity(job.id, 'client', identity),
            )
            try:
                async with asyncio.timeout(ace_music_runtime.GENERATION_DEADLINE_SECONDS):
                    while client_proc.returncode is None:
                        if _cancel_intent(job.id):
                            raise AceMusicError('ace_music_cancelled', 409)
                        await asyncio.sleep(1)
                    result_json = await read_owned_output(client_proc, max_bytes=ace_music_runtime.JSON_MAX_BYTES,
                        timeout=ace_music_runtime.GENERATION_DEADLINE_SECONDS)
            except AceMusicError:
                raise
            finally:
                try:
                    await await_cleanup(kill_process_tree(client_proc))
                except (OSError, TimeoutError):
                    _unverified.add(job.id)
                    raise AceMusicError('ace_music_worker_unverified', 503)
                _store_identity(job.id, 'client', None)

            if client_proc.returncode != 0:
                raise AceMusicError('ace_music_generation_failed', 502)

            result = ace_music_runtime.parse_upstream_result(result_json, pending_path, job.effective_seed)

            # Stop the private service.
            job.stage = 'stopping'
            _store(job)
            await _stop_service(job.id, service_proc)
            service_proc = None

            # Validate and publish.
            job.stage = 'validating'
            _store(job)
            duration_s = _validate_audio(pending_path)
            if abs(duration_s - result.seconds) > 0.25:
                raise AceMusicError('ace_music_invalid_result', 502)

            job.stage = 'publishing'
            _store(job)
            sha256 = _compute_sha256(pending_path)
            output = _output(job)
            _publish_audio(pending_path, output)
            track_id = _insert_track(job, output, sha256, duration_s, result)
            saved = db.get_track(track_id)
            if saved is None:
                raise AceMusicError('ace_music_save_failed', 502)
            job.track = track_response(saved)
            job.status = 'done'
            job.stage = 'finished'
            job.progress = 100
            job.actual_duration_seconds = duration_s
            _store(job, sha256=sha256)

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
        # Any process still alive at this boundary is unproven cleanup.
        for proc in (service_proc, client_proc):
            if proc is not None and proc.returncode is None:
                _unverified.add(job.id)
        if service_log is not None:
            service_log.close()
        if scratch is not None:
            scratch.cleanup()
        _tasks.pop(job.id, None)


def _cancel_intent(identifier: str) -> bool:
    row = db.get_db().execute('SELECT cancel_intent FROM ace_music_jobs WHERE id=?', (identifier,)).fetchone()
    return row is not None and int(row['cancel_intent']) == 1


def _store_identity(identifier: str, role: str, identity: WorkerIdentity | None) -> None:
    """Persist ownership proof so recovery can verify termination."""
    payload = identity.model_dump_json() if identity is not None else None
    db.get_db().execute('UPDATE ace_music_jobs SET worker_json=? WHERE id=?', (payload, identifier))
    db.get_db().commit()


def _allocate_port() -> int:
    """Allocate a private loopback port in the range 23765-23784."""
    import socket
    for port in range(23765, 23785):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(('127.0.0.1', port))
                return port
            except OSError:
                continue
    raise AceMusicError('ace_music_start_failed', 502)


async def _wait_for_service(proc: asyncio.subprocess.Process, port: int) -> None:
    """Wait until the private service listens on its allocated port."""
    import socket
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ace_music_runtime.STARTUP_TIMEOUT_SECONDS
    while loop.time() < deadline:
        if proc.returncode is not None:
            raise AceMusicError('ace_music_start_failed', 502)
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=1):
                await asyncio.sleep(1)
                return
        except (OSError, ConnectionRefusedError):
            await asyncio.sleep(1)
    raise AceMusicError('ace_music_start_timeout', 502)


async def _stop_service(identifier: str, proc: asyncio.subprocess.Process) -> None:
    """Terminate the private service and verify cleanup."""
    from .job_lifecycle import kill_process_tree
    proc.terminate()
    try:
        async with asyncio.timeout(ace_music_runtime.GRACEFUL_SHUTDOWN_SECONDS):
            while proc.returncode is None:
                await asyncio.sleep(0.5)
    except asyncio.TimeoutError:
        pass
    try:
        await await_cleanup(kill_process_tree(proc))
    except (OSError, TimeoutError):
        _unverified.add(identifier)
        raise AceMusicError('ace_music_worker_unverified', 503)
    _store_identity(identifier, 'service', None)


def _insert_track(job: AceMusicJob, output: Path, sha256: str, duration_s: float, result: AceMusicUpstreamResult) -> int:
    """Insert the generated audio into the track library and attach it to the job."""
    params: JsonObject = {
        'prompt': job.request.prompt,
        'seed': job.effective_seed,
        'duration_seconds': duration_s,
        'source': 'ace_music',
        'model_revision': ace_music_runtime.ACE_MUSIC_MODEL_REVISION,
        'source_commit': ace_music_runtime.ACE_MUSIC_SOURCE_COMMIT,
        'sha256': sha256,
        'runtime_backend': ace_music_runtime.RUNTIME_BACKEND,
        'runtime_lm_backend': ace_music_runtime.RUNTIME_LM_BACKEND,
        'runtime_bits': ace_music_runtime.RUNTIME_BITS,
    }
    return db.insert_track(
        model='ace_music',
        title=job.request.title or result.title or 'ACE Music',
        lyrics=job.request.lyrics,
        seed=job.effective_seed,
        duration_ms=duration_s * 1000,
        wall_ms=None,
        params=params,
        audio_path=output,
        abc_path=None,
        ace_music_job_id=job.id,
    )


def cancel(identifier: str) -> AceMusicJob:
    """Request cancellation of a running or queued job."""
    job = get(identifier)
    if job.status not in ('queued', 'running'):
        return job
    connection = db.get_db()
    connection.execute(
        'UPDATE ace_music_jobs SET cancel_intent=1 WHERE id=?', (identifier,)
    )
    connection.commit()
    # The running task will check cancel_intent and stop.
    return get(identifier)


async def shutdown() -> None:
    """Close admissions, cancel running jobs, and drain verified cleanup."""
    global _closing
    _closing = True
    tasks = [task for task in _tasks.values() if not task.done()]
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await asyncio.shield(task)
        except (asyncio.CancelledError, Exception):  # cleanup ran in the task's finally
            pass


def recover() -> None:
    """Recover interrupted jobs after restart; quarantine unproven workers."""
    ensure_schema()
    rows = db.get_db().execute('SELECT id, payload_json, worker_json FROM ace_music_jobs').fetchall()
    for row in rows:
        try:
            job = AceMusicJob.model_validate_json(row['payload_json'])
        except ValidationError:
            logger.warning('ACE Music record %s is unreadable and was skipped', row['id'])
            continue
        if job.status in ('queued', 'running'):
            job.status = 'interrupted'
            job.error_code = 'ace_music_interrupted'
            _store(job)
            # A stored identity means a worker may have survived the crash.
            if row['worker_json']:
                _unverified.add(job.id)