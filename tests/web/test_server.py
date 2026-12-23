import asyncio
import json
import tempfile
import time
import unittest
from functools import partial
from pathlib import Path

from fastapi.testclient import TestClient

from productcrew.contracts import GRAPH
from productcrew.web import server
from tests.web.fake_events import run_fake
from tests.web.fake_server import write_example

BASE = "http://127.0.0.1:8000"
ORIGIN = {"origin": BASE}


def read_events(text):
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


class ServerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.example = asyncio.run(write_example(Path(folder.name) / "example_run.json"))
        self.client = self.make_client()

    def make_client(self, **options):
        settings = {"runner": partial(run_fake, delay=0), "example_path": self.example,
                    "replay_speed": 0, "idea_max_length": 50}
        client = TestClient(server.create_app(**{**settings, **options}), base_url=BASE)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def start(self, idea="split grocery bills", client=None, headers=ORIGIN):
        return (client or self.client).post("/api/runs", json={"idea": idea}, headers=headers)

    def events(self, run_id, query=""):
        return read_events(self.client.get(f"/api/runs/{run_id}/events{query}").text)

    def test_graph_carries_limit_from_server(self):
        body = self.client.get("/api/graph").json()
        self.assertEqual(body["nodes"], GRAPH["nodes"])
        self.assertEqual(body["edges"], GRAPH["edges"])
        self.assertEqual(body["idea_max_length"], 50)

    def test_full_run_resume_and_download(self):
        response = self.start()
        self.assertEqual(response.status_code, 202)
        run_id = response.json()["run_id"]
        events = self.events(run_id)
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual({e["run_id"] for e in events}, {run_id})
        self.assertEqual(events[-1]["kind"], "run_finished")
        self.assertEqual(self.events(run_id, "?after=5")[0]["seq"], 6)
        resumed = self.client.get(f"/api/runs/{run_id}/events", headers={"last-event-id": "7"})
        self.assertEqual(read_events(resumed.text)[0]["seq"], 8)
        done = self.client.get(f"/api/runs/{run_id}/events?after={len(events)}")
        self.assertEqual(done.status_code, 204)
        plan = self.client.get(f"/api/runs/{run_id}/plan.md")
        self.assertIn("Development plan", plan.text)
        self.assertIn("Simulated example", plan.text)
        self.assertIn("attachment", plan.headers["content-disposition"])

    def test_origin_is_required_and_checked(self):
        for headers in ({}, {"origin": "https://evil.example"}, {"origin": "null"},
                        {"origin": "http://127.0.0.1:9999"}):
            self.assertEqual(self.start(headers=headers).status_code, 403, headers)

    def test_foreign_host_name_is_refused(self):
        self.assertEqual(self.client.get("/api/graph", headers={"host": "evil.example"}).status_code, 400)

    def test_input_is_checked_by_the_server(self):
        self.assertEqual(self.start("x" * 51).status_code, 422)
        self.assertEqual(self.start("   ").status_code, 422)
        self.assertEqual(self.start("x" * 100_000).status_code, 413)
        for body in ("[]", "{}", '{"idea": 3}', "not json", '{"idea": "\\ud800"}'):
            response = self.client.post("/api/runs", content=body,
                                        headers={**ORIGIN, "content-type": "application/json"})
            self.assertEqual(response.status_code, 400, body)
        plain = self.client.post("/api/runs", content='{"idea": "x"}',
                                 headers={**ORIGIN, "content-type": "text/plain"})
        self.assertEqual(plain.status_code, 415)

    def test_second_run_is_refused_while_one_is_active(self):
        first = self.start("please hang")
        second = self.start()
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json()["run_id"], first.json()["run_id"])
        self.assertEqual(self.client.get("/api/graph").json()["active_run_id"], first.json()["run_id"])

    def test_start_limit(self):
        for _ in range(server.START_LIMIT):
            run_id = self.start().json()["run_id"]
            self.events(run_id)
        self.assertEqual(self.start().status_code, 429)

    def test_refused_failed_and_crashed_runs(self):
        for idea, kind in (("refuse me", "run_refused"), ("please fail", "run_failed"), ("please crash", "run_failed")):
            run_id = self.start(idea).json()["run_id"]
            events = self.events(run_id)
            self.assertEqual(events[-1]["kind"], kind)
            self.assertNotIn("AIza", json.dumps(events))
            self.assertEqual(self.client.get(f"/api/runs/{run_id}/plan.md").status_code, 404)

    def test_stream_that_ends_without_result_is_a_failure(self):
        async def short(idea):
            async for event in run_fake(idea, delay=0):
                yield event
                return

        client = self.make_client(runner=short)
        run_id = self.start(client=client).json()["run_id"]
        events = read_events(client.get(f"/api/runs/{run_id}/events").text)
        self.assertEqual(events[-1]["kind"], "run_failed")

    def test_pipeline_is_read_to_the_end_after_the_result(self):
        cleaned_up = []

        async def saves_afterwards(idea):
            async for event in run_fake(idea, delay=0):
                yield event
            cleaned_up.append(True)
            raise RuntimeError("saving failed")

        client = self.make_client(runner=saves_afterwards)
        run_id = self.start(client=client).json()["run_id"]
        events = read_events(client.get(f"/api/runs/{run_id}/events").text)
        client.get("/api/graph")
        self.assertEqual(events[-1]["kind"], "run_finished")
        for _ in range(100):
            if cleaned_up:
                break
            time.sleep(0.01)
        self.assertTrue(cleaned_up)
        again = read_events(client.get(f"/api/runs/{run_id}/events").text)
        self.assertEqual(again[-1]["kind"], "run_finished")

    def test_missing_pipeline_gives_a_plain_message(self):
        def missing(idea):
            raise ImportError("no module")

        client = self.make_client(runner=missing)
        run_id = self.start(client=client).json()["run_id"]
        events = read_events(client.get(f"/api/runs/{run_id}/events").text)
        self.assertIn("could not be loaded", events[-1]["message"])

    def test_example_replay_is_marked_simulated(self):
        saved = json.loads(self.example.read_text())
        for item in saved:
            item["simulated"] = False
        self.example.write_text(json.dumps(saved))
        events = read_events(self.client.get("/api/example/events").text)
        self.assertEqual(len(events), len(saved))
        self.assertTrue(all(e["simulated"] for e in events))
        self.assertIn("Simulated example", self.client.get("/api/runs/example/plan.md").text)
        self.assertEqual(self.client.get(f"/api/example/events?after={len(events)}").status_code, 204)

    def test_missing_example(self):
        client = self.make_client(example_path=self.example.parent / "none.json")
        self.assertEqual(client.get("/api/example/events").status_code, 404)
        self.assertFalse(client.get("/api/graph").json()["example_available"])

    def test_security_headers_and_static_files(self):
        page = self.client.get("/")
        self.assertIn("script-src 'self'", page.headers["content-security-policy"])
        for name in ("app.js", "render.js", "style.css"):
            text = self.client.get(f"/static/{name}").text
            self.assertNotIn("innerHTML", text)
        self.assertEqual(self.client.get("/static/..%2Fserver.py").status_code, 404)

    def test_server_does_not_import_the_agent_framework(self):
        source = Path(server.__file__).read_text()
        self.assertNotIn("google", source.replace("Google", ""))

    def test_binds_to_local_address_only(self):
        self.assertEqual(server.HOST, "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
