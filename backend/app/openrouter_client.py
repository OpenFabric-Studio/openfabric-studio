"""Fixed-origin, bounded OpenRouter media calls; there are no paid retries."""
from __future__ import annotations
import asyncio
import base64
import binascii
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import threading
import unicodedata
from collections.abc import AsyncIterator, Callable
from typing import Literal
import httpx
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from . import openrouter_catalog as catalog, openrouter_requests as ledger, openrouter_settings as settings, openrouter_credentials as credentials
from .contracts import JsonObject, JsonValue
from .clip_host_contracts import HostedClip
from .job_lifecycle import await_cleanup
from .openrouter_contracts import OpenRouterCatalog, OpenRouterConnection, OpenRouterModel, OpenRouterMusicRequest, OpenRouterQuoteRequest, OpenRouterSpeechRequest, OpenRouterVideoRequest, OpenRouterVideoJob, OpenRouterImageEditRequest, OpenRouterVideoEditRequest, Usd
from .openrouter_errors import OpenRouterError, rejection_code

_ORIGIN = 'https://openrouter.ai'
_BASE = _ORIGIN+'/api/v1'
_JSON_LIMIT = 4*1024*1024
_IMAGE_LIMIT = 32*1024*1024
_IMAGE_JSON_LIMIT = 44*1024*1024
_AUDIO_LIMIT = 64*1024*1024
_AUDIO_BASE64_LIMIT = 4*((_AUDIO_LIMIT+2)//3)
# Music providers may deliver the entire song in a single SSE event.
_MUSIC_EVENT_LIMIT = _AUDIO_BASE64_LIMIT+65536
_VIDEO_LIMIT = 512*1024*1024
_SSE_LIMIT = 192*1024*1024
_REJECTION_LIMIT = 16*1024
_REJECTION_TIMEOUT = 5.0
_BEAT_PLAN_TEXT_LIMIT = 256*1024
_READ_TRANSIENT_HTTP = frozenset({408, 429, 500, 502, 503, 504})
_LOG = logging.getLogger(__name__)
_ACTIVE: set[asyncio.Task[object]] = set()
_REGISTRY_LOCK = threading.RLock()
_STOPPING = False
_json: TypeAdapter[JsonObject] = TypeAdapter(JsonObject)

@dataclass(frozen=True)
class AudioResult:
    data: bytes
    format: Literal['mp3','wav']
    generation_id: str | None = None
    actual_cost_usd: float | None = None
    transcript: str = ''

@dataclass(frozen=True)
class BeatPlanResult:
    text: str
    generation_id: str | None = None
    actual_cost_usd: float | None = None
    finish_reason: Literal['stop','length','content_filter'] = 'stop'

@dataclass(frozen=True)
class VideoDownload:
    bytes: int
    sha256: str

@dataclass(frozen=True)
class ImageResult:
    data: bytes
    media_type: Literal['image/png','image/jpeg','image/webp']
    generation_id: str | None = None
    actual_cost_usd: float | None = None

class _Wire(BaseModel):
    model_config=ConfigDict(extra='ignore',allow_inf_nan=False)
class _Usage(_Wire):
    model_config=ConfigDict(extra='ignore',strict=True,allow_inf_nan=False)
    cost: Usd | None = None
class _BeatPlanMessage(_Wire):
    model_config=ConfigDict(extra='ignore',strict=True,allow_inf_nan=False)
    content: str | None = Field(max_length=_BEAT_PLAN_TEXT_LIMIT)
    refusal: str | None = Field(default=None,max_length=16000)
class _BeatPlanChoice(_Wire):
    model_config=ConfigDict(extra='ignore',strict=True,allow_inf_nan=False)
    index: Literal[0] = 0
    message: _BeatPlanMessage
    finish_reason: Literal['stop','length','content_filter']
class _BeatPlanResponse(_Wire):
    model_config=ConfigDict(extra='ignore',strict=True,allow_inf_nan=False)
    id: str | None = Field(default=None,min_length=1,max_length=160,pattern=r'^[A-Za-z0-9_-]+$')
    choices: list[_BeatPlanChoice] = Field(min_length=1,max_length=1)
    usage: _Usage | None = None
class _Remote(_Wire):
    id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,160}$')
    status: Literal['pending','queued','in_progress','processing','completed','failed','cancelled','expired']
    progress: float | None = Field(default=None,ge=0,le=100)
    usage: _Usage | None = None
