"""Every model request goes through GatedModel: rate limit, call cap, retry, audit and timing.

Also holds SimulatedModel, which stands in for Gemini when there is no key (tests and the example run).
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from typing import Any, AsyncGenerator, Callable

import httpx
import httpx2  # the Google client uses this one, so network errors can come from either
from google.adk.models import BaseLlm, Gemini, LlmResponse
from google.adk.models.llm_request import LlmRequest
from google import genai
from google.genai import errors, types
from pydantic import BaseModel

MAX_ATTEMPTS = 3
NETWORK_ERRORS = (httpx.TransportError, httpx2.TransportError, ConnectionError)
TIMEOUT_ERRORS = (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException)
RETRY_CODES = (429, 500, 502, 504)
# 503 means Gemini is overloaded, which often passes within a minute or two. These waits have their
# own limit, and a refused request is not counted against the run's model calls.
OVERLOAD_WAITS = (5, 15, 30, 60)
EMBEDDING_SIZE = 768  # must match vector(768) in supabase/schema.sql


class CallLimitReached(Exception):
    """This run has used all the model calls it is allowed."""


class RateLimiter:
    """Keeps requests under a number per minute. One instance is shared by all runs in the process."""

    def __init__(self, window_seconds: float = 60):
        self.window = window_seconds
        self.started: deque[float] = deque()

    async def wait(self, per_minute: int) -> float:
        waited = 0.0
        while True:
            now = time.monotonic()
            while self.started and now - self.started[0] >= self.window:
                self.started.popleft()
            if len(self.started) < per_minute:  # no await between this check and the append
                self.started.append(now)
                return waited
            delay = self.started[0] + self.window - now
            waited += delay
            await asyncio.sleep(delay)


LIMITER = RateLimiter()


class CallMeter:
    """Counts the model calls of one run and remembers what each one cost."""

    def __init__(self, max_calls: int, per_minute: int | None, timeout_seconds: float,
                 retry_wait_seconds: float, audit: Callable[[dict], None],
                 notify: Callable[[str, str], None] = lambda step, message: None):
        self.max_calls = max_calls
        self.per_minute = per_minute  # None: no limit (the simulated model)
        self.timeout_seconds = timeout_seconds
        self.retry_wait_seconds = retry_wait_seconds  # 0 turns every wait off (simulated model and tests)
        self.audit = audit
        self.notify = notify
        self.used = 0
        self.trace: list[dict] = []

    def remaining(self) -> int:
        return self.max_calls - self.used

    def take(self, step: str) -> None:
        # One call is kept back so that the Plan Writer can always write the summary.
        limit = self.max_calls if step == "plan_writer" else self.max_calls - 1
        if self.used >= limit:
            raise CallLimitReached(f"The limit of {self.max_calls} model calls for one run was reached.")
        self.used += 1

    async def call(self, step: str, model: str, action, tokens=lambda result: None):
        """Runs one request to Gemini: counted, rate limited, timed, retried and written to the audit log."""
        attempt, overloads = 1, 0
        self.take(step)
        while True:
            if self.per_minute:
                await LIMITER.wait(self.per_minute)
            started = time.monotonic()
            record = {"kind": "model_call", "step": step, "model": model, "attempt": attempt + overloads}
            try:
                async with asyncio.timeout(self.timeout_seconds):
                    result = await action()
            except Exception as error:
                record.update(seconds=round(time.monotonic() - started, 2), status="error",
                              error=f"{type(error).__name__}: {error}"[:500])
                self._record(record)
                if getattr(error, "code", None) == 503 and overloads < len(OVERLOAD_WAITS):
                    wait = OVERLOAD_WAITS[overloads]
                    overloads += 1
                    self.notify(step, f"Gemini is overloaded. Waiting {wait} seconds, then trying again "
                                      f"(retry {overloads} of {len(OVERLOAD_WAITS)}).")
                    await asyncio.sleep(wait if self.retry_wait_seconds else 0)
                    continue  # the same call again, so nothing more is counted
                if attempt == MAX_ATTEMPTS or not is_retryable(error):
                    raise
                await asyncio.sleep(retry_delay(error, attempt, self.retry_wait_seconds))
                attempt += 1
                self.take(step)
                continue
            record.update(seconds=round(time.monotonic() - started, 2), status="ok", tokens=tokens(result))
            self._record(record)
            return result

    def _record(self, record: dict) -> None:
        self.trace.append(record)
        self.audit(record)


class GatedModel(BaseLlm):
    inner: BaseLlm
    step: str
    meter: Any

    @property
    def capabilities(self):
        return self.inner.capabilities

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False
                                     ) -> AsyncGenerator[LlmResponse, None]:
        async def request():
            return [r async for r in self.inner.generate_content_async(llm_request, stream=False)]

        def tokens(responses):
            usage = next((r.usage_metadata for r in responses if r.usage_metadata), None)
            return usage.total_token_count if usage else None

        for response in await self.meter.call(self.step, self.model, request, tokens):
            yield response


async def ask_once(model: GatedModel, instruction: str, data: dict, schema: type[BaseModel]) -> BaseModel:
    """One structured request outside the workflow, used by the memory summariser and the evaluation judge."""
    # "<" is escaped so that nothing inside the data can close the <data> block.
    message = "<data>\n" + json.dumps(data, ensure_ascii=False).replace("<", "\\u003c") + "\n</data>"
    request = LlmRequest(
        model=model.model,
        contents=[types.Content(role="user", parts=[types.Part(text=message)])],
        config=types.GenerateContentConfig(system_instruction=instruction,
                                           response_mime_type="application/json", response_schema=schema),
    )
    text = ""
    async for response in model.generate_content_async(request):
        if response.content and response.content.parts:
            text += "".join(part.text or "" for part in response.content.parts)
    return schema.model_validate_json(text)


async def embed(texts: list[str], model: str, api_key: str, meter: CallMeter) -> list[list[float]]:
    """One vector per text. Each text is wrapped separately, or Gemini would merge them into one vector."""
    client = genai.Client(vertexai=False, api_key=api_key,
                          http_options=types.HttpOptions(timeout=int(meter.timeout_seconds * 1000)))

    async def request():
        result = await client.aio.models.embed_content(
            model=model, contents=[types.Content(parts=[types.Part(text=text)]) for text in texts],
            config=types.EmbedContentConfig(output_dimensionality=EMBEDDING_SIZE))
        vectors = [embedding.values for embedding in result.embeddings or []]
        if len(vectors) != len(texts) or any(len(v or []) != EMBEDDING_SIZE for v in vectors):
            raise ValueError("The embedding reply had an unexpected shape.")
        return vectors

    try:
        return await meter.call("memory_embedding", model, request)
    finally:
        await client.aio.aclose()


def is_daily_quota(error: Exception) -> bool:
    return getattr(error, "code", None) == 429 and "perday" in str(getattr(error, "details", "")).lower()


def is_retryable(error: Exception) -> bool:
    if isinstance(error, errors.APIError):
        return error.code in RETRY_CODES and not is_daily_quota(error)
    return isinstance(error, NETWORK_ERRORS + TIMEOUT_ERRORS)


def retry_delay(error: Exception, attempt: int, base_seconds: float) -> float:
    """Uses the delay Gemini asks for when it gives one, otherwise doubles the base delay each time."""
    asked = re.search(r"retryDelay\W+(\d+(\.\d+)?)s", str(getattr(error, "details", "")))
    if asked and base_seconds:
        return min(float(asked.group(1)), 60)
    return base_seconds * 2 ** (attempt - 1)


def explain_error(error: BaseException) -> str:
    """Turns an exception from a model call into a sentence a person can act on."""
    code = getattr(error, "code", None)
    text = str(getattr(error, "details", error)).lower()
    if isinstance(error, errors.APIError):
        if code in (401, 403) or "api key not valid" in text or "api_key_invalid" in text:
            return "Google rejected the key. Check GOOGLE_API_KEY in the .env file."
        if is_daily_quota(error):
            return ("The free daily limit for this model is used up. Try again tomorrow, "
                    "or set a different MODEL in the .env file.")
        if code == 429:
            return "Gemini is still refusing requests because of the rate limit. Wait a minute and try again."
        if code == 404:
            return "Gemini does not know this model name. Check MODEL and STRONG_MODEL in the .env file."
        if code and code >= 500:
            return "Gemini is busy or unavailable. Try again in a few minutes."
        return f"Gemini refused the request (error {code}). Details are in logs/audit.jsonl."
    if isinstance(error, TIMEOUT_ERRORS):
        return "Gemini did not answer in time. Try again."
    if isinstance(error, NETWORK_ERRORS):
        return "Could not reach Gemini. Check your internet connection."
    return f"An unexpected problem occurred ({type(error).__name__}). Details are in logs/audit.jsonl."


def real_model(name: str, api_key: str, timeout_seconds: float) -> BaseLlm:
    # retry_options is left unset, so the Google client makes exactly one attempt. Retries happen above.
    # vertexai=False: the environment variable GOOGLE_GENAI_USE_VERTEXAI must not send requests elsewhere.
    return Gemini(model=name, client_kwargs={
        "api_key": api_key,
        "vertexai": False,
        "http_options": types.HttpOptions(timeout=int(timeout_seconds * 1000)),
    })


# ---------------------------------------------------------------------------
# Simulated model
# ---------------------------------------------------------------------------

SIMULATED = "Simulated example"


class SimulatedModel(BaseLlm):
    """Returns fixed, clearly labelled example answers. It reads the request only to reuse identifiers."""

    step: str
    delay_seconds: float = 0

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False
                                     ) -> AsyncGenerator[LlmResponse, None]:
        await asyncio.sleep(self.delay_seconds)
        text = llm_request.contents[-1].parts[0].text if llm_request.contents else ""
        found = re.search(r"<data>\s*(.*?)\s*</data>", text, re.DOTALL)
        answer = simulated_answer(self.step, json.loads(found.group(1)) if found else {})
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=json.dumps(answer))]))


def simulated_answer(step: str, data: dict) -> dict:
    s = SIMULATED
    sources = [source["id"] for source in data.get("sources", [])]
    ids = [r["id"] for r in data.get("requirements", [])]
    idea = data.get("idea", "the idea")[:120]
    feedback = data.get("review_feedback")

    if step == "product_manager_brief":
        return {
            "objective": f"{s}: turn this idea into a small first release. Idea: {idea}",
            "target_user": f"{s}: the people named in the idea, trying it for the first time.",
            "scope": [f"{s}: sign up and profile", f"{s}: search and matching", f"{s}: saving and tracking"],
            "non_goals": [f"{s}: payments in the first release"],
            "success_measures": [f"{s}: share of new users who finish the main task in the first week"],
            "user_search_queries": [f"{idea} user problems", f"{idea} user survey"],
            "competitor_search_queries": [f"{idea} alternatives", f"{idea} existing apps"],
        }
    if step == "user_research":
        return {
            "findings": [
                {"statement": f"{s} finding: people lose track of options spread over many places.",
                 "evidence": sources[:2]},
                {"statement": f"{s} finding: people want to know whether an option suits them before applying.",
                 "evidence": sources[2:3]},
                {"statement": f"{s} assumption: most people will use a telephone first.", "evidence": []},
            ],
            "open_questions": [f"{s}: how often would people return each week?"],
        }
    if step == "competitor_analysis":
        return {
            "competitors": [
                {"name": "Example Competitor A (simulated, not a real company)",
                 "offering": f"{s}: a general listing site.", "strengths": [f"{s}: many listings"],
                 "gaps": [f"{s}: weak matching"], "evidence": sources[:1]},
                {"name": "Example Competitor B (simulated, not a real company)",
                 "offering": f"{s}: a community message board.", "strengths": [f"{s}: trusted by its members"],
                 "gaps": [f"{s}: no tracking"], "evidence": sources[1:2]},
            ],
            "opportunities": [{"statement": f"{s}: combine matching with tracking.", "evidence": sources[:1]}],
        }
    if step == "product_manager_requirements":
        rows = [("Create a profile", "The user records skills and interests.", sources[2:3]),
                ("Find matching options", "Options are listed in order of fit with the profile.", sources[:2]),
                ("Explain each match", "Each option shows why it was suggested.", sources[2:3]),
                ("Track progress", "The user marks what they saved and applied to.", [])]
        return {"requirements": [{"id": f"R{n}", "title": t, "description": f"{s}: {d}", "evidence": e}
                                 for n, (t, d, e) in enumerate(rows, 1)]}
    if step == "user_experience":
        # The first answer leaves the last requirement without a screen, so the example shows a send-back.
        covered = ids if feedback else ids[:-1]
        return {
            "journeys": [{"name": f"{s}: first visit",
                          "steps": ["Create a profile", "Read the suggested options", "Save one"]}],
            "screens": [{"name": f"Screen for {rid}", "purpose": f"{s}: supports {rid}.",
                         "wireframe": "+----------------------+\n| Heading              |\n| List of items        |\n"
                                      "| [ Main button ]      |\n+----------------------+",
                         "requirement_ids": [rid]} for rid in covered],
            "requirements_without_screen": [],
        }
    if step == "technical_architect":
        return {
            "components": [{"name": "Web application", "responsibility": f"{s}: screens and sign in.",
                            "requirement_ids": ids},
                           {"name": "Matching service", "responsibility": f"{s}: orders options by fit.",
                            "requirement_ids": ids[1:3]}],
            "stack": [{"layer": "Front end", "choice": "React", "reason": f"{s}: widely known."},
                      {"layer": "Back end", "choice": "Python and FastAPI", "reason": f"{s}: quick to build."},
                      {"layer": "Database", "choice": "PostgreSQL", "reason": f"{s}: reliable and free."}],
            "data_model": [{"name": "User", "fields": ["name", "skills", "interests"]},
                           {"name": "Option", "fields": ["title", "requirements", "closing date"]}],
            "risks": [{"risk": f"{s}: too few options at launch.", "mitigation": "Start with one city."}],
            "efforts": [{"requirement_id": rid, "person_weeks": weeks, "depends_on": depends} for rid, weeks, depends in
                        zip(ids, [2, 3, 1.5, 1], [[], ids[:1], ids[1:2], ids[:1]])],
        }
    if step == "prioritisation":
        numbers = [(800, 2, 0.8), (700, 3, 0.8), (600, 1, 0.5), (400, 1, 0.5)]
        return {"estimates": [{"requirement_id": rid, "reach": r, "impact": i, "confidence": c,
                               "reason": f"{s}: illustrative numbers only."}
                              for rid, (r, i, c) in zip(ids, numbers)]}
    if step == "quality_review":
        return {"issues": [{"severity": "minor", "owner": "user_research",
                            "problem": f"{s}: the assumption about telephone use has not been checked.",
                            "requirement_ids": []}]}
    if step == "plan_writer":
        return {"executive_summary": f"{s}. This plan was produced without a real model, to show how the "
                                     f"team works. Idea: {idea}",
                "next_steps": [f"{s}: interview five possible users.", f"{s}: build the first phase."]}
    if step == "judge":
        return {"usefulness": 4, "consistency": 4, "honesty": 4,
                "reason": "Simulated judge: these scores are fixed and say nothing about quality."}
    raise ValueError(f"No simulated answer for step {step}")
