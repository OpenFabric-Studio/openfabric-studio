"""GPU labels represent the actual lock holder, including cancellation."""
from __future__ import annotations

import asyncio
import contextlib
import unittest

from app.gpu_lease import gpu_lease, gpu_owner
from app.loop_isolation import scoped_admission_lock


class GpuLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_waiter_never_relabels_holder_and_cancel_releases_owner(self) -> None:
        lock = asyncio.Lock()
        entered = asyncio.Event()
        async def train() -> None:
            async with gpu_lease(lock, 'voice_training', 'Singer'):
                entered.set()
                await asyncio.Event().wait()
        async def convert() -> None:
            async with gpu_lease(lock, 'voice_conversion', 'Track'):
                self.assertEqual(gpu_owner(lock).label, 'Track')
        training = asyncio.create_task(train())
        await entered.wait()
        conversion = asyncio.create_task(convert())
        await asyncio.sleep(0)
        self.assertEqual(gpu_owner(lock).reason, 'voice_training')
        conversion.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await conversion
        self.assertEqual(gpu_owner(lock).label, 'Singer')
        training.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await training
        self.assertFalse(lock.locked())
        self.assertEqual(gpu_owner(lock).reason, 'gpu_busy')

    async def test_unannotated_holder_has_honest_fallback(self) -> None:
        lock = asyncio.Lock()
        async with lock:
            self.assertEqual(gpu_owner(lock).reason, 'gpu_busy')
            self.assertEqual(gpu_owner(lock).label, '')


if __name__ == '__main__':
    unittest.main()


class QuarantineRaceTest(unittest.IsolatedAsyncioTestCase):
    """F04: admission rechecked inside the protected section.

    The test holds the outer lock, waits (event-driven, no sleeps) until the
    lease's pre-check has passed, raises the durable ACE Music quarantine,
    then releases the lock. A lease that only trusts its pre-check would be
    granted anyway; the protected recheck must reject it.
    """

    async def asyncSetUp(self) -> None:
        from app import db
        db.get_db()
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()
        # Event-loop isolation: this test's loops get a fresh admission lock
        # instance; the production lock object is restored afterwards.
        self._lock_stack = contextlib.ExitStack()
        self.addCleanup(self._lock_stack.close)
        self._lock_stack.enter_context(scoped_admission_lock())

    async def asyncTearDown(self) -> None:
        from app import db
        db.get_db().execute('DELETE FROM ace_music_jobs')
        db.get_db().commit()

    async def _run_lease_with_interleaved_quarantine(
        self, *, engine: str, quarantine: bool,
    ) -> tuple[bool, asyncio.Lock]:
        """Run one lease; return (body_executed, lock)."""
        from unittest.mock import patch
        from app import ace_music_jobs as jobs_module
        from app import resource_admission
        from app.resource_admission import ResourceBusyError
        lock = asyncio.Lock()
        await lock.acquire()
        precheck_passed = asyncio.Event()
        real_check = resource_admission.require_accelerator_available
        calls = 0

        def wrapper(*, engine: str = '') -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                precheck_passed.set()
            real_check(engine=engine)

        async def body() -> bool:
            async with gpu_lease(lock, 'gpu_busy', 'race', engine=engine):
                return True

        task = asyncio.create_task(body())
        identifier = 'c' * 32
        from app import db
        db.get_db().execute(
            'INSERT INTO ace_music_jobs (id, payload_json, created_at) VALUES (?, ?, ?)',
            (identifier, '{}', '2026-12-14T00:00:00Z'))
        db.get_db().commit()
        with patch.object(resource_admission, 'require_accelerator_available', wrapper):
            await asyncio.wait_for(precheck_passed.wait(), timeout=10)
            if quarantine:
                jobs_module._quarantine(identifier)
            lock.release()
            try:
                executed = await asyncio.wait_for(task, timeout=10)
            except ResourceBusyError:
                executed = False
            finally:
                if quarantine:
                    jobs_module._clear_quarantine(identifier)
        return executed, lock

    async def test_quarantine_after_precheck_blocks_the_lease(self) -> None:
        executed, lock = await self._run_lease_with_interleaved_quarantine(
            engine='', quarantine=True)
        self.assertFalse(executed, 'quarantine raised after the pre-check must block')
        self.assertEqual(gpu_owner(lock).reason, 'gpu_busy', 'no owner may be registered')

    async def test_ace_music_lease_stays_exempt_during_quarantine(self) -> None:
        executed, lock = await self._run_lease_with_interleaved_quarantine(
            engine='ace_music', quarantine=True)
        self.assertTrue(executed, 'ACE Music owns the quarantine and must not be blocked by it')

    async def test_unblocked_lease_proceeds(self) -> None:
        executed, lock = await self._run_lease_with_interleaved_quarantine(
            engine='', quarantine=False)
        self.assertTrue(executed, 'with no quarantine the protected recheck must pass')
