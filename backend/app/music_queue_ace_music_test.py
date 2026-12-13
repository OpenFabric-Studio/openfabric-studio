"""T08 acceptance tests: queue/terms consistency for the ACE Music engine.

Covers payload union shape, seed ownership, terms admission at submit and
execution, quarantine-aware child inspection, job-deadline waits, shared
readiness verification and retry-save reconciliation. Existing engine queue
fixtures remain untouched in music_queue_engines_test.
"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from app import music_queue_engines as engines
from app.ace_music_contracts import AceMusicError, AceMusicJob, AceMusicRequest
from app.music_queue_contracts import (
    MusicQueueAceMusicRequest, MusicQueueError, MusicQueueItem,
    MusicQueueEngineSelection,
)
from app.ace_music_runtime import JOB_DEADLINE_SECONDS


def _ace_payload(seed: int | None) -> MusicQueueAceMusicRequest:
    return MusicQueueAceMusicRequest(engine='ace_music', request=AceMusicRequest(
        engine='ace_music', title='Fixture', prompt='Warm jazz', lyrics='', duration_seconds=60, seed=seed))


def _item(seed: int | None, *, child: str | None = None) -> MusicQueueItem:
    return MusicQueueItem(id='b' * 32, batch_id='c' * 32, engine='ace_music',
        payload=_ace_payload(seed), variation_index=1, resolved_seed=71, child_job_id=child)


def _fake_job(identifier: str, *, seed: int, status: str = 'queued') -> AceMusicJob:
    return AceMusicJob(id=identifier, status=status, created_at='now',
        request=AceMusicRequest(engine='ace_music', prompt='Warm jazz', seed=seed),
        effective_seed=seed, stage='queued')


class PayloadUnionTest(unittest.TestCase):
    def test_ace_music_payload_carries_only_ace_request(self) -> None:
        payload = _ace_payload(71)
        self.assertIsInstance(payload, MusicQueueAceMusicRequest)
        self.assertEqual(payload.request.engine, 'ace_music')
        # Stable Audio request/variant/adapter settings are not part of the union.
        with self.assertRaises(ValidationError):
            MusicQueueAceMusicRequest.model_validate({'engine': 'ace_music', 'request': {
                'engine': 'ace_music', 'prompt': 'x'}, 'variant': 'medium', 'adapter': {'id': 'a'}})

    def test_selection_rejects_conditioning_for_ace_music(self) -> None:
        # ACE conditioning never reaches the ACE Music engine: the selection
        # contract rejects the combination (the engine-mismatch guard runs on
        # top of the conditioning union's own shape validation).
        with self.assertRaises(ValidationError):
            MusicQueueEngineSelection.model_validate({'engine': 'ace_music', 'conditioning': {
                'source': {'kind': 'version', 'version_id': 1}, 'mode': 'ace_complete'}})

    def test_selection_rejects_adapter_and_variant_for_ace_music(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            MusicQueueEngineSelection.model_validate({'engine': 'ace_music', 'variant': 'medium'})
        self.assertIn('adapter_or_variant_unsupported', str(ctx.exception))
        with self.assertRaises(ValidationError):
            MusicQueueEngineSelection.model_validate({'engine': 'ace_music', 'adapter': {
                'id': 'a' * 32}})


class SubmitSeedTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.session = engines.EngineSession()
        self.session._current = 'ace_music'
        self.enterContext(patch.object(engines.ownership, 'busy', return_value=True))
        self.enterContext(patch.object(engines.ownership, 'blocked', return_value=False))
        self.enterContext(patch.object(engines.ownership, 'require_access'))

    async def test_model_led_seed_is_normalized_to_resolved_seed(self) -> None:
        captured: list[AceMusicRequest] = []

        async def fake_submit(request: AceMusicRequest, **_: object) -> AceMusicJob:
            captured.append(request)
            return _fake_job('a' * 32, seed=request.seed or 0)

        with patch.object(engines.ace_music_jobs, 'submit', new=fake_submit), \
                patch.object(engines.ace_music_jobs, 'get', return_value=_fake_job('a' * 32, seed=71)):
            identifier = await self.session.submit(_item(None))
        self.assertEqual(identifier, 'a' * 32)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].seed, 71, 'the queue seed must reach the child')

    async def test_mismatched_seed_is_rejected_before_submit(self) -> None:
        with patch.object(engines.ace_music_jobs, 'submit', new=AsyncMock()) as submit:
            with self.assertRaises(MusicQueueError) as ctx:
                await self.session.submit(_item(99))
        self.assertEqual(ctx.exception.code, 'music_queue_plan_invalid')
        submit.assert_not_awaited()

    async def test_child_effective_seed_mismatch_cancels_child(self) -> None:
        async def fake_submit(request: AceMusicRequest, **_: object) -> AceMusicJob:
            return _fake_job('a' * 32, seed=request.seed or 0)

        cancel = AsyncMock()
        with patch.object(engines.ace_music_jobs, 'submit', new=fake_submit), \
                patch.object(engines.ace_music_jobs, 'get', return_value=_fake_job('a' * 32, seed=999)), \
                patch.object(engines.ace_music_jobs, 'cancel', new=cancel):
            with self.assertRaises(MusicQueueError) as ctx:
                await self.session.submit(_item(None))
        self.assertEqual(ctx.exception.code, 'music_queue_plan_invalid')
        cancel.assert_awaited_once_with('a' * 32)


class TermsAdmissionTest(unittest.TestCase):
    def test_submit_rejects_when_terms_disabled(self) -> None:
        from app import music_terms
        with patch.object(music_terms, 'require', side_effect=music_terms.MusicTermsError('music_terms_required')):
            with self.assertRaises(AceMusicError) as ctx:
                asyncio.run(_submit_stub())
        self.assertEqual(ctx.exception.code, 'music_terms_required')

    def test_terms_store_unavailable_fails_closed(self) -> None:
        from app import music_terms
        with patch.object(music_terms, 'require', side_effect=OSError('db gone')):
            with self.assertRaises(AceMusicError) as ctx:
                asyncio.run(_submit_stub())
        self.assertEqual(ctx.exception.code, 'ace_music_terms_unavailable')


def _submit_stub() -> object:
    """Call only the terms gate of submit, without the admission machinery."""
    import app.ace_music_jobs as jobs_module
    return jobs_module._require_terms()


class InspectChildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.item_ = _item(71, child='a' * 32)

    def test_quarantine_blocks_even_terminal_jobs(self) -> None:
        job = _fake_job('a' * 32, seed=71, status='done')
        with patch.object(engines.ace_music_jobs, 'get', return_value=job), \
                patch.object(engines.ace_music_jobs, 'quarantine_active', return_value=True), \
                patch.object(engines.ace_music_jobs, '_tasks', {}):
            result = engines.inspect_child(self.item_)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.status, 'blocked')
        self.assertEqual(result.error_code, 'music_queue_cleanup_failed')

    def test_clean_terminal_job_passes_through(self) -> None:
        job = _fake_job('a' * 32, seed=71, status='done')
        with patch.object(engines.ace_music_jobs, 'get', return_value=job), \
                patch.object(engines.ace_music_jobs, 'quarantine_active', return_value=False), \
                patch.object(engines.ace_music_jobs, '_tasks', {}), \
                patch.object(engines.ace_music_jobs, '_unverified', set()):
            result = engines.inspect_child(self.item_)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.status, 'done')


class WaitTimeoutTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.enterContext(patch.object(engines.ownership, 'busy', return_value=True))
        self.enterContext(patch.object(engines.ownership, 'blocked', return_value=False))
        self.enterContext(patch.object(engines.ownership, 'require_access'))

    async def test_wait_covers_full_job_deadline(self) -> None:
        session = engines.EngineSession()
        session._current = 'ace_music'
        captured: list[float] = []

        async def fake_wait(item: MusicQueueItem, seconds: float) -> engines.EngineResult:
            captured.append(seconds)
            return engines.EngineResult('done', [])

        with patch.object(session, '_wait', new=fake_wait):
            await session.wait(_item(71, child='a' * 32))
        self.assertEqual(captured, [JOB_DEADLINE_SECONDS + 300])
        self.assertGreater(JOB_DEADLINE_SECONDS, 7200,
            'queue timeout must exceed the bare generation deadline plus startup')


class ReadinessVerificationTest(unittest.TestCase):
    def test_preview_uses_shared_weights_verifier(self) -> None:
        from app import music_queue_plan as plan_module
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            from app.module_catalog import ModuleEnvironment
            env = ModuleEnvironment.for_root(root, platform='darwin', architecture='aarch64')
            with patch.object(plan_module, 'ace_music_runtime') as runtime, \
                    patch('app.module_ace_music.weights_ready', return_value=False):
                runtime.engine_status.return_value = (True, True, None)
                selection = MusicQueueEngineSelection(engine='ace_music')
                ready = plan_module._weights_ready(env, selection)
            self.assertFalse(ready)


class RetrySaveTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.enterContext(patch.object(engines.ownership, 'busy', return_value=True))
        self.enterContext(patch.object(engines.ownership, 'blocked', return_value=False))
        self.enterContext(patch.object(engines.ownership, 'require_access'))

    async def test_retry_save_reconciles_without_inference(self) -> None:
        session = engines.EngineSession()
        session._current = 'ace_music'
        item = _item(71, child='a' * 32)
        recover = AsyncMock(return_value=None)
        submit = AsyncMock()
        with patch.object(engines.ace_music_jobs, 'recover_job', new=recover), \
                patch.object(engines.ace_music_jobs, 'submit', new=submit), \
                patch.object(engines.ace_music_jobs, 'get', return_value=_fake_job('a' * 32, seed=71, status='failed')):
            await session.retry_save(item)
        recover.assert_awaited_once_with('a' * 32)
        submit.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()