class _KeyData(_Wire):
    limit: Usd | None = None
    limit_remaining: Usd | None = None
    usage: Usd = 0
    is_free_tier: bool = False
class _Key(_Wire):
    data: _KeyData
class _ImageData(_Wire):
    model_config=ConfigDict(extra='ignore',strict=True,allow_inf_nan=False)
    b64_json: str = Field(min_length=1,max_length=4*((_IMAGE_LIMIT+2)//3))
    media_type: Literal['image/png','image/jpeg','image/webp'] | None = None
class _ImageResponse(_Wire):
    data: list[_ImageData] = Field(min_length=1,max_length=1)
    usage: _Usage | None = None
class _RejectionDetails(_Wire):
    model_config=ConfigDict(extra='ignore',strict=True,allow_inf_nan=False)
    message: str | None = Field(default=None,max_length=_REJECTION_LIMIT)
    code: str | int | None = None
class _RejectionBody(_Wire):
    error: _RejectionDetails | None = None
class _AudioDelta(_Wire):
    data: str = Field(default='',max_length=_AUDIO_BASE64_LIMIT)
    transcript: str = Field(default='',max_length=16000)
class _Delta(_Wire):
    audio: _AudioDelta | None = None
class _Choice(_Wire):
    index: int = Field(default=0,ge=0,le=3)
    delta: _Delta = Field(default_factory=_Delta)
    finish_reason: str | None = Field(default=None,max_length=40)
class _Chunk(_Wire):
    id: str | None = Field(default=None,max_length=160,pattern=r'^[A-Za-z0-9_-]+$')
    choices: list[_Choice] = Field(default_factory=list,max_length=4)
    usage: _Usage | None = None
    error: JsonObject | None = None


def _remote_id(value: str) -> str:
    if re.fullmatch(r'[A-Za-z0-9_-]{1,160}',value) is None: raise OpenRouterError('provider_response_invalid')
    return value

def _remote(value: JsonObject) -> OpenRouterVideoJob:
    try:
        wire=_Remote.model_validate(value)
        # Provider URLs are advisory metadata, never request destinations. The
        # official response permits external delivery URLs; poll/download use
        # only our fixed OpenRouter paths and the validated remote identity.
        status: Literal['pending','queued','processing','completed','failed','cancelled','expired']
        status='processing' if wire.status=='in_progress' else wire.status
        return OpenRouterVideoJob(id=wire.id,status=status,progress=wire.progress,actual_cost_usd=wire.usage.cost if wire.usage else None)
    except (ValidationError,ValueError) as error: raise OpenRouterError('provider_response_invalid') from error

def _http_error(status: int) -> OpenRouterError:
    code=rejection_code(status) or 'provider_request_failed'
    return OpenRouterError(code,409 if status in {402,429} else 503,provider_http_status=status)

def _read_retry_delay(attempt: int, retry_after: str) -> float | None:
    delay = float(2 ** attempt)
    value = retry_after.strip()
    if not value: return delay
    if len(value) > 128: return None
    if value.isascii() and value.isdigit():
        requested = float(value)
    else:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None: return delay
            requested = (when - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError): return delay
    # A long server delay ends this read; truncating it would retry too early.
    return max(delay, requested) if requested <= 30 else None

def _diagnostic_text(value: str) -> str:
    return ''.join(character for character in value if unicodedata.category(character)[0]!='C'
        and unicodedata.category(character) not in {'Zl','Zp'})

def _redact_patterns(value: str) -> str:
    text=re.sub(r'(?i)\bbearer\s*[^\s\"\'<>]+','[redacted]',value)
    text=re.sub(r'(?i)\bsk-[A-Za-z0-9_-]+','[redacted]',text)
    text=re.sub(r'(?i)\bdata:[^\s\"\'<>]+','[redacted]',text)
    return re.sub(r'(?i)\b(?:[A-Za-z][A-Za-z0-9+.-]*://|www\.)[^\s\"\'<>]+','[redacted]',text)

def _redacted_detail(value: str, payload: JsonObject | None, credential: str, *, limit: int) -> str:
    text=_diagnostic_text(value)
    private={credential} if credential else set()
    pending: list[JsonValue]=list(payload.values()) if payload else []
    while pending:
        item=pending.pop()
        if isinstance(item,str):
            # A longer value cannot fit in this bounded response. Data URI/URL
            # patterns below also remove ordinary truncated media references.
            if item and len(item)<=_REJECTION_LIMIT: private.add(item)
        elif isinstance(item,dict): pending.extend(item.values())
        elif isinstance(item,list): pending.extend(item)
    # Remove credential/URI shapes first: a short payload string such as "data"
    # must not break a URL prefix before the corresponding filter sees it.
    text=_redact_patterns(text)
    variants: set[str]=set()
    for item in private:
        # The provider may embed a JSON scalar in its decoded message. Construct
        # both escaped spellings before removing actual control characters.
        for variant in (item,json.dumps(item,ensure_ascii=True)[1:-1],json.dumps(item,ensure_ascii=False)[1:-1]):
            # Match the same filtered value when a private prompt contains a URI.
            variants.add(_redact_patterns(_diagnostic_text(variant)))
    for item in sorted(variants,key=len,reverse=True):
        if item: text=text.replace(item,'[redacted]')
    return ' '.join(text.split())[:limit]

class OpenRouterClient:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None=None) -> None:
        self.transport=transport

    @asynccontextmanager
    async def _session(self, *, authenticated: bool) -> AsyncIterator[httpx.AsyncClient]:
        if _STOPPING: raise OpenRouterError('provider_stopping')
        headers={'X-Title':'OpenFabric Studio'}
        if authenticated:
            key,_source=credentials.resolve()
            if key is None: raise OpenRouterError('credential_required',409)
            # A configured environment key is also an untrusted header boundary.
            if not re.fullmatch(r'[A-Za-z0-9_-]{16,512}',key): raise OpenRouterError('credential_invalid',409)
            headers['Authorization']='Bearer '+key
        task: asyncio.Task[object] | None=asyncio.current_task()
        if task is None: raise OpenRouterError('provider_stopping')
        with _REGISTRY_LOCK: _ACTIVE.add(task)
        client=httpx.AsyncClient(base_url=_BASE,headers=headers,follow_redirects=False,trust_env=False,transport=self.transport,timeout=httpx.Timeout(120,connect=10,write=30,pool=10))
        try:
            yield client
        finally:
            try: await await_cleanup(client.aclose())
            finally:
                with _REGISTRY_LOCK: _ACTIVE.discard(task)

    async def _json_request(self, method: str, path: str, *, payload: JsonObject | None=None, authenticated: bool=True, limit: int | None=None, receipt_id: str | None=None) -> JsonObject:
        try:
            async with asyncio.timeout(180), self._session(authenticated=authenticated) as client:
                attempt = 0
                while True:
                    try:
                        async with client.stream(method,_BASE+path,json=payload) as response:
                            if receipt_id is not None: ledger.record_http_status(receipt_id,response.status_code)
                            if not 200<=response.status_code<300:
                                if receipt_id is not None: await self._log_rejection(response,payload,receipt_id)
                                response.raise_for_status()
                            data=await self._read(response,_JSON_LIMIT if limit is None else limit)
                            return _json.validate_json(data)
                    except (httpx.HTTPStatusError, httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError) as error:
                        failed_response = error.response if isinstance(error, httpx.HTTPStatusError) else None
                        if method != 'GET' or receipt_id is not None or attempt >= 2:
                            raise
                        if failed_response is not None and failed_response.status_code not in _READ_TRANSIENT_HTTP:
                            raise
                        delay = _read_retry_delay(attempt, failed_response.headers.get('retry-after', '') if failed_response is not None else '')
                        if delay is None: raise
                        attempt += 1
                        await asyncio.sleep(delay)
        except OpenRouterError: raise
        except httpx.HTTPStatusError as error: raise _http_error(error.response.status_code) from error
        except (httpx.HTTPError,TimeoutError) as error: raise OpenRouterError('provider_unavailable') from error
        except (ValidationError,ValueError) as error: raise OpenRouterError('provider_response_invalid') from error

    async def _read(self, response: httpx.Response, limit: int) -> bytes:
        data=bytearray()
        async for chunk in response.aiter_bytes(min(65536,limit+1)):
            if len(data)+len(chunk)>limit: raise OpenRouterError('provider_output_too_large')
            data.extend(chunk)
        if not data: raise OpenRouterError('provider_response_invalid')
        return bytes(data)

    async def _log_rejection(self, response: httpx.Response, payload: JsonObject | None, receipt_id: str) -> None:
        message='unavailable'; code='unavailable'
        try:
            async with asyncio.timeout(_REJECTION_TIMEOUT):
                wire=_RejectionBody.model_validate_json(await self._read(response,_REJECTION_LIMIT))
            if wire.error is not None:
                authorization=response.request.headers.get('authorization','')
                credential=authorization[7:] if authorization.startswith('Bearer ') else ''
                if wire.error.message is not None:
                    message=_redacted_detail(wire.error.message,payload,credential,limit=1000)
                if wire.error.code is not None:
                    code=_redacted_detail(str(wire.error.code),payload,credential,limit=128)
        except (httpx.HTTPError,TimeoutError,OpenRouterError,OSError,ValueError):
            # Diagnostics never change what the already received headers prove.
            # Never log a raw body, parser exception, or arbitrary error metadata.
            pass
        finally:
            _LOG.warning('OpenRouter HTTP rejection status=%s receipt=%s code=%s message=%s',
                response.status_code,receipt_id,code,message)

    async def connection(self) -> OpenRouterConnection:
        try: key=_Key.model_validate(await self._json_request('GET','/key'))
        except ValidationError as error: raise OpenRouterError('provider_response_invalid') from error
        return OpenRouterConnection(connected=True,limit_usd=key.data.limit,limit_remaining_usd=key.data.limit_remaining,usage_usd=key.data.usage,is_free_tier=key.data.is_free_tier,checked_at=catalog.now())

    async def refresh_catalog(self) -> OpenRouterCatalog:
        try:
            video=catalog.normalize_video(await self._json_request('GET','/videos/models',authenticated=False))
            speech=catalog.normalize_audio(await self._json_request('GET','/models?output_modalities=speech',authenticated=False),'speech')
            music=catalog.normalize_audio(await self._json_request('GET','/models?output_modalities=audio',authenticated=False),'music')
            images: list[OpenRouterModel]=[]
            try:
                images.append(catalog.normalize_image_edit(await self._json_request('GET','/images/models/bytedance-seed/seedream-4.5/endpoints',authenticated=False)))
            except (OpenRouterError,ValueError):
                # Missing optional editing metadata must not disable other models.
                pass
            reviewed=[]
            for model in speech:
                endpoints=await self._json_request('GET',f'/models/{model.id}/endpoints',authenticated=False)
                reviewed.append(catalog.apply_endpoints(model,endpoints))
            plans: list[OpenRouterModel]=[]
            try:
                plans.append(catalog.normalize_beat_plan(await self._json_request('GET',f'/models/{catalog.BEAT_PLAN_MODEL}/endpoints',authenticated=False)))
            except (OpenRouterError,ValueError,KeyError):
                # Optional planning must not disable existing media capabilities.
                pass
            return catalog.publish([*video,*reviewed,*music,*images,*plans])
        except (ValidationError,ValueError,KeyError) as error: raise OpenRouterError('catalog_invalid') from error

    def _begin(self, receipt_id: str, quote_id: str, body: OpenRouterQuoteRequest, before_submit: Callable[[], None] | None = None) -> None:
        if _STOPPING: raise OpenRouterError('provider_stopping')
        if not settings.load().enabled: raise OpenRouterError('provider_disabled',409)
        quote=catalog.validate_quote(quote_id,body)
        receipt=ledger.get(receipt_id)
        if receipt.model_id!=quote.model_id or receipt.model_fingerprint!=quote.model_fingerprint or receipt.kind!=quote.kind:
            raise OpenRouterError('quote_mismatch',409)
        # Resolve before intent becomes ambiguous, but never persist this value.
        key,_source=credentials.resolve()
        if key is None: raise OpenRouterError('credential_required',409)
        if not re.fullmatch(r'[A-Za-z0-9_-]{16,512}',key): raise OpenRouterError('credential_invalid',409)
        if before_submit is not None: before_submit()
        ledger.begin_submit(receipt_id,quote_id,quote.request_fingerprint)
        catalog.consume_quote(quote_id)

    def _failed(self, receipt_id: str, error: BaseException) -> OpenRouterError:
        # Only explicit HTTP rejection is a confirmed failure. Invalid bodies,
        # interrupted streams and disconnects can follow paid acceptance.
        provider_status=error.provider_http_status if isinstance(error,OpenRouterError) else None
        if provider_status is None:
            try: provider_status=ledger.get(receipt_id).provider_http_status
            except OpenRouterError: pass
        confirmed_code=rejection_code(provider_status)
        certain=confirmed_code is not None
        code=confirmed_code or 'submission_unknown'
        try: ledger.update(receipt_id,state='failed' if certain else 'submission_unknown',error_code=code,provider_http_status=provider_status)
        except OpenRouterError: pass
        return OpenRouterError(code,409 if certain else 503,provider_http_status=provider_status)

    async def complete_beat_plan(self, receipt_id: str, parameters: OpenRouterQuoteRequest, quote_id: str, *, on_result: Callable[[BeatPlanResult], None] | None = None) -> BeatPlanResult:
        if parameters.kind!='beat_plan': raise OpenRouterError('beat_plan_parameters_unsupported',422)
        self._begin(receipt_id,quote_id,parameters)
        payload: JsonObject={'model':catalog.BEAT_PLAN_MODEL,'messages':[{'role':'user','content':parameters.text}],
            'seed':parameters.seed,'max_tokens':catalog.BEAT_PLAN_MAX_TOKENS,'stream':False,
            'response_format':{'type':'json_schema','json_schema':{'name':'beat_score','strict':True,'schema':catalog.BEAT_PLAN_SCHEMA}},
            'provider':{'only':['openai'],'allow_fallbacks':False,'require_parameters':True}}
        try:
            wire=_BeatPlanResponse.model_validate(await self._json_request('POST','/chat/completions',payload=payload,limit=2*1024*1024,receipt_id=receipt_id))
            choice=wire.choices[0]
            cost=wire.usage.cost if wire.usage is not None else None
            result=BeatPlanResult(text=choice.message.content or '',generation_id=wire.id,actual_cost_usd=cost,
                finish_reason='content_filter' if choice.message.refusal is not None else choice.finish_reason)
            if on_result is not None: on_result(result)
            ledger.update(receipt_id,state='completed',remote_id=wire.id,actual_cost_usd=cost)
            return result
        except asyncio.CancelledError as error:
            self._failed(receipt_id,error)
            raise
        except (OpenRouterError,OSError,ValueError) as error: raise self._failed(receipt_id,error) from error

    async def submit_video(self, receipt_id: str, body: OpenRouterVideoRequest, quote_id: str) -> OpenRouterVideoJob:
        self._begin(receipt_id,quote_id,catalog.video_parameters(body))
        payload=_json.validate_json(body.model_dump_json(exclude={'reference_image'},exclude_none=True))
        if body.reference_image:
            payload['frame_images']=[{'type':'image_url','image_url':{'url':body.reference_image},'frame_type':'first_frame'}]
        try:
            result=_remote(await self._json_request('POST','/videos',payload=payload,receipt_id=receipt_id))
            ledger.update(receipt_id,state='submitted',remote_id=result.id,actual_cost_usd=result.actual_cost_usd)
            return result
        except asyncio.CancelledError as error:
            self._failed(receipt_id,error)
            raise
        except (OpenRouterError,OSError,ValueError) as error: raise self._failed(receipt_id,error) from error

    async def submit_image_edit(self, receipt_id: str, body: OpenRouterImageEditRequest, quote_id: str) -> ImageResult:
        self._begin(receipt_id,quote_id,catalog.image_parameters(body))
        payload: JsonObject={'model':body.model,'prompt':body.prompt,'n':1,'resolution':'2K',
            'aspect_ratio':body.aspect_ratio,'seed':body.seed,'provider':{'only':['seed'],'allow_fallbacks':False},
            'input_references':[{'type':'image_url','image_url':{'url':body.source_frame}},
                {'type':'image_url','image_url':{'url':body.reference_image}}]}
        try:
            wire=_ImageResponse.model_validate(await self._json_request('POST','/images',payload=payload,limit=_IMAGE_JSON_LIMIT,receipt_id=receipt_id))
            data=base64.b64decode(wire.data[0].b64_json,validate=True)
            if not data or len(data)>_IMAGE_LIMIT: raise OpenRouterError('provider_output_too_large')
            with Image.open(io.BytesIO(data)) as image:
                if image.width*image.height>16777216: raise OpenRouterError('provider_output_too_large')
                media_type: Literal['image/png','image/jpeg','image/webp']
                if image.format=='PNG': media_type='image/png'
                elif image.format=='JPEG': media_type='image/jpeg'
                elif image.format=='WEBP': media_type='image/webp'
                else: raise OpenRouterError('provider_response_invalid')
                image.verify()
            if wire.data[0].media_type not in (None,media_type): raise OpenRouterError('provider_response_invalid')
            cost=wire.usage.cost if wire.usage is not None else None
            ledger.update(receipt_id,state='completed',actual_cost_usd=cost)
            return ImageResult(data=data,media_type=media_type,actual_cost_usd=cost)
        except asyncio.CancelledError as error:
            self._failed(receipt_id,error)
            raise
        except (OpenRouterError,OSError,ValueError,SyntaxError,Image.DecompressionBombError) as error:
            raise self._failed(receipt_id,error) from error

    async def submit_video_edit(self, receipt_id: str, body: OpenRouterVideoEditRequest, quote_id: str, *, hosted: HostedClip) -> OpenRouterVideoJob:
        parameters=catalog.video_edit_parameters(body)
        checked=HostedClip.model_validate(hosted.model_dump())
        if checked.receipt_id!=receipt_id or checked.source_sha256!=parameters.source_sha256:
            raise OpenRouterError('request_mismatch',409)
        if checked.expires_at<=datetime.now(timezone.utc)+timedelta(minutes=1):
            raise OpenRouterError('clip_host_expired',409)
        self._begin(receipt_id,quote_id,parameters)
        payload: JsonObject={'model':body.model,'prompt':body.prompt,
            'input_references':[{'type':'video_url','video_url':{'url':checked.url}}],
            'provider':{'options':{'runway':{'parameters':{'keyframes':[{'seconds':0,'uri':body.reference_image}]}}}}}
        if body.seed is not None: payload['seed']=body.seed
        try:
            result=_remote(await self._json_request('POST','/videos',payload=payload,receipt_id=receipt_id))
            ledger.update(receipt_id,state='submitted',remote_id=result.id,actual_cost_usd=result.actual_cost_usd)
            return result
        except asyncio.CancelledError as error:
            self._failed(receipt_id,error)
            raise
        except (OpenRouterError,OSError,ValueError) as error: raise self._failed(receipt_id,error) from error

    async def poll_video(self, remote_id: str) -> OpenRouterVideoJob:
        identifier=_remote_id(remote_id)
        result=_remote(await self._json_request('GET',f'/videos/{identifier}'))
        if result.id!=identifier: raise OpenRouterError('provider_response_invalid')
        return result

    async def download_video(self, remote_id: str, dest: Path) -> VideoDownload:
        identifier=_remote_id(remote_id)
        if dest.is_symlink() or dest.exists(): raise OpenRouterError('provider_output_exists',409)
        created=False
        try:
            async with asyncio.timeout(300), self._session(authenticated=True) as client, client.stream('GET',f'{_BASE}/videos/{identifier}/content?index=0') as response:
                if not 200<=response.status_code<300: raise _http_error(response.status_code)
                if response.headers.get('content-type','').split(';')[0] not in {'video/mp4','application/octet-stream'}: raise OpenRouterError('provider_response_invalid')
                count=0; checksum=hashlib.sha256()
                with dest.open('xb') as handle:
                    created=True
                    async for chunk in response.aiter_bytes(65536):
                        count+=len(chunk)
                        if count>_VIDEO_LIMIT: raise OpenRouterError('provider_output_too_large')
                        handle.write(chunk); checksum.update(chunk)
                    if not count: raise OpenRouterError('provider_response_invalid')
                    handle.flush(); os.fsync(handle.fileno())
                return VideoDownload(bytes=count,sha256=checksum.hexdigest())
        except (httpx.HTTPError,TimeoutError) as error: raise OpenRouterError('provider_unavailable') from error
        except OSError as error: raise OpenRouterError('provider_storage_unavailable') from error
        finally:
            # Domain validates the uniquely owned staging file before publication.
            # Failed/canceled downloads must leave no partial media.
            import sys
            if created and sys.exc_info()[0] is not None:
                try: dest.unlink(missing_ok=True)
                except OSError: pass

    async def speech(self, receipt_id: str, body: OpenRouterSpeechRequest, quote_id: str, *, before_submit: Callable[[], None] | None = None) -> AudioResult:
        self._begin(receipt_id,quote_id,catalog.speech_parameters(body),before_submit)
        payload: JsonObject={'model':body.model,'input':body.input,'response_format':'mp3'}
        if body.voice is not None: payload['voice']=body.voice
        if body.reference_audio is not None:
            parts: list[JsonObject]=[{'type':'input_audio','input_audio':{'data':body.reference_audio}}]
            if body.reference_transcript is not None: parts.append({'type':'text','text':body.reference_transcript})
            payload['input_references']=list(parts)
        try:
            async with asyncio.timeout(300), self._session(authenticated=True) as client, client.stream('POST',_BASE+'/audio/speech',json=payload) as response:
                ledger.record_http_status(receipt_id,response.status_code)
                if not 200<=response.status_code<300:
                    await self._log_rejection(response,payload,receipt_id)
                    raise _http_error(response.status_code)
                if response.headers.get('content-type','').split(';')[0]!='audio/mpeg': raise OpenRouterError('provider_response_invalid')
                data=await self._read(response,_AUDIO_LIMIT)
                generation=response.headers.get('x-generation-id')
                if generation is not None: _remote_id(generation)
                ledger.update(receipt_id,state='completed',remote_id=generation)
                return AudioResult(data=data,format='mp3',generation_id=generation)
        except asyncio.CancelledError as error:
            self._failed(receipt_id,error); raise
        except (httpx.HTTPError,TimeoutError,OpenRouterError,ValueError) as error: raise self._failed(receipt_id,error) from error

    async def complete_music(self, receipt_id: str, body: OpenRouterMusicRequest, quote_id: str) -> AudioResult:
        parameters=catalog.music_parameters(body)
        self._begin(receipt_id,quote_id,parameters)
        payload: JsonObject={'model':body.model,'messages':[{'role':'user','content':parameters.text}],
            'stream':True,'modalities':['text','audio'],'audio':{'format':'mp3'}}
        if body.seed is not None: payload['seed']=body.seed
        if body.temperature is not None: payload['temperature']=body.temperature
        if body.top_p is not None: payload['top_p']=body.top_p
        try:
            async with asyncio.timeout(600), self._session(authenticated=True) as client, client.stream('POST',_BASE+'/chat/completions',json=payload) as response:
                ledger.record_http_status(receipt_id,response.status_code)
                if not 200<=response.status_code<300:
                    await self._log_rejection(response,payload,receipt_id)
                    raise _http_error(response.status_code)
                if response.headers.get('content-type','').split(';')[0]!='text/event-stream': raise OpenRouterError('provider_response_invalid')
                result=await self._music_stream(response)
                ledger.update(receipt_id,state='completed',remote_id=result.generation_id,actual_cost_usd=result.actual_cost_usd)
                return result
        except asyncio.CancelledError as error:
            self._failed(receipt_id,error); raise
        except (httpx.HTTPError,TimeoutError,OpenRouterError,ValueError) as error: raise self._failed(receipt_id,error) from error

    async def _music_stream(self, response: httpx.Response) -> AudioResult:
        buffer=bytearray(); search_from=0; fragments: list[str]=[]; encoded_size=0
        transcript=''; generation: str | None=None; cost: float | None=None; done=False; received=0
        async for incoming in response.aiter_bytes(65536):
            received+=len(incoming)
            if received>_SSE_LIMIT: raise OpenRouterError('provider_output_too_large')
            buffer.extend(incoming)
            while True:
                newline=buffer.find(b'\n',search_from)
                if newline<0:
                    search_from=len(buffer); break
                if newline>_MUSIC_EVENT_LIMIT: raise OpenRouterError('provider_output_too_large')
                line=buffer[:newline].rstrip(b'\r'); del buffer[:newline+1]; search_from=0
                if not line.startswith(b'data:'): continue
                content=line[5:].strip()
                if content==b'[DONE]': done=True; continue
                if done: raise OpenRouterError('provider_response_invalid')
                try: chunk=_Chunk.model_validate_json(content)
                except ValidationError as error: raise OpenRouterError('provider_response_invalid') from error
                if chunk.error or any(choice.finish_reason=='error' for choice in chunk.choices): raise OpenRouterError('provider_request_failed')
                if chunk.id:
                    if generation is not None and generation!=chunk.id: raise OpenRouterError('provider_response_invalid')
                    generation=chunk.id
                if chunk.usage and chunk.usage.cost is not None: cost=chunk.usage.cost
                for choice in chunk.choices:
                    if choice.index!=0: raise OpenRouterError('provider_response_invalid')
                    audio=choice.delta.audio
                    if audio is None: continue
                    encoded_size+=len(audio.data)
                    if encoded_size>4*((_AUDIO_LIMIT+2)//3) or len(transcript)+len(audio.transcript)>16000: raise OpenRouterError('provider_output_too_large')
                    if audio.data: fragments.append(audio.data)
                    transcript+=audio.transcript
            if len(buffer)>_MUSIC_EVENT_LIMIT: raise OpenRouterError('provider_output_too_large')
        if buffer.strip() or not done or not fragments: raise OpenRouterError('provider_response_invalid')
        # SSE fragments can split a base64 quartet; decode only the joined value.
        try: data=base64.b64decode(''.join(fragments),validate=True)
        except ValueError as error: raise OpenRouterError('provider_response_invalid') from error
        if len(data)>_AUDIO_LIMIT: raise OpenRouterError('provider_output_too_large')
        if not data: raise OpenRouterError('provider_response_invalid')
        return AudioResult(data=data,format='mp3',generation_id=generation,actual_cost_usd=cost,transcript=transcript)


def work_busy() -> bool:
    with _REGISTRY_LOCK: return bool(_ACTIVE)

def start() -> None:
    global _STOPPING
    ledger.recover()
    _STOPPING=False

async def _cancel_and_drain(task: asyncio.Task[object]) -> None:
    # This coroutine always executes on the HTTP owner's loop, including
    # asyncio.run loops inside synchronous speech synthesis worker threads.
    if not task.done() and not task.cancelling(): task.cancel()
    await asyncio.gather(task,return_exceptions=True)

async def shutdown() -> None:
    global _STOPPING
    _STOPPING=True
    current=asyncio.current_task(); own_loop=asyncio.get_running_loop()
    with _REGISTRY_LOCK: tasks=tuple(task for task in _ACTIVE if task is not current)
    waits: list[asyncio.Future[None] | asyncio.Task[None]]=[]
    for task in tasks:
        if task.done(): continue
        loop=task.get_loop()
        if loop is own_loop:
            waits.append(asyncio.create_task(_cancel_and_drain(task)))
        else:
            if loop.is_closed(): raise OpenRouterError('provider_worker_unverified')
            future=asyncio.run_coroutine_threadsafe(_cancel_and_drain(task),loop)
            waits.append(asyncio.wrap_future(future))
    if waits: await await_cleanup(asyncio.gather(*waits,return_exceptions=True))
