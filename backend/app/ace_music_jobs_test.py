"""Tests for the ACE Music jobs module."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import app.module_catalog as catalog_module
from app.ace_music_contracts import AceMusicError, AceMusicJob, AceMusicRequest
from app.ace_music_jobs import (
    _compute_sha256,
    _validate_audio,
    migrate,
)
from app.loop_isolation import scoped_admission_lock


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

    def test_malformed_envelope_checks_disk_executor_evidence(self) -> None:
        # R04: an incomplete DB envelope must never skip the nested executor
        # check; live executor evidence on disk keeps the job quarantined.
        import app.ace_music_jobs as jobs_module
        from app.ace_music_runtime import AceMusicExecutorProof
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job, worker_json='{"version": 2, "service": {"pid": 1, "token": "nope", "receipt": "x"}}')
        identity, pid = self._spawn_sleeper(job.id)
        (_artifact(job.id, 'executor-worker.json')).write_text(AceMusicExecutorProof(
            pid=pid, pgid=pid, supervisor_pid=identity.pid,
            token=job.id).model_dump_json())
        asyncio.run(recover())
        self.assertIn(job.id, jobs_module._unverified)
        self.assertTrue(self._process_alive(pid))

    def test_malformed_envelope_without_evidence_supersedes(self) -> None:
        # No receipts anywhere: nothing owned can remain, so the malformed
        # row is superseded by a clean envelope and recovery completes.
        import app.ace_music_jobs as jobs_module
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job, worker_json='{"version": 2, "service": {"pid": 1, "token": "nope", "receipt": "x"}}')
        asyncio.run(recover())
        self.assertNotIn(job.id, jobs_module._unverified)

    def test_recovery_drains_service_before_executor_proof(self) -> None:
        # R04: recovery must terminate verified owned clients/services BEFORE
        # proving the nested executor group exited: the executor's exit
        # depends on the supervised service dying. Proving the executor first
        # waits out the deadline against a live service and quarantines a
        # recoverable job.
        import subprocess as _subprocess

        job = _new_job()
        job.id = _unique_job_id()
        identity, service_pid = self._spawn_sleeper(job.id)
        receipt = _artifact(job.id, 'executor-worker.json')
        # The watcher exits when the supervised service dies, mirroring the
        # parent-watcher relationship. It is double-forked so its exit is
        # reaped by init and process accounting stays valid.
        watcher_code = (
            'import os, sys, time, json\n'
            'if os.fork() == 0:\n'
            '    os.setsid()\n'
            '    me = os.getpid()\n'
            '    proof = {"pid": me, "pgid": me, "supervisor_pid": SVC, "token": TOK}\n'
            '    with open(RECEIPT, "w") as fh:\n'
            '        fh.write(json.dumps(proof))\n'
            '    while True:\n'
            '        try:\n'
            '            os.kill(SVC, 0)\n'
            '        except ProcessLookupError:\n'
            '            os._exit(0)\n'
            '        time.sleep(0.05)\n'
            'os._exit(0)\n'
        ).replace('SVC', str(service_pid)).replace('TOK', repr(job.id)).replace('RECEIPT', repr(str(receipt)))
        watcher = _subprocess.Popen([sys.executable, '-c', watcher_code], start_new_session=True)
        deadline = time.monotonic() + 10
        while not receipt.is_file() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(receipt.is_file(), 'watcher never wrote its receipt')
        watcher_pid = json.loads(receipt.read_text())['pid']
        try:
            envelope = AceMusicWorkerEnvelope(service=identity)
            _insert_job(job, worker_json=envelope.model_dump_json())
            asyncio.run(recover())
            self.assertFalse(self._process_alive(service_pid))
            self.assertFalse(self._process_alive(watcher_pid))
            self.assertNotIn(job.id, jobs_module._unverified)
            self.assertFalse(receipt.exists())
        finally:
            try:
                os.kill(watcher_pid, 9)
            except ProcessLookupError:
                pass
            watcher.wait(timeout=10)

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

class ReadinessAdmissionTest(unittest.TestCase):
    """F03: admission and execution use the authoritative typed readiness.

    The real readiness evaluator runs against a fully built verified
    fixture; only the process-spawn boundary is mocked so tests can prove
    no subprocess starts when validation fails.
    """

    def setUp(self) -> None:
        if sys.platform != 'darwin' or platform.machine() != 'arm64':
            self.skipTest('ACE Music admission requires the Apple Silicon platform check')
        db.get_db()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()
        import app.ace_music_jobs as jobs_module
        jobs_module._unverified.clear()
        jobs_module._closing = False
        # Event-loop isolation: this test's loops get a fresh admission lock
        # instance; the production lock object is restored afterwards.
        self._lock_stack = contextlib.ExitStack()
        self.addCleanup(self._lock_stack.close)
        self._lock_stack.enter_context(scoped_admission_lock())
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        from app.module_ace_music_test import build_ready_engine
        self.fixture = build_ready_engine(self.root)
        self.addCleanup(self._tmp.cleanup)
        import app.config as config_module
        import app.module_ace_music as ace_music_module
        for patcher in (
            patch.object(config_module, 'ACE_MUSIC_DIR', self.fixture.engine),
            patch.dict(os.environ, {'OPENFABRIC_MODULE_ROOT': str(self.root)}),
            patch.object(ace_music_module, 'SOURCE_COMMIT', self.fixture.commit),
            patch('app.music_terms.require', return_value=None),
            patch('app.resource_admission.require_setup_idle', return_value=None),
            patch('app.music_queue_ownership.require_access', return_value=None),
            patch('app.work_busy.other_work_busy', new=AsyncMock(return_value=False)),
        ):
            patcher.start()  # type: ignore[attr-defined]
            self.addCleanup(patcher.stop)  # type: ignore[attr-defined]

    def _paths(self) -> AceMusicRuntimePaths:
        from app.ace_music_runtime import AceMusicRuntimePaths
        return AceMusicRuntimePaths(
            engine_root=self.fixture.engine,
            binary=self.fixture.binary,
            python=self.fixture.engine / '.venv' / 'bin' / 'python',
            models_dir=self.fixture.engine / 'models',
            target_release=self.fixture.engine / 'target' / 'release',
        )

    def _submit_expect(self, code: str) -> None:
        from app.ace_music_jobs import submit
        with self.assertRaises(AceMusicError) as ctx:
            asyncio.run(submit(AceMusicRequest(engine='ace_music', prompt='readiness')))
        self.assertEqual(ctx.exception.code, code)

    def _run_job_expect(self, code: str) -> None:
        from app.ace_music_jobs import _run_job
        import app.ace_music_jobs as jobs_module
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        spawn = MagicMock()
        with patch('app.ace_music_runtime.resolve_paths', return_value=self._paths()), \
                patch.object(jobs_module, 'spawn_owned', spawn):
            asyncio.run(_run_job(job))
        spawn.assert_not_called()
        self.assertEqual(job.status, 'failed')
        self.assertEqual(job.error_code, code)

    def test_submit_with_missing_weights_is_rejected(self) -> None:
        shutil.rmtree(self.fixture.engine / 'models')
        self._submit_expect('ace_music_models_unverified')

    def test_submit_without_receipt_is_rejected(self) -> None:
        import app.module_ace_music as ace_music_module
        ace_music_module.receipt_path(self.fixture.engine).unlink()
        self._submit_expect('ace_music_engine_not_installed')

    def test_run_job_without_receipt_launches_no_subprocess(self) -> None:
        import app.module_ace_music as ace_music_module
        ace_music_module.receipt_path(self.fixture.engine).unlink()
        self._run_job_expect('ace_music_engine_not_installed')

    def test_run_job_with_replaced_binary_launches_no_subprocess(self) -> None:
        self.fixture.binary.write_bytes(b'#!/bin/sh\nexit 0\n# replaced\n')
        self._run_job_expect('ace_music_binary_unverified')

    def test_readiness_change_between_submit_and_execution_blocks_launch(self) -> None:
        # The job is recorded while everything verifies (as a successful
        # submission would leave it); the binary is replaced afterwards, the
        # exact late change between submission and execution that the strict
        # pre-launch recheck must catch before any process starts.
        import app.module_ace_music as ace_music_module
        from app.ace_music_jobs import _run_job
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        readiness = ace_music_module.evaluate_readiness(
            catalog_module.configured_environment(), strict=True)
        self.assertTrue(readiness.generation_permitted, 'fixture must start fully verified')
        self.fixture.binary.write_bytes(b'#!/bin/sh\nexit 0\n# replaced\n')
        spawn = MagicMock()
        with patch('app.ace_music_runtime.resolve_paths', return_value=self._paths()), \
                patch.object(jobs_module, 'spawn_owned', spawn):
            asyncio.run(_run_job(job))
        spawn.assert_not_called()
        self.assertEqual(job.status, 'failed')
        self.assertEqual(job.error_code, 'ace_music_binary_unverified')


_LISTENER_SOURCE = (
    'import socket, time\n'
    's = socket.socket()\n'
    's.bind(("127.0.0.1", 0))\n'
    's.listen(1)\n'
    'print(s.getsockname()[1], flush=True)\n'
    'time.sleep(30)\n'
)


class ProcessCleanupTest(unittest.IsolatedAsyncioTestCase):
    """F05: typed reap results, identity safety, quarantine without receipts,
    and port-ownership verification before the pinned stop command.

    Critical scenarios run real subprocesses; only the failure injection
    (killpg error) and the command spy are mocked.
    """

    def setUp(self) -> None:
        if sys.platform == 'win32':
            self.skipTest('POSIX process groups and pgrep/lsof unavailable')
        db.get_db()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def tearDown(self) -> None:
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()

    def _new_job_id(self) -> str:
        job = _new_job()
        job.id = _unique_job_id()
        _insert_job(job)
        return job.id

    async def _kill_group(self, proc: asyncio.subprocess.Process) -> None:
        """Kill a start_new_session process group; a lone kill leaves the
        listening child holding the stdout pipe and stalls the wait."""
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            if proc.returncode is None:
                proc.kill()
        await proc.wait()

    async def _spawn_supervisor(self) -> tuple[asyncio.subprocess.Process, int, int]:
        """Spawn a supervisor with one listening child; return (proc, child_pid, port)."""
        listener = self.root / 'listener.py'
        listener.write_text(_LISTENER_SOURCE)
        supervisor = self.root / 'supervisor.py'
        supervisor.write_text(
            'import subprocess, sys, time\n'
            f'child = subprocess.Popen([sys.executable, "{listener}"])\n'
            'print(child.pid, flush=True)\n'
            'time.sleep(30)\n')
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(supervisor),
            stdout=asyncio.subprocess.PIPE, start_new_session=True)
        async def read_int() -> int:
            line = await asyncio.wait_for(proc.stdout.readline(), timeout=15)
            return int(line.strip())
        child_pid = await read_int()
        port = await read_int()
        return proc, child_pid, port

    async def test_reap_failure_keeps_identity_and_quarantines(self) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, '-c', 'import time; time.sleep(30)',
            stdout=asyncio.subprocess.DEVNULL, start_new_session=True)
        try:
            job_id = self._new_job_id()
            _store_identity = jobs_module._store_identity
            _store_identity(job_id, 'client', _identity(proc.pid, 'a' * 32, str(self.root / 'r.json')))
            with patch.object(jobs_module.os, 'killpg', side_effect=OSError('injected')):
                result = await jobs_module._reap_owned(proc, job_id, 'client')
            self.assertEqual(result, 'quarantined')
            self.assertIn(job_id, jobs_module._unverified)
            envelope, _legacy = jobs_module._load_envelope(job_id)
            self.assertIsNotNone(envelope)
            self.assertIsNotNone(envelope.client, 'failed cleanup must never release identity')
            row = db.get_db().execute(
                'SELECT quarantined FROM ace_music_jobs WHERE id=?', (job_id,)).fetchone()
            self.assertEqual(int(row['quarantined']), 1)
        finally:
            proc.kill()
            await proc.wait()

    async def test_cleanup_unproven_quarantines_executor_without_receipt(self) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, '-c', 'import time; time.sleep(30)',
            stdout=asyncio.subprocess.DEVNULL, start_new_session=True)
        try:
            job_id = self._new_job_id()
            proof = jobs_module.ace_music_runtime.AceMusicExecutorProof(
                pid=proc.pid, pgid=proc.pid, supervisor_pid=proc.pid, token='b' * 32)
            _store_identity = jobs_module._store_identity
            _store_identity(job_id, 'service', _identity(proc.pid, 'b' * 32, str(self.root / 's.json')))
            envelope, _legacy = jobs_module._load_envelope(job_id)
            envelope.executor = proof
            db.get_db().execute('UPDATE ace_music_jobs SET worker_json=? WHERE id=?',
                                (envelope.model_dump_json(), job_id))
            db.get_db().commit()
            self.assertFalse(jobs_module._artifact(job_id, 'executor-worker.json').exists())
            # No process objects are passed: the executor identity exists only
            # as the durable envelope record, and the process it names is
            # still alive, so the exit proof cannot succeed.
            with patch.object(jobs_module, '_EXECUTOR_PROOF_TIMEOUT_SECONDS', 0.5):
                await jobs_module._cleanup_unproven(job_id, None, None)
            row = db.get_db().execute(
                'SELECT quarantined FROM ace_music_jobs WHERE id=?', (job_id,)).fetchone()
            self.assertEqual(int(row['quarantined']), 1,
                             'unproven executor identity must quarantine even without a receipt')
        finally:
            proc.kill()
            await proc.wait()

    async def test_verify_stop_port_owner_accepts_only_owned_listener(self) -> None:
        proc, child_pid, port = await self._spawn_supervisor()
        try:
            self.assertTrue(await jobs_module._verify_stop_port_owner(proc, port))
            self.assertFalse(await jobs_module._verify_stop_port_owner(proc, port + 1))
        finally:
            await self._kill_group(proc)

    async def test_stop_command_never_targets_foreign_port_owner(self) -> None:
        proc, child_pid, port = await self._spawn_supervisor()
        foreign = await asyncio.create_subprocess_exec(
            sys.executable, str(self.root / 'listener.py'),
            stdout=asyncio.subprocess.PIPE, start_new_session=True)
        try:
            line = await asyncio.wait_for(foreign.stdout.readline(), timeout=15)
            foreign_port = int(line.strip())
            job_id = self._new_job_id()
            jobs_module._store_identity(job_id, 'service',
                                        _identity(proc.pid, 'c' * 32, str(self.root / 'v.json')))
            from app.ace_music_runtime import AceMusicRuntimePaths
            paths = AceMusicRuntimePaths(
                engine_root=self.root, binary=self.root / 'bin',
                python=self.root / 'python', models_dir=self.root / 'models',
                target_release=self.root / 'release')
            real = jobs_module.run_owned_command
            argvs: list[list[str]] = []
            async def spy(argv, **kwargs):
                argvs.append(list(argv))
                return await real(argv, **kwargs)
            # The announced port belongs to the foreign process: the stop
            # command must be skipped and the verified kill fallback used.
            with patch.object(jobs_module, 'run_owned_command', spy):
                await jobs_module._stop_service_verified(
                    job_id, paths, proc, {}, None, announced_port=foreign_port)
            self.assertFalse([a for a in argvs if 'service' in a],
                             'a foreign port listener must never receive the stop command')
            self.assertIsNotNone(proc.returncode, 'fallback verified kill must run')
            jobs_module._clear_quarantine(job_id)
        finally:
            for p in (proc, foreign):
                if p.returncode is None:
                    await self._kill_group(p)
