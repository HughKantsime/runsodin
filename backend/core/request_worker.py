"""Serial handoff for blocking work using the request session."""
import asyncio
from concurrent.futures import Future

from anyio import CancelScope
from fastapi.concurrency import run_in_threadpool


async def run_serially(function, *args, **kwargs):
    """Keep dependency cleanup from racing a worker, even at loop shutdown."""
    finished = Future()

    def run():
        # Cancellation before dispatch must also prevent a queued thread
        # from starting after the request session has been released.
        if not finished.set_running_or_notify_cancel():
            return
        try:
            return function(*args, **kwargs)
        finally:
            finished.set_result(None)

    worker = asyncio.create_task(run_in_threadpool(run))
    try:
        await asyncio.wait({worker})
        return worker.result()
    except asyncio.CancelledError:
        with CancelScope(shield=True):
            while not worker.done():
                try:
                    await asyncio.wait({worker})
                except asyncio.CancelledError:
                    continue
            if not worker.cancelled():
                worker.exception()  # The request cancellation takes precedence.
            # A native cancel of the inner task can abandon a running thread.
            if not finished.cancel():
                completion = asyncio.wrap_future(finished)
                while not finished.done():
                    try:
                        await asyncio.shield(completion)
                    except asyncio.CancelledError:
                        continue
        raise


async def run_transaction(function, db, *args, **kwargs):
    """Run a self-committing request mutation, releasing locks on every exit."""
    def mutate():
        try:
            return function(db, *args, **kwargs)
        finally:
            if db.in_transaction():
                db.rollback()

    return await run_serially(mutate)
