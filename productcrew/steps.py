"""The work of each node in the graph. Agents never call each other: each step reads earlier
results from the session state and writes its own result back."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Callable

from google.adk import Context, Event
from google.adk.agents import LlmAgent
from pydantic import ValidationError

from . import guardrails
from .config import Settings, prompt
from .contracts import GRAPH, RunEvent
from .model import (CallLimitReached, CallMeter, GatedModel, SimulatedModel, explain_error, real_model)
from .render import build_plan, code_summary
from .schemas import AGENT_SCHEMAS
from .scoring import prioritise
from .search import duckduckgo_search, grounding_searcher, research, simulated_search

# Steps whose results can be sent back, in pipeline order.
PRODUCERS = ["product_manager_brief", "user_research", "competitor_analysis", "product_manager_requirements",
             "user_experience", "technical_architect", "prioritisation"]
# Where the graph is re-entered. A pair that runs in parallel is re-entered just before both of them,
# and the one that was not criticised returns its earlier result without a model call.
ROUTES = {"product_manager_brief": "brief", "user_research": "research", "competitor_analysis": "research",
          "product_manager_requirements": "requirements", "user_experience": "design",
          "technical_architect": "design", "prioritisation": "prioritisation"}
LABELS = {node["id"]: node["label"] for node in GRAPH["nodes"]}


class BadOutput(Exception):
    """The model did not return the required format, even after one repair request."""


class StepFailed(Exception):
    """A step could not finish. The message is safe to show to a person."""


class Run:
    """Everything that belongs to one run: settings, events, model calls and the final result."""

    def __init__(self, run_id: str, idea: str, settings: Settings, simulated: bool,
                 publish: Callable[[RunEvent], None], inner_model=None, searcher=None):
        self.id, self.idea, self.settings, self.simulated = run_id, idea, settings, simulated
        self.publish = publish
        self.inner_model = inner_model  # tests pass a function step -> model
        self.searcher = searcher  # tests pass a fake search
        self.events: list[RunEvent] = []
        self.meter = CallMeter(
            settings.max_model_calls, None if simulated else settings.max_requests_per_minute,
            settings.request_timeout_seconds, 0 if simulated else settings.retry_wait_seconds, self.log,
            # Search and memory calls are not steps in the graph, so their notices name no step.
            lambda step, message: self.emit("notice", step if step in LABELS else None, message))
        self.attempts: dict[str, int] = {}
        self.refusal: str | None = None
        self.failure: str | None = None
        self.failure_cause = "service"  # "model_output" when the model itself answered wrongly
        self.result: dict | None = None
        self.revision_abandoned = False
        self.ended = False  # True once the outcome event has been sent
        self.gemini_clients: dict = {}  # one per model name, so connections are reused
        self.memory = None  # set by the service; stays None for simulated runs and when MEMORY=off
        self.episode: dict | None = None  # what memory keeps about this run

    def log(self, record: dict) -> None:
        line = guardrails.audit(self.settings.logs_folder, {"run_id": self.id, **record},
                                self.settings.api_key, self.settings.supabase_key)
        if self.settings.hosted and "error" in record:  # the file is lost on Vercel; the runtime log is not
            print(line, file=sys.stderr, flush=True)

    def emit(self, kind: str, step: str | None = None, message: str = "", data: dict | None = None) -> RunEvent:
        event = RunEvent(seq=len(self.events) + 1, run_id=self.id, time=datetime.now(timezone.utc).isoformat(),
                         kind=kind, step=step, attempt=self.attempts.get(step, 1), message=message,
                         data=data or {}, simulated=self.simulated)
        self.events.append(event)
        self.log({"kind": kind, "step": step, "attempt": event.attempt, "message": message})
        self.publish(event)
        return event

    def start(self, step: str, kind: str = "step_started", message: str = "", data: dict | None = None) -> None:
        self.attempts[step] = self.attempts.get(step, 0) + 1
        self.emit(kind, step, message or f"{LABELS[step]} started.", data)

    def model(self, step: str) -> GatedModel:
        strong = step in ("quality_review", "plan_writer")
        name = (self.settings.strong_model or self.settings.model) if strong else self.settings.model
        if step.startswith("search:"):
            step, name = step.split(":", 1)[1], self.settings.grounding_model
        if self.inner_model:
            inner = self.inner_model(step)
        elif self.simulated:
            inner = SimulatedModel(model=name, step=step, delay_seconds=self.settings.simulated_delay_seconds)
        else:
            if name not in self.gemini_clients:
                self.gemini_clients[name] = real_model(name, self.settings.api_key,
                                                       self.settings.request_timeout_seconds)
            inner = self.gemini_clients[name]
        return GatedModel(model=name, inner=inner, step=step, meter=self.meter)

    def search_function(self, step: str):
        if self.searcher:
            return self.searcher
        if self.simulated:
            return simulated_search
        provider = self.settings.search_provider
        if provider == "duckduckgo":
            return duckduckgo_search
        if provider == "gemini_grounding":
            return grounding_searcher(self.model(f"search:{step}"))
        return None


# ---------------------------------------------------------------------------
# Shared machinery
# ---------------------------------------------------------------------------

async def ask(run: Run, ctx: Context, step: str, payload: dict) -> dict:
    """Calls one agent and returns its structured output, with exactly one repair retry."""
    feedback = ctx.state.get("feedback", {}).get(step)
    if feedback:
        previous = dict(ctx.state.get("before_revision", {}).get(step) or {})
        previous.pop("sources", None)
        payload = {**payload, "review_feedback": feedback, "your_previous_answer": previous}

    instruction = prompt(run.settings, step) + prompt(run.settings, "shared")
    agent = LlmAgent(
        name=f"{step}_agent", model=run.model(step), output_schema=AGENT_SCHEMAS[step], include_contents="none",
        instruction=lambda _context: instruction,  # a function, so braces in the text are never templated
    )
    # "<" is escaped so that nothing inside the data can close the <data> block.
    message = "<data>\n" + json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c") + "\n</data>"

    for attempt in (1, 2):
        try:
            answer = await ctx.run_node(agent, node_input=message)
            if answer is not None:
                return answer
            problem = "the answer was empty"
        except Exception as failure:
            # ADK wraps an agent's error; the original one is in its .error attribute.
            error = getattr(failure, "error", failure)
            if not isinstance(error, ValidationError):
                raise error
            problem = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
        if attempt == 1:
            run.emit("step_repaired", step, f"{LABELS[step]} returned the wrong format. Asking once more.")
            message += f"\nYour last answer was rejected ({problem}). Return only the required structured format."
    raise BadOutput(problem)


async def run_step(run: Run, ctx: Context, step: str, work, fallback=None) -> dict:
    """Runs `work`, records events, and decides what happens when it cannot run.

    fallback(reason) gives a stand-in result for the two steps the plan can do without a model.
    """
    earlier = ctx.state.get(step)
    if earlier is None and run.revision_abandoned and step != "quality_review":
        earlier = ctx.state.get("before_revision", {}).get(step)
        ctx.state[step] = earlier
    if earlier is not None and step in PRODUCERS:
        run.start(step, "step_reused", f"{LABELS[step]} kept its earlier result (no model call).",
                  {"output": earlier})
        return earlier

    run.start(step)
    calls_before = len(run.meter.trace)
    started = datetime.now(timezone.utc)
    try:
        try:
            output = await work()
        except (CallLimitReached, BadOutput) as error:
            bad_format = isinstance(error, BadOutput)
            problem = f"{LABELS[step]} returned the wrong format twice." if bad_format else str(error)
            run.log({"kind": "step_problem", "step": step, "error": str(error)})
            previous = ctx.state.get("before_revision", {}).get(step)
            if previous is not None:  # a revision failed, but a complete first version exists
                run.revision_abandoned = True
                run.emit("notice", step, f"{problem} The revision is dropped and the first version is kept.")
                output = previous
            elif fallback:
                run.emit("notice", step, problem)
                output = fallback("the model returned the wrong format twice" if bad_format
                                  else "the limit on model calls for this run was reached")
            elif bad_format:
                run.failure_cause = "model_output"
                raise StepFailed(f"The model returned output in the wrong format twice in the step "
                                 f"'{LABELS[step]}'. Try again, or set a different MODEL in the .env file.")
            else:
                raise StepFailed(f"{problem} The plan was not complete. Raise MAX_MODEL_CALLS in the .env file.")
    except Exception as error:
        run.log({"kind": "step_error", "step": step, "error": f"{type(error).__name__}: {error}"[:2000]})
        message = str(error) if isinstance(error, StepFailed) else explain_error(error)
        run.failure = run.failure or message
        raise StepFailed(message) from None

    ctx.state[step] = output
    calls = [c for c in run.meter.trace[calls_before:] if c["step"] == step]
    tokens = [c["tokens"] for c in calls if c.get("tokens")]
    run.emit("step_finished", step, f"{LABELS[step]} finished.", {
        "output": output, "seconds": round((datetime.now(timezone.utc) - started).total_seconds(), 2),
        "model_calls": len(calls), "tokens": sum(tokens) if tokens else None, "trace": calls})
    return output


def finish(run: Run, step: str, answer: dict, valid_ids: set[str]) -> dict:
    """Output filter and citation check, applied to every agent's answer."""
    removed: list[str] = []
    output = guardrails.check_citations(guardrails.clean_output(answer), valid_ids, removed)
    if removed:
        output["removed_citations"] = sorted(set(removed))
        run.emit("notice", step, f"Removed citations that the search did not return: {', '.join(sorted(set(removed)))}.")
    return output


