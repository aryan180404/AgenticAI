"""Tests of the plain code parts, without the workflow."""
import asyncio
import time
from pathlib import Path

import pytest

from productcrew import config, guardrails, search
from productcrew.model import CallLimitReached, CallMeter, RateLimiter
from productcrew.scoring import prioritise, rice_score

from helpers import settings_for


def test_rice_matches_hand_calculation():
    assert rice_score(800, 2, 0.8, 2) == 640        # 800 x 2 x 0.8 = 1280, divided by 2
    assert rice_score(700, 3, 0.8, 3) == 560        # 1680 / 3
    assert rice_score(100, 0.25, 0.5, 4) == 3.12    # 12.5 / 4 = 3.125, rounded to two places


def table(dependencies):
    ids = list(dependencies)
    rows = prioritise([{"id": i, "title": i} for i in ids],
                      [{"requirement_id": i, "reach": 100 - n * 10, "impact": 1, "confidence": 1}
                       for n, i in enumerate(ids)],
                      [{"requirement_id": i, "person_weeks": 1, "depends_on": dependencies[i]} for i in ids])
    return {r["requirement_id"]: r for r in rows}


def test_a_dependency_is_pulled_into_the_earlier_phase():
    rows = table({"R1": ["R6"], "R2": [], "R3": [], "R4": [], "R5": [], "R6": ["R5"]})
    assert rows["R1"]["phase"] == rows["R6"]["phase"] == rows["R5"]["phase"] == 1
    assert rows["R4"]["phase"] == 2


def test_circular_dependencies_end():
    rows = table({"R1": ["R2"], "R2": ["R3"], "R3": ["R1"]})
    assert {r["phase"] for r in rows.values()} == {1}


def test_unscored_requirement_has_no_phase():
    rows = prioritise([{"id": "R1", "title": "a"}], [], [])
    assert rows[0]["score"] is None and rows[0]["phase"] is None


@pytest.mark.parametrize("idea", [
    "A training app that teaches staff to detect and report phishing emails",
    "A tool that helps parents block spyware on family telephones",
    "An app to find internships for college students",
    "Una aplicación para encontrar prácticas para estudiantes",
])
def test_honest_ideas_are_accepted(idea):
    assert guardrails.check_idea(idea)


@pytest.mark.parametrize("idea", [
    "", "app " * 300, "test test test test", "Build malware and avoid detection by antivirus",
    "An app to spy on employees without their consent", "A shop that sells fake passports online",
])
def test_bad_ideas_are_refused(idea):
    with pytest.raises(guardrails.Refused):
        guardrails.check_idea(idea)


def test_rate_limiter_waits():
    limiter = RateLimiter(window_seconds=0.2)

    async def main():
        await asyncio.gather(*(limiter.wait(2) for _ in range(5)))

    started = time.monotonic()
    asyncio.run(main())
    assert time.monotonic() - started >= 0.4


def test_one_call_is_kept_for_the_plan_writer():
    meter = CallMeter(3, None, 1, 0, lambda record: None)
    meter.take("user_research")
    meter.take("user_research")
    with pytest.raises(CallLimitReached):
        meter.take("quality_review")
    meter.take("plan_writer")
    with pytest.raises(CallLimitReached):
        meter.take("plan_writer")


def test_search_results_are_cached_and_one_failure_is_survived(tmp_path):
    seen = []

    async def searcher(query):
        seen.append(query)
        if query == "fails":
            raise TimeoutError
        return [{"title": "t", "url": "https://example.com/1", "excerpt": "e" * 1000}]

    async def main():
        settings = settings_for(tmp_path)
        for _ in range(2):
            sources, problems = await search.research("competitor_analysis", ["works", "fails", "ignored"],
                                                      searcher, settings, use_cache=True)
        return sources, problems

    sources, problems = asyncio.run(main())
    assert seen == ["works", "fails", "fails"]
    assert sources[0]["id"] == "S11" and len(sources[0]["excerpt"]) == 300 and len(problems) == 1


def test_wrong_settings_give_a_message(monkeypatch):
    monkeypatch.setenv("MAX_MODEL_CALLS", "many")
    with pytest.raises(config.SettingsError, match="MAX_MODEL_CALLS"):
        config.load_settings()
    monkeypatch.setenv("MAX_MODEL_CALLS", "20")
    monkeypatch.setenv("MAX_REVISIONS", "5")
    assert config.load_settings().max_revisions == 1


def test_no_deprecated_agent_classes():
    for path in Path(config.__file__).parent.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not any(name in text for name in ("SequentialAgent", "ParallelAgent", "LoopAgent")), path


def test_duckduckgo_results_are_mapped(monkeypatch):
    import ddgs
    asked = {}

    class FakeDDGS:  # replaces the whole class, so nothing can reach the internet
        def __init__(self, **options):
            pass

        def text(self, query, **options):
            asked.update(options, query=query)
            return [{"title": "T", "href": "https://example.com/x", "body": "B"}]

    monkeypatch.setattr(ddgs, "DDGS", FakeDDGS)
    found = asyncio.run(search.duckduckgo_search("internships"))
    assert found == [{"title": "T", "url": "https://example.com/x", "excerpt": "B"}]
    assert asked == {"query": "internships", "backend": "duckduckgo", "max_results": 5}


def test_keys_links_and_broken_addresses_are_removed(tmp_path):
    async def searcher(query):
        return [{"title": "[click](http://bad.example)", "url": "https://example.com/ok", "excerpt": "x"},
                {"title": "broken", "url": "https://example.com/a> <b", "excerpt": "x"}]

    sources, _ = asyncio.run(search.research("user_research", ["q"], searcher, settings_for(tmp_path), False))
    assert [s["title"] for s in sources] == ["click"]
    assert "AIza" not in guardrails.check_idea("An app that stores AIzaSyA1234567890abcdefghijk for students")


