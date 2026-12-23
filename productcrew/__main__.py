"""Command line: python -m productcrew "your product idea" """
from __future__ import annotations

import argparse
import asyncio
import sys

from .config import SettingsError, load_settings
from .service import run_product_crew


async def show(idea: str, simulated: bool) -> int:
    try:
        folder = load_settings().runs_folder
    except SettingsError as error:
        print(error)
        return 1
    exit_code = 1
    # Read to the very end: with memory on, summarising it happens after the plan is ready.
    async for event in run_product_crew(idea, simulated=simulated):
        if event.kind != "step_started" or event.step != "input_guard":
            print(f"  {event.message}")
        if event.kind == "run_finished":
            print(f"\nPlan: {folder / event.run_id / 'plan.md'}")
            print(f"Model calls used: {event.data['model_calls']}")
            exit_code = 0
        elif event.kind == "run_refused":
            exit_code = 2
    return exit_code


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m productcrew",
                                     description="Turn a product idea into a development plan.")
    parser.add_argument("idea", help="the product idea, in quotation marks")
    parser.add_argument("--simulated", action="store_true",
                        help="use the simulated model: no key, no internet, made-up content")
    arguments = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # Windows terminals
    try:
        sys.exit(asyncio.run(show(arguments.idea, arguments.simulated)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
