"""The hosted (Vercel) mode, simulated on this computer with VERCEL=1. Nothing is sent anywhere."""
import asyncio
import builtins
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi.testclient import TestClient

from productcrew import config, memory
from productcrew.service import run_product_crew
from productcrew.web import server
from tests.pipeline.helpers import Script, fake_search
from tests.web.fake_events import run_fake

ROOT = config.ROOT
CODE = "correct-horse-battery"
HOST = "productcrew.vercel.app"
BASE = f"https://{HOST}"
GOOD = {"origin": BASE, "x-access-code": CODE}
IDEA = "I want to build an app that helps college students find internships"
SETTING_NAMES = ("GOOGLE_API_KEY", "GEMINI_API_KEY", "SUPABASE_URL", "SUPABASE_SECRET_KEY", "ACCESS_CODE", "MEMORY",
                 "MEMORY_SUMMARISE_EVERY", "SEARCH_PROVIDER", "MODEL", "VERCEL")


def read_events(text):
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


@contextmanager
def environment(**values):
    """Only these settings exist: a .env file or keys on this computer are never used."""
    with patch.dict(os.environ, {}), patch.object(config, "dotenv_values", lambda _path: {}):
        for name in SETTING_NAMES:
            os.environ.pop(name, None)
        os.environ.update(values)
        yield


@contextmanager
def read_only_project():
    """Makes any attempt to write inside the project folder fail, as it would on Vercel."""
    attempts = []

    def inside(path):
        if not isinstance(path, (str, os.PathLike)):
            return False
        full = Path(os.path.abspath(path))
        return full.is_relative_to(ROOT) and "__pycache__" not in full.parts

    def refuse(path):
        attempts.append(str(path))
        raise PermissionError(f"read-only file system: {path}")

    def guarded_open(original):
        def opener(file, mode="r", *args, **kwargs):
            if set(mode) & set("wax+") and inside(file):
                refuse(file)
            return original(file, mode, *args, **kwargs)
        return opener

    def guarded(original):
        def call(path, *args, **kwargs):
            if inside(path):
                refuse(path)
            return original(path, *args, **kwargs)
        return call

    with patch.object(builtins, "open", guarded_open(builtins.open)), patch.object(io, "open", guarded_open(io.open)), \
            patch.object(os, "mkdir", guarded(os.mkdir)), patch.object(os, "replace", guarded(os.replace)), \
            patch.object(os, "rename", guarded(os.rename)):
        yield attempts


class FakeSupabase(memory.FileStore):
    """Stands in for the Supabase tables; keeps them in one temporary file."""

    name = "Supabase"
    path_to_use: Path

    def __init__(self, url, key):
        super().__init__(FakeSupabase.path_to_use)


class HostedTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def client(self, runner=None, base=BASE, **options):
        settings = {"runner": runner or partial(run_fake, delay=0), "idea_max_length": 600, "hosted": True,
                    "wrong_code_delay": 0, "replay_speed": 0}
        client = TestClient(server.create_app(**{**settings, **options}), base_url=base)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def stream(self, client, idea=IDEA, headers=GOOD):
        return client.post("/api/runs/stream", json={"idea": idea}, headers=headers)

    # ---------- who may start a live run ----------

    def test_without_a_usable_code_only_the_example_works(self):
        for values in ({"ACCESS_CODE": "short"}, {"ACCESS_CODE": "x" * 11}):
            with environment(VERCEL="1", **values):
                client = self.client()
                state = client.get("/api/config").json()
                self.assertEqual((state["hosted"], state["live_runs"], state["access_code_required"]),
                                 (True, False, False), values)
                self.assertIn("switched off", state["message"])
                response = self.stream(client, headers={"origin": BASE, "x-access-code": values.get("ACCESS_CODE", "")})
                self.assertEqual(response.status_code, 403)
                self.assertEqual(client.get("/api/example/events").status_code, 200)

    def test_without_any_code_everyone_may_run_and_nothing_is_remembered(self):
        for values in ({}, {"ACCESS_CODE": ""}):
            with environment(VERCEL="1", SUPABASE_URL="https://example.supabase.co",
                             SUPABASE_SECRET_KEY="sb_secret_TEST_ONLY", **values):
                client = self.client()
                state = client.get("/api/config").json()
                self.assertEqual((state["live_runs"], state["access_code_required"], state["shared_memory"]),
                                 (True, False, False), values)
                self.assertFalse(config.load_settings().memory)
                self.assertEqual(self.stream(client, headers={"origin": BASE}).status_code, 200)
                self.assertEqual(self.stream(client, headers={}).status_code, 403)  # not from this page

    def test_the_code_is_required_and_a_wrong_one_is_slowed(self):
        with environment(VERCEL="1", ACCESS_CODE=CODE):
            client = self.client(wrong_code_delay=0.3)
            state = client.get("/api/config").json()
            self.assertEqual((state["live_runs"], state["access_code_required"]), (True, True))
            self.assertNotIn(CODE, client.get("/api/config").text)
            for given in (None, "", CODE[:-1], CODE + "x", CODE.upper()):
                headers = {"origin": BASE} if given is None else {"origin": BASE, "x-access-code": given}
                started = time.monotonic()
                response = self.stream(client, headers=headers)
                self.assertEqual(response.status_code, 401, given)
                self.assertGreaterEqual(time.monotonic() - started, 0.3)
                self.assertNotIn(CODE, response.text)
            response = self.stream(client)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(CODE, response.text)
            self.assertEqual(read_events(response.text)[-1]["kind"], "run_finished")

    def test_the_wrong_code_delay_is_on_by_default(self):
        self.assertGreater(server.serverless.WRONG_CODE_DELAY_SECONDS, 0)

    def test_origin_must_be_this_site_over_https(self):
        with environment(VERCEL="1", ACCESS_CODE=CODE):
            client = self.client()
            for origin in (None, "null", f"http://{HOST}", "https://evil.example", f"https://{HOST}:444"):
                headers = {"x-access-code": CODE, **({"origin": origin} if origin else {})}
                self.assertEqual(self.stream(client, headers=headers).status_code, 403, origin)
            local = self.client(base="http://127.0.0.1:3000")  # "vercel dev" on your own computer
            headers = {"origin": "http://127.0.0.1:3000", "x-access-code": CODE}
            self.assertEqual(self.stream(local, headers=headers).status_code, 200)

    def test_background_runs_are_not_a_way_around_the_code(self):
        with environment(VERCEL="1", ACCESS_CODE=CODE):
            client = self.client()
            response = client.post("/api/runs", json={"idea": IDEA}, headers={"origin": BASE})
            self.assertEqual(response.status_code, 404)

    def test_the_local_server_is_unchanged(self):
        with environment(ACCESS_CODE=CODE):
            client = self.client(hosted=None, base="http://127.0.0.1:8000")
            state = client.get("/api/config").json()
            self.assertEqual((state["hosted"], state["live_runs"], state["access_code_required"]), (False, True, False))
            headers = {"origin": "http://127.0.0.1:8000", "x-access-code": CODE}
            self.assertEqual(self.stream(client, headers=headers).status_code, 404)
            self.assertEqual(client.get("/api/config", headers={"host": HOST}).status_code, 400)

    # ---------- the streaming run ----------

    def test_everything_after_the_plan_is_sent_and_finished(self):
        steps = []

        async def with_memory_work(idea):
            async for event in run_fake(idea, delay=0):
                yield event
            await asyncio.sleep(0.25)  # summarising, during which nothing is said
            yield event.model_copy(update={"kind": "notice", "message": "Memory summarised.", "data": {}})
            steps.append("all done")

        with environment(VERCEL="1", ACCESS_CODE=CODE):
            response = self.stream(self.client(with_memory_work, stream_keepalive=0.05))
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        self.assertIn(": still working", response.text)
        events = read_events(response.text)
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual(len({e["run_id"] for e in events}), 1)
        self.assertEqual([e["kind"] for e in events[-2:]], ["run_finished", "notice"])
        self.assertEqual(steps, ["all done"])

    def test_time_limit_gives_a_clear_message_and_stops_the_pipeline(self):
        stopped = []

        async def never_ends(idea):
            try:
                async for event in run_fake("hang", delay=0):
                    yield event
            finally:
                stopped.append(True)

        with environment(VERCEL="1", ACCESS_CODE=CODE):
            client = self.client(never_ends, stream_deadline=0.3, stream_keepalive=0.1)
            events = read_events(self.stream(client).text)
            client.get("/api/config")
            self.assertEqual(events[-1]["kind"], "run_failed")
            self.assertIn("300 seconds", events[-1]["message"])
            self.assertTrue(stopped)
            self.assertEqual(self.stream(client).status_code, 200)  # the next run may start

    def test_a_crash_is_reported_without_details(self):
        with environment(VERCEL="1", ACCESS_CODE=CODE):
            events = read_events(self.stream(self.client(), idea="please crash").text)
        self.assertEqual(events[-1]["kind"], "run_failed")
        self.assertNotIn("AIza", json.dumps(events))

    def test_closing_the_page_stops_the_pipeline(self):
        stopped = threading.Event()

        async def never_ends(idea):
            try:
                async for event in run_fake("hang", delay=0):
                    yield event
            finally:
                stopped.set()

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        with environment(VERCEL="1", ACCESS_CODE=CODE):
            app = server.create_app(runner=never_ends, hosted=True, stream_keepalive=0.1)
            web = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical"))
            thread = threading.Thread(target=web.run, daemon=True)
            thread.start()
            try:
                while not web.started:
                    time.sleep(0.02)
                address = f"http://127.0.0.1:{port}"
                headers = {"origin": address, "x-access-code": CODE}
                with httpx.Client(trust_env=False, timeout=10) as client:
                    with client.stream("POST", address + "/api/runs/stream", json={"idea": IDEA},
                                       headers=headers) as response:
                        for line in response.iter_lines():
                            if line.startswith("data: "):
                                break  # leave while the pipeline is still busy
                self.assertTrue(stopped.wait(5), "the pipeline kept running after the visitor left")
            finally:
                web.should_exit = True
                thread.join(5)

    # ---------- the real pipeline, hosted ----------

    def real_pipeline(self, script=None):
        async def embedder(texts):
            return [[1.0, 0.5] for _ in texts]

        def run(idea):
            settings = replace(config.load_settings(), max_requests_per_minute=10_000, retry_wait_seconds=0)
            return run_product_crew(idea, settings=settings, inner_model=script or Script(), searcher=fake_search,
                                    embedder=embedder)

        return run

    def test_hosted_settings_write_under_the_temporary_folder_and_fit_the_time_limit(self):
        with environment(VERCEL="1"):
            settings = config.load_settings()
        for folder in (settings.runs_folder, settings.logs_folder, settings.cache_folder):
            self.assertTrue(folder.is_relative_to(tempfile.gettempdir()), folder)
        saving = 10  # the longest one Supabase request may take
        self.assertLess(settings.run_timeout_seconds + saving + settings.summary_timeout_seconds,
                        server.serverless.DEADLINE_SECONDS)
        self.assertLess(server.serverless.DEADLINE_SECONDS, 300)

    def test_a_full_run_needs_no_write_to_the_project_and_memory_is_off_without_supabase(self):
        with environment(VERCEL="1", ACCESS_CODE=CODE, GOOGLE_API_KEY="test-key-SECRET-123"):
            client = self.client(self.real_pipeline())
            with read_only_project() as attempts:
                response = self.stream(client)
        events = read_events(response.text)
        self.assertEqual(events[-1]["kind"], "run_finished", events[-1])
        self.assertEqual(attempts, [])
        notices = " ".join(e["message"] for e in events if e["kind"] == "notice")
        self.assertIn("Memory is off", notices)
        self.assertNotIn("test-key-SECRET-123", response.text)

    def test_supabase_memory_is_saved_and_summarised_inside_the_request(self):
        FakeSupabase.path_to_use = self.folder / "tables.json"
        values = dict(VERCEL="1", ACCESS_CODE=CODE, GOOGLE_API_KEY="test-key-SECRET-123", MEMORY_SUMMARISE_EVERY="1",
                      SUPABASE_URL="https://example.supabase.co", SUPABASE_SECRET_KEY="sb_secret_TEST_ONLY")
        script = Script(memory_summariser=[{"facts": ["Ideas are aimed at students."]}])
        with environment(**values), patch.object(memory, "SupabaseStore", FakeSupabase):
            client = self.client(self.real_pipeline(script))
            self.assertTrue(client.get("/api/config").json()["shared_memory"])
            response = self.stream(client)
        events = read_events(response.text)
        kinds = [e["kind"] for e in events]
        self.assertIn("run_finished", kinds)
        self.assertIn("Memory summarised 1 runs", events[-1]["message"])
        saved = json.loads(FakeSupabase.path_to_use.read_text(encoding="utf-8"))
        self.assertEqual((len(saved["episodes"]), len(saved["facts"])), (1, 1))
        self.assertNotIn("sb_secret_TEST_ONLY", response.text)

    def test_a_missing_key_points_to_vercel_not_to_a_file(self):
        with environment(VERCEL="1", ACCESS_CODE=CODE):
            client = self.client(run_product_crew)
            with read_only_project() as attempts:
                events = read_events(self.stream(client).text)
        self.assertEqual(events[-1]["kind"], "run_failed")
        self.assertIn("Vercel project's environment variables", events[-1]["message"])
        self.assertNotIn(".env", events[-1]["message"])
        self.assertEqual(attempts, [])

    def test_a_bad_setting_points_to_vercel_and_writes_nothing_to_the_project(self):
        with environment(VERCEL="1", ACCESS_CODE=CODE, SEARCH_PROVIDER="nonsense"):
            client = self.client(run_product_crew)
            with read_only_project() as attempts:
                events = read_events(self.stream(client).text)
        self.assertIn("SEARCH_PROVIDER in the Vercel project's environment variables", events[-1]["message"])
        self.assertEqual(attempts, [])

    def test_memory_choice(self):
        with environment(VERCEL="1"):
            store, warning = memory.choose_store(config.load_settings())
        self.assertIsNone(store)
        self.assertIn("SUPABASE_URL", warning)


