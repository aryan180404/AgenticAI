"""Local web interface for ProductCrew.

Run with:  python -m productcrew.web.server

The server listens on 127.0.0.1 only, runs one pipeline at a time and keeps runs in memory.
It never imports the agent framework itself: the pipeline is loaded when a run starts.

On Vercel (see app.py) the same application runs in "hosted" mode: a live run needs the access code
and happens inside one streaming request. See hosted.py.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Callable
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from productcrew.config import SettingsError, access_code, load_settings, on_vercel, open_to_everyone
from productcrew.contracts import GRAPH, RunEvent
from productcrew.web import hosted as serverless
from productcrew.web.hosted import TERMINAL_KINDS, sse as _sse

log = logging.getLogger("productcrew.web")

HOST = "127.0.0.1"
STATIC_DIR = Path(__file__).parent / "static"
EXAMPLE_PATH = Path(__file__).resolve().parents[2] / "examples" / "example_run.json"

DEFAULT_IDEA_MAX_LENGTH = 600
MAX_BODY_BYTES = 32_000
START_LIMIT = 5              # run starts allowed ...
START_WINDOW_SECONDS = 60.0  # ... in this many seconds
KEPT_RUNS = 10
KEEPALIVE_SECONDS = 15.0

# Pause before each replayed event, chosen so a person can follow the example run.
REPLAY_DELAYS = {
    "run_started": 0.2, "step_started": 0.5, "step_finished": 1.3, "step_reused": 0.7,
    "step_repaired": 0.8, "sent_back": 2.2, "notice": 0.6, "run_finished": 0.9,
    "run_refused": 0.9, "run_failed": 0.9,
}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

Runner = Callable[[str], AsyncIterator[RunEvent]]


def configured_idea_max_length() -> int:
    """The longest idea accepted: the input filter's own limit, so the two cannot disagree."""
    try:
        from productcrew.guardrails import MAX_CHARACTERS
    except ImportError:
        return DEFAULT_IDEA_MAX_LENGTH
    return MAX_CHARACTERS


def pipeline_runner(idea: str) -> AsyncIterator[RunEvent]:
    """Load the real pipeline only when a run is started."""
    from productcrew.service import run_product_crew

    return run_product_crew(idea)


class Run:
    def __init__(self, run_id: str, idea: str) -> None:
        self.id = run_id
        self.idea = idea
        self.events: list[RunEvent] = []
        self.done = False
        self.changed = asyncio.Event()
        self.task: asyncio.Task | None = None

    def _wake(self) -> None:
        waiting, self.changed = self.changed, asyncio.Event()
        waiting.set()

    def add(self, event: RunEvent) -> None:
        # The server owns the run identifier and numbering, so that resuming is reliable.
        self.events.append(event.model_copy(update={"run_id": self.id, "seq": len(self.events) + 1}))
        self._wake()

    def add_failure(self, message: str) -> None:
        self.add(RunEvent(seq=0, run_id=self.id, time=_now(), kind="run_failed", message=message))

    def close(self) -> None:
        self.done = True
        self._wake()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _drive(run: Run, runner: Runner) -> None:
    """Consume the pipeline independently of any browser, so closing a tab does not stop a run."""
    finished = False
    try:
        # Read to the very end even after the result, so the pipeline can finish saving its files.
        async for item in runner(run.idea):
            if finished:
                continue
            event = item if isinstance(item, RunEvent) else RunEvent.model_validate(item)
            run.add(event)
            if event.kind in TERMINAL_KINDS:
                finished = True
                run.close()
        if not finished:
            run.add_failure("The run stopped before a plan was written. Start the run again.")
    except ImportError as error:
        if finished:
            return
        log.error("Pipeline could not be loaded: %s", type(error).__name__)
        run.add_failure(
            "The agent pipeline could not be loaded. Install the packages in requirements.txt, "
            "then restart the server."
        )
    except asyncio.CancelledError:
        if not finished:
            run.add_failure("The server stopped while the run was in progress.")
        raise
    except Exception as error:
        if finished:
            log.error("Run %s: %s after the result was sent", run.id, type(error).__name__)
            return
        # Only the error type is logged or shown: error text can contain request details.
        log.error("Run %s failed: %s", run.id, type(error).__name__)
        run.add_failure(
            f"The run stopped because of an unexpected error ({type(error).__name__}). "
            "Check the terminal where the server is running."
        )
    finally:
        run.close()


