"""Bounded same-origin API for ACE Music V1 Flash generation jobs."""
from __future__ import annotations

from collections.abc import Callable, Coroutine
import asyncio
import logging
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.responses import Response
from starlette.types import Message

from .. import ace_music_jobs, ace_music_runtime, music_terms
from ..ace_music_contracts import AceMusicError, AceMusicEngineStatus, AceMusicJob, AceMusicJobs, AceMusicRequest
from .routes_music_terms import require_usage
from ..module_security import require_local_origin

logger = logging.getLogger(__name__)


class AceMusicRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def bounded(request: Request) -> Response:
            if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
                require_local_origin(request)
            count = 0

            async def receive() -> Message:
                nonlocal count
                message = await request.receive()
                if message['type'] == 'http.request':
                    body: object = message.get('body', b'')
                    if isinstance(body, bytes):
                        count += len(body)
                    if count > 131072:
                        raise HTTPException(413, 'ace_music_request_too_large')
                return message

            try:
                return await handler(Request(request.scope, receive))
            except RequestValidationError as error:
                raise HTTPException(422, 'ace_music_request_invalid') from error
            except AceMusicError as error:
                raise HTTPException(error.status, error.code) from error
            except (OSError, ValueError, sqlite3.Error) as error:
                logger.exception('ACE Music API storage failure')
                raise HTTPException(503, 'ace_music_storage_unavailable') from error
        return bounded


router = APIRouter(prefix='/api/ace-music', tags=['ace-music'], route_class=AceMusicRoute)


@router.get('/engine', response_model=AceMusicEngineStatus)
async def engine() -> AceMusicEngineStatus:
    # Status polling must never block the event loop on a large rehash:
    # a receipt mismatch forces a full weights verification, so run the
    # synchronous readiness evaluations in a worker thread.
    supported, installed, detail = await asyncio.to_thread(ace_music_runtime.engine_status)
    busy = ace_music_jobs.work_busy()
    return AceMusicEngineStatus(
        id='ace_music',
        supported=supported,
        installed=installed,
        weights_ready=installed and await asyncio.to_thread(_weights_ready),
        runtime='MLX 4-bit',
        detail=detail,
        busy=busy,
        terms_allowed=music_terms.snapshot('ace_music', 'generation').allowed,
    )


def _weights_ready() -> bool:
    from .. import module_ace_music
    from ..module_catalog import configured_environment
    return module_ace_music.weights_ready(configured_environment())


@router.get('/jobs', response_model=AceMusicJobs)
async def jobs() -> AceMusicJobs:
    return ace_music_jobs.list_jobs()


@router.post('/jobs', response_model=AceMusicJob)
async def submit(body: AceMusicRequest) -> AceMusicJob:
    require_usage('ace_music', 'generation')
    return await ace_music_jobs.submit(body)


@router.get('/jobs/{identifier}', response_model=AceMusicJob)
async def job(identifier: str) -> AceMusicJob:
    return ace_music_jobs.get(identifier)


@router.post('/jobs/{identifier}/cancel', response_model=AceMusicJob)
async def cancel(identifier: str) -> AceMusicJob:
    return await ace_music_jobs.cancel(identifier)