"""Builds plan.md from the structured outputs, so every number and label in it comes from code."""
from __future__ import annotations

SIMULATED_BANNER = ("> **Simulated example.** No real model or web search was used. Every company, source and "
                    "number below is made up to show how the pipeline works.")
NO_SOURCES_BANNER = ("> **No web sources were retrieved.** Everything this plan says about users and competitors "
                     "is an assumption from the model. Check it before relying on it.")


def label(evidence: list[str]) -> str:
    return f"source cited (search excerpt): {', '.join(evidence)}" if evidence else "assumption"


def _cell(value) -> str:
    return "not set" if value is None else str(value).replace("|", "/").replace("\n", " ")


def _bullets(items: list[str]) -> list[str]:
    return [f"- {item}" for item in items] or ["- None"]


def code_summary(requirements: list[dict], table: list[dict], reason: str) -> dict:
    """Used in place of the Plan Writer's text when the model cannot be called."""
    first = [f"{r['requirement_id']} ({r['title']})" for r in table if r["phase"] == 1]
    return {
        "executive_summary": (f"This summary was written by code, not by the model, because {reason}. "
                              f"The plan has {len(requirements)} requirements. "
                              f"The first release phase contains: {', '.join(first) or 'nothing scored yet'}."),
        "next_steps": ["Check the assumptions with real users.", "Settle the unresolved issues listed below.",
                       "Start the first release phase."],
    }


def build_plan(idea: str, outputs: dict, summary: dict, unresolved: list[dict], sources: list[dict],
               simulated: bool) -> str:
    brief = outputs["product_manager_brief"]
    research = outputs["user_research"]
    competitors = outputs["competitor_analysis"]
    requirements = outputs["product_manager_requirements"]["requirements"]
    design = outputs["user_experience"]
    architecture = outputs["technical_architect"]
    table = outputs["prioritisation"]["table"]

    out = [f"# Development plan: {idea}", ""]
    if simulated:
        out += [SIMULATED_BANNER, ""]
    if not sources:
        out += [NO_SOURCES_BANNER, ""]
    out += ["## Executive summary", "", summary["executive_summary"], "",
            "## Product brief", "", f"**Objective:** {brief['objective']}", "",
            f"**Target user:** {brief['target_user']}", "",
            "**In scope**", "", *_bullets(brief["scope"]), "",
            "**Out of scope**", "", *_bullets(brief["non_goals"]), "",
            "**Success measures**", "", *_bullets(brief["success_measures"]), "",
            "## User research", "",
            *_bullets([f"{c['statement']} _({label(c['evidence'])})_" for c in research["findings"]]), "",
            "**Open questions**", "", *_bullets(research["open_questions"]), "",
            "## Competitors", ""]
    for c in competitors["competitors"]:
        out += [f"### {c['name']}", "", f"{c['offering']} _({label(c['evidence'])})_", "",
                f"- Strengths: {'; '.join(c['strengths']) or 'none recorded'}",
                f"- Gaps: {'; '.join(c['gaps']) or 'none recorded'}", ""]
    out += ["**Opportunities**", "",
            *_bullets([f"{c['statement']} _({label(c['evidence'])})_" for c in competitors["opportunities"]]), "",
            "## Requirements", ""]
    out += _bullets([f"**{r['id']} {r['title']}**: {r['description']} _({label(r['evidence'])})_"
                     for r in requirements])

    out += ["", "## Priorities", "",
            "Score = reach x impact x confidence / effort. Reach, impact and confidence are estimates made by "
            "the model, not measurements. Effort is the Technical Architect's estimate in person-weeks, also "
            "made by the model. A requirement is never released after something that depends on it.", "",
            "| Phase | Requirement | Reach (model estimate) | Impact (model estimate) "
            "| Confidence (model estimate) | Effort | Score | Depends on |",
            "|---|---|---|---|---|---|---|---|"]
    for r in table:
        out.append("| " + " | ".join(_cell(v) for v in (
            r["phase"], f"{r['requirement_id']} {r['title']}", r["reach"], r["impact"], r["confidence"],
            r["effort"], r["score"], ", ".join(r["depends_on"]) or "nothing")) + " |")

    reasons = {e["requirement_id"]: e["reason"] for e in outputs["prioritisation"]["estimates"]}
    out += ["", "**Reason given for each score**", "",
            *_bullets([f"{r['requirement_id']} (score {_cell(r['score'])}): "
                       f"{reasons.get(r['requirement_id']) or 'no reason was given'}" for r in table])]

    out += ["", "## User journeys", ""]
    for journey in design["journeys"]:
        out += [f"### {journey['name']}", "", *[f"{n}. {s}" for n, s in enumerate(journey["steps"], 1)], ""]
    out += ["## Screens", ""]
    for screen in design["screens"]:
        out += [f"### {screen['name']}", "",
                f"{screen['purpose']} (requirements: {', '.join(screen['requirement_ids']) or 'none'})", "",
                "```text", screen["wireframe"].replace("```", "'''"), "```", ""]
    if design["requirements_without_screen"]:
        out += ["**Requirements without a screen**", "",
                *_bullets([f"{n['requirement_id']}: {n['reason']}" for n in design["requirements_without_screen"]]), ""]

    out += ["## Architecture", "", "**Components**", "",
            *_bullets([f"**{c['name']}**: {c['responsibility']} (requirements: "
                       f"{', '.join(c['requirement_ids']) or 'none'})" for c in architecture["components"]]), "",
            "**Technology choices**", "",
            *_bullets([f"{c['layer']}: {c['choice']}. {c['reason']}" for c in architecture["stack"]]), "",
            "**Data model**", "",
            *_bullets([f"{e['name']}: {', '.join(e['fields'])}" for e in architecture["data_model"]]), "",
            "**Risks**", "",
            *_bullets([f"{r['risk']} Mitigation: {r['mitigation']}" for r in architecture["risks"]]), "",
            "## Unresolved issues", "",
            *_bullets([f"({i['severity']}, {i['owner'].replace('_', ' ')}) {i['problem']}" for i in unresolved]), "",
            "## Next steps", "", *_bullets(summary["next_steps"]), "",
            "## Sources", "",
            "An excerpt is the text the search returned, not the whole page. Open the page before relying on it.", ""]
    out += [f"- **{s['id']}** {s['title']} <{s['url']}>\n  > {s['excerpt']}" for s in sources] or \
        ["- No sources were retrieved, so the research in this plan is assumption."]
    return "\n".join(out) + "\n"
