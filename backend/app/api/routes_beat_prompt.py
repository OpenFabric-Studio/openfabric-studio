"""Cost-approved beat planning and free local publication of retained scores."""
from __future__ import annotations

from collections.abc import Callable, Coroutine
import logging
import sqlite3
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request
from starlette.responses import Response

from .routes_openrouter import ProviderRoute
from .. import beat_prompt
from ..beat_contracts import BeatEasyResponse, BeatError
from ..beat_prompt_contracts import BeatPromptJob, BeatPromptJobs, BeatPromptPublishRequest, BeatPromptRequest, BeatPromptSubmitRequest
from ..openrouter_contracts import OpenRouterQuote

logger = logging.getLogger(__name__)
PlanId = Annotated[str, Path(pattern=r'^[0-9a-f]{32}$')]


class BeatPromptRoute(ProviderRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def safe(request: Request) -> Response:
            try:
                return await handler(request)
            except BeatError as error:
                raise HTTPException(409, error.code) from error
            except sqlite3.Error as error:
                logger.exception('Beat plan storage failed')
                raise HTTPException(503, 'beat_plan_storage_unavailable') from error
        return safe


router = APIRouter(prefix='/api/beats/prompt', tags=['beats'], route_class=BeatPromptRoute)


@router.post('/quote', response_model=OpenRouterQuote)
async def quote(body: BeatPromptRequest) -> OpenRouterQuote:
    return await beat_prompt.quote(body)


@router.post('/jobs', response_model=BeatPromptJob, status_code=202)
async def submit(body: BeatPromptSubmitRequest) -> BeatPromptJob:
    return await beat_prompt.submit(body)


@router.get('/jobs', response_model=BeatPromptJobs)
async def jobs() -> BeatPromptJobs:
    return beat_prompt.list_jobs()


@router.get('/jobs/{identifier}', response_model=BeatPromptJob)
async def get_job(identifier: PlanId) -> BeatPromptJob:
    return beat_prompt.get(identifier)


@router.post('/jobs/{identifier}/publish', response_model=BeatEasyResponse, status_code=201)
async def publish(identifier: PlanId, body: BeatPromptPublishRequest) -> BeatEasyResponse:
    return beat_prompt.publish(identifier, body)
