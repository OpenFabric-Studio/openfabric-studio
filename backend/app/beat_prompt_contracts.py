"""Prompt planning is paid once; publishing and rendering saved notes are local."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .beat_contracts import BeatContract, BeatDocument, BeatDocumentSummary, BeatIdentifier, BeatSha256
from .openrouter_contracts import Identifier, OpenRouterReceipt


class BeatPromptRequest(BeatContract):
    prompt: str = Field(min_length=1, max_length=2000, pattern=r'\S')
    title: str = Field(default='Prompt beat', min_length=1, max_length=120, pattern=r'\S')
    kit_id: BeatIdentifier = 'procedural-core'
    kit_manifest_sha256: BeatSha256
    seed: int = Field(default=4471, ge=0, le=2147483647)


class BeatPromptSubmitRequest(BeatPromptRequest):
    quote_id: Identifier
    transfers_confirmed: bool


class BeatPromptPublishRequest(BeatContract):
    count: int = Field(default=4, ge=1, le=10)


class BeatPromptJob(BeatContract):
    id: Identifier
    status: Literal['queued', 'planning', 'ready', 'failed', 'submission_unknown', 'interrupted']
    created_at: str
    updated_at: str
    request: BeatPromptRequest
    receipt_id: Identifier
    receipt: OpenRouterReceipt | None = None
    summary: str = Field(default='', max_length=1000)
    warnings: list[str] = Field(default_factory=list, max_length=6)
    document: BeatDocument | None = None
    error_code: str = Field(default='', max_length=80)
    created_documents: list[BeatDocumentSummary] = Field(default_factory=list, max_length=10)


class BeatPromptJobs(BeatContract):
    jobs: list[BeatPromptJob] = Field(max_length=100)
    history_incomplete: bool = False


BEAT_PROMPT_CLIENT_MODELS: list[type[BaseModel]] = [
    BeatPromptRequest, BeatPromptSubmitRequest, BeatPromptPublishRequest, BeatPromptJob, BeatPromptJobs,
]
