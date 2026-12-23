"""Web research. Fixed code decides what to search, not the model, so every run searches the same way
and a web page can never talk the model into running a search or opening a link."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Awaitable, Callable

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from .config import Settings
from .guardrails import clean_text, looks_like_injection, redact_personal_data
from .model import GatedModel

QUERIES_PER_TOPIC = 2
RESULTS_PER_QUERY = 5
EXCERPT_CHARACTERS = 300
FALLBACK_ENGINES = "brave,mojeek,startpage"
# Each research topic numbers its sources from a different start, so two searches that run at the
# same time never give the same identifier to different pages.
FIRST_SOURCE_NUMBER = {"user_research": 1, "competitor_analysis": 11}

# A searcher takes a query and returns a list of {"title", "url", "excerpt"}.
Searcher = Callable[[str], Awaitable[list[dict]]]


async def duckduckgo_search(query: str) -> list[dict]:
    """Asks DuckDuckGo, and if that fails or finds nothing, tries other search engines once."""
    from ddgs import DDGS

    def run(backend: str):
        return DDGS(timeout=10).text(query, backend=backend, max_results=RESULTS_PER_QUERY)

    try:
        found = await asyncio.to_thread(run, "duckduckgo")
    except Exception:  # ddgs raises both for errors and for no results
        found = []
    if not found:
        found = await asyncio.to_thread(run, FALLBACK_ENGINES)
    return [{"title": r.get("title", ""), "url": r.get("href", ""), "excerpt": r.get("body", "")} for r in found]


def grounding_searcher(model: GatedModel) -> Searcher:
    """Uses Gemini's Google Search tool. The request goes through the same limiter and call counter."""

    async def search(query: str) -> list[dict]:
        request = LlmRequest(
            model=model.model,
            contents=[types.Content(role="user", parts=[types.Part(text=f"Search the web for: {query}")])],
            config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]),
        )
        results = []
        async for response in model.generate_content_async(request):
            grounding = response.grounding_metadata
            if not grounding:
                continue
            chunks = grounding.grounding_chunks or []
            for number, chunk in enumerate(chunks):
                if not chunk.web:
                    continue
                # The excerpt is the text that Google says this page supports.
                excerpt = " ".join(s.segment.text for s in grounding.grounding_supports or []
                                   if number in (s.grounding_chunk_indices or []) and s.segment and s.segment.text)
                results.append({"title": chunk.web.title or "", "url": chunk.web.uri or "", "excerpt": excerpt})
        return results[:RESULTS_PER_QUERY]

    return search


async def simulated_search(query: str) -> list[dict]:
    slug = hashlib.sha1(query.encode()).hexdigest()[:8]
    return [{"title": f"Simulated example source {n}", "url": f"https://example.com/simulated/{slug}/{n}",
             "excerpt": f"Simulated example excerpt {n}. This is not a real web page."} for n in range(1, 4)]


async def research(topic: str, queries: list[str], searcher: Searcher | None, settings: Settings,
                   use_cache: bool) -> tuple[list[dict], list[str]]:
    """Returns (sources, problems). It never raises: with no sources, every claim becomes an assumption."""
    if searcher is None:
        return [], ["Web search is switched off, so every research claim is an assumption."]
    results, problems = [], []
    for query in [q.strip() for q in queries if q.strip()][:QUERIES_PER_TOPIC]:
        query = redact_personal_data(query)[:200]
        cache_file = settings.cache_folder / "search" / (
            hashlib.sha256(f"{settings.search_provider}|{query}".encode()).hexdigest() + ".json")
        try:
            if use_cache and cache_file.exists():
                found = json.loads(cache_file.read_text(encoding="utf-8"))
            else:
                found = await asyncio.wait_for(searcher(query), settings.request_timeout_seconds)
                if found and use_cache:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(json.dumps(found), encoding="utf-8")
            results.extend(found)
        except Exception as error:  # one failed query must not end the run
            problems.append(f"A web search failed ({type(error).__name__}).")

    sources, seen = [], set()
    for result in results:
        url = str(result.get("url", ""))
        title, excerpt = _tidy(result.get("title"), 150), _tidy(result.get("excerpt"), EXCERPT_CHARACTERS)
        if not re.fullmatch(r"https?://[^\s<>\"'`]+", url) or url in seen:
            continue
        if looks_like_injection(f"{title} {excerpt}"):
            problems.append("A search result was dropped because it contained instructions aimed at the agents.")
            continue
        seen.add(url)
        sources.append({"id": f"S{FIRST_SOURCE_NUMBER[topic] + len(sources)}", "title": title,
                        "url": url, "excerpt": excerpt})
        if len(sources) == QUERIES_PER_TOPIC * RESULTS_PER_QUERY:
            break
    if not sources:
        problems.append("No usable search results, so these research claims are assumptions.")
    return sources, problems


def _tidy(text, limit: int) -> str:
    text = re.sub(r"<[^<>]*>", " ", str(text or ""))
    text = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text).split())
    return clean_text(text)[:limit]  # web text gets the same output filter as model text
