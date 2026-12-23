"""All settings come from the .env file or the environment. Nothing else reads the environment."""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
PROMPTS = Path(__file__).resolve().parent / "prompts"
SEARCH_PROVIDERS = ("duckduckgo", "gemini_grounding", "none")

# On Vercel every request ends after 300 seconds, and only the temporary folder can be written to.
# The two limits below plus saving to memory stay safely under that.
HOSTED_FOLDER = Path(tempfile.gettempdir()) / "productcrew"
HOSTED_RUN_SECONDS = 230
HOSTED_SUMMARY_SECONDS = 30
MIN_ACCESS_CODE_CHARACTERS = 12


def on_vercel() -> bool:
    return bool(os.environ.get("VERCEL", "").strip())


def open_to_everyone() -> bool:
    """With no ACCESS_CODE at all, anyone who opens a hosted copy may start a live run."""
    return not os.environ.get("ACCESS_CODE", "").strip()


def access_code() -> str:
    """The code a hosted copy asks for, or "" when none is set or the one set is too weak to use."""
    code = os.environ.get("ACCESS_CODE", "").strip()
    usable = len(code) >= MIN_ACCESS_CODE_CHARACTERS and code.isascii() and code.isprintable()
    return code if usable else ""


class SettingsError(Exception):
    """A setting in .env is wrong. The message is safe to show to a person."""


@dataclass
class Settings:
    api_key: str = ""
    model: str = "gemini-3.5-flash-lite"
    strong_model: str = ""  # used by quality review and plan writer; empty means "same as model"
    grounding_model: str = "gemini-2.5-flash-lite"
    search_provider: str = "duckduckgo"
    prompt_version: str = "v1"
    max_requests_per_minute: int = 10
    max_model_calls: int = 20
    max_revisions: int = 1
    request_timeout_seconds: float = 90
    run_timeout_seconds: float = 1200  # room for waiting out an overloaded model
    retry_wait_seconds: float = 5
    simulated_delay_seconds: float = 0.6
    memory: bool = False  # load_settings turns it on unless MEMORY=off, so code that builds Settings stays safe
    memory_summarise_every: int = 3
    embedding_model: str = "gemini-embedding-2"
    supabase_url: str = ""
    supabase_key: str = ""
    memory_file: Path = ROOT / ".memory" / "memory.json"
    runs_folder: Path = ROOT / "runs"
    logs_folder: Path = ROOT / "logs"
    cache_folder: Path = ROOT / ".cache"
    summary_timeout_seconds: float = 300  # summarising memory, after the plan is ready
    hosted: bool = False  # running on Vercel


def default_settings() -> Settings:
    """The settings before .env and the environment are applied."""
    if not on_vercel():
        return Settings()
    return replace(Settings(), hosted=True, runs_folder=HOSTED_FOLDER / "runs", logs_folder=HOSTED_FOLDER / "logs",
                   cache_folder=HOSTED_FOLDER / "cache", run_timeout_seconds=HOSTED_RUN_SECONDS,
                   summary_timeout_seconds=HOSTED_SUMMARY_SECONDS)


def load_settings() -> Settings:
    # .env is read again for every run. A value set in the environment wins, unless it is blank, so a
    # key added to .env while the web server is running works without a restart.
    values = {name: value for source in (dotenv_values(ROOT / ".env"), os.environ)
              for name, value in source.items() if value and value.strip()}
    settings = replace(
        default_settings(),
        api_key=(values.get("GOOGLE_API_KEY") or values.get("GEMINI_API_KEY") or "").strip(),
        model=values.get("MODEL") or Settings.model,
        strong_model=values.get("STRONG_MODEL") or "",
        search_provider=values.get("SEARCH_PROVIDER") or Settings.search_provider,
        prompt_version=values.get("PROMPT_VERSION") or Settings.prompt_version,
        max_requests_per_minute=_number(values, "MAX_REQUESTS_PER_MINUTE", Settings.max_requests_per_minute, 1),
        max_model_calls=_number(values, "MAX_MODEL_CALLS", Settings.max_model_calls, 1),
        max_revisions=min(1, _number(values, "MAX_REVISIONS", Settings.max_revisions, 0)),
        # Memory is shared by everyone who can run, so a site open to strangers keeps none.
        memory=values.get("MEMORY", "on").strip().lower() == "on" and not (on_vercel() and open_to_everyone()),
        memory_summarise_every=_number(values, "MEMORY_SUMMARISE_EVERY", Settings.memory_summarise_every, 1),
        embedding_model=values.get("EMBEDDING_MODEL") or Settings.embedding_model,
        supabase_url=values.get("SUPABASE_URL", "").strip(),
        supabase_key=values.get("SUPABASE_SECRET_KEY", "").strip(),
    )
    if values.get("MEMORY", "on").strip().lower() not in ("on", "off"):
        raise SettingsError("MEMORY in .env must be on or off.")
    if settings.search_provider not in SEARCH_PROVIDERS:
        raise SettingsError(f"SEARCH_PROVIDER in .env must be one of: {', '.join(SEARCH_PROVIDERS)}.")
    if not (PROMPTS / settings.prompt_version).is_dir():
        raise SettingsError(f"PROMPT_VERSION in .env points to '{settings.prompt_version}', which does not exist.")
    return settings


def _number(values: dict, name: str, default: int, minimum: int) -> int:
    text = values.get(name, "").strip()
    if not text:
        return default
    if not text.isdigit() or int(text) < minimum:
        raise SettingsError(f"{name} in .env must be a whole number of at least {minimum}.")
    return int(text)


def prompt(settings: Settings, name: str) -> str:
    return (PROMPTS / settings.prompt_version / f"{name}.md").read_text(encoding="utf-8")