class DeploymentFilesTest(unittest.TestCase):
    def test_app_is_exposed_and_hosted_on_vercel(self):
        code = ("import app, fastapi; from fastapi.testclient import TestClient;"
                "assert isinstance(app.app, fastapi.FastAPI);"
                "r = TestClient(app.app, base_url='https://x.vercel.app').get('/api/config').json();"
                "assert r['hosted'] and r['live_runs'] and not r['access_code_required'], r")
        env = {**os.environ, "VERCEL": "1", "ACCESS_CODE": ""}
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)

    def test_vercel_configuration(self):
        settings = json.loads((ROOT / "vercel.json").read_text())["functions"]["app.py"]
        self.assertEqual(settings["maxDuration"], 300)
        excluded = settings["excludeFiles"]
        for needed in ("productcrew", "examples", "static", "prompts"):
            self.assertNotIn(needed, excluded)
        self.assertIn("tests/**", excluded)
        self.assertIn("evals/**", excluded)
        self.assertEqual((ROOT / ".python-version").read_text().strip(), "3.13")

    def test_requirements_hold_only_what_runs(self):
        self.assertNotIn("pytest", (ROOT / "requirements.txt").read_text())
        self.assertIn("pytest", (ROOT / "requirements-dev.txt").read_text())

    def test_secrets_stay_out_of_git_and_uploads(self):
        for name in (".gitignore", ".vercelignore"):
            lines = (ROOT / name).read_text().split()
            self.assertIn(".env", lines, name)
            self.assertIn(".memory/", lines, name)


if __name__ == "__main__":
    unittest.main()
