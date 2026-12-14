"""Bounded ACE Music V1 Flash requests, jobs and engine status."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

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


class AceMusicServiceAnnouncement(Contract):
    """Bounded ``{url, port, pid}`` file a private service announces on port 0.

    The upstream foreground service binds ``127.0.0.1`` with port 0, then
    announces the actual address under ``$XDG_CONFIG_HOME/acemusic/service.json``.
    A valid-looking file is necessary but never sufficient: the port, pid, and
    subsequent ``ps`` probe must all match the owned service.
    """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    url: str = Field(min_length=1, max_length=256)
    port: int = Field(ge=1, le=65535, strict=True)
    pid: int = Field(ge=1, strict=True)


def _normalize_precision(value: object) -> object:
    """Map the pinned upstream precision forms to the internal integer width.

    Upstream ``acemusic/engine.py`` reports the LM worker's ``weight_precision``
    verbatim in its ``ready`` event and echoes it as ``flash_precision`` in the
    service info (``acemusic/backend/mlx/lm.py``: ``"BF16"`` for 16-bit,
    ``"<bits>-bit"`` otherwise). Older fixtures and the legacy golden contract
    carry the plain integer width. Both verified forms normalize here before
    any comparison; unknown forms are contract violations, never coerced.
    """
    if isinstance(value, str):
        if value == 'BF16':
            return 16
        match = re.fullmatch(r'([0-9]{1,2})-bit', value)
        if match is not None:
            return int(match.group(1))
        raise ValueError('ace_music_precision_unrecognized')
    return value


AceMusicPrecision = Annotated[
    int, Field(ge=1, le=64, strict=True), BeforeValidator(_normalize_precision),
]


class AceMusicRuntimeSettings(Contract):
    """Runtime settings actually validated from a ready private service."""
    model_config = ConfigDict(extra='forbid')
    backend: str = Field(min_length=1, max_length=40)
    language_model: str = Field(min_length=1, max_length=40)
    audio: str = Field(min_length=1, max_length=40)
    precision: int = Field(ge=1, le=64, strict=True)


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
    runtime_settings: AceMusicRuntimeSettings | None = None
    # Durable cleanup/ownership quarantine is read from the database, never
    # from the stored payload, so the UI can distinguish it from a failure.
    quarantined: bool = False


class AceMusicJobs(Contract):
    jobs: list[AceMusicJob] = Field(max_length=1000)
    history_incomplete: bool = False


def _normalize_time_signature(value: object) -> object:
    """Accept the verified legacy integer form alongside upstream's string form.

    Upstream ``parse_cot_metadata`` (``acemusic/lm/contract.py``) stringifies
    the YAML value, so a real plan carries e.g. ``"4/4"``; the legacy golden
    fixture (``Compatibility.test_run_modes.json``) carries the integer ``4``.
    """
    if isinstance(value, bool):
        raise ValueError('ace_music_timesignature_invalid')
    if isinstance(value, int):
        if 1 <= value <= 64:
            return str(value)
        raise ValueError('ace_music_timesignature_invalid')
    return value


AceMusicTimeSignature = Annotated[
    str, Field(min_length=1, max_length=16), BeforeValidator(_normalize_time_signature),
]


class AceMusicPlan(Contract):
    """Plan metadata inside an ``acemusic run --json`` result.

    Upstream ``parse_cot_metadata`` (``acemusic/lm/contract.py``) emits any
    subset of caption, bpm, keyscale, timesignature, duration and language:
    fields with unavailable values are omitted, timesignature is a string,
    and an empty plan object is legitimate. This is optional musical
    metadata only — generation-integrity evidence (song id, effective seed,
    output path/format, measured duration, audio integrity) stays mandatory
    and strictly validated on :class:`AceMusicUpstreamResult`.
    """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    caption: str | None = Field(default=None, min_length=1, max_length=4096)
    bpm: int | None = Field(default=None, ge=1, le=1000, strict=True)
    keyscale: str | None = Field(default=None, min_length=1, max_length=64)
    timesignature: AceMusicTimeSignature | None = None
    duration: float | None = Field(default=None, gt=0, le=600.25)
    language: str | None = Field(default=None, min_length=1, max_length=40)


class AceMusicUpstreamResult(Contract):
    """Typed boundary for the acemusic run --json output.

    Shape mirrors upstream ``Compatibility.test_run_modes.json`` at the pinned
    commit. ``score_file``/``score_format`` are documented optional score
    export metadata; OpenFabric never opens, imports or serves those paths.
    """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    id: str = Field(pattern=r'^[0-9a-f]{32}$')
    title: str = Field(max_length=500)
    # The 600 s ceiling plus the documented 0.25 s rounding tolerance used by
    # the audio cross-check; actual sample validation enforces the hard bound.
    seconds: float = Field(gt=0, le=600.25)
    file: str = Field(min_length=1, max_length=4096)
    format: Literal['wav']
    seed: int = Field(ge=0, le=2147483647, strict=True)
    plan: AceMusicPlan | None = None
    score_file: str | None = Field(default=None, max_length=4096)
    score_format: Literal['abc', 'midi', 'musicxml'] | None = None

    @model_validator(mode='after')
    def validate_file_absolute(self) -> Self:
        if not Path(self.file).is_absolute():
            raise ValueError('ace_music_result_path_not_absolute')
        return self


class AceMusicGeneratingSong(Contract):
    """One entry of the ``generating`` list in an ``acemusic ps`` response."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    id: str = Field(pattern=r'^[0-9a-f]{32}$')
    title: str = Field(max_length=500)
    status: str = Field(min_length=1, max_length=40)


class AceMusicUpstreamStatus(Contract):
    """Typed boundary for ``acemusic ps --json`` output.

    Mirrors upstream ``Compatibility.test_controls.json`` and
    ``client/service_control.rs`` at the pinned commit. The not-running form
    carries only ``running`` and ``host``; the running form adds readiness and
    backend fields that may be null while the service warms up. Missing or
    unknown readiness is "not ready", enforced by the caller.
    """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    running: bool
    host: str = Field(min_length=1, max_length=256)
    readiness: str | None = Field(default=None, max_length=40)
    language_model: str | None = Field(default=None, max_length=40)
    # The real MLX worker reports the string form ("4-bit"); legacy fixtures
    # carry the integer width. Both normalize to the internal integer before
    # the readiness comparison; null is only legitimate while warming.
    precision: AceMusicPrecision | None = Field(default=None)
    audio: str | None = Field(default=None, max_length=40)
    device: str | None = Field(default=None, max_length=40)
    sheetsage2: bool | None = None
    busy: bool | None = None
    generating: list[AceMusicGeneratingSong] | None = Field(default=None, max_length=64)


ACE_MUSIC_CLIENT_MODELS: list[type[BaseModel]] = [
    AceMusicRequest, AceMusicEngineStatus, AceMusicJob, AceMusicJobs,
]