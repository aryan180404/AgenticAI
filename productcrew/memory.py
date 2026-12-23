"""Memory between runs, following the three kinds in the course note.

Procedural memory (how to act) is the prompt files in prompts/v1.
Episodic memory is one row per finished run, fetched by recency.
Semantic memory is lasting facts summarised from several runs, fetched by closeness in meaning.

Stored in Supabase when SUPABASE_URL and SUPABASE_SECRET_KEY are set, otherwise in a local file.
Memory is a convenience: every failure here becomes a notice, and the run carries on.
"""
from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .config import Settings, prompt
from .guardrails import clean_output, clean_text, looks_like_injection
from .model import ask_once, embed
from .schemas import LastingFacts

RECENT_RUNS = 3
CLOSEST_FACTS = 5
SUMMARISE_AT_MOST = 20  # runs read by the summariser at once
FACTS_PER_SUMMARY = 3
CALLS_FOR_A_PLAN = 10  # below this limit, no call is spent on searching memory
EPISODE_FIELDS = "run_id,created_at,idea,summary,requirements,unresolved"

_summarising = False  # two runs finishing together must not summarise the same rows twice


class SupabaseStore:
    """Supabase's REST interface. The tables and the search function are in supabase/schema.sql."""

    name = "Supabase"

    def __init__(self, url: str, key: str):
        self.base = url.rstrip("/") + "/rest/v1/"
        # A secret key goes in the apikey header only. An older service_role key (a token starting
        # "eyJ") also has to be sent as a bearer token.
        self.headers = {"apikey": key, "User-Agent": "productcrew"}
        if key.startswith("eyJ"):
            self.headers["Authorization"] = f"Bearer {key}"

    async def _send(self, method: str, path: str, body=None, params=None, prefer: str = ""):
        headers = {**self.headers, **({"Prefer": prefer} if prefer else {})}
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.request(method, self.base + path, json=body, params=params, headers=headers)
        response.raise_for_status()
        return response.json() if response.content else None

    async def recent(self, count: int) -> list[dict]:
        return await self._send("GET", "memory_episodes", params={
            "select": EPISODE_FIELDS, "order": "created_at.desc", "limit": count})

    async def add_episode(self, episode: dict) -> None:
        await self._send("POST", "memory_episodes", body=episode, prefer="return=minimal")

    async def waiting(self, count: int) -> list[dict]:
        return await self._send("GET", "memory_episodes", params={
            "select": EPISODE_FIELDS, "consolidated": "eq.false", "order": "created_at.asc", "limit": count})

    async def mark_summarised(self, run_ids: list[str]) -> None:
        quoted = ",".join(f'"{run_id}"' for run_id in run_ids)
        await self._send("PATCH", "memory_episodes", body={"consolidated": True},
                         params={"run_id": f"in.({quoted})"}, prefer="return=minimal")

    async def has_facts(self) -> bool:
        return bool(await self._send("GET", "memory_facts", params={"select": "id", "limit": 1}))

    async def closest_facts(self, vector: list[float], count: int, model: str) -> list[str]:
        rows = await self._send("POST", "rpc/match_memory_facts", body={
            "query_embedding": vector, "match_count": count, "model_name": model})
        return [row["fact"] for row in rows]

    async def add_facts(self, rows: list[dict]) -> None:
        await self._send("POST", "memory_facts", body=rows, params={"on_conflict": "fact"},
                         prefer="resolution=ignore-duplicates,return=minimal")


class FileStore:
    """The same operations on one JSON file, used when Supabase is not set up."""

    name = "local file"

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict:
        if not self.path.exists():
            return {"episodes": [], "facts": []}
        return json.loads(self.path.read_text(encoding="utf-8"))  # a damaged file is never overwritten

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.path.with_suffix(".tmp")
        draft.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        draft.replace(self.path)

    async def recent(self, count: int) -> list[dict]:
        return self._read()["episodes"][::-1][:count]

    async def add_episode(self, episode: dict) -> None:
        data = self._read()
        data["episodes"].append({**episode, "consolidated": False})
        self._write(data)

    async def waiting(self, count: int) -> list[dict]:
        return [e for e in self._read()["episodes"] if not e["consolidated"]][:count]

    async def mark_summarised(self, run_ids: list[str]) -> None:
        data = self._read()
        for episode in data["episodes"]:
            if episode["run_id"] in run_ids:
                episode["consolidated"] = True
        self._write(data)

    async def has_facts(self) -> bool:
        return bool(self._read()["facts"])

    async def closest_facts(self, vector: list[float], count: int, model: str) -> list[str]:
        facts = [f for f in self._read()["facts"] if f["embedding_model"] == model]
        facts.sort(key=lambda f: _similarity(vector, f["embedding"]), reverse=True)
        return [f["fact"] for f in facts[:count]]

    async def add_facts(self, rows: list[dict]) -> None:
        data = self._read()
        known = {f["fact"] for f in data["facts"]}
        data["facts"] += [row for row in rows if row["fact"] not in known]
        self._write(data)


def _similarity(a: list[float], b: list[float]) -> float:
    length = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b)) / length if length else 0.0


