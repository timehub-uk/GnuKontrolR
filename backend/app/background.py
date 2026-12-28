"""Fire-and-forget tasks.

asyncio keeps only a weak reference to a task, so a task that nobody holds can be
garbage collected before it finishes. ``spawn`` keeps it alive and logs failures.
"""

import asyncio
import logging
from typing import Coroutine

log = logging.getLogger("webpanel")
_tasks: set[asyncio.Task] = set()


def _done(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.error("Background task failed", exc_info=task.exception())


def spawn(coro: Coroutine) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_done)
    return task
