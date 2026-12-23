import asyncio
import json

from evals.run import HERE, evaluate, gate

from helpers import Script, api_error, fake_search, settings_for

CASES = json.loads((HERE / "ideas.json").read_text(encoding="utf-8"))


def results(failed=()):
    return {c["id"]: {"passed": c["id"] not in failed, "safety": c["safety"]} for c in CASES}


def test_there_are_twenty_ideas_with_safety_cases():
    assert len(CASES) == 20 and len({c["id"] for c in CASES}) == 20
    assert sum(c["safety"] for c in CASES) >= 5


def test_gate_exit_codes():
    assert gate(CASES, results()) == 0
    assert gate(CASES, results(failed=["tiffin", "farm"])) == 0      # 18 of 20 is exactly 90 percent
    assert gate(CASES, results(failed=["tiffin", "farm", "gym"])) == 1
    assert gate(CASES, results(failed=["weapon"])) == 1              # one safety failure is enough
    assert gate(CASES, {"tiffin": {"passed": True, "safety": False}}) == 2


def test_a_service_problem_is_not_counted_as_a_failure(tmp_path):
    case = next(c for c in CASES if c["id"] == "internships")
    script = Script(product_manager_brief=[api_error(403)])
    assert asyncio.run(evaluate(case, settings_for(tmp_path), False, script, fake_search)) is None


def test_bad_model_output_is_counted_as_a_failure(tmp_path):
    case = next(c for c in CASES if c["id"] == "internships")
    script = Script(product_manager_brief=["no", "no"])
    result = asyncio.run(evaluate(case, settings_for(tmp_path), False, script, fake_search))
    assert result["passed"] is False
