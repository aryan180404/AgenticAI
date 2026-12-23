"""A stand-in for productcrew.service.run_product_crew, used only by the web tests.

The idea text chooses the scenario: "refuse", "fail", "crash" or "hang" anywhere in it; "remember" adds a memory notice after the result, as the real pipeline can.
Everything here is invented test data and is marked simulated.
"""
import asyncio
from datetime import datetime, timezone

from productcrew.contracts import RunEvent

HOSTILE = '<img src=x onerror="window.__pwned=1"><script>window.__pwned=2</script>'

SOURCES = [
    {"id": "S1", "title": "Shared expenses among students " + HOSTILE,
     "url": "https://example.org/students", "excerpt": "Students often split grocery bills unevenly. " + HOSTILE},
    {"id": "S2", "title": "A link that must not work", "url": "javascript:window.__pwned=3",
     "excerpt": "This address is not http."},
]

PLAN = f"""# Development plan: shared grocery bills

## Executive summary
A small web application that lets **hostel students** record and settle shared grocery bills. {HOSTILE}

## Requirements
| Identifier | Requirement | Evidence | Priority score | Release |
|---|---|---|---|---|
| R1 | Add a bill and choose who shares it | S1 | 48 | First |
| R2 | Show who owes whom | assumption | 32 | First |

## Screens
```
+----------------------+
| Bills          [Add] |
| Milk      shared by 3|
+----------------------+
```

- Build R1 first
  - then R2
- [Read the source](https://example.org/students)
- [Do not follow](javascript:window.__pwned=4)

1. Interview five students
2. Build a clickable prototype
"""


def now():
    return datetime.now(timezone.utc).isoformat()


async def run_fake(idea: str, delay: float = 0.05):
    seq = 0

    def event(kind, step=None, attempt=1, message="", **data):
        nonlocal seq
        seq += 1
        return RunEvent(seq=seq, run_id="fake", time=now(), kind=kind, step=step, attempt=attempt,
                        message=message, data=data, simulated=True)

    async def one(step, output, attempt=1):
        yield event("step_started", step, attempt)
        await asyncio.sleep(delay)
        yield event("step_finished", step, attempt, output=output, seconds=1.234, model_calls=1, tokens=812)

    async def pair(first, second, first_output, second_output, attempt=1):
        yield event("step_started", first, attempt)
        yield event("step_started", second, attempt)
        await asyncio.sleep(delay * 2)
        yield event("step_finished", first, attempt, output=first_output, seconds=2.1, model_calls=1, tokens=900)
        await asyncio.sleep(delay)
        yield event("step_finished", second, attempt, output=second_output, seconds=2.9, model_calls=1, tokens=950)

    yield event("run_started", message="Run started")
    if "crash" in idea:
        raise RuntimeError("secret-key-AIza123 must never reach the browser")
    if "hang" in idea:
        yield event("step_started", "input_guard")
        await asyncio.sleep(3600)
    async for item in one("input_guard", {"accepted": True, "cleaned_idea": idea, "removed": []}):
        yield item
    if "refuse" in idea:
        yield event("run_refused", "input_guard", message="The idea asks for something dangerous.")
        return
    async for item in one("product_manager_brief", {
        "objective": "Make splitting grocery bills fair and quick. " + HOSTILE,
        "target_user": "Hostel students who share food",
        "scope": ["Record a bill", "Split it", "Settle up"],
        "non_goals": ["Payments inside the application"],
        "user_queries": ["how students split grocery bills"],
    }):
        yield item
    if "fail" in idea:
        yield event("step_started", "user_research")
        yield event("run_failed", message="The model service refused the request because the daily limit was reached.")
        return
    research = {"findings": [{"statement": "Bills are often split unevenly", "evidence": ["S1"]},
                             {"statement": "Students prefer not to install applications", "evidence": []}],
                "open_questions": ["How often do groups change?"]}
    rivals = {"competitors": [{"name": "Splitwise", "offering": "General expense splitting",
                               "strengths": ["Well known"], "gaps": ["Not built for hostels"], "evidence": ["S1"]}],
              "opportunities": [{"statement": "A version that needs no installation", "evidence": []}]}
    async for item in pair("user_research", "competitor_analysis", research, rivals):
        yield item
    requirements = {"requirements": [
        {"id": "R1", "title": "Add a bill", "description": "Record the total and who shares it.", "evidence": ["S1"]},
        {"id": "R2", "title": "Show balances", "description": "Show who owes whom.", "evidence": []}]}
    yield event("step_repaired", "product_manager_requirements",
                message="The first reply did not match the required shape, so it was asked for again.")
    async for item in one("product_manager_requirements", requirements):
        yield item
    experience = {"journeys": [{"name": "After shopping", "steps": ["Open the page", "Add the bill"]}],
                  "screens": [{"name": "Bills", "purpose": "List and add bills",
                               "wireframe": "+------------------+\n| Bills      [Add] |\n+------------------+",
                               "requirement_ids": ["R1", "R2"]}],
                  "requirements_without_screen": []}
    architecture = {"components": [{"name": "Web application", "responsibility": "Records bills",
                                    "requirement_ids": ["R1"]}],
                    "stack": [{"layer": "Server", "choice": "Python", "reason": "The team knows it."}],
                    "data_model": [{"name": "Bill", "fields": ["total", "paid_by", "shared_with"]}],
                    "risks": [{"risk": "People stop adding bills", "mitigation": "Make it take ten seconds."}],
                    "efforts": [{"requirement_id": "R1", "person_weeks": 2.0, "depends_on": []},
                                {"requirement_id": "R2", "person_weeks": 1.0, "depends_on": ["R1"]}]}
    async for item in pair("user_experience", "technical_architect", experience, architecture):
        yield item
    scores = {"ranked": [
        {"requirement_id": "R1", "reach": 80, "impact": 2, "confidence": 0.6, "effort": 2, "score": 48.0, "rank": 1, "phase": 1},
        {"requirement_id": "R2", "reach": 80, "impact": 1, "confidence": 0.8, "effort": 2, "score": 32.0, "rank": 2, "phase": 1}]}
    async for item in one("prioritisation", scores):
        yield item
    issue = {"owner": "technical_architect", "severity": "serious", "problem": "R2 has no effort estimate. " + HOSTILE,
             "requirement_ids": ["R2"]}
    async for item in one("quality_review", {"issues": [issue]}):
        yield item
    yield event("sent_back", "technical_architect", 2,
                message="Quality Review sent work back to Technical Architect", issues=[issue])
    await asyncio.sleep(delay * 4)
    yield event("step_reused", "user_experience", 2, message="User Experience reused its earlier result.")
    for step, output in (("technical_architect", architecture), ("prioritisation", scores),
                         ("quality_review", {"issues": []}),
                         ("plan_writer", {"executive_summary": "A small web application.", "next_steps": ["Interview students"]})):
        async for item in one(step, output, 2 if step != "plan_writer" else 1):
            yield item
    yield event("run_finished", message="The plan is ready", plan_markdown=PLAN, model_calls=11, sources=SOURCES,
                unresolved_issues=[{"owner": "product_manager_requirements", "severity": "minor",
                                    "problem": "No requirement covers deleting a bill.", "requirement_ids": []}])
    if "remember" in idea:
        await asyncio.sleep(delay * 4)
        yield event("notice", message="Memory summarised 3 runs into 1 lasting fact(s).")
