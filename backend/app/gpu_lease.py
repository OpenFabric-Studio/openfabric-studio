"""Label GPU lock holders and honor the active music coordinator reservation."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from .voice_contracts import VoiceQueueReason


@dataclass(frozen=True)
class GpuOwner:
    reason: VoiceQueueReason
    label: str = ''


_owners: dict[asyncio.Lock, GpuOwner] = {}


def gpu_owner(lock: asyncio.Lock) -> GpuOwner:
    """Bare legacy holders are busy, never inferred from a queued registry."""
    return _owners.get(lock, GpuOwner('gpu_busy'))


@asynccontextmanager
async def gpu_lease(
    lock: asyncio.Lock,
    reason: VoiceQueueReason,
    label: str = '',
    *,
    engine: str = '',
) -> AsyncIterator[None]:
    """Hold the shared accelerator lock, honoring the ACE Music quarantine.

    An unresolved ACE Music quarantine means an owned native worker may still
    be executing outside this lock; no other accelerator operation may start
    until verified recovery clears it. ACE Music's own lease is exempt — its
    job machinery is exactly what the quarantine is tracking. Verified
    shutdown and recovery paths never pass through this check.
    """
    from .music_queue_ownership import require_access
    from .resource_admission import admission_lock, require_accelerator_available
    require_access()
    require_accelerator_available(engine=engine)
    async with lock:
        async with admission_lock:
            require_access()
            # F04: the pre-check above can be stale by the time the protected
            # section is entered; recheck accelerator admission here so a
            # quarantine (or access block) raised in between cannot be missed.
            require_accelerator_available(engine=engine)
            owner = GpuOwner(reason, label.strip()[:200])
            _owners[lock] = owner
        try:
            yield
        finally:
            if _owners.get(lock) is owner:
                _owners.pop(lock)
