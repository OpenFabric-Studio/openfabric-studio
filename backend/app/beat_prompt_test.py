"""Saved AI plans, one paid admission, and atomic local beat publication."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from app import beat_prompt, beat_store, db
from app.beat_contracts import BeatError, manifest_sha256
from app.beat_prompt_contracts import BeatPromptPublishRequest, BeatPromptRequest, BeatPromptSubmitRequest
from app.beat_prompt_score_test import manifest_fixture, score_fixture
from app.beat_prompt_score import score_document
from app.openrouter_contracts import OpenRouterQuote, OpenRouterReceipt
from app.openrouter_errors import OpenRouterError


class BeatPromptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.manifest = manifest_fixture()
        self.quote = OpenRouterQuote(id='a' * 32, kind='beat_plan', model_id='openai/gpt-4.1-mini',
            model_fingerprint='b' * 64, request_fingerprint='c' * 64,
            estimated_usd=0.03, expires_at=99999999999, transfers=['prompt'])
        self.receipt = OpenRouterReceipt(id=self.quote.id, owner_id='beat-plan:test', kind='beat_plan',
            model_id=self.quote.model_id, model_fingerprint='b' * 64, request_fingerprint='c' * 64,
            quote_id=self.quote.id, estimated_usd=0.03, state='intent', created_at='2026-11-03', updated_at='2026-11-03')
        self.patches = [patch.object(db, '_db', None), patch.object(db, 'DATA_DIR', root),
            patch.object(db, 'DB_PATH', root / 'catalog.db'), patch.object(db, 'FILES_DIR', root / 'files'),
            patch.object(beat_prompt, '_closing', False),
            patch.object(beat_prompt.beat_render, 'load_kit', return_value=self.manifest),
            patch.object(beat_prompt.catalog, 'validate_quote', return_value=self.quote),
            patch.object(beat_prompt.catalog, 'quote', return_value=self.quote),
            patch.object(beat_prompt.requests, 'prepare', return_value=self.receipt),
            patch.object(beat_prompt.requests, 'get', side_effect=lambda _identifier: self.receipt)]
        for item in self.patches:
            item.start()
        self.connection = db.get_db()

    async def asyncTearDown(self) -> None:
        await beat_prompt.shutdown()
        self.connection.close()
        for item in reversed(self.patches):
            item.stop()

    def request(self) -> BeatPromptRequest:
        return BeatPromptRequest(prompt='Soulful syncopated beat, C major, 112 BPM.', title='Soulful beat',
            kit_id=self.manifest.kit_id, kit_manifest_sha256=manifest_sha256(self.manifest), seed=17)

    def body(self) -> BeatPromptSubmitRequest:
        return BeatPromptSubmitRequest(**self.request().model_dump(), quote_id=self.quote.id, transfers_confirmed=True)

    async def ready(self) -> str:
        with patch.object(beat_prompt, '_generate', new=AsyncMock(return_value=(score_fixture().model_dump_json(), 'stop'))):
            job = await beat_prompt.submit(self.body())
            await beat_prompt._tasks[job.id]
        return job.id

    async def test_quote_and_submit_bind_exact_prompt_seed_and_installed_kit(self) -> None:
        await beat_prompt.quote(self.request())
        with patch.object(beat_prompt, '_generate', new=AsyncMock(return_value=(score_fixture().model_dump_json(), 'stop'))) as generate:
            job = await beat_prompt.submit(self.body())
            await beat_prompt._tasks[job.id]
        final = beat_prompt.get(job.id)
        self.assertEqual(final.status, 'ready')
        self.assertEqual(final.request, self.request())
        self.assertEqual(final.summary, score_fixture().summary)
        self.assertEqual(final.document.renderer_version if final.document else None, 'beat-render-v1')
        row = self.connection.execute('SELECT * FROM beat_prompt_jobs WHERE id=?', (job.id,)).fetchone()
        self.assertEqual(row['raw_response'], score_fixture().model_dump_json())
        self.assertIn(self.request().prompt, row['input_text'])
        self.assertIn(self.manifest.kit_id, row['input_text'])
        self.assertIn('note_min', row['input_text'])
        self.assertNotIn('asset_id', row['input_text'])
        self.assertEqual(generate.call_args.args[1].text, row['input_text'])
        self.assertEqual(generate.call_args.args[1].seed, 17)

    async def test_confirmation_and_strict_request_validation_precede_receipts(self) -> None:
        with self.assertRaises(OpenRouterError):
            await beat_prompt.submit(self.body().model_copy(update={'transfers_confirmed': False}))
        for changes in ({'seed': True}, {'prompt': '   '}, {'title': '../' * 80}, {'kit_id': '../escape'}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                BeatPromptRequest.model_validate({**self.request().model_dump(), **changes})
        self.assertEqual(beat_prompt.list_jobs().jobs, [])

    async def test_same_quote_cannot_create_or_pay_for_two_jobs(self) -> None:
        gate = asyncio.Event()
        async def generate(*_args: object) -> tuple[str, str]:
            await gate.wait()
            return score_fixture().model_dump_json(), 'stop'
        with patch.object(beat_prompt, '_generate', side_effect=generate) as generate_mock:
            first = await beat_prompt.submit(self.body())
            second = await beat_prompt.submit(self.body())
            self.assertEqual(first.id, second.id)
            gate.set()
            await beat_prompt._tasks[first.id]
        self.assertEqual(generate_mock.call_count, 1)
        self.assertEqual(len(beat_prompt.list_jobs().jobs), 1)
        with self.assertRaises(OpenRouterError):
            await beat_prompt.submit(self.body().model_copy(update={'prompt': 'A different paid plan'}))

    async def test_bad_or_incomplete_paid_result_is_retained_without_a_preset_substitution(self) -> None:
        for text, reason in (('{"broken"', 'stop'), (score_fixture().model_dump_json(), 'length'), ('', 'content_filter')):
            with self.subTest(reason=reason), patch.object(beat_prompt, '_generate', new=AsyncMock(return_value=(text, reason))):
                job = await beat_prompt.submit(self.body())
                await beat_prompt._tasks[job.id]
            final = beat_prompt.get(job.id)
            self.assertEqual((final.status, final.error_code), ('failed', 'beat_plan_invalid'))
            self.assertIsNone(final.document)
            row = self.connection.execute('SELECT raw_response FROM beat_prompt_jobs WHERE id=?', (job.id,)).fetchone()
            self.assertEqual(row['raw_response'], text)
            self.connection.execute('DELETE FROM beat_prompt_jobs WHERE id=?', (job.id,))
            self.connection.commit()
        self.assertEqual(beat_store.list_documents(), [])

    async def test_local_publication_is_idempotent_and_preserves_pitches_structure_and_first_score(self) -> None:
        identifier = await self.ready()
        with patch.object(beat_prompt, '_generate', new=AsyncMock()) as generate:
            batch = beat_prompt.publish(identifier, BeatPromptPublishRequest(count=3))
            again = beat_prompt.publish(identifier, BeatPromptPublishRequest(count=3))
        self.assertEqual(batch, again)
        self.assertEqual(len(beat_store.list_documents()), 3)
        self.assertEqual([item.title for item in batch.documents], ['Soulful beat 1', 'Soulful beat 2', 'Soulful beat 3'])
        plan = beat_prompt.get(identifier).document
        if plan is None:
            self.fail('Missing saved plan document')
        for index, summary in enumerate(batch.documents):
            created = beat_store.get(summary.id)
            self.assertEqual(created.chain, plan.chain)
            self.assertEqual(created.renderer_version, 'beat-render-v1')
            self.assertEqual([[[(step.index, step.note_midi, step.gate_steps) for step in lane.steps]
                for lane in pattern.lanes] for pattern in created.patterns],
                [[[(step.index, step.note_midi, step.gate_steps) for step in lane.steps]
                for lane in pattern.lanes] for pattern in plan.patterns])
            if index == 0:
                self.assertEqual(created.patterns, plan.patterns)
            else:
                self.assertNotEqual(created.patterns, plan.patterns)
        generate.assert_not_called()
        with self.assertRaises(OpenRouterError):
            beat_prompt.publish(identifier, BeatPromptPublishRequest(count=2))

    async def test_publication_rolls_back_every_beat_if_history_write_fails(self) -> None:
        identifier = await self.ready()
        self.connection.execute("CREATE TRIGGER fail_prompt_publish BEFORE UPDATE ON beat_prompt_jobs WHEN NEW.payload_json LIKE '%Soulful beat 2%' BEGIN SELECT RAISE(ABORT,'simulated write interruption'); END")
        with self.assertRaises((sqlite3.Error, OpenRouterError)):
            beat_prompt.publish(identifier, BeatPromptPublishRequest(count=3))
        self.assertEqual(beat_store.list_documents(), [])
        self.assertEqual(beat_prompt.get(identifier).created_documents, [])
        self.connection.execute('DROP TRIGGER fail_prompt_publish')
        saved = beat_prompt.publish(identifier, BeatPromptPublishRequest(count=3))
        self.assertEqual(len(saved.documents), 3)

    async def test_shutdown_drains_tasks_and_recovery_never_submits_again(self) -> None:
        started = asyncio.Event()
        async def generate(*_args: object) -> tuple[str, str]:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError('unreachable')
        with patch.object(beat_prompt, '_generate', side_effect=generate):
            job = await beat_prompt.submit(self.body())
            await started.wait()
            self.receipt = self.receipt.model_copy(update={'state': 'submission_unknown'})
            await beat_prompt.shutdown()
        self.assertFalse(beat_prompt.work_busy())
        self.assertEqual(beat_prompt.get(job.id).status, 'submission_unknown')
        with patch.object(beat_prompt, '_generate', new=AsyncMock()) as generate_mock:
            await beat_prompt.recover()
        generate_mock.assert_not_called()
        self.assertEqual(beat_prompt.get(job.id).status, 'submission_unknown')

    async def test_restart_can_finish_a_retained_response_without_provider_or_installed_kit(self) -> None:
        identifier = await self.ready()
        job = beat_prompt.get(identifier)
        beat_prompt._store(job.model_copy(update={'status': 'planning', 'document': None, 'summary': ''}))
        with patch.object(beat_prompt, '_generate', new=AsyncMock()) as generate, patch.object(beat_prompt.beat_render, 'load_kit', side_effect=BeatError('beat_instrument_missing')):
            await beat_prompt.recover()
        generate.assert_not_called()
        self.assertEqual(beat_prompt.get(identifier).status, 'ready')

    async def test_missing_receipt_keeps_a_ready_local_plan_usable(self) -> None:
        identifier = await self.ready()
        with patch.object(beat_prompt.requests, 'get', side_effect=OpenRouterError('request_not_found', 404)):
            job = beat_prompt.get(identifier)
            self.assertEqual(job.status, 'ready')
            self.assertIsNone(job.receipt)
            self.assertEqual(len(beat_prompt.publish(identifier, BeatPromptPublishRequest(count=1)).documents), 1)

    async def test_corrupt_job_is_retained_and_history_marks_incomplete(self) -> None:
        identifier = await self.ready()
        self.connection.execute('UPDATE beat_prompt_jobs SET payload_json=? WHERE id=?', ('{}', identifier))
        self.connection.commit()
        self.assertTrue(beat_prompt.list_jobs().history_incomplete)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM beat_prompt_jobs').fetchone()[0], 1)

    async def test_paid_score_remains_usable_if_receipt_finalization_fails(self) -> None:
        async def complete(_receipt: str, _parameters: object, _quote: str, *, on_result: object) -> object:
            if not callable(on_result):
                self.fail('Provider output must be retained before receipt finalization')
            on_result(beat_prompt.BeatPlanResult(score_fixture().model_dump_json(), 'gen-retained', 0.002, 'stop'))
            raise OpenRouterError('submission_unknown')
        with patch.object(beat_prompt.OpenRouterClient, 'complete_beat_plan', side_effect=complete):
            job = await beat_prompt.submit(self.body())
            await beat_prompt._tasks[job.id]
        self.assertEqual(beat_prompt.get(job.id).status, 'ready')
        metadata = self.connection.execute('SELECT result_metadata FROM beat_prompt_jobs WHERE id=?', (job.id,)).fetchone()[0]
        self.assertIn('gen-retained', metadata)
        self.assertIn('0.002', metadata)

    async def test_failed_job_insert_rolls_back_and_leaves_manual_authoring_available(self) -> None:
        self.connection.execute("CREATE TRIGGER fail_prompt_insert BEFORE INSERT ON beat_prompt_jobs BEGIN SELECT RAISE(ABORT,'simulated disk error'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            await beat_prompt.submit(self.body())
        self.assertFalse(self.connection.in_transaction)
        self.assertFalse(beat_prompt.work_busy())
        manual = beat_store.create(score_document(score_fixture(), self.manifest,
            identifier='e' * 32, title='Manual after failure', seed=1))
        self.assertEqual(beat_store.get(manual.id).title, 'Manual after failure')

    async def test_failed_result_and_status_writes_also_rollback(self) -> None:
        identifier = await self.ready()
        self.connection.execute('UPDATE beat_prompt_jobs SET raw_response=NULL,finish_reason=NULL,result_metadata=NULL WHERE id=?', (identifier,))
        self.connection.commit()
        self.connection.execute("CREATE TRIGGER fail_prompt_update BEFORE UPDATE ON beat_prompt_jobs BEGIN SELECT RAISE(ABORT,'simulated disk error'); END")
        for operation in (lambda: beat_prompt._store(beat_prompt.get(identifier)),
                lambda: beat_prompt._retain_result(identifier, score_fixture().model_dump_json(), 'stop')):
            with self.subTest(operation=operation), self.assertRaises(sqlite3.IntegrityError):
                operation()
            self.assertFalse(self.connection.in_transaction)
        self.connection.execute('DROP TRIGGER fail_prompt_update')
        self.assertEqual(len(beat_prompt.publish(identifier, BeatPromptPublishRequest(count=1)).documents), 1)

    async def test_no_default_articulations_are_rejected_before_quote_or_receipt(self) -> None:
        raw = self.manifest.model_dump()
        for instrument in raw['instruments']:
            for region in instrument['regions']:
                region['articulation_id'] = 'normal'
        unsupported = type(self.manifest).model_validate(raw)
        body = self.request().model_copy(update={'kit_manifest_sha256': manifest_sha256(unsupported)})
        with patch.object(beat_prompt.beat_render, 'load_kit', return_value=unsupported), patch.object(beat_prompt.catalog, 'quote') as quote:
            with self.assertRaises(OpenRouterError) as caught:
                await beat_prompt.quote(body)
            self.assertEqual(caught.exception.code, 'beat_plan_kit_unsupported')
            quote.assert_not_called()
            with self.assertRaises(OpenRouterError):
                await beat_prompt.submit(BeatPromptSubmitRequest(**body.model_dump(), quote_id=self.quote.id, transfers_confirmed=True))
        self.assertEqual(beat_prompt.list_jobs().jobs, [])

    async def test_advertised_kit_ranges_exclude_unusable_articulations_and_include_velocity(self) -> None:
        raw = self.manifest.model_dump()
        raw['instruments'][0]['regions'][0]['articulation_id'] = 'normal'
        raw['instruments'][1]['regions'][0]['velocity_min'] = 80
        raw['instruments'][1]['regions'][0]['velocity_max'] = 90
        limited = type(self.manifest).model_validate(raw)
        body = self.request().model_copy(update={'kit_manifest_sha256': manifest_sha256(limited)})
        parameters = beat_prompt._parameters(body, limited)
        context = json.loads(parameters.text.rsplit('\n\n', 1)[1])
        self.assertEqual([item['instrument_id'] for item in context['instruments']], ['tone'])
        self.assertEqual(context['instruments'][0]['ranges'][0]['velocity_min'], 80)
        self.assertEqual(context['instruments'][0]['ranges'][0]['velocity_max'], 90)

    async def test_http_boundaries_and_idempotent_publication(self) -> None:
        from fastapi import FastAPI
        import httpx
        from app.api.routes_beat_prompt import router
        from app.beat_prompt_contracts import BeatPromptJob
        application = FastAPI()
        application.include_router(router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url='http://127.0.0.1:9000') as client:
            external = await client.post('/api/beats/prompt/jobs', json=self.body().model_dump(), headers={'Origin': 'https://untrusted.invalid'})
            self.assertEqual(external.status_code, 403)
            invalid = await client.post('/api/beats/prompt/jobs', json={**self.body().model_dump(), 'seed': True, 'private': '/private/secret'})
            self.assertEqual(invalid.status_code, 422)
            self.assertNotIn('/private/secret', invalid.text)
            huge = await client.post('/api/beats/prompt/jobs', content=b' ' * 65537)
            self.assertEqual(huge.status_code, 413)
            with patch.object(beat_prompt, '_generate', new=AsyncMock(return_value=(score_fixture().model_dump_json(), 'stop'))) as generate:
                response = await client.post('/api/beats/prompt/jobs', json=self.body().model_dump())
                self.assertEqual(response.status_code, 202, response.text)
                job = BeatPromptJob.model_validate_json(response.content)
                repeated = await client.post('/api/beats/prompt/jobs', json=self.body().model_dump())
                self.assertEqual(BeatPromptJob.model_validate_json(repeated.content).id, job.id)
                await beat_prompt._tasks[job.id]
                saved = await client.post(f'/api/beats/prompt/jobs/{job.id}/publish', json={'count': 2})
                self.assertEqual(saved.status_code, 201, saved.text)
                repeated_save = await client.post(f'/api/beats/prompt/jobs/{job.id}/publish', json={'count': 2})
                self.assertEqual(repeated_save.content, saved.content)
                self.assertEqual(generate.await_count, 1)
            with patch.object(beat_prompt, 'list_jobs', side_effect=sqlite3.OperationalError('/private/secret')):
                unavailable = await client.get('/api/beats/prompt/jobs')
            self.assertEqual(unavailable.status_code, 503)
            self.assertEqual(unavailable.json(), {'detail': 'beat_plan_storage_unavailable'})


if __name__ == '__main__':
    unittest.main()