def load_example(path: Path) -> list[RunEvent]:
    """Read a saved run. Every event is forced to be marked as simulated."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("A saved run must be a list of events.")
    return [
        RunEvent.model_validate(item).model_copy(
            update={"run_id": "example", "seq": number, "simulated": True}
        )
        for number, item in enumerate(raw, start=1)
    ]


def _resume_point(request: Request) -> int:
    """The last sequence number the browser already has."""
    value = request.headers.get("last-event-id") or request.query_params.get("after") or "0"
    try:
        return max(0, int(value))
    except ValueError:
        return 0


def _error(status: int, message: str, **extra) -> JSONResponse:
    return JSONResponse({"message": message, **extra}, status_code=status)


def _plan_response(events: list[RunEvent], run_id: str) -> Response:
    for event in reversed(events):
        if event.kind == "run_finished":
            plan = event.data.get("plan_markdown")
            if isinstance(plan, str) and plan.strip():
                if any(e.simulated for e in events) and "Simulated example" not in plan:
                    plan = (
                        "> Simulated example. This plan was not produced by a real model "
                        "and its research is not real.\n\n" + plan
                    )
                name = "simulated-example-plan.md" if run_id == "example" else "plan.md"
                return PlainTextResponse(
                    plan,
                    media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'},
                )
    return _error(404, "There is no finished plan for this run.")


async def _read_idea(request: Request, max_length: int) -> tuple[str, JSONResponse | None]:
    """The idea from the request body, or the answer that refuses it."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return "", _error(415, "Send the idea as JSON.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return "", _error(413, f"The idea is too long. The limit is {max_length} characters.")
    try:
        idea = json.loads(bytes(body))["idea"]
        if not isinstance(idea, str):
            raise TypeError
        idea.encode("utf-8")
    except (ValueError, KeyError, TypeError, RecursionError):
        return "", _error(400, 'Send JSON of the form {"idea": "your product idea"}.')
    idea = idea.strip()
    if not idea:
        return "", _error(422, "Write a product idea first.")
    if len(idea) > max_length:
        return "", _error(422, f"The idea is too long. The limit is {max_length} characters.")
    return idea, None


def _memory_is_shared() -> bool:
    """Whether a hosted copy saves live ideas to the owner's memory, so that the page can say so."""
    try:
        settings = load_settings()
    except SettingsError:
        return False
    return bool(settings.memory and settings.supabase_url and settings.supabase_key)


