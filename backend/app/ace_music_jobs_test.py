"""Tests for the ACE Music jobs module."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from app.ace_music_contracts import AceMusicError, AceMusicJob, AceMusicRequest
from app.ace_music_jobs import (
    _compute_sha256,
    _validate_audio,
    migrate,
)


class MigrateTest(unittest.TestCase):
    def test_creates_table(self) -> None:
        connection = sqlite3.connect(':memory:')
        connection.row_factory = sqlite3.Row
        connection.execute('''CREATE TABLE tracks (id INTEGER PRIMARY KEY, model TEXT)''')
        migrate(connection)
        # Verify table exists.
        cursor = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='ace_music_jobs'"
        )
        self.assertIsNotNone(cursor.fetchone())
        # Verify columns.
        cursor = connection.execute('PRAGMA table_info(ace_music_jobs)')
        columns = {row[1] for row in cursor.fetchall()}
        self.assertIn('id', columns)
        self.assertIn('payload_json', columns)
        self.assertIn('track_id', columns)
        self.assertIn('worker_json', columns)
        self.assertIn('output_sha256', columns)
        self.assertIn('cancel_intent', columns)
        self.assertIn('created_at', columns)
        connection.close()

    def test_idempotent(self) -> None:
        connection = sqlite3.connect(':memory:')
        connection.row_factory = sqlite3.Row
        connection.execute('''CREATE TABLE tracks (id INTEGER PRIMARY KEY, model TEXT)''')
        migrate(connection)
        migrate(connection)  # Should not raise.
        connection.close()


class ValidateAudioTest(unittest.TestCase):
    def _make_wav(self, path: Path, duration_s: float = 1.0, rate: int = 48000,
                  channels: int = 2, subtype: str = 'PCM_16') -> None:
        import soundfile as sf
        import numpy as np
        frames = int(duration_s * rate)
        data = np.zeros((frames, channels), dtype=np.float32)
        sf.write(path, data, rate, subtype=subtype)

    def test_valid_wav(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path)
            duration = _validate_audio(path)
            self.assertAlmostEqual(duration, 1.0, places=1)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_non_wav(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            f.write(b'NOT A WAV FILE')
            path = Path(f.name)
        try:
            with self.assertRaises(AceMusicError) as ctx:
                _validate_audio(path)
            self.assertEqual(ctx.exception.code, 'ace_music_invalid_audio')
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_wrong_sample_rate(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, rate=44100)
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_mono(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, channels=1)
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_too_long(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            # Create a 601-second WAV (exceeds 600s cap).
            self._make_wav(path, duration_s=601)
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_accepts_600_seconds(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, duration_s=600)
            duration = _validate_audio(path)
            self.assertAlmostEqual(duration, 600.0, places=0)
        finally:
            path.unlink(missing_ok=True)

    def test_rejects_empty_file(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            with self.assertRaises(AceMusicError):
                _validate_audio(path)
        finally:
            path.unlink(missing_ok=True)

    def test_accepts_float_subtype(self) -> None:
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as f:
            path = Path(f.name)
        try:
            self._make_wav(path, subtype='FLOAT')
            duration = _validate_audio(path)
            self.assertAlmostEqual(duration, 1.0, places=1)
        finally:
            path.unlink(missing_ok=True)


class ComputeSha256Test(unittest.TestCase):
    def test_computes_correct_hash(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b'hello world')
            path = Path(f.name)
        try:
            result = _compute_sha256(path)
            # Known SHA-256 of "hello world"
            self.assertEqual(result, 'b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9')
        finally:
            path.unlink(missing_ok=True)

    def test_empty_file(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            path = Path(f.name)
        try:
            result = _compute_sha256(path)
            # Known SHA-256 of empty string
            self.assertEqual(result, 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855')
        finally:
            path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# T02: durable ownership envelope and verified recovery
# ---------------------------------------------------------------------------

import asyncio
import sys
import time

import app.ace_music_jobs as jobs_module
from app import db
from app.ace_music_contracts import AceMusicJob as _Job
from app.ace_music_contracts import AceMusicJobStatus, AceMusicStage
from app.ace_music_jobs import (
    _artifact,
    _store_identity,
    _store,
    recover,
    submit,
)
from app.ace_music_runtime import AceMusicWorkerEnvelope
from app.video_process import WorkerIdentity


def _new_job(status: AceMusicJobStatus = 'queued', stage: AceMusicStage = 'queued') -> _Job:
    return _Job(
        id='ab' + '0' * 30,
        status=status,
        created_at='2026-12-13T00:00:00Z',
        request=AceMusicRequest(engine='ace_music', prompt='test prompt'),
        effective_seed=42,
        stage=stage,
    )


def _unique_job_id() -> str:
    import secrets
    return secrets.token_hex(16)


def _insert_job(job: _Job, worker_json: str | None = None) -> None:
    from app.ace_music_jobs import record_job
    record_job(job)
    if worker_json is not None:
        db.get_db().execute('UPDATE ace_music_jobs SET worker_json=? WHERE id=?', (worker_json, job.id))
        db.get_db().commit()


def _identity(pid: int, token: str, receipt: str) -> WorkerIdentity:
    return WorkerIdentity(pid=pid, token=token, receipt=receipt)


class OwnershipEnvelopeTest(unittest.TestCase):
    def setUp(self) -> None:
        db.get_db()  # ensure schema in the temporary test data dir

    def test_service_and_client_records_are_independent(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)

        def current() -> AceMusicWorkerEnvelope:
            row = db.get_db().execute(
                'SELECT worker_json FROM ace_music_jobs WHERE id=?', (job.id,)).fetchone()
            return AceMusicWorkerEnvelope.model_validate_json(row['worker_json'])

        service_id = _identity(1111, 'a' * 32, str(_artifact(job.id, 'service-worker.json', create=True)))
        client_id = _identity(2222, 'b' * 32, str(_artifact(job.id, 'client-worker.json', create=True)))
        _store_identity(job.id, 'service', service_id)
        _store_identity(job.id, 'client', client_id)
        self.assertEqual(current().service, service_id)
        self.assertEqual(current().client, client_id)
        # Clearing the client preserves the service record.
        _store_identity(job.id, 'client', None)
        self.assertIsNone(current().client)
        self.assertEqual(current().service, service_id)
        # Re-storing the client works after a clear.
        _store_identity(job.id, 'client', client_id)
        self.assertEqual(current().client, client_id)
        # Clearing the service leaves the client intact.
        _store_identity(job.id, 'service', None)
        self.assertIsNone(current().service)
        self.assertEqual(current().client, client_id)

    def test_store_does_not_touch_ownership_or_cancel_intent(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        identity = _identity(1111, 'a' * 32, str(_artifact(job.id, 'service-worker.json', create=True)))
        _store_identity(job.id, 'service', identity)
        db.get_db().execute('UPDATE ace_music_jobs SET cancel_intent=1 WHERE id=?', (job.id,))
        db.get_db().commit()
        _store(job)
        row = db.get_db().execute(
            'SELECT worker_json, cancel_intent FROM ace_music_jobs WHERE id=?', (job.id,)).fetchone()
        self.assertIsNotNone(row['worker_json'])
        self.assertEqual(row['cancel_intent'], 1)

    def test_unknown_role_is_rejected(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        with self.assertRaises(ValueError):
            _store_identity(job.id, 'bogus', _identity(1, 'a' * 32, '/tmp/x'))

    def test_ownership_survives_injected_exception(self) -> None:
        class FlakyCommit:
            """Pass-through connection wrapper that fails the Nth commit."""

            def __init__(self, real: sqlite3.Connection, fail_on: int) -> None:
                self._real = real
                self._calls = 0
                self._fail_on = fail_on

            def execute(self, *args: object, **kwargs: object) -> sqlite3.Cursor:
                return self._real.execute(*args, **kwargs)  # type: ignore[arg-type]

            def commit(self) -> None:
                self._calls += 1
                if self._calls == self._fail_on:
                    raise OSError('injected')
                self._real.commit()

        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        service_id = _identity(1111, 'a' * 32, str(_artifact(job.id, 'service-worker.json', create=True)))
        _store_identity(job.id, 'service', service_id)
        client_id = _identity(2222, 'b' * 32, str(_artifact(job.id, 'client-worker.json', create=True)))
        real = db.get_db()
        with patch('app.ace_music_jobs.db.get_db', return_value=FlakyCommit(real, fail_on=1)):
            with self.assertRaises(OSError):
                _store_identity(job.id, 'client', client_id)
        # The failed write must not become durable; the previously persisted
        # service record must be untouched.
        real.rollback()
        row = real.execute('SELECT worker_json FROM ace_music_jobs WHERE id=?', (job.id,)).fetchone()
        envelope = AceMusicWorkerEnvelope.model_validate_json(row['worker_json'])
        self.assertEqual(envelope.service, service_id)
        self.assertIsNone(envelope.client)


class RecoverWorkerTest(unittest.TestCase):
    def setUp(self) -> None:
        db.get_db()
        self._loop = asyncio.new_event_loop()
        self._procs: list[asyncio.subprocess.Process] = []

    def tearDown(self) -> None:
        # Reap any fixture processes on their own loop so transports close
        # cleanly and no "Event loop is closed" noise leaks from GC.
        for proc in self._procs:
            if proc.returncode is None:
                try:
                    self._loop.run_until_complete(asyncio.wait_for(proc.wait(), 5))
                except (TimeoutError, OSError, RuntimeError):
                    pass
        self._loop.close()

    def _spawn_sleeper(self, job_id: str, role: str = 'service') -> tuple[WorkerIdentity, int]:
        """Start a real owned worker and return its identity plus pid."""
        from app.video_process import spawn_owned
        receipt = _artifact(job_id, f'{role}-worker.json', create=True)
        identities: list[WorkerIdentity] = []

        async def go() -> asyncio.subprocess.Process:
            proc = await spawn_owned(
                [sys.executable, '-c', 'import time; time.sleep(120)'],
                receipt_path=receipt,
                on_identity=lambda identity: identities.append(identity),
            )
            self._procs.append(proc)
            # The supervisor writes its receipt asynchronously; wait for the
            # durable proof before the test proceeds.
            deadline = time.monotonic() + 10
            while not receipt.is_file() and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            return proc

        self._loop.run_until_complete(go())
        self.assertEqual(len(identities), 1)
        self.assertTrue(receipt.is_file(), 'supervisor receipt was not written')
        return identities[0], identities[0].pid

    def _process_alive(self, pid: int) -> bool:
        for _ in range(50):
            try:
                os.kill(pid, 0)
                return True
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
        return True

    def test_recover_verifies_and_terminates_owned_worker(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        identity, pid = self._spawn_sleeper(job.id)
        _insert_job(job, worker_json=AceMusicWorkerEnvelope(service=identity).model_dump_json())
        self.assertTrue(self._process_alive(pid))
        asyncio.run(recover())
        self.assertFalse(self._process_alive(pid))
        self.assertNotIn(job.id, jobs_module._unverified)
        row = db.get_db().execute('SELECT payload_json FROM ace_music_jobs WHERE id=?', (job.id,)).fetchone()
        recovered = _Job.model_validate_json(row['payload_json'])
        self.assertEqual(recovered.status, 'interrupted')

    def test_recover_legacy_identity_proven_by_receipt(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        identity, pid = self._spawn_sleeper(job.id)
        # Legacy single-identity shape (pre-envelope rows).
        _insert_job(job, worker_json=identity.model_dump_json())
        asyncio.run(recover())
        self.assertFalse(self._process_alive(pid))

    def test_receipt_mismatch_does_not_signal_process(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        identity, pid = self._spawn_sleeper(job.id)
        # Tamper: the stored identity carries a different token than the worker.
        forged = _identity(identity.pid, 'f' * 32, identity.receipt)
        _insert_job(job, worker_json=AceMusicWorkerEnvelope(service=forged).model_dump_json())
        asyncio.run(recover())
        # The unrelated real process must still be alive and the job quarantined.
        self.assertTrue(self._process_alive(pid))
        import app.ace_music_jobs as jobs_module
        self.assertIn(job.id, jobs_module._unverified)
        # Clean up the fixture through its real owner.
        from app.video_process import terminate_verified
        from app.job_lifecycle import await_cleanup
        asyncio.run(await_cleanup(terminate_verified(identity)))

    def test_pid_reuse_does_not_kill_unrelated_process(self) -> None:
        import subprocess
        job = _new_job()
        job.id = _unique_job_id()
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
        try:
            forged_receipt = _artifact(job.id, 'service-worker.json', create=True)
            forged = _identity(unrelated.pid, 'e' * 32, str(forged_receipt))
            _insert_job(job, worker_json=AceMusicWorkerEnvelope(service=forged).model_dump_json())
            asyncio.run(recover())
            self.assertIsNone(unrelated.poll(), msg='unrelated process must still be running')
            import app.ace_music_jobs as jobs_module
            self.assertIn(job.id, jobs_module._unverified)
        finally:
            unrelated.kill()
            unrelated.wait(timeout=10)

    def test_missing_identity_with_valid_receipt_is_drained(self) -> None:
        # Crash window: the supervisor wrote its receipt but the DB identity was
        # never persisted. Recovery must still prove termination via the receipt.
        job = _new_job()
        job.id = _unique_job_id()
        identity, pid = self._spawn_sleeper(job.id)
        _insert_job(job, worker_json=None)
        self.assertTrue(( _artifact(job.id, 'service-worker.json')).is_file())
        asyncio.run(recover())
        self.assertFalse(self._process_alive(pid))
        self.assertNotIn(job.id, jobs_module._unverified)

    def test_terminal_row_worker_is_verified_without_status_change(self) -> None:
        job = _new_job(status='done')
        job.id = _unique_job_id()
        identity, pid = self._spawn_sleeper(job.id)
        _insert_job(job, worker_json=AceMusicWorkerEnvelope(service=identity).model_dump_json())
        asyncio.run(recover())
        self.assertFalse(self._process_alive(pid))
        row = db.get_db().execute('SELECT payload_json FROM ace_music_jobs WHERE id=?', (job.id,)).fetchone()
        recovered = _Job.model_validate_json(row['payload_json'])
        self.assertEqual(recovered.status, 'done')

    def test_malformed_envelope_fails_closed(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job, worker_json='{"version": 2, "service": {"pid": 1, "token": "nope", "receipt": "x"}}')
        asyncio.run(recover())
        import app.ace_music_jobs as jobs_module
        self.assertIn(job.id, jobs_module._unverified)

    def test_recovery_twice_is_safe(self) -> None:
        job = _new_job()
        job.id = _unique_job_id()
        identity, pid = self._spawn_sleeper(job.id)
        _insert_job(job, worker_json=AceMusicWorkerEnvelope(service=identity).model_dump_json())
        asyncio.run(recover())
        asyncio.run(recover())  # second pass must not raise or duplicate effects
        self.assertFalse(self._process_alive(pid))

    def test_recovery_closes_admissions_then_reopens(self) -> None:
        import app.ace_music_jobs as jobs_module
        observed: list[bool] = []
        original = jobs_module._recover_worker

        async def spy(identifier: str) -> bool:
            observed.append(jobs_module._closing)
            return await original(identifier)

        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        with patch.object(jobs_module, '_recover_worker', spy):
            asyncio.run(recover())
        self.assertTrue(observed)
        self.assertTrue(all(observed))
        self.assertFalse(jobs_module._closing)

    def test_submit_during_recovery_is_rejected(self) -> None:
        original = jobs_module._recover_worker

        async def spy(identifier: str) -> bool:
            with self.assertRaises(AceMusicError) as ctx:
                await submit(AceMusicRequest(engine='ace_music', prompt='too late'))
            self.assertEqual(ctx.exception.code, 'ace_music_shutting_down')
            return await original(identifier)

        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        with patch.object(jobs_module, '_recover_worker', spy):
            asyncio.run(recover())


class ScratchConfinementTest(unittest.TestCase):
    def test_scratch_is_deterministic_and_private(self) -> None:
        from app.ace_music_runtime import AceMusicJobScratch
        job_id = _unique_job_id()
        root = db.DATA_DIR / 'ace-music' / job_id / 'scratch'
        scratch = AceMusicJobScratch.create_under(root)
        self.assertEqual(scratch.root, root)
        self.assertTrue(root.is_dir())
        mode = root.stat().st_mode & 0o777
        self.assertEqual(mode, 0o700)
        # Cleanup removes only the scratch directory, not the job directory
        # where ownership receipts live.
        receipt = _artifact(job_id, 'service-worker.json')
        receipt.write_text('{"pid": 1, "token": "' + 'a' * 32 + '", "receipt": ""}')
        scratch.cleanup()
        self.assertFalse(root.exists())
        self.assertTrue(receipt.is_file())


if __name__ == '__main__':
    unittest.main()