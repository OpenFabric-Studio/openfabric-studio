"""T05 admission tests: shared resource admission and durable quarantine.

Every rejection must leave no orphan job row, every durable quarantine must
survive a simulated restart, and only verified recovery may clear it.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import patch

_T = TypeVar('_T')

import app.ace_music_jobs as jobs_module
import app.ace_music_runtime as runtime_module
from app import db
from app.ace_music_contracts import AceMusicError, AceMusicJob, AceMusicRequest
from app.ace_music_jobs import (
    _clear_quarantine,
    _quarantine,
    cancel,
    get,
    quarantine_active,
    recover,
    shutdown,
    submit,
    work_busy,
)
from app.gpu_lease import gpu_lease
from app.loop_isolation import scoped_admission_lock
from app.module_ace_music import AceMusicReadiness
from app.module_catalog import ModuleEnvironment
from app.resource_admission import ResourceBusyError, reserve_native
from app.stems import gpu_lock

import fastapi

_MiB = 1024 * 1024


def _request(duration: int = 10) -> AceMusicRequest:
    return AceMusicRequest(engine='ace_music', duration_seconds=duration, prompt='admission test')


def _record(job: AceMusicJob, *, quarantined: int = 0) -> None:
    connection = db.get_db()
    connection.execute(
        'INSERT INTO ace_music_jobs(id, payload_json, created_at, quarantined) VALUES (?, ?, ?, ?)',
        (job.id, job.model_dump_json(), time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), quarantined),
    )
    connection.commit()


class AdmissionTest(unittest.TestCase):
    def setUp(self) -> None:
        db.get_db()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()
        jobs_module._unverified.clear()
        jobs_module._closing = False
        # Event-loop isolation: this test's loops get a fresh admission lock
        # instance; the production lock object is restored afterwards.
        self._lock_stack = contextlib.ExitStack()
        self.addCleanup(self._lock_stack.close)
        self._lock_stack.enter_context(scoped_admission_lock())
        self._tmp = tempfile.TemporaryDirectory()
        # F03: submission admission now runs the authoritative typed
        # readiness evaluator against real filesystem evidence, so every
        # admission test needs a fully verified engine fixture.
        from app.module_ace_music_test import build_ready_engine
        self.fixture = build_ready_engine(Path(self._tmp.name) / 'ready')
        import app.config as config_module
        import app.module_ace_music as ace_music_module
        self._patch(
            patch.object(runtime_module, 'engine_status', return_value=(True, True, None)),
            # Terms admission has dedicated tests; these focus on resource admission.
            patch('app.music_terms.require', return_value=None),
            patch.object(jobs_module, '_schedule', lambda job: None),
            patch.object(jobs_module, 'available_bytes', lambda path: 64 * 1024 * _MiB),
            patch.object(config_module, 'ACE_MUSIC_DIR', self.fixture.engine),
            patch.dict(os.environ, {'OPENFABRIC_MODULE_ROOT': str(self.fixture.engine.parent.parent)}),
            patch.object(ace_music_module, 'SOURCE_COMMIT', self.fixture.commit),
        )

    def _patch(self, *patchers: object) -> None:
        for patcher in patchers:
            patcher.start()  # type: ignore[attr-defined]
            self.addCleanup(patcher.stop)  # type: ignore[attr-defined]

    def tearDown(self) -> None:
        jobs_module._closing = False
        jobs_module._unverified.clear()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()
        self._tmp.cleanup()

    def _run(self, coro: Coroutine[Any, Any, _T]) -> _T:
        return asyncio.run(coro)

    def _row_count(self) -> int:
        row = db.get_db().execute('SELECT COUNT(*) AS n FROM ace_music_jobs').fetchone()
        return int(row['n'])

    def _assert_rejected(self, coro: Coroutine[Any, Any, Any], code: str) -> None:
        with self.assertRaises(AceMusicError) as ctx:
            self._run(coro)
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(self._row_count(), 0, 'a rejected submit must not leave an orphan row')

    # ------------------------------------------------------------------
    # T05.1 submission admission
    # ------------------------------------------------------------------

    async def _closing_body(self) -> None:
        jobs_module._closing = True
        await submit(_request())

    def test_rejected_while_closing(self) -> None:
        self._assert_rejected(self._closing_body(), 'ace_music_shutting_down')

    async def _quarantined_body(self) -> None:
        _record(AceMusicJob(id='a' * 32, status='failed', created_at='now',
                            request=_request(), effective_seed=1, stage='finished',
                            error_code='ace_music_worker_unverified'), quarantined=1)
        await submit(_request())

    def test_rejected_while_quarantined(self) -> None:
        with self.assertRaises(AceMusicError) as ctx:
            self._run(self._quarantined_body())
        self.assertEqual(ctx.exception.code, 'ace_music_worker_unverified')
        self.assertEqual(self._row_count(), 1, 'the quarantine record itself is kept')

    async def _setup_busy_body(self) -> None:
        with patch.object(__import__('app.module_jobs', fromlist=['work_busy']),
                          'work_busy', return_value=True):
            await submit(_request())

    def test_rejected_while_module_setup_busy(self) -> None:
        with self.assertRaises(fastapi.HTTPException) as ctx:
            self._run(self._setup_busy_body())
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self._row_count(), 0)

    async def _queue_owner_active_body(self) -> None:
        from app import music_queue_ownership
        owner = music_queue_ownership.MusicQueueOwner()
        music_queue_ownership._owner = owner
        try:
            await submit(_request())
        finally:
            music_queue_ownership._owner = None

    def test_rejected_while_queue_owner_active_externally(self) -> None:
        with self.assertRaises(fastapi.HTTPException) as ctx:
            self._run(self._queue_owner_active_body())
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self._row_count(), 0)

    async def _local_music_busy_body(self) -> None:
        from app import local_music
        with patch.object(local_music, 'work_busy', return_value=True):
            await submit(_request())

    def test_rejected_while_local_music_busy(self) -> None:
        self._assert_rejected(self._local_music_busy_body(), 'ace_music_busy')

    async def _native_inflight_body(self) -> None:
        from app import resource_admission
        with patch.object(resource_admission, '_native_inflight', 1):
            await submit(_request())

    def test_rejected_while_native_work_inflight(self) -> None:
        self._assert_rejected(self._native_inflight_body(), 'ace_music_busy')

    async def _video_busy_body(self) -> None:
        from app import video_jobs
        with patch.object(video_jobs, 'work_busy', return_value=True):
            await submit(_request())

    def test_rejected_while_video_busy(self) -> None:
        self._assert_rejected(self._video_busy_body(), 'ace_music_busy')

    async def _other_work_busy_body(self) -> None:
        from app import work_busy as work_busy_module
        async def busy() -> bool:
            return True
        with patch.object(work_busy_module, 'other_work_busy', busy):
            await submit(_request())

    def test_rejected_while_other_work_busy(self) -> None:
        self._assert_rejected(self._other_work_busy_body(), 'ace_music_busy')

    async def _gpu_lock_held_body(self) -> None:
        async with gpu_lock:
            await submit(_request())

    def test_rejected_while_gpu_lock_held(self) -> None:
        self._assert_rejected(self._gpu_lock_held_body(), 'ace_music_busy')

    async def _unsupported_body(self) -> None:
        import app.module_ace_music as ace_music_module
        with patch.object(ace_music_module, 'supported', return_value=False):
            await submit(_request())

    def test_rejected_on_unsupported_platform(self) -> None:
        self._assert_rejected(self._unsupported_body(), 'ace_music_runtime_unsupported')

    async def _not_installed_body(self) -> None:
        import app.module_ace_music as ace_music_module
        ace_music_module.receipt_path(self.fixture.engine).unlink()
        await submit(_request())

    def test_rejected_when_engine_not_installed(self) -> None:
        self._assert_rejected(self._not_installed_body(), 'ace_music_engine_not_installed')

    async def _insufficient_disk_body(self) -> None:
        with patch.object(jobs_module, 'available_bytes', lambda path: 100 * _MiB):
            await submit(_request(600))

    def test_rejected_on_insufficient_disk(self) -> None:
        self._assert_rejected(self._insufficient_disk_body(), 'insufficient_disk')

    async def _disk_math_body(self) -> None:
        # Correct budget for 600 s: two 48 kHz/2ch/4-byte PCM copies (~440 MiB)
        # plus scratch allowance and reserve. The old 4x-inflated formula
        # demanded ~1.8 GiB and wrongly rejected this volume.
        with patch.object(jobs_module, 'available_bytes', lambda path: 600 * _MiB):
            job = await submit(_request(600))
        self.assertEqual(job.status, 'queued')

    def test_disk_budget_uses_actual_pcm_format(self) -> None:
        self._run(self._disk_math_body())
        self.assertEqual(self._row_count(), 1)

    async def _queue_owned_submit_body(self) -> None:
        from app import music_queue_ownership
        owner = music_queue_ownership.MusicQueueOwner()
        music_queue_ownership._owner = owner
        try:
            with owner.context():
                job = await submit(_request())
            self.assertEqual(job.status, 'queued')
            self.assertEqual(self._row_count(), 1)
        finally:
            music_queue_ownership._owner = None

    def test_queue_owned_submit_succeeds(self) -> None:
        self._run(self._queue_owned_submit_body())

    async def _competing_submits_body(self) -> None:
        results = await asyncio.gather(
            submit(_request()), submit(_request()), return_exceptions=True)
        successes = [r for r in results if isinstance(r, AceMusicJob)]
        conflicts = [r for r in results if isinstance(r, AceMusicError)
                     and r.code == 'ace_music_busy']
        self.assertEqual(len(successes), 1, 'exactly one competing submit may register')
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(self._row_count(), 1)

    def test_competing_submits_cannot_both_register(self) -> None:
        self._run(self._competing_submits_body())

    # ------------------------------------------------------------------
    # T05.2 durable quarantine and shared enforcement
    # ------------------------------------------------------------------

    async def _quarantine_helpers_body(self) -> None:
        _record(AceMusicJob(id='b' * 32, status='failed', created_at='now',
                            request=_request(), effective_seed=1, stage='finished'))
        _quarantine('b' * 32)
        self.assertTrue(quarantine_active())
        # Simulate a restart: in-memory state is gone, durable state remains.
        jobs_module._unverified.clear()
        self.assertTrue(quarantine_active())
        self.assertTrue(work_busy())
        _clear_quarantine('b' * 32)
        self.assertFalse(quarantine_active())
        self.assertFalse(work_busy())

    def test_quarantine_persists_across_simulated_restart(self) -> None:
        self._run(self._quarantine_helpers_body())

    def test_work_busy_fail_closed_on_malformed_evidence(self) -> None:
        db.get_db().execute(
            "INSERT INTO ace_music_jobs(id, payload_json, created_at) "
            "VALUES ('cccccccccccccccccccccccccccccccc', '{{{not json', 'now')")
        db.get_db().commit()
        self.assertTrue(work_busy(), 'malformed ownership evidence must fail closed')

    def test_work_busy_not_confused_by_many_done_rows(self) -> None:
        connection = db.get_db()
        for index in range(1200):
            job = AceMusicJob(id=f'{index:032x}', status='done', created_at='now',
                              request=_request(), effective_seed=1, stage='finished')
            _record(job)
        self.assertFalse(work_busy())

    async def _gpu_lease_quarantine_body(self) -> None:
        _record(AceMusicJob(id='d' * 32, status='failed', created_at='now',
                            request=_request(), effective_seed=1, stage='finished'), quarantined=1)
        with self.assertRaises(ResourceBusyError) as ctx:
            async with gpu_lease(gpu_lock, 'gpu_busy', 'other engine', engine='other'):
                pass
        self.assertEqual(ctx.exception.code, 'ace_music_quarantine')
        # ACE Music's own lease is never blocked by its own quarantine bookkeeping.
        async with gpu_lease(gpu_lock, 'gpu_busy', 'ace_music', engine='ace_music'):
            pass

    def test_gpu_lease_blocked_while_quarantined(self) -> None:
        self._run(self._gpu_lease_quarantine_body())

    async def _reserve_native_ace_busy_body(self) -> None:
        job = await submit(_request())  # _schedule is a no-op: row stays queued
        self.assertTrue(work_busy())
        with self.assertRaises(ResourceBusyError):
            await reserve_native(lambda: False)
        _clear_quarantine(job.id)  # no quarantine record exists; clean the row below
        db.get_db().execute('DELETE FROM ace_music_jobs WHERE id=?', (job.id,))
        db.get_db().commit()

    def test_reserve_native_blocked_while_ace_active(self) -> None:
        self._run(self._reserve_native_ace_busy_body())

    async def _recovery_clears_body(self) -> None:
        _record(AceMusicJob(id='e' * 32, status='failed', created_at='now',
                            request=_request(), effective_seed=1, stage='finished'), quarantined=1)
        jobs_module._unverified.add('e' * 32)
        self.assertTrue(work_busy())
        await recover()
        self.assertFalse(quarantine_active())
        self.assertFalse(work_busy())

    def test_verified_recovery_unblocks(self) -> None:
        self._run(self._recovery_clears_body())

    async def _controls_stay_available_body(self) -> None:
        _record(AceMusicJob(id='f' * 32, status='failed', created_at='now',
                            request=_request(), effective_seed=1, stage='finished',
                            error_code='ace_music_worker_unverified'), quarantined=1)
        # Read-only status, cancellation, and shutdown stay available while
        # the quarantine is unresolved.
        job = get('f' * 32)
        self.assertEqual(job.status, 'failed')
        cancelled = await cancel('f' * 32)
        self.assertEqual(cancelled.status, 'failed')
        await shutdown()
        self.assertTrue(quarantine_active())

    def test_status_cancel_shutdown_stay_available_while_quarantined(self) -> None:
        self._run(self._controls_stay_available_body())

    def test_raw_gpu_lock_sites_respect_quarantine(self) -> None:
        from app.resource_admission import require_accelerator_available
        # Idle: accelerator work is available, and ACE Music is always exempt.
        require_accelerator_available()
        require_accelerator_available(engine='ace_music')
        _record(AceMusicJob(id='a1' + '0' * 30, status='failed', created_at='now',
                            request=_request(), effective_seed=1, stage='finished'), quarantined=1)
        with self.assertRaises(ResourceBusyError) as ctx:
            require_accelerator_available()
        self.assertEqual(ctx.exception.code, 'ace_music_quarantine')
        # ACE Music's own machinery stays exempt from its own bookkeeping.
        require_accelerator_available(engine='ace_music')


async def _blocked_waiter(lock: asyncio.Lock) -> None:
    """Acquire the lock once its current holder releases it."""
    async with lock:
        pass


class AsyncAdmissionIsolationTest(unittest.TestCase):
    """v4.1: async admission correctness and event-loop isolation.

    Expensive verification runs off the event loop and outside the shared
    admission lock; the bounded identity recheck inside the lock rejects
    evidence that changed since the expensive pass. Every test runs on its
    own event loop with a scoped admission lock (loop_isolation.py), and
    synchronization uses controlled events and deterministic yields, never
    arbitrary sleeps.
    """

    def setUp(self) -> None:
        db.get_db()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()
        jobs_module._unverified.clear()
        jobs_module._closing = False
        self._lock_stack = contextlib.ExitStack()
        self.addCleanup(self._lock_stack.close)
        self._lock_stack.enter_context(scoped_admission_lock())
        self._tmp = tempfile.TemporaryDirectory()
        from app.module_ace_music_test import build_ready_engine
        self.fixture = build_ready_engine(Path(self._tmp.name) / 'ready')
        import app.config as config_module
        import app.module_ace_music as ace_music_module
        for patcher in (
            patch.object(runtime_module, 'engine_status', return_value=(True, True, None)),
            patch('app.music_terms.require', return_value=None),
            patch.object(jobs_module, '_schedule', lambda job: None),
            patch.object(jobs_module, 'available_bytes', lambda path: 64 * 1024 * _MiB),
            patch.object(config_module, 'ACE_MUSIC_DIR', self.fixture.engine),
            patch.dict(os.environ, {'OPENFABRIC_MODULE_ROOT': str(self.fixture.engine.parent.parent)}),
            patch.object(ace_music_module, 'SOURCE_COMMIT', self.fixture.commit),
        ):
            patcher.start()  # type: ignore[attr-defined]
            self.addCleanup(patcher.stop)  # type: ignore[attr-defined]

    def tearDown(self) -> None:
        jobs_module._closing = False
        jobs_module._unverified.clear()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()
        self._tmp.cleanup()

    def _run(self, coro: Coroutine[Any, Any, _T]) -> _T:
        return asyncio.run(coro)

    def _queued_rows(self) -> int:
        import json
        rows = db.get_db().execute('SELECT payload_json FROM ace_music_jobs').fetchall()
        return sum(1 for row in rows if json.loads(row[0]).get('status') == 'queued')

    def _stale_verifier(self, started: threading.Event,
                        proceed: threading.Event) -> Callable[..., Any]:
        """Wrap the real strict verifier: verify, signal, then wait for release.

        The result is captured *before* the signal, so whatever evidence
        changes while the verifier waits reaches the lock as a stale
        "permitted" answer — exactly the race the bounded evidence recheck
        must catch.
        """
        import app.module_ace_music as ace_music_module
        real = ace_music_module.evaluate_readiness_with_evidence

        def stale(environment: ModuleEnvironment) -> Any:
            result = real(environment)
            started.set()
            proceed.wait(timeout=30)
            return result

        return stale

    # ------------------------------------------------------------------
    # Expensive verification never blocks the event loop.
    # ------------------------------------------------------------------

    async def _responsive_body(self) -> None:
        import app.module_ace_music as ace_music_module
        started = threading.Event()
        proceed = threading.Event()
        spins = 0
        stop = asyncio.Event()

        async def spin() -> None:
            nonlocal spins
            while not stop.is_set():
                spins += 1
                await asyncio.sleep(0)

        with patch.object(ace_music_module, 'evaluate_readiness_with_evidence',
                          self._stale_verifier(started, proceed)):
            spinner = asyncio.create_task(spin())
            task = asyncio.create_task(submit(_request()))
            # Controlled bridge: the main coroutine parks on an executor
            # thread, leaving the event loop free for unrelated work while
            # the worker thread sits inside the (blocking) verification.
            await asyncio.to_thread(started.wait, 30)
            self.assertTrue(started.is_set())
            observed_spins = spins
            proceed.set()
            job = await task
            stop.set()
            await spinner
        self.assertIsInstance(job, AceMusicJob)
        self.assertGreater(observed_spins, 0)

    def test_expensive_verification_does_not_block_event_loop(self) -> None:
        self._run(self._responsive_body())

    # ------------------------------------------------------------------
    # Evidence that changes during verification rejects the submission.
    # ------------------------------------------------------------------

    async def _identity_change_body(self) -> None:
        import app.module_ace_music as ace_music_module
        started = threading.Event()
        proceed = threading.Event()
        with patch.object(ace_music_module, 'evaluate_readiness_with_evidence',
                          self._stale_verifier(started, proceed)):
            task = asyncio.create_task(submit(_request()))
            await asyncio.to_thread(started.wait, 30)
            receipt = ace_music_module.load_receipt(self.fixture.engine)
            assert receipt is not None
            ace_music_module.write_receipt(
                self.fixture.engine, receipt.model_copy(update={'source_commit': 'f' * 40}))
            proceed.set()
            with self.assertRaises(AceMusicError) as ctx:
                await task
        self.assertEqual(ctx.exception.code, 'ace_music_engine_not_installed')
        self.assertEqual(self._queued_rows(), 0)

    def test_identity_change_during_verification_prevents_generation(self) -> None:
        self._run(self._identity_change_body())

    async def _binary_change_body(self) -> None:
        import app.module_ace_music as ace_music_module
        started = threading.Event()
        proceed = threading.Event()
        with patch.object(ace_music_module, 'evaluate_readiness_with_evidence',
                          self._stale_verifier(started, proceed)):
            task = asyncio.create_task(submit(_request()))
            await asyncio.to_thread(started.wait, 30)
            # The native executable is replaced while the strict verifier
            # waits: the in-lock evidence recheck must catch the new identity.
            self.fixture.binary.write_bytes(b'#!/bin/sh\nexit 1\n# replaced\n')
            proceed.set()
            with self.assertRaises(AceMusicError) as ctx:
                await task
        self.assertEqual(ctx.exception.code, 'ace_music_binary_unverified')
        self.assertEqual(self._queued_rows(), 0)

    def test_binary_change_during_verification_prevents_generation(self) -> None:
        self._run(self._binary_change_body())

    async def _lock_change_body(self) -> None:
        import app.module_ace_music as ace_music_module
        started = threading.Event()
        proceed = threading.Event()
        with patch.object(ace_music_module, 'evaluate_readiness_with_evidence',
                          self._stale_verifier(started, proceed)):
            task = asyncio.create_task(submit(_request()))
            await asyncio.to_thread(started.wait, 30)
            # A dependency lock changes after the strict pass: the bounded
            # in-lock evidence recheck must reject instead of launching.
            (self.fixture.engine / 'Cargo.lock').write_bytes(b'tampered-cargo-lock\n')
            proceed.set()
            with self.assertRaises(AceMusicError) as ctx:
                await task
        self.assertEqual(ctx.exception.code, 'ace_music_environment_unverified')
        self.assertEqual(self._queued_rows(), 0)

    def test_dependency_lock_change_during_verification_prevents_generation(self) -> None:
        self._run(self._lock_change_body())

    async def _quarantine_change_body(self) -> None:
        import app.module_ace_music as ace_music_module
        started = threading.Event()
        proceed = threading.Event()
        with patch.object(ace_music_module, 'evaluate_readiness_with_evidence',
                          self._stale_verifier(started, proceed)):
            task = asyncio.create_task(submit(_request()))
            await asyncio.to_thread(started.wait, 30)
            _record(AceMusicJob(id='c' * 32, status='failed', created_at='now',
                                request=_request(), effective_seed=1, stage='finished'))
            _quarantine('c' * 32)
            proceed.set()
            with self.assertRaises(AceMusicError) as ctx:
                await task
        self.assertEqual(ctx.exception.code, 'ace_music_worker_unverified')
        _clear_quarantine('c' * 32)
        self.assertEqual(self._queued_rows(), 0)

    def test_quarantine_during_verification_prevents_generation(self) -> None:
        self._run(self._quarantine_change_body())

    # ------------------------------------------------------------------
    # Sequential event loops never poison the shared admission lock.
    # ------------------------------------------------------------------

    async def _loop_with_waiter_body(self) -> None:
        from app import resource_admission
        lock = resource_admission.admission_lock
        async with lock:
            waiter = asyncio.create_task(_blocked_waiter(lock))
            # Deterministic yield: the waiter reaches its blocked acquire
            # (and binds the lock to this loop) before the holder releases.
            await asyncio.sleep(0)
            self.assertFalse(waiter.done())
        await waiter  # the release wakes it; drained before the loop closes

    def test_sequential_event_loops_do_not_poison_admission_lock(self) -> None:
        from app import resource_admission
        outer = resource_admission.admission_lock
        # Loop A forces a real waiter, binding its scoped lock to loop A.
        with scoped_admission_lock() as first:
            self.assertIsNot(first, outer)
            self._run(self._loop_with_waiter_body())
        # The original object is restored after each scope.
        self.assertIs(resource_admission.admission_lock, outer)
        # Loop B gets its own fresh instance: no cross-loop lock error.
        with scoped_admission_lock() as second:
            self.assertIsNot(second, first)
            self.assertIsNot(second, outer)
            self._run(self._loop_with_waiter_body())
        self.assertIs(resource_admission.admission_lock, outer)


if __name__ == '__main__':
    unittest.main()