def create_app(
    runner: Runner | None = None,
    example_path: Path = EXAMPLE_PATH,
    replay_speed: float = 1.0,
    idea_max_length: int | None = None,
    hosted: bool | None = None,
    stream_deadline: float = serverless.DEADLINE_SECONDS,
    stream_keepalive: float = serverless.KEEPALIVE_SECONDS,
    wrong_code_delay: float = serverless.WRONG_CODE_DELAY_SECONDS,
) -> FastAPI:
    app = FastAPI(title="ProductCrew", docs_url=None, redoc_url=None, openapi_url=None)
    runs: OrderedDict[str, Run] = OrderedDict()
    recent_starts: deque[float] = deque()
    max_length = idea_max_length or configured_idea_max_length()
    run_with = runner or pipeline_runner
    hosted = on_vercel() if hosted is None else hosted
    one_at_a_time = serverless.OneAtATime()
    if hosted and not access_code() and not open_to_everyone():
        log.warning("Live runs are off: ACCESS_CODE is shorter than 12 characters or has unusual characters.")

    def active_run() -> Run | None:
        return next((run for run in runs.values() if not run.done), None)

    def too_many_starts() -> JSONResponse | None:
        """A simple start limit. Records this start when it is allowed."""
        now = time.monotonic()
        while recent_starts and now - recent_starts[0] > START_WINDOW_SECONDS:
            recent_starts.popleft()
        if len(recent_starts) >= START_LIMIT:
            wait = int(START_WINDOW_SECONDS - (now - recent_starts[0])) + 1
            return _error(429, f"Too many runs were started just now. Try again in {wait} seconds.")
        recent_starts.append(now)
        return None

    def from_this_page(request: Request) -> bool:
        origin, host = request.headers.get("origin", ""), request.headers.get("host", "")
        if not hosted:
            return origin == f"http://{host}"
        # A hosted copy is served over https. Plain http is accepted only for a test on this computer.
        local = urlsplit("//" + host).hostname in ("127.0.0.1", "localhost")
        return origin == f"https://{host}" or (local and origin == f"http://{host}")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        try:
            host = urlsplit("//" + request.headers.get("host", "")).hostname
        except ValueError:
            host = None
        # On your own computer, refusing other host names stops a web page elsewhere from reaching
        # this server by pointing its own name at 127.0.0.1. Vercel only forwards requests for the
        # project's own domain names, which are not known in advance.
        if not host or (not hosted and host not in ("127.0.0.1", "localhost")):
            return _error(400, "Open this page at http://127.0.0.1 or http://localhost.")
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/config")
    def config():
        live = open_to_everyone() or bool(access_code()) if hosted else True
        return {
            "hosted": hosted,
            "live_runs": live,
            "access_code_required": hosted and bool(access_code()),
            "shared_memory": hosted and live and _memory_is_shared(),
            "message": "" if live else "Live runs are switched off on this site. You can watch the example run.",
        }

    @app.get("/api/graph")
    def graph():
        active = active_run()
        return {
            **GRAPH,
            "idea_max_length": max_length,
            "active_run_id": active.id if active else None,
            "example_available": example_path.is_file(),
        }

    @app.post("/api/runs/stream")
    async def stream_run(request: Request):
        if not hosted:
            return _error(404, "Streaming runs are used only on the hosted copy.")
        expected = access_code()
        if not expected and not open_to_everyone():
            return _error(403, "Live runs are switched off on this site. You can watch the example run.")
        if not from_this_page(request):
            return _error(403, "This request did not come from the ProductCrew page, so it was refused.")
        if expected and not serverless.code_matches(request.headers.get("x-access-code", ""), expected):
            await asyncio.sleep(wrong_code_delay)
            return _error(401, "The access code is not correct.")
        idea, refusal = await _read_idea(request, max_length)
        if refusal:
            return refusal
        # Nothing below this line awaits, so two requests cannot both pass these checks.
        release = one_at_a_time.claim(stream_deadline)
        if release is None:
            return _error(409, "Another run is in progress. Wait for it to finish, then try again.")
        refusal = too_many_starts()
        if refusal:
            release()
            return refusal
        return StreamingResponse(
            serverless.stream_run(idea, run_with, release, stream_deadline, stream_keepalive),
            media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.post("/api/runs")
    async def start_run(request: Request):
        if hosted:  # a background run would be lost, and would not ask for the access code
            return _error(404, "Background runs are used only on your own computer.")
        if not from_this_page(request):
            return _error(403, "This request did not come from the ProductCrew page, so it was refused.")
        idea, refusal = await _read_idea(request, max_length)
        if refusal:
            return refusal

        # Nothing below this line awaits, so two requests cannot both pass these checks.
        active = active_run()
        if active:
            return _error(409, "A run is already in progress. Wait for it to finish.", run_id=active.id)
        refusal = too_many_starts()
        if refusal:
            return refusal

        run = Run(uuid.uuid4().hex, idea)
        runs[run.id] = run
        while len(runs) > KEPT_RUNS:
            runs.popitem(last=False)
        run.task = asyncio.create_task(_drive(run, run_with))
        return JSONResponse({"run_id": run.id}, status_code=202)

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request):
        run = runs.get(run_id)
        if run is None:
            return _error(404, "This run is no longer available. The server may have restarted.")
        after = _resume_point(request)
        if run.done and after >= len(run.events):
            return Response(status_code=204)  # tells the browser to stop reconnecting

        async def stream():
            position = after
            yield "retry: 1500\n\n"
            while True:
                changed = run.changed
                while position < len(run.events):
                    yield _sse(run.events[position])
                    position += 1
                if run.done:
                    return
                try:
                    await asyncio.wait_for(changed.wait(), KEEPALIVE_SECONDS)
                except asyncio.TimeoutError:
                    yield ": still working\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/example/events")
    async def example_events(request: Request):
        try:
            events = load_example(example_path)
        except (OSError, ValueError):
            return _error(404, "The saved example run is missing or cannot be read.")
        after = _resume_point(request)
        if after >= len(events):
            return Response(status_code=204)

        async def stream():
            yield "retry: 1500\n\n"
            for event in events[after:]:
                await asyncio.sleep(REPLAY_DELAYS[event.kind] * replay_speed)
                yield _sse(event)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/api/runs/{run_id}/plan.md")
    def plan(run_id: str):
        if run_id == "example":
            try:
                return _plan_response(load_example(example_path), run_id)
            except (OSError, ValueError):
                return _error(404, "The saved example run is missing or cannot be read.")
        run = runs.get(run_id)
        if run is None:
            return _error(404, "This run is no longer available. The server may have restarted.")
        return _plan_response(run.events, run_id)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def serve(app: FastAPI, port: int) -> None:
    import uvicorn

    print(f"ProductCrew is running at http://{HOST}:{port}  (press Control and C to stop)")
    uvicorn.run(app, host=HOST, port=port, log_level="warning", timeout_graceful_shutdown=2)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m productcrew.web.server")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    # .env is not loaded here: the pipeline reads it afresh for every run, so a corrected key or model
    # name takes effect without restarting the server.
    serve(create_app(), args.port)


if __name__ == "__main__":
    main()
