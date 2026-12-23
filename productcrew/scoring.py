"""RICE scoring, ranking and release phases. Plain arithmetic in code, so every score can be explained."""
from __future__ import annotations


def rice_score(reach: float, impact: float, confidence: float, effort: float) -> float:
    return round(reach * impact * confidence / effort, 2)


def prioritise(requirements: list[dict], estimates: list[dict], efforts: list[dict]) -> list[dict]:
    """One row per requirement, ordered by release phase and then by score.

    Effort is the Technical Architect's person-weeks, so the plan never shows two different efforts.
    A requirement with no estimate or no effort cannot be scored and gets phase None.
    """
    estimate_by_id = {e["requirement_id"]: e for e in estimates}
    effort_by_id = {e["requirement_id"]: e for e in efforts}
    known = {r["id"] for r in requirements}
    rows = []
    for requirement in requirements:
        rid = requirement["id"]
        estimate = estimate_by_id.get(rid)
        effort = effort_by_id.get(rid)
        row = {"requirement_id": rid, "title": requirement["title"], "reach": None, "impact": None,
               "confidence": None, "effort": None, "score": None, "rank": None, "phase": None,
               "depends_on": []}
        if effort:
            row["effort"] = effort["person_weeks"]
            row["depends_on"] = [d for d in effort["depends_on"] if d in known and d != rid]
        if estimate:
            row.update(reach=estimate["reach"], impact=estimate["impact"], confidence=estimate["confidence"])
        if estimate and effort:
            row["score"] = rice_score(row["reach"], row["impact"], row["confidence"], row["effort"])
        rows.append(row)

    scored = sorted((r for r in rows if r["score"] is not None), key=lambda r: -r["score"])
    for position, row in enumerate(scored):
        row["rank"] = position + 1
        row["phase"] = 1 + position * 3 // len(scored)  # best third, middle third, last third
    _pull_dependencies_earlier(rows)
    return sorted(rows, key=lambda r: (r["phase"] or 99, r["rank"] or 99))


def _pull_dependencies_earlier(rows: list[dict]) -> None:
    """Nothing may be released after something that depends on it. Phases only ever move earlier,
    so this stops even when requirements depend on each other in a circle."""
    by_id = {r["requirement_id"]: r for r in rows}
    changed = True
    while changed:
        changed = False
        for row in rows:
            for dependency_id in row["depends_on"]:
                dependency = by_id[dependency_id]
                if row["phase"] and dependency["phase"] and dependency["phase"] > row["phase"]:
                    dependency["phase"] = row["phase"]
                    changed = True
