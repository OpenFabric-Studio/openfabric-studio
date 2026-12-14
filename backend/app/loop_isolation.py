"""Test-only event-loop scoping for module-global synchronization objects.

``resource_admission.admission_lock`` is a single module-global
``asyncio.Lock`` shared by every engine's admission path. Python binds such
a lock to the event loop that first waits on it: an unlocked acquire takes a
fast path that never checks the loop, but a blocked acquire binds the lock's
loop internally, and every later event loop then fails with "is bound to a
different event loop".

Unit tests each run on fresh short-lived loops, so a waiter left by one test
would poison every subsequent test in the process. ``scoped_admission_lock``
installs a fresh, fully functional ``asyncio.Lock`` for the duration of one
test and restores the original object afterwards. The production lock object
and its mutual-exclusion semantics are untouched; each test's event loop
simply owns its own instance, so synchronization objects always belong to
their intended loop. Consumers resolve the lock at call time (function-level
imports or ``resource_admission.admission_lock`` attribute access), so the
scoped instance is what the code under test uses.

``drain_owned_tasks`` cancels and awaits owned tasks so a test never leaves
pending tasks or lock waiters behind when its event loop closes.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from . import resource_admission


@contextmanager
def scoped_admission_lock() -> Iterator[asyncio.Lock]:
    """Install a fresh admission lock for the current test; restore after."""
    original = resource_admission.admission_lock
    fresh: asyncio.Lock = asyncio.Lock()
    resource_admission.admission_lock = fresh
    try:
        yield fresh
    finally:
        resource_admission.admission_lock = original


async def drain_owned_tasks(tasks: Iterable[asyncio.Task[None]]) -> None:
    """Cancel and await owned tasks so none outlive the test's event loop."""
    pending = [task for task in tasks if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)