def choose_store(settings: Settings) -> tuple[SupabaseStore | FileStore | None, str]:
    """Returns the store and, when something is wrong with the settings, a sentence saying what."""
    url, key = settings.supabase_url, settings.supabase_key
    if url and key:
        parts = urlsplit(url)
        if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
            return None, "SUPABASE_URL must start with https://, so memory was not used."
        return SupabaseStore(url, key), ""
    if settings.hosted:  # files do not last on Vercel, and visitors must not share one by accident
        return None, ("Memory is off. The hosted copy keeps memory only in Supabase: set SUPABASE_URL and "
                      "SUPABASE_SECRET_KEY in the Vercel project's environment variables.")
    warning = ("Only one of SUPABASE_URL and SUPABASE_SECRET_KEY is set, so memory is kept in a local file."
               if url or key else "")
    return FileStore(settings.memory_file), warning


def _why(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        code = error.response.status_code
        if code in (401, 403):
            return f"Supabase answered {code}: check SUPABASE_SECRET_KEY"
        if code == 404:
            return "Supabase answered 404: run supabase/schema.sql in your project and check SUPABASE_URL"
        return f"Supabase answered {code}"
    return type(error).__name__


def _as_data(row: dict) -> dict:
    """An earlier run as the agents see it. Stored text is filtered again, in case a table was edited by hand."""
    text = clean_output({key: row[key] for key in ("idea", "summary", "requirements", "unresolved")})
    return {"date": str(row["created_at"])[:10], **text}


def _short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


class Memory:
    """What one run does with memory. `run` provides settings, the call meter, models and events."""

    def __init__(self, run, embedder=None):
        self.run = run
        self.embedder = embedder  # tests pass an async function texts -> vectors
        self.store, self.warning = choose_store(run.settings)
        self._recalled: dict | None = None

    def _notice(self, message: str, step: str | None = None) -> None:
        self.run.emit("notice", step, message)

    def _failed(self, doing: str, error: Exception) -> None:
        self.run.log({"kind": "memory_error", "doing": doing, "error": f"{type(error).__name__}: {error}"[:1000]})
        self._notice(f"Memory could not be {doing} ({_why(error)}). The run is not affected.")

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if self.embedder:
            return await self.embedder(texts)
        settings = self.run.settings
        return await embed(texts, settings.embedding_model, settings.api_key, self.run.meter)

    async def recall(self, idea: str) -> dict:
        """The most recent runs and the facts closest in meaning, fetched once per run."""
        if self._recalled is not None:
            return self._recalled
        self._recalled = {}
        step = "product_manager_brief"
        if self.warning:
            self._notice(self.warning, step)
        if not self.store:
            return self._recalled
        runs, facts = [], []
        try:
            rows = await self.store.recent(RECENT_RUNS)
            runs = [run for run in map(_as_data, rows) if not looks_like_injection(json.dumps(run))]
        except Exception as error:
            self._failed("read", error)
        try:
            if self.run.settings.max_model_calls > CALLS_FOR_A_PLAN and await self.store.has_facts():
                [vector] = await self._embed([f"task: search result | query: {idea}"])
                found = await self.store.closest_facts(vector, CLOSEST_FACTS, self.run.settings.embedding_model)
                facts = [clean_text(f) for f in found if not looks_like_injection(f)]
        except Exception as error:
            self._failed("searched", error)

        if runs:
            self._recalled["earlier_runs"] = runs
        if facts:
            self._recalled["lasting_facts"] = facts

        if self._recalled:
            used = []
            if runs:
                used.append(f"{len(runs)} earlier run(s): " + "; ".join(_short(r["idea"]) for r in runs))
            if facts:
                used.append(f"{len(facts)} lasting fact(s): " + "; ".join(_short(f) for f in facts))
            self._notice(f"Memory used from the {self.store.name}. " + " | ".join(used), step)
        else:
            self._notice(f"Memory ({self.store.name}) had nothing to add.", step)
        return self._recalled

    async def remember(self) -> None:
        """Saves one row about the finished run."""
        if not self.store or not self.run.episode:
            return
        try:
            await self.store.add_episode(self.run.episode)
            self._notice(f"This run was saved to memory ({self.store.name}).")
        except Exception as error:
            self._failed("saved", error)

    async def consolidate(self) -> None:
        """Once enough new runs have collected, a summariser agent turns them into lasting facts."""
        global _summarising
        if not self.store or _summarising:
            return
        _summarising = True
        try:
            async with asyncio.timeout(self.run.settings.summary_timeout_seconds):
                await self._summarise()
        except Exception as error:
            self._failed("summarised", error)  # the rows stay unmarked, so a later run tries again
        finally:
            _summarising = False

    async def _summarise(self) -> None:
        run, settings = self.run, self.run.settings
        episodes = await self.store.waiting(SUMMARISE_AT_MOST)
        if len(episodes) < settings.memory_summarise_every:
            return
        if run.meter.remaining() < 3:  # the summary, the embeddings and the call kept for the Plan Writer
            self._notice("Not enough model calls left to summarise memory. A later run will do it.")
            return
        answer = await ask_once(run.model("memory_summariser"), prompt(settings, "memory_summariser"), {
            "runs": [_as_data(e) for e in episodes],
            "known_facts": (self._recalled or {}).get("lasting_facts", []),
        }, LastingFacts)
        facts = [clean_text(f).strip()[:300] for f in answer.facts]
        facts = [f for f in dict.fromkeys(facts) if f and not looks_like_injection(f)][:FACTS_PER_SUMMARY]
        if facts:
            vectors = await self._embed([f"title: none | text: {fact}" for fact in facts])
            await self.store.add_facts([
                {"fact": fact, "embedding": vector, "embedding_model": settings.embedding_model}
                for fact, vector in zip(facts, vectors)])
        await self.store.mark_summarised([e["run_id"] for e in episodes])
        self._notice(f"Memory summarised {len(episodes)} runs into {len(facts)} lasting fact(s).")
