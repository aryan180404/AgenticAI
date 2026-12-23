"""A model grades the finished plan. It passes when every score is at least 3 out of 5."""
from __future__ import annotations

from productcrew.config import Settings, prompt
from productcrew.guardrails import audit
from productcrew.model import CallMeter, GatedModel, SimulatedModel, ask_once, real_model
from productcrew.schemas import Judgement

PASS_SCORE = 3


async def judge(idea: str, plan: str, settings: Settings, simulated: bool) -> dict:
    name = settings.strong_model or settings.model
    inner = (SimulatedModel(model=name, step="judge") if simulated
             else real_model(name, settings.api_key, settings.request_timeout_seconds))
    meter = CallMeter(4, None if simulated else settings.max_requests_per_minute, settings.request_timeout_seconds,
                      0 if simulated else settings.retry_wait_seconds,
                      lambda record: audit(settings.logs_folder, record, settings.api_key))
    model = GatedModel(model=name, inner=inner, step="judge", meter=meter)
    answer = await ask_once(model, prompt(settings, "judge"), {"idea": idea, "plan": plan}, Judgement)
    scores = answer.model_dump()
    scores["passed"] = min(scores["usefulness"], scores["consistency"], scores["honesty"]) >= PASS_SCORE
    return scores
