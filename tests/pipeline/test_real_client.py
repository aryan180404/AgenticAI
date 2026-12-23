"""Uses the real Gemini class and Google client against a small fake server on this computer.

It shows what the program sends and how it reads replies and errors. It cannot show how a real
Gemini model behaves.
"""
import asyncio
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from productcrew.model import simulated_answer
from productcrew.steps import LABELS

from helpers import KEY, collect, of, settings_for

FIRST_LINES = {}


class FakeGemini(BaseHTTPRequestHandler):
    requests: list = []
    failure = None  # (status code, body)

    def log_message(self, *_):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append((self.path, self.headers.get("x-goog-api-key"), body))
        if self.failure:
            return self.reply(*self.failure)
        if any("googleSearch" in tool for tool in body.get("tools", [])):
            return self.reply(200, {"candidates": [{
                "content": {"role": "model", "parts": [{"text": "Students miss deadlines."}]},
                "groundingMetadata": {
                    "groundingChunks": [{"web": {"uri": "https://example.com/grounded", "title": "Grounded"}}],
                    "groundingSupports": [{"segment": {"text": "Students miss deadlines."},
                                           "groundingChunkIndices": [0]}]}}]})
        instruction = body["systemInstruction"]["parts"][0]["text"]
        step = next(step for start, step in FIRST_LINES.items() if instruction.startswith(start))
        text = body["contents"][-1]["parts"][0]["text"]
        data = json.loads(re.search(r"<data>\s*(.*?)\s*</data>", text, re.DOTALL).group(1))
        self.reply(200, {"candidates": [{"content": {"role": "model", "parts": [
            {"text": json.dumps(simulated_answer(step, data))}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}})


@pytest.fixture
def server(monkeypatch):
    from productcrew import config
    for step in LABELS:
        if step != "input_guard":
            FIRST_LINES[config.prompt(config.Settings(), step).split("\n")[0]] = step
    FakeGemini.requests, FakeGemini.failure = [], None
    http = ThreadingHTTPServer(("127.0.0.1", 0), FakeGemini)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{http.server_port}")
    monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)
    yield FakeGemini
    http.shutdown()


def test_whole_run_through_the_google_client(tmp_path, server):
    settings = settings_for(tmp_path, search_provider="gemini_grounding", strong_model="gemini-3.5-flash")
    events = asyncio.run(collect(settings=settings))
    assert events[-1].kind == "run_finished", events[-1].message
    assert not any(e.simulated for e in events)
    assert events[-1].data["sources"][0] == {"id": "S1", "title": "Grounded", "url": "https://example.com/grounded",
                                             "excerpt": "Students miss deadlines."}
    path, key, body = server.requests[0]
    assert "gemini-3.5-flash-lite:generateContent" in path and key == KEY
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert "responseSchema" in body["generationConfig"] or "responseJsonSchema" in body["generationConfig"]
    assert len(body["contents"]) == 1
    paths = [r[0] for r in server.requests]
    assert sum("gemini-2.5-flash-lite:" in p for p in paths) == 4  # two queries for each research topic
    assert sum("gemini-3.5-flash:" in p for p in paths) == 3  # two reviews and the plan writer
    assert events[-1].data["model_calls"] == len(paths) == 16
    assert of(events, "step_finished", "prioritisation")[0].data["tokens"] == 15


@pytest.mark.parametrize("status, error, words, attempts", [
    (400, {"code": 400, "message": "API key not valid. Please pass a valid API key.",
           "status": "INVALID_ARGUMENT"}, "GOOGLE_API_KEY", 1),
    (429, {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}, "daily limit", 1),
    (429, {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}, "rate limit", 3),
    (503, {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}, "busy", 5),
])
def test_errors_from_the_google_client(tmp_path, server, status, error, words, attempts):
    server.failure = (status, {"error": error})
    events = asyncio.run(collect(settings=settings_for(tmp_path, search_provider="none")))
    assert events[-1].kind == "run_failed" and words in events[-1].message, events[-1].message
    assert len(server.requests) == attempts  # the client library adds no retries of its own


def test_vertex_environment_variables_do_not_redirect_requests(tmp_path, server, monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_GENAI_USE_ENTERPRISE", "true")
    events = asyncio.run(collect(settings=settings_for(tmp_path, search_provider="none")))
    assert events[-1].kind == "run_finished", events[-1].message
    assert all(path.startswith("/v1beta/models/") and key == KEY for path, key, _ in server.requests)


def test_no_network_gives_a_clear_message(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://127.0.0.1:9")  # nothing listens here
    events = asyncio.run(collect(settings=settings_for(tmp_path, search_provider="none")))
    assert events[-1].kind == "run_failed" and "internet connection" in events[-1].message, events[-1].message
