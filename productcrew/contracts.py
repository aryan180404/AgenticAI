"""Shared contract between the agent pipeline and the web interface. Do not change without telling both."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class RunEvent(BaseModel):
    seq: int
    run_id: str
    time: str  # ISO 8601
    kind: Literal[
        "run_started", "step_started", "step_finished", "step_reused", "step_repaired",
        "sent_back", "notice", "run_finished", "run_refused", "run_failed",
    ]
    step: str | None = None  # a node id from GRAPH
    attempt: int = 1
    message: str = ""  # plain English, safe to show to a person
    data: dict = Field(default_factory=dict)
    simulated: bool = False


# step_finished.data  = {"output": <structured output of that step>, "seconds": float, "model_calls": int,
#                        "tokens": int | None}
# sent_back.step      = the step that receives the work again; data = {"issues": [..]}
# run_finished.data   = {"plan_markdown": str, "unresolved_issues": [..], "model_calls": int,
#                        "sources": [{"id","title","url","excerpt"}]}
#
# The pipeline exposes, in productcrew/service.py:
#   async def run_product_crew(idea: str, *, simulated: bool = False) -> AsyncIterator[RunEvent]
# Expected failures arrive as run_refused or run_failed events, never as exceptions.
# A saved run.json and examples/example_run.json are JSON lists of RunEvent objects.

# column = order from left to right; lane = vertical position when steps run at the same time
GRAPH: dict = {
    "nodes": [
        {"id": "input_guard", "label": "Input filter", "kind": "code", "column": 0, "lane": 0},
        {"id": "product_manager_brief", "label": "Product Manager: brief", "kind": "agent", "column": 1, "lane": 0},
        {"id": "user_research", "label": "User Research", "kind": "agent", "column": 2, "lane": 0},
        {"id": "competitor_analysis", "label": "Competitor Analysis", "kind": "agent", "column": 2, "lane": 1},
        {"id": "product_manager_requirements", "label": "Product Manager: requirements", "kind": "agent", "column": 3, "lane": 0},
        {"id": "user_experience", "label": "User Experience", "kind": "agent", "column": 4, "lane": 0},
        {"id": "technical_architect", "label": "Technical Architect", "kind": "agent", "column": 4, "lane": 1},
        {"id": "prioritisation", "label": "Prioritisation", "kind": "agent", "column": 5, "lane": 0},
        {"id": "quality_review", "label": "Quality Review", "kind": "agent", "column": 6, "lane": 0},
        {"id": "plan_writer", "label": "Plan Writer", "kind": "agent", "column": 7, "lane": 0},
    ],
    "edges": [
        ["input_guard", "product_manager_brief"],
        ["product_manager_brief", "user_research"],
        ["product_manager_brief", "competitor_analysis"],
        ["user_research", "product_manager_requirements"],
        ["competitor_analysis", "product_manager_requirements"],
        ["product_manager_requirements", "user_experience"],
        ["product_manager_requirements", "technical_architect"],
        ["user_experience", "prioritisation"],
        ["technical_architect", "prioritisation"],
        ["prioritisation", "quality_review"],
        ["quality_review", "plan_writer"],
    ],
}
