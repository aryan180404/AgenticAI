"""The one entry point used by the web interface, the command line and the evaluation."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import warnings
from contextlib import suppress
from datetime import datetime
from typing import AsyncIterator

from google.adk import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from .config import Settings, SettingsError, default_settings, load_settings
from .contracts import RunEvent
from .guardrails import redact_personal_data
from .memory import Memory
from .model import explain_error
from .steps import Run
from .workflow import build_workflow

# The libraries print tracebacks for errors that this program already reports in plain words.
for _name in ("google_adk", "google_genai"):
    logging.getLogger(_name).setLevel(logging.CRITICAL)
warnings.filterwarnings("ignore", module=r"google\..*")


async def run_product_crew(idea: str, *, simulated: bool = False, settings: Settings | None = None,
                           inner_model=None, searcher=None, embedder=None) -> AsyncIterator[RunEvent]:
    """Yields one event at a time. Expected failures arrive as events, never as exceptions.

    The outcome (run_finished, run_refused or run_failed) is the last event, except that when memory
    is on, a few notices about summarising it can follow a finished run.

    settings, inner_model, searcher and embedder exist so that tests can replace Gemini and the web search.
    """
    settings_problem = None
    if settings is None:
        try:
            settings = load_settings()
        except SettingsError as error:
            settings, settings_problem = default_settings(), str(error)

    queue: asyncio.Queue = asyncio.Queue()
    run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    run = Run(run_id, idea, settings, simulated, queue.put_nowait, inner_model, searcher)
    if settings.memory and not simulated:  # simulated runs never read or write memory
        run.memory = Memory(run, embedder)
    task = asyncio.create_task(_execute(run, settings_problem, queue))
    try:
        while (event := await queue.get()) is not None:
            yield event
    finally:
        if not task.done():
            if not run.ended:  # the listener went away, so stop spending model calls
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def _execute(run: Run, settings_problem: str | None, queue: asyncio.Queue) -> None:
    try:
        run.emit("run_started", message="Simulated run started. No real model is used." if run.simulated
                 else "Run started.", data={"idea": redact_personal_data(run.idea)[:600]})
        if settings_problem:
            run.failure = settings_problem
        elif not run.simulated and not run.settings.api_key:
            run.failure = ("No Google key was found. Add GOOGLE_API_KEY in the Vercel project's environment "
                           "variables and deploy again, or use the example run, which needs no key."
                           if run.settings.hosted else
                           "No Google key was found. Copy .env.example to .env and put your key after "
                           "GOOGLE_API_KEY=, or use the example run, which needs no key.")
        else:
            try:
                async with asyncio.timeout(run.settings.run_timeout_seconds):
                    await _run_workflow(run)
            except TimeoutError:
                limit = (" The hosted copy has a time limit because Vercel ends every request after 300 "
                         "seconds. Run it on your own computer for a longer run." if run.settings.hosted else "")
                run.failure = run.failure or (f"The run took longer than "
                                              f"{int(run.settings.run_timeout_seconds)} seconds and was stopped.{limit}")
            except Exception as error:
                run.log({"kind": "run_error", "error": f"{type(error).__name__}: {error}"[:2000]})
                run.failure = run.failure or explain_error(error)
        if run.memory and run.result and not run.failure:
            await run.memory.remember()
        _finish(run)
        if run.memory and run.result and not run.failure:  # after the plan has been handed over
            await run.memory.consolidate()
            _save(run)
    except Exception as error:  # the listener must always get an outcome
        run.log({"kind": "run_error", "error": f"{type(error).__name__}: {error}"[:2000]})
        if not run.ended:
            run.emit("run_failed", message=explain_error(error))
    finally:
        queue.put_nowait(None)


async def _run_workflow(run: Run) -> None:
    sessions = InMemorySessionService()
    runner = Runner(node=build_workflow(run), app_name="productcrew", session_service=sessions)
    await sessions.create_session(app_name="productcrew", user_id="local", session_id=run.id)
    start = types.Content(role="user", parts=[types.Part(text="start")])
    async for _event in runner.run_async(user_id="local", session_id=run.id, new_message=start):
        pass  # progress is reported by the steps themselves


def _finish(run: Run) -> None:
    """Emits the outcome and saves runs/<run id>/run.json and plan.md (under /tmp on Vercel)."""
    if run.refusal:
        kind, message, data = "run_refused", run.refusal, {}
    elif run.result and not run.failure:
        kind, message, data = "run_finished", "The development plan is ready.", run.result
    else:
        kind, message = "run_failed", run.failure or "The run ended without a plan."
        data = {"cause": run.failure_cause}
    if run.settings.hosted:  # there is no .env file or log file for a visitor to look at
        for local, hosted in (("in the .env file", "in the Vercel project's environment variables"),
                              ("in .env", "in the Vercel project's environment variables"),
                              ("in logs/audit.jsonl", "in the Vercel runtime logs")):
            message = message.replace(local, hosted)

    publish, run.publish = run.publish, lambda _event: None  # save the files before the listener hears the end
    event = run.emit(kind, message=message, data=data)
    _save(run)
    run.publish, run.ended = publish, True
    publish(event)


def _save(run: Run) -> None:
    folder = run.settings.runs_folder / run.id
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "run.json").write_text(
            json.dumps([e.model_dump() for e in run.events], indent=1, ensure_ascii=False), encoding="utf-8")
        if run.result and not run.failure:
            (folder / "plan.md").write_text(run.result["plan_markdown"], encoding="utf-8")
    except OSError as error:
        run.log({"kind": "save_error", "error": str(error)})
