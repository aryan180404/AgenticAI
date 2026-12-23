"""A scripted stand-in for Gemini and small functions to run the pipeline in tests."""
import asyncio
import json
import re
import time

from google.adk.models import BaseLlm, LlmResponse
from google.genai import errors, types

from productcrew.config import Settings
from productcrew.model import simulated_answer
from productcrew.service import run_product_crew

IDEA = "I want to build an app that helps college students find internships"
KEY = "test-key-SECRET-123"


def settings_for(folder, **changes) -> Settings:
    values = dict(api_key=KEY, runs_folder=folder / "runs", logs_folder=folder / "logs",
                  cache_folder=folder / "cache", simulated_delay_seconds=0, retry_wait_seconds=0,
                  memory_file=folder / "memory.json",  # memory itself stays off unless a test turns it on
                  max_requests_per_minute=10_000)
    return Settings(**{**values, **changes})


async def fake_search(query):
    return [{"title": f"Page {n}", "url": f"https://example.com/{abs(hash(query))}/{n}",
             "excerpt": f"Excerpt {n}"} for n in range(3)]


def api_error(code, message="", status="", details=None):
    body = {"error": {"code": code, "message": message, "status": status, "details": details or []}}
    return (errors.ServerError if code >= 500 else errors.ClientError)(code, body)


DAILY = [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]


class Script:
    """behaviour[step] is a list used one item per call. An item is an Exception to raise,
    a str to return as the raw answer, a dict to return as JSON, or a function(data) returning one.
    When the list is used up, the simulated answer is returned."""

    def __init__(self, delay=0.0, natural_gap=False, **behaviour):
        self.behaviour = {step: list(items) for step, items in behaviour.items()}
        self.delay, self.natural_gap = delay, natural_gap
        self.calls = []  # (step, started, ended, data)

    def __call__(self, step):
        return ScriptedModel(model="scripted", step=step, script=self)

    def steps(self):
        return [c[0] for c in self.calls]


class ScriptedModel(BaseLlm):
    step: str
    script: object

    @property
    def capabilities(self):
        from google.adk.models import LlmCapabilities
        return LlmCapabilities(output_schema_and_tools=False)

    async def generate_content_async(self, llm_request, stream=False):
        started = time.monotonic()
        found = re.search(r"<data>\s*(.*?)\s*</data>", llm_request.contents[-1].parts[0].text, re.DOTALL)
        data = json.loads(found.group(1)) if found else {}
        await asyncio.sleep(self.script.delay)
        self.script.calls.append((self.step, started, time.monotonic(), data))
        queue = self.script.behaviour.get(self.step)
        item = queue.pop(0) if queue else None
        if callable(item) and not isinstance(item, BaseException):
            item = item(data)
        if isinstance(item, BaseException):
            raise item
        if item is None:
            if self.step == "user_experience" and not self.script.natural_gap:
                data = {**data, "review_feedback": True}  # cover every requirement
            item = simulated_answer(self.step, data)
        text = item if isinstance(item, str) else json.dumps(item)
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]))


def serious(owner):
    return {"issues": [{"severity": "serious", "owner": owner, "problem": f"Change {owner}.", "requirement_ids": []}]}


async def collect(idea=IDEA, **options):
    return [event async for event in run_product_crew(idea, **options)]


def run(folder, script=None, idea=IDEA, searcher=fake_search, **changes):
    script = script or Script()
    events = asyncio.run(collect(idea, settings=settings_for(folder, **changes), inner_model=script,
                                 searcher=searcher))
    return events, script


def of(events, kind, step=None):
    return [e for e in events if e.kind == kind and (step is None or e.step == step)]