def all_sources(state) -> list[dict]:
    return [source for step in ("user_research", "competitor_analysis")
            for source in (state.get(step) or {}).get("sources", [])]


def requirements_of(state) -> list[dict]:
    return state["product_manager_requirements"]["requirements"]


def brief_of(state) -> dict:
    return {k: state["product_manager_brief"][k]
            for k in ("objective", "target_user", "scope", "non_goals", "success_measures")}


def without_sources(output: dict) -> dict:
    return {k: v for k, v in output.items() if k not in ("sources", "removed_citations")}


# ---------------------------------------------------------------------------
# The steps
# ---------------------------------------------------------------------------

async def input_guard(run: Run, ctx: Context):
    run.start("input_guard")
    try:
        idea = guardrails.check_idea(run.idea)
    except guardrails.Refused as refusal:
        run.refusal = str(refusal)
        run.emit("step_finished", "input_guard", run.refusal,
                 {"output": {"accepted": False, "reason": run.refusal}, "seconds": 0, "model_calls": 0, "tokens": None})
        return Event(output={"accepted": False}, route="refused")
    ctx.state["idea"] = idea
    run.emit("step_finished", "input_guard", "The idea passed the input filter.",
             {"output": {"accepted": True, "idea": idea}, "seconds": 0, "model_calls": 0, "tokens": None})
    return Event(output={"accepted": True}, route="accepted")