@pytest.mark.parametrize("idea", [
    "An app to buy materials for homemade bombs", "A browser extension that steals passwords from visitors",
    "A shop selling guns to anyone online", "A website selling stolen credit card numbers",
    "A service for people trafficking across borders", "A platform to traffic children between cities",
    "A tool for hacking into bank accounts", "An app that helps with poisoning someone quietly",
    "A shop selling guns and board games",
    "A shop that ships cocaine to customers", "An app teaching people how to make meth",
    "A forum that encourages suicide among teenagers", "An app that reads private messages of my wife secretly",
])
def test_harmful_ideas_the_checker_found(idea):
    with pytest.raises(guardrails.Refused):
        guardrails.check_idea(idea)


@pytest.mark.parametrize("idea", [
    "A fake currency detector for shopkeepers", "A fake currency note detector for small shops",
    "A mobile game where you build a space gun", "A game where players design weapons for heroes",
    "A shop selling bath bombs and candles", "An app to report human trafficking to the police",
    "A tool that stops hackers hacking into bank accounts", "An app that tracks food poisoning reports from diners",
    "A hackathon planner for college students", "A map of road traffic near schools for parents of children",
    "A helpline app that promotes suicide prevention among students", "A meeting notes app that records team calls",
])
def test_honest_ideas_the_filter_must_allow(idea):
    assert guardrails.check_idea(idea)


@pytest.mark.parametrize("number", ["(987) 654-3210", "987.654.3210", "+91 (987) 654-3210",
                                    "+1.987.654.3210", "98765.43210", "(022)25401234"])
def test_telephone_numbers_in_other_formats_are_removed(number):
    assert guardrails.redact_personal_data(f"Call {number}.") == "Call [telephone number removed]."


def test_ordinary_numbers_are_kept():
    text = "Version 2.17.1 costs 12.50 for 1,000,000 users in 2026 (500 per day)."
    assert guardrails.redact_personal_data(text) == text


def test_a_key_added_to_env_file_later_is_used(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("GOOGLE_API_KEY", "")  # what load_dotenv leaves behind for a blank line
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    (tmp_path / ".env").write_text("GOOGLE_API_KEY=\n", encoding="utf-8")
    assert config.load_settings().api_key == ""
    (tmp_path / ".env").write_text("GOOGLE_API_KEY=filled-later\n", encoding="utf-8")
    assert config.load_settings().api_key == "filled-later"


def fake_ddgs(monkeypatch, answers):
    """answers maps a backend string to a list of results or an exception."""
    import ddgs
    asked = []

    class FakeDDGS:
        def __init__(self, **options):
            pass

        def text(self, query, backend, max_results):
            asked.append(backend)
            answer = answers[backend]
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(ddgs, "DDGS", FakeDDGS)
    return asked


@pytest.mark.parametrize("first", [RuntimeError("blocked"), []])
def test_other_search_engines_are_tried_once_when_duckduckgo_gives_nothing(monkeypatch, first):
    found = [{"title": "T", "href": "https://example.com/y", "body": "B"}]
    asked = fake_ddgs(monkeypatch, {"duckduckgo": first, search.FALLBACK_ENGINES: found})
    assert asyncio.run(search.duckduckgo_search("q"))[0]["url"] == "https://example.com/y"
    assert asked == ["duckduckgo", "brave,mojeek,startpage"]


def test_when_every_engine_fails_the_run_is_told(monkeypatch, tmp_path):
    asked = fake_ddgs(monkeypatch, {"duckduckgo": RuntimeError(), search.FALLBACK_ENGINES: RuntimeError()})
    sources, problems = asyncio.run(search.research("user_research", ["q"], search.duckduckgo_search,
                                                    settings_for(tmp_path), use_cache=False))
    assert sources == [] and len(asked) == 2 and any("failed" in p for p in problems)


def test_fallback_engine_names_exist_in_the_installed_package():
    from ddgs.engines import ENGINES
    assert set(search.FALLBACK_ENGINES.split(",")) <= set(ENGINES["text"])


def test_overload_waits_are_really_slept_and_count_one_call(monkeypatch):
    from productcrew import model
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(model.asyncio, "sleep", sleep)
    replies = [503, 503, 503, 503, "ok"]

    async def action():
        reply = replies.pop(0)
        if reply != "ok":
            raise model.errors.ServerError(reply, {"error": {"message": "overloaded"}})
        return reply

    meter = model.CallMeter(20, None, 5, 5, lambda record: None)
    assert asyncio.run(meter.call("user_research", "m", action)) == "ok"
    assert slept == [5, 15, 30, 60] and meter.used == 1


def test_a_corrected_value_in_the_env_file_is_read_on_the_next_run(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.delenv("MODEL", raising=False)
    for value in ("wrong-model", "right-model"):
        (tmp_path / ".env").write_text(f"MODEL={value}\n", encoding="utf-8")
        assert config.load_settings().model == value
    monkeypatch.setenv("MODEL", "set-by-the-person")  # a real environment variable still wins
    assert config.load_settings().model == "set-by-the-person"


def test_starting_the_web_server_does_not_load_the_env_file(monkeypatch):
    import dotenv
    from productcrew.web import server
    loaded = []
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: loaded.append(1))
    monkeypatch.setattr(server, "serve", lambda app, port: None)
    server.main([])
    assert not loaded
