"""Beat planning uses public capabilities and one admitted, mocked paid request."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from app import openrouter_catalog as catalog, openrouter_client as client_module
from app import openrouter_requests as ledger, openrouter_settings as settings
from app.beat_prompt_score import BeatPromptScore
from app.contracts import JsonObject, JsonValue
from app.openrouter_client import BeatPlanResult, OpenRouterClient
from app.openrouter_contracts import OpenRouterKeyRequest, OpenRouterQuoteRequest, OpenRouterSettingsRequest
from app.openrouter_errors import OpenRouterError


def endpoint_fixture(*, tag: str = 'openai', parameters: list[str] | None = None,
                     maximum: int = 32768, pricing: JsonObject | None = None) -> JsonObject:
    return {'data': {'id': 'openai/gpt-4.1-mini', 'name': 'GPT-4.1 Mini',
        'architecture': {'output_modalities': ['text']}, 'endpoints': [{
            'model_id': 'openai/gpt-4.1-mini', 'tag': tag, 'provider_name': 'OpenAI',
            'pricing': pricing if pricing is not None else {'prompt': '0.0000004', 'completion': '0.0000016'},
            'supported_parameters': parameters if parameters is not None else ['max_tokens', 'seed', 'structured_outputs', 'response_format'],
            'max_completion_tokens': maximum}]}}


def completion_fixture(*, content: str | None = '{"raw":"retained before domain validation"}',
                       finish_reason: str | None = 'stop', refusal: str | None = None,
                       cost: JsonValue = 0.012) -> JsonObject:
    return {'id': 'gen-beat-1', 'choices': [{'index': 0, 'message': {'content': content,
        'refusal': refusal}, 'finish_reason': finish_reason}], 'usage': {'cost': cost}}


class BeatPlanProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'OPENFABRIC_CONFIG': str(self.root/'config.json'),
            'REMIQORA_CONFIG': str(self.root/'config.json'), 'OPENFABRIC_DATA_DIR': str(self.root/'library'),
            'REMIQORA_DATA_DIR': str(self.root/'library'), 'OPENFABRIC_MODULE_ROOT': str(self.root/'modules'),
            'SEED_VC_DIR': str(self.root/'seed'), 'OPENROUTER_API_KEY': ''}))
        for module, name, path in ((settings, 'SETTINGS_PATH', self.root/'settings.json'),
                (catalog, 'CATALOG_PATH', self.root/'catalog.json'), (ledger, 'REQUESTS_ROOT', self.root/'requests')):
            self.enterContext(patch.object(module, name, path))
        self.enterContext(patch.object(settings.credentials, 'native_backend', return_value=None))
        self.enterContext(patch.object(client_module, '_STOPPING', False))
        self.enterContext(patch.object(catalog, '_QUOTES', {}))
        settings.credentials.clear_session()
        settings.save(OpenRouterSettingsRequest(enabled=True, estimate_limit_usd=1))
        settings.set_credential(OpenRouterKeyRequest(api_key='sk-or-v1-'+'x'*48, persist=False))

    async def asyncTearDown(self) -> None:
        settings.credentials.clear_session()

    def admitted(self) -> tuple[OpenRouterQuoteRequest, str, str]:
        catalog.publish([catalog.normalize_beat_plan(endpoint_fixture())])
        parameters = catalog.beat_plan_parameters('beat-prompt-v1\nExact full prompt 🎵', 42)
        quote = catalog.quote(parameters)
        receipt = ledger.prepare('beat-test', quote)
        return parameters, quote.id, receipt.id

    async def test_catalog_requires_exact_provider_capabilities_and_finite_live_prices(self) -> None:
        model = catalog.normalize_beat_plan(endpoint_fixture())
        self.assertEqual(model.id, catalog.BEAT_PLAN_MODEL)
        self.assertEqual(model.kind, 'beat_plan')
        self.assertEqual([(price.unit, price.rate_usd) for price in model.prices],
            [('input_token', 0.0000004), ('output_token', 0.0000016)])
        self.assertTrue(model.supports_seed)
        self.assertEqual(model.input_character_limit, 10000)
        invalid = [endpoint_fixture(tag='azure'), endpoint_fixture(maximum=16383)]
        for capability in ('max_tokens', 'seed', 'structured_outputs', 'response_format'):
            invalid.append(endpoint_fixture(parameters=[value for value in ['max_tokens', 'seed', 'structured_outputs', 'response_format'] if value != capability]))
        for value in ('NaN', 'Infinity', '-1', '1000001'):
            invalid.append(endpoint_fixture(pricing={'prompt': value, 'completion': '0.0000016'}))
            invalid.append(endpoint_fixture(pricing={'prompt': '0.0000004', 'completion': value}))
        invalid.append(endpoint_fixture(pricing={'prompt': '0.0000004'}))
        invalid.append(endpoint_fixture(pricing={'prompt': '0.0000004', 'completion': '0.0000016', 'input_cache_read': 'NaN'}))
        for fixture in invalid:
            with self.subTest(fixture=fixture), self.assertRaises((ValueError, KeyError)):
                catalog.normalize_beat_plan(fixture)
        changed = catalog.normalize_beat_plan(endpoint_fixture(pricing={'prompt': '0.0000005', 'completion': '0.0000016'}))
        self.assertNotEqual(model.fingerprint, changed.fingerprint)

    async def test_catalog_rejects_unestimated_provider_fees_and_more_expensive_cached_input(self) -> None:
        base: JsonObject = {'prompt': '0.0000004', 'completion': '0.0000016'}
        for extra in ({'request': '1'}, {'unknown_fee': '0.0000001'}, {'discount': '0.1'},
                      {'input_cache_read': '0.0000005'}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                catalog.normalize_beat_plan(endpoint_fixture(pricing={**base, **extra}))
        model = catalog.normalize_beat_plan(endpoint_fixture(pricing={**base,
            'input_cache_read': '0.0000001', 'web_search': '0.01', 'discount': 0, 'request': '0'}))
        self.assertEqual([(price.unit, price.rate_usd) for price in model.prices],
            [('input_token', 0.0000004), ('output_token', 0.0000016)])

    async def test_quote_preserves_exact_input_and_budgets_schema_bytes_and_maximum_output(self) -> None:
        parameters, quote_id, _receipt = self.admitted()
        quote = catalog.saved_quote(quote_id)
        schema_bytes = len(json.dumps(BeatPromptScore.model_json_schema(), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8'))
        expected = (len(parameters.text.encode('utf-8')) + schema_bytes + 1024) * 0.0000004 + 16384 * 0.0000016
        self.assertAlmostEqual(quote.estimated_usd, expected)
        self.assertEqual(quote.prompt_preview, parameters.text)
        self.assertEqual(quote.transfers, ['prompt'])
        changed = catalog.beat_plan_parameters(parameters.text+' ', 42)
        with self.assertRaisesRegex(OpenRouterError, 'quote_mismatch'):
            catalog.validate_quote(quote_id, changed)
        settings.save(OpenRouterSettingsRequest(enabled=True, estimate_limit_usd=0.001))
        with self.assertRaisesRegex(OpenRouterError, 'estimate_limit_exceeded'):
            catalog.quote(parameters)
        with self.assertRaisesRegex(OpenRouterError, 'estimate_limit_exceeded'):
            catalog.validate_quote(quote_id, parameters)

    async def test_plan_rejects_unrelated_parameters_and_invalid_seed(self) -> None:
        parameters, _quote_id, _receipt = self.admitted()
        extras: list[JsonObject] = [{'duration_seconds': 4}, {'size': '1280x720'}, {'resolution': '720p'},
            {'aspect_ratio': '16:9'}, {'voice': 'voice'}, {'generate_audio': True}, {'temperature': 0.2},
            {'top_p': 0.8}, {'reference_bytes': 1, 'reference_sha256': 'a'*64},
            {'reference_transcript': 'private'}, {'source_bytes': 1, 'source_sha256': 'a'*64},
            {'workflow': 'image_edit'}, {'model_id': 'other/model'}, {'seed': None}]
        for extra in extras:
            with self.subTest(extra=extra), self.assertRaises(OpenRouterError):
                catalog.quote(OpenRouterQuoteRequest.model_validate({**parameters.model_dump(), **extra}))
        for seed in (-1, 2147483648, True):
            with self.subTest(seed=seed), self.assertRaises((ValidationError, OpenRouterError)):
                catalog.beat_plan_parameters('text', seed)
        with self.assertRaises((ValidationError, OpenRouterError)):
            catalog.beat_plan_parameters('x'*10001, 1)

    async def test_completion_wire_is_fixed_schema_route_and_receipt_records_cost(self) -> None:
        parameters, quote_id, receipt_id = self.admitted()
        calls: list[httpx.Request] = []
        def serve(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            self.assertEqual(request.method, 'POST')
            self.assertEqual(str(request.url), 'https://openrouter.ai/api/v1/chat/completions')
            self.assertEqual(json.loads(request.content), {'model': 'openai/gpt-4.1-mini',
                'messages': [{'role': 'user', 'content': parameters.text}], 'seed': 42,
                'max_tokens': 16384, 'stream': False, 'response_format': {'type': 'json_schema',
                    'json_schema': {'name': 'beat_score', 'strict': True, 'schema': BeatPromptScore.model_json_schema()}},
                'provider': {'only': ['openai'], 'allow_fallbacks': False, 'require_parameters': True}})
            return httpx.Response(200, json=completion_fixture())
        client = OpenRouterClient(transport=httpx.MockTransport(serve))
        result = await client.complete_beat_plan(receipt_id, parameters, quote_id)
        self.assertEqual(result.text, '{"raw":"retained before domain validation"}')
        self.assertEqual(result.generation_id, 'gen-beat-1')
        self.assertEqual(result.actual_cost_usd, 0.012)
        self.assertEqual(result.finish_reason, 'stop')
        receipt = ledger.get(receipt_id)
        self.assertEqual((receipt.state, receipt.remote_id, receipt.actual_cost_usd, receipt.provider_http_status),
            ('completed', 'gen-beat-1', 0.012, 200))
        with self.assertRaises(OpenRouterError):
            await client.complete_beat_plan(receipt_id, parameters, quote_id)
        self.assertEqual(len(calls), 1)
        self.assertFalse(client_module.work_busy())

    async def test_refusal_is_private_and_length_retains_text_with_completed_receipt(self) -> None:
        for fixture, expected, reason in ((completion_fixture(content=None, refusal='private provider refusal'), '', 'content_filter'),
                (completion_fixture(content='{"retained":"rejected score"}', refusal='private provider refusal'), '{"retained":"rejected score"}', 'content_filter'),
                (completion_fixture(content='{"partial":', finish_reason='length'), '{"partial":', 'length'),
                (completion_fixture(content='', finish_reason='content_filter'), '', 'content_filter')):
            with self.subTest(reason=reason):
                parameters, quote_id, receipt_id = self.admitted()
                result = await OpenRouterClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=fixture))).complete_beat_plan(receipt_id, parameters, quote_id)
                self.assertEqual(result.text, expected)
                self.assertEqual(result.finish_reason, reason)
                self.assertEqual(ledger.get(receipt_id).state, 'completed')

    async def test_result_callback_retains_paid_text_before_receipt_finalization_failure(self) -> None:
        parameters, quote_id, receipt_id = self.admitted()
        retained: list[BeatPlanResult] = []
        def retain(result: BeatPlanResult) -> None:
            self.assertEqual(ledger.get(receipt_id).state, 'submitting')
            retained.append(result)
        client = OpenRouterClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=completion_fixture())))
        with patch.object(ledger, 'update', side_effect=OpenRouterError('provider_storage_unavailable')):
            with self.assertRaisesRegex(OpenRouterError, 'submission_unknown'):
                await client.complete_beat_plan(receipt_id, parameters, quote_id, on_result=retain)
        self.assertEqual(len(retained), 1)
        self.assertEqual(retained[0].text, '{"raw":"retained before domain validation"}')
        self.assertEqual(retained[0].generation_id, 'gen-beat-1')
        self.assertEqual(retained[0].actual_cost_usd, 0.012)
        self.assertEqual(retained[0].finish_reason, 'stop')
        self.assertFalse(client_module.work_busy())

    async def test_invalid_or_incomplete_response_stays_unknown_without_retry(self) -> None:
        for fixture in ({}, completion_fixture(finish_reason=None), completion_fixture(cost='0.1'),
                completion_fixture(content='x'*(256*1024+1)), completion_fixture(cost=float('inf'))):
            with self.subTest(fixture=str(fixture)[:80]):
                parameters, quote_id, receipt_id = self.admitted()
                calls = 0
                def serve(_request: httpx.Request) -> httpx.Response:
                    nonlocal calls
                    calls += 1
                    return httpx.Response(200, content=json.dumps(fixture).encode())
                with self.assertRaisesRegex(OpenRouterError, 'submission_unknown'):
                    await OpenRouterClient(transport=httpx.MockTransport(serve)).complete_beat_plan(receipt_id, parameters, quote_id)
                self.assertEqual(calls, 1)
                self.assertEqual(ledger.get(receipt_id).state, 'submission_unknown')
                self.assertFalse(client_module.work_busy())

    async def test_http_rejection_disconnect_and_cancellation_never_retry(self) -> None:
        for mode in ('rejected', 'disconnect', 'cancelled'):
            with self.subTest(mode=mode):
                parameters, quote_id, receipt_id = self.admitted()
                calls = 0
                def serve(request: httpx.Request) -> httpx.Response:
                    nonlocal calls
                    calls += 1
                    if mode == 'disconnect': raise httpx.ReadError('synthetic disconnect', request=request)
                    if mode == 'cancelled': raise asyncio.CancelledError()
                    return httpx.Response(402, json={'error': {'message': 'insufficient credits'}})
                with self.assertRaises(asyncio.CancelledError if mode == 'cancelled' else OpenRouterError):
                    await OpenRouterClient(transport=httpx.MockTransport(serve)).complete_beat_plan(receipt_id, parameters, quote_id)
                self.assertEqual(calls, 1)
                self.assertEqual(ledger.get(receipt_id).state, 'failed' if mode == 'rejected' else 'submission_unknown')
                self.assertFalse(client_module.work_busy())

    async def test_optional_planner_catalog_does_not_disable_existing_media(self) -> None:
        for available in (False, True):
            with self.subTest(available=available):
                calls: list[tuple[str, str, str | None]] = []
                def serve(request: httpx.Request) -> httpx.Response:
                    calls.append((request.method, str(request.url), request.headers.get('authorization')))
                    if request.url.path.endswith('/models/openai/gpt-4.1-mini/endpoints'):
                        return httpx.Response(200, json=endpoint_fixture()) if available else httpx.Response(404)
                    if '/images/' in request.url.path: return httpx.Response(404)
                    return httpx.Response(200, json={'data': []})
                result = await OpenRouterClient(transport=httpx.MockTransport(serve)).refresh_catalog()
                self.assertEqual([model.kind for model in result.models], ['beat_plan'] if available else [])
                self.assertIn(('GET', 'https://openrouter.ai/api/v1/models/openai/gpt-4.1-mini/endpoints', None), calls)


if __name__ == '__main__':
    unittest.main()