async def product_manager_brief(run: Run, ctx: Context):
    step = "product_manager_brief"

    async def work():
        payload = {"idea": ctx.state["idea"]}
        if run.memory and (remembered := await run.memory.recall(ctx.state["idea"])):
            payload["memory"] = remembered  # data for the agent to weigh, never a research source
        output = finish(run, step, await ask(run, ctx, step, payload), set())
        output["user_search_queries"] = output["user_search_queries"][:2]
        output["competitor_search_queries"] = output["competitor_search_queries"][:2]
        return output

    return await run_step(run, ctx, step, work)


async def research_step(run: Run, ctx: Context, step: str, query_field: str):
    async def work():
        sources, problems = await research(
            step, ctx.state["product_manager_brief"][query_field], run.search_function(step), run.settings,
            use_cache=not (run.simulated or run.searcher))
        for problem in dict.fromkeys(problems):
            run.emit("notice", step, problem)
        answer = await ask(run, ctx, step, {"idea": ctx.state["idea"], "brief": brief_of(ctx.state),
                                            "sources": sources})
        output = finish(run, step, answer, {s["id"] for s in sources})
        output["sources"] = sources
        return output

    return await run_step(run, ctx, step, work)


async def user_research(run: Run, ctx: Context):
    return await research_step(run, ctx, "user_research", "user_search_queries")


async def competitor_analysis(run: Run, ctx: Context):
    return await research_step(run, ctx, "competitor_analysis", "competitor_search_queries")


async def product_manager_requirements(run: Run, ctx: Context):
    step = "product_manager_requirements"

    async def work():
        sources = all_sources(ctx.state)
        answer = await ask(run, ctx, step, {
            "idea": ctx.state["idea"], "brief": brief_of(ctx.state),
            "user_research": without_sources(ctx.state["user_research"]),
            "competitor_analysis": without_sources(ctx.state["competitor_analysis"]), "sources": sources})
        output = finish(run, step, answer, {s["id"] for s in sources})
        for number, requirement in enumerate(output["requirements"], 1):
            requirement["id"] = f"R{number}"  # numbered by code, so identifiers are always unique
        return output

    return await run_step(run, ctx, step, work)


