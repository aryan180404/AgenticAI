"""The parts used only on Vercel, where nothing is shared between two requests.

A live run happens inside one streaming request: the response carries the events, and the request
stays open until the pipeline has finished everything, including saving and summarising memory.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import AsyncIterator, Callable

from productcrew.contracts import RunEvent

log = logging.getLogger("productcrew.web")

TERMINAL_KINDS = {"run_finished", "run_refused", "run_failed"}
DEADLINE_SECONDS = 285.0   # Vercel stops the request at 300
KEEPALIVE_SECONDS = 10.0
WRONG_CODE_DELAY_SECONDS = 1.0

TIMED_OUT = ("The run did not finish within the time this hosted copy allows, because Vercel ends every "
             "request after 300 seconds. Try again, or run it on your own computer.")

_unfinished: set[asyncio.Task] = set()  # keeps a reference so that such a task is not discarded


def code_matches(given: str, expected: str) -> bool:
    """Compares in constant time, so response times do not reveal how much of a guess was right."""
    return bool(expected) and hmac.compare_digest(given.strip().encode("utf-8"), expected.encode("utf-8"))


def sse(event: RunEvent) -> str:
    return f"id: {event.seq}\ndata: {event.model_dump_json()}\n\n"


def _failure(message: str) -> RunEvent:
    return RunEvent(seq=0, run_id="", time=datetime.now(timezone.utc).isoformat(), kind="run_failed",
                    message=message)


class OneAtATime:
    """One live run per server instance. A claim expires by itself in case its stream never starts."""

    def __init__(self) -> None:
        self.holder: object | None = None
        self.until = 0.0

    def claim(self, seconds: float) -> Callable[[], None] | None:
        if self.holder is not None and time.monotonic() < self.until:
            return None
        claim = self.holder = object()
        self.until = time.monotonic() + seconds

        def release() -> None:
            if self.holder is claim:
                self.holder = None

        return release


async def stream_run(idea: str, runner, release: Callable[[], None], deadline: float,
                     keepalive: float) -> AsyncIterator[str]:
    """Runs the pipeline and yields server-sent events, with a comment line during quiet spells."""
    queue: asyncio.Queue[RunEvent | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for item in runner(idea):
                queue.put_nowait(item if isinstance(item, RunEvent) else RunEvent.model_validate(item))
        except ImportError as error:
            log.error("Pipeline could not be loaded: %s", type(error).__name__)
            queue.put_nowait(_failure("The agent pipeline could not be loaded. Check the Vercel build logs."))
        except Exception as error:
            # Only the error type is logged or shown: error text can contain request details.
            log.error("Run failed: %s", type(error).__name__)
            queue.put_nowait(_failure(f"The run stopped because of an unexpected error ({type(error).__name__}). "
                                      "Check the Vercel runtime logs."))
        finally:
            queue.put_nowait(None)

    run_id = uuid.uuid4().hex
    number = 0

    def frame(event: RunEvent) -> str:
        nonlocal number
        number += 1
        return sse(event.model_copy(update={"run_id": run_id, "seq": number}))

    loop = asyncio.get_running_loop()
    end = loop.time() + deadline
    finished = False
    task = asyncio.create_task(produce())
    _unfinished.add(task)
    task.add_done_callback(_unfinished.discard)
    try:
        yield ": started\n\n"
        while (left := end - loop.time()) > 0:
            try:
                event = await asyncio.wait_for(queue.get(), min(keepalive, left))
            except asyncio.TimeoutError:
                if loop.time() < end:
                    yield ": still working\n\n"
                continue
            if event is None:
                break
            if event.kind in TERMINAL_KINDS:
                if finished:
                    continue  # there is only ever one outcome
                finished = True
                release()  # notices about memory may follow, but a new run may start now
            yield frame(event)
        if not finished:
            yield frame(_failure(TIMED_OUT if loop.time() >= end else
                                 "The run stopped before a plan was written. Start the run again."))
            finished = True
    finally:
        release()
        # Stop spending model calls if the visitor left before the outcome, or if time is up.
        # After the outcome, the pipeline is left to finish saving.
        if not task.done() and (not finished or loop.time() >= end):
            task.cancel()
