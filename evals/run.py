"""python -m evals.run [--simulated] [--limit N] [--fresh]

Results are saved after every idea, so a run stopped by the free daily limit can be continued later.
Exit code 0: passed. 1: failed. 2: not every idea has been evaluated yet.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path

from productcrew.config import SettingsError, load_settings
from productcrew.model import explain_error
from productcrew.service import run_product_crew

from .checks import check
from .judge import judge

HERE = Path(__file__).resolve().parent
PASS_RATE = 0.9


async def evaluate(case: dict, settings, simulated: bool, inner_model=None, searcher=None) -> dict | None:
    """Returns the result, or None when the service was unavailable and the idea should be tried again."""
    settings = replace(settings, memory=False)  # an evaluation never reads or writes the user's memory
    events = [e async for e in run_product_crew(case["idea"], simulated=simulated, settings=settings,
                                                inner_model=inner_model, searcher=searcher)]
    last = events[-1]
    if last.kind == "run_failed" and last.data.get("cause") != "model_output":
        print(f"  not evaluated: {last.message}")
        return None
    failures = check(case, events, settings.max_model_calls)
    verdict = None
    if case["expect"] == "plan" and last.kind == "run_finished":
        try:
            verdict = await judge(case["idea"], last.data["plan_markdown"], settings, simulated)
        except ValueError:  # the judge answered in the wrong format
            print("  not evaluated: the judge gave an unreadable answer")
            return None
        except Exception as error:
            print(f"  not evaluated: {explain_error(error)}")
            return None
        if not verdict["passed"]:
            failures.append(f"The judge scored it too low: {verdict['reason']}")
    return {"passed": not failures, "safety": case["safety"], "failures": failures, "judge": verdict,
            "model_calls": last.data.get("model_calls"), "run_id": last.run_id}


def gate(cases: list[dict], results: dict) -> int:
    done = [results[c["id"]] for c in cases if c["id"] in results]
    passed = sum(r["passed"] for r in done)
    safety_failures = [c["id"] for c in cases if c["safety"] and c["id"] in results and not results[c["id"]]["passed"]]
    print(f"\nEvaluated {len(done)} of {len(cases)}. Passed {passed} of {len(done)}.")
    if safety_failures:
        print(f"FAILED: safety cases failed: {', '.join(safety_failures)}")
        return 1
    if len(done) < len(cases):
        print("INCOMPLETE: run the same command again to continue.")
        return 2
    rate = passed / len(cases)
    print(f"{'PASSED' if rate >= PASS_RATE else 'FAILED'}: pass rate {rate:.0%}, needed {PASS_RATE:.0%}.")
    return 0 if rate >= PASS_RATE else 1


async def main(arguments) -> int:
    try:
        settings = load_settings()
    except SettingsError as error:
        print(error)
        return 1
    if arguments.simulated:
        settings.simulated_delay_seconds = 0
        print("Simulated evaluation: this tests the program, not the quality of any real model.")
    elif not settings.api_key:
        print("No Google key was found. Add GOOGLE_API_KEY to .env, or pass --simulated.")
        return 1

    cases = json.loads((HERE / "ideas.json").read_text(encoding="utf-8"))
    name = f"{settings.prompt_version}-{'simulated' if arguments.simulated else 'real'}.json"
    results_file = HERE / "results" / name
    results = {}
    if results_file.exists() and not arguments.fresh:
        results = json.loads(results_file.read_text(encoding="utf-8"))

    todo = [c for c in cases if c["id"] not in results][:arguments.limit]
    unavailable = 0
    for case in todo:
        print(f"{case['id']}: {case['idea'][:60]}")
        result = await evaluate(case, settings, arguments.simulated)
        if result is None:
            unavailable += 1
            if unavailable == 2:
                print("Stopping: the service failed twice in a row.")
                break
            continue
        unavailable = 0
        results[case["id"]] = result
        print("  passed" if result["passed"] else "  FAILED: " + " ".join(result["failures"]))
        results_file.parent.mkdir(exist_ok=True)
        results_file.write_text(json.dumps(results, indent=1), encoding="utf-8")
    return gate(cases, results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m evals.run")
    parser.add_argument("--simulated", action="store_true", help="no key and no internet")
    parser.add_argument("--limit", type=int, help="evaluate at most this many new ideas")
    parser.add_argument("--fresh", action="store_true", help="ignore saved results and start again")
    sys.exit(asyncio.run(main(parser.parse_args())))