async def user_experience(run: Run, ctx: Context):
    step = "user_experience"

    async def work():
        answer = await ask(run, ctx, step, {"brief": brief_of(ctx.state), "requirements": requirements_of(ctx.state)})
        output = finish(run, step, answer, set())
        known = {r["id"] for r in requirements_of(ctx.state)}
        for screen in output["screens"]:
            screen["requirement_ids"] = [i for i in screen["requirement_ids"] if i in known]
        output["requirements_without_screen"] = [
            n for n in output["requirements_without_screen"] if n["requirement_id"] in known and n["reason"].strip()]
        return output

    return await run_step(run, ctx, step, work)


async def technical_architect(run: Run, ctx: Context):
    step = "technical_architect"

    async def work():
        answer = await ask(run, ctx, step, {"brief": brief_of(ctx.state), "requirements": requirements_of(ctx.state)})
        output = finish(run, step, answer, set())
        known = {r["id"] for r in requirements_of(ctx.state)}
        for component in output["components"]:
            component["requirement_ids"] = [i for i in component["requirement_ids"] if i in known]
        output["efforts"] = one_per_requirement(output["efforts"], known)
        for effort in output["efforts"]:
            effort["depends_on"] = [i for i in effort["depends_on"] if i in known and i != effort["requirement_id"]]
        return output

    return await run_step(run, ctx, step, work)


def one_per_requirement(items: list[dict], known: set[str]) -> list[dict]:
    first = {}
    for item in items:
        if item["requirement_id"] in known:
            first.setdefault(item["requirement_id"], item)
    return list(first.values())


async def prioritisation(run: Run, ctx: Context):
    step = "prioritisation"

    async def work():
        efforts = ctx.state["technical_architect"]["efforts"]
        answer = await ask(run, ctx, step, {
            "brief": brief_of(ctx.state), "requirements": requirements_of(ctx.state), "effort_estimates": efforts,
            "user_research": without_sources(ctx.state["user_research"])})
        output = finish(run, step, answer, set())
        output["estimates"] = one_per_requirement(output["estimates"], {r["id"] for r in requirements_of(ctx.state)})
        output["table"] = prioritise(requirements_of(ctx.state), output["estimates"], efforts)
        return output

    return await run_step(run, ctx, step, work)


def issue(severity: str, owner: str, problem: str, ids: list[str]) -> dict:
    return {"severity": severity, "owner": owner, "problem": problem, "requirement_ids": ids}


def code_checks(state) -> list[dict]:
    """The checks that need no judgement. They run before the reviewing agent."""
    issues = []
    design = state["user_experience"]
    with_screen = {i for s in design["screens"] for i in s["requirement_ids"]}
    with_screen |= {n["requirement_id"] for n in design["requirements_without_screen"]}
    with_effort = {e["requirement_id"] for e in state["technical_architect"]["efforts"]}
    with_estimate = {e["requirement_id"] for e in state["prioritisation"]["estimates"]}
    for requirement in requirements_of(state):
        rid = requirement["id"]
        if rid not in with_screen:
            issues.append(issue("serious", "user_experience", f"{rid} has no screen and no reason for having none.", [rid]))
        if rid not in with_effort:
            issues.append(issue("serious", "technical_architect", f"{rid} has no effort estimate.", [rid]))
        if rid not in with_estimate:
            issues.append(issue("serious", "prioritisation", f"{rid} has no score.", [rid]))

    phase = {r["requirement_id"]: r["phase"] for r in state["prioritisation"]["table"]}
    for row in state["prioritisation"]["table"]:
        for dependency in row["depends_on"]:
            if row["phase"] and phase.get(dependency) and phase[dependency] > row["phase"]:
                issues.append(issue("serious", "prioritisation",
                                    f"{dependency} is released after {row['requirement_id']}, which depends on it.",
                                    [dependency, row["requirement_id"]]))

    known = {s["id"] for s in all_sources(state)}
    for step in ("user_research", "competitor_analysis", "product_manager_requirements"):
        cited: list[str] = []
        guardrails.check_citations(without_sources(state[step]), known, cited)
        if cited:
            issues.append(issue("serious", step, f"Cites sources that were not retrieved: {', '.join(cited)}.", []))
        if state[step].get("removed_citations"):
            issues.append(issue("minor", step, "Cited sources that the search did not return. They were removed.", []))
    return issues


def downstream(owners: set[str]) -> set[str]:
    """The owners and every step that builds on their work."""
    stale = set(owners)
    while True:
        more = {b for a, b in GRAPH["edges"] if a in stale and b in PRODUCERS} - stale
        if not more:
            return stale
        stale |= more


