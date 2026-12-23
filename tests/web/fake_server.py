"""Start the web interface on the fake pipeline, for checking the page by hand or in a browser.

    python -m tests.web.fake_server --port 8765 --delay 0.6
    python -m tests.web.fake_server --hosted --access-code a-long-test-code     (imitates Vercel)
"""
import argparse
import asyncio
import json
import os
import tempfile
from functools import partial
from pathlib import Path

from productcrew.web.server import create_app, serve
from tests.web.fake_events import run_fake


async def write_example(path: Path) -> Path:
    events = [e.model_dump() async for e in run_fake("a test idea", delay=0)]
    path.write_text(json.dumps(events), encoding="utf-8")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--delay", type=float, default=0.6)
    parser.add_argument("--hosted", action="store_true")
    parser.add_argument("--access-code", default="")
    args = parser.parse_args()
    if args.hosted:
        os.environ.update(VERCEL="1", ACCESS_CODE=args.access_code)
    example = asyncio.run(write_example(Path(tempfile.mkdtemp()) / "example_run.json"))
    serve(create_app(runner=partial(run_fake, delay=args.delay), example_path=example,
                     replay_speed=min(1.0, args.delay), idea_max_length=500), args.port)
