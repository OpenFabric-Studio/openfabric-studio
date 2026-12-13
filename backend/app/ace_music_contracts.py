"""Bounded ACE Music V1 Flash requests, jobs and engine status."""
from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts import Contract, SavedTrack

AceMusicEngineId = Literal['ace_music']

AceMusicJobStatus = Literal['queued', 'running', 'done', 'failed', 'cancelled', 'interrupted']
AceMusicStage = Literal['queued', 'starting', 'generating', 'stopping', 'validating', 'publishing', 'finished']


class AceMusicError(Exception):
    """Stable user-facing code; technical details stay in backend logs."""

    def __init__(self, code: str, status: int = 409) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


class AceMusicRequest(Contract):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    engine: AceMusicEngineId
    title: str = Field(default='', max_length=500)
    prompt: str = Field(min_length=1, max_length=4000)
    lyrics: str = Field(default='', max_length=20000)
    duration_seconds: int | None = Field(default=None, ge=10, le=600, strict=True)
    seed: int | None = Field(default=None, ge=0, le=2147483647, strict=True)

    @model_validator(mode='after')
    def validate_prompt(self) -> Self:
        if not self.prompt.strip():
            raise ValueError('ace_music_prompt_required')
        if '\x00' in self.prompt:
            raise ValueError('ace_music_prompt_nul')
        if '\x00' in self.lyrics:
            raise ValueError('ace_music_lyrics_nul')
        return self


class AceMusicEngineStatus(Contract):
    id: AceMusicEngineId
    supported: bool
    installed: bool
    weights_ready: bool
    runtime: str
    detail: str
    busy: bool = False
    terms_allowed: bool = False


class AceMusicJob(Contract):
    id: str = Field(pattern=r'^[0-9a-f]{32}$')
    status: AceMusicJobStatus
    created_at: str
    request: AceMusicRequest
    effective_seed: int
    stage: AceMusicStage
    progress: int | None = Field(default=None, ge=0, le=100)
    track: SavedTrack | None = None
    error_code: str | None = Field(default=None, max_length=80)
    actual_duration_seconds: float | None = None


class AceMusicJobs(Contract):
    jobs: list[AceMusicJob] = Field(max_length=1000)
    history_incomplete: bool = False


class AceMusicUpstreamResult(Contract):
    """Typed boundary for the acemusic run --json output."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    id: str = Field(pattern=r'^[0-9a-f]{32}$')
    title: str = Field(max_length=500)
    seconds: float = Field(gt=0)
    file: str = Field(min_length=1)
    format: Literal['wav']
    seed: int = Field(ge=0, le=2147483647)
    plan: dict[str, str] | None = None


class AceMusicUpstreamStatus(Contract):
    """Typed boundary for acemusic ps --json output."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    running: bool
    readiness: str
    backend: str | None = None
    lm_backend: str | None = None
    precision: str | None = None
    device: str | None = None
    concurrency: int | None = None


ACE_MUSIC_CLIENT_MODELS: list[type[BaseModel]] = [
    AceMusicRequest, AceMusicEngineStatus, AceMusicJob, AceMusicJobs,
]