def calls_needed(run: Run, stale: set[str]) -> int:
    searches = 0
    if run.settings.search_provider == "gemini_grounding" and not (run.simulated or run.searcher):
        searches = 2 * len(stale & {"user_research", "competitor_analysis"})
    return len(stale) + searches + 2  # plus the second review and the Plan Writer


async def quality_review(run: Run, ctx: Context):
    step = "quality_review"

    async def work():
        if run.revision_abandoned:  # put the complete first version back, so the plan stays consistent
            for name, earlier in ctx.state["before_revision"].items():
                ctx.state[name] = earlier
            return {"issues": ctx.state["first_review"], "model_review": "not repeated"}
        found = code_checks(ctx.state)
        answer = await ask(run, ctx, step, {
            "idea": ctx.state["idea"], **{name: without_sources(ctx.state[name]) for name in PRODUCERS},
            "sources": all_sources(ctx.state), "code_check_issues": found})
        known = {r["id"] for r in requirements_of(ctx.state)}
        judged = finish(run, step, answer, {s["id"] for s in all_sources(ctx.state)})["issues"]
        for item in judged:
            item["requirement_ids"] = [i for i in item["requirement_ids"] if i in known]
        return {"issues": found + judged, "model_review": "done"}

    def without_model(reason: str) -> dict:
        return {"issues": code_checks(ctx.state) + [issue(
            "minor", "quality_review", f"Only the automatic checks ran, because {reason}.", [])],
            "model_review": "skipped"}

    output = await run_step(run, ctx, step, work, without_model)
    serious = [i for i in output["issues"] if i["severity"] == "serious"]
    revisions = ctx.state.get("revisions", 0)

    if serious and revisions < run.settings.max_revisions and not run.revision_abandoned:
        owners = {i["owner"] for i in serious}
        stale = downstream(owners)
        if run.meter.remaining() >= calls_needed(run, stale):
            ctx.state["revisions"] = revisions + 1
            ctx.state["before_revision"] = {name: ctx.state[name] for name in PRODUCERS}
            ctx.state["first_review"] = output["issues"]
            ctx.state["feedback"] = {o: [i for i in serious if i["owner"] == o] for o in owners}
            for name in stale:
                ctx.state[name] = None
            ordered = [name for name in PRODUCERS if name in owners]
            for name in ordered:
                run.emit("sent_back", name, f"Quality Review sent work back to {LABELS[name]}.",
                         {"issues": ctx.state["feedback"][name]})
            return Event(output={"route": ROUTES[ordered[0]]}, route=ROUTES[ordered[0]])
        run.emit("notice", step, "There are not enough model calls left to revise, so the issues are listed instead.")

    ctx.state["unresolved_issues"] = output["issues"]
    return Event(output={"route": "finish"}, route="finish")


async def plan_writer(run: Run, ctx: Context):
    step = "plan_writer"
    outputs = {name: ctx.state[name] for name in PRODUCERS}
    unresolved = ctx.state["unresolved_issues"]
    sources = all_sources(ctx.state)

    def by_code(reason: str) -> dict:
        return {**code_summary(requirements_of(ctx.state), outputs["prioritisation"]["table"], reason),
                "written_by": "code"}

    async def work():
        answer = await ask(run, ctx, step, {
            "idea": ctx.state["idea"], "brief": brief_of(ctx.state), "requirements": requirements_of(ctx.state),
            "priorities": outputs["prioritisation"]["table"], "unresolved_issues": unresolved})
        output = finish(run, step, answer, {s["id"] for s in sources})
        return {**output, "written_by": "model"}

    summary = await run_step(run, ctx, step, work, by_code)
    run.episode = {
        "run_id": run.id, "created_at": datetime.now(timezone.utc).isoformat(), "idea": ctx.state["idea"],
        "summary": summary["executive_summary"][:600],
        "requirements": [r["title"][:100] for r in requirements_of(ctx.state)],
        "unresolved": [i["problem"][:200] for i in unresolved][:5],
    }
    run.result = {
        "plan_markdown": build_plan(ctx.state["idea"], outputs, summary, unresolved, sources, run.simulated),
        "unresolved_issues": unresolved, "model_calls": run.meter.used, "sources": sources,
        "outputs": outputs,  # the final version of every step, used by the evaluation
    }
    return {"done": True}
