"""Serial handoff for blocking work inside an open request transaction."""
import asyncio

from anyio import CancelScope
from fastapi.concurrency import run_in_threadpool


async def run_serially(function, *args, **kwargs):
    """Give the worker exclusive use of the session until it returns.

    A second session cannot see uncommitted changes. Even direct asyncio
    cancellation must not let dependency cleanup race the worker's commit.
    """
    worker = asyncio.create_task(run_in_threadpool(function, *args, **kwargs))
    try:
        await asyncio.wait({worker})
    except asyncio.CancelledError:
        with CancelScope(shield=True):
            while not worker.done():
                try:
                    await asyncio.wait({worker})
                except asyncio.CancelledError:
                    continue
        if not worker.cancelled():
            worker.exception()  # Cancellation takes precedence over a late worker failure.
        raise
    return worker.result()
