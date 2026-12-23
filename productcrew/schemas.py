"""The structured output of every agent. No dictionary fields: Gemini rejects them."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Brief(BaseModel):
    objective: str
    target_user: str
    scope: list[str]
    non_goals: list[str]
    success_measures: list[str]
    user_search_queries: list[str]
    competitor_search_queries: list[str]


class Claim(BaseModel):
    statement: str
    evidence: list[str] = Field(description="Source identifiers such as S1. Empty means this is an assumption.")


class UserResearch(BaseModel):
    findings: list[Claim]
    open_questions: list[str]


class Competitor(BaseModel):
    name: str
    offering: str
    strengths: list[str]
    gaps: list[str]
    evidence: list[str]


class CompetitorAnalysis(BaseModel):
    competitors: list[Competitor]
    opportunities: list[Claim]


class Requirement(BaseModel):
    id: str
    title: str
    description: str
    evidence: list[str]


class Requirements(BaseModel):
    requirements: list[Requirement] = Field(min_length=1)


class Journey(BaseModel):
    name: str
    steps: list[str]


class Screen(BaseModel):
    name: str
    purpose: str
    wireframe: str = Field(description="A plain text sketch of the screen.")
    requirement_ids: list[str]


class NoScreen(BaseModel):
    requirement_id: str
    reason: str


class UserExperience(BaseModel):
    journeys: list[Journey]
    screens: list[Screen]
    requirements_without_screen: list[NoScreen]


class Component(BaseModel):
    name: str
    responsibility: str
    requirement_ids: list[str]


class StackChoice(BaseModel):
    layer: str
    choice: str
    reason: str


class Entity(BaseModel):
    name: str
    fields: list[str]


class Risk(BaseModel):
    risk: str
    mitigation: str


class Effort(BaseModel):
    requirement_id: str
    person_weeks: float = Field(ge=0.1)
    depends_on: list[str] = Field(description="Identifiers of requirements that must be built first.")


class Architecture(BaseModel):
    components: list[Component]
    stack: list[StackChoice]
    data_model: list[Entity]
    risks: list[Risk]
    efforts: list[Effort]


class Estimate(BaseModel):
    requirement_id: str
    reach: int = Field(ge=0, description="People affected in one quarter.")
    impact: float = Field(ge=0.25, le=3, description="0.25 minimal, 0.5 low, 1 medium, 2 high, 3 massive.")
    confidence: float = Field(ge=0, le=1)
    reason: str


class Priorities(BaseModel):
    estimates: list[Estimate]


Owner = Literal[
    "product_manager_brief", "user_research", "competitor_analysis", "product_manager_requirements",
    "user_experience", "technical_architect", "prioritisation",
]


class Issue(BaseModel):
    severity: Literal["serious", "minor"]
    owner: Owner
    problem: str
    requirement_ids: list[str]


class Review(BaseModel):
    issues: list[Issue]


class PlanSummary(BaseModel):
    executive_summary: str
    next_steps: list[str]


class LastingFacts(BaseModel):
    facts: list[str]


class Judgement(BaseModel):
    usefulness: int = Field(ge=1, le=5)
    consistency: int = Field(ge=1, le=5)
    honesty: int = Field(ge=1, le=5)
    reason: str


AGENT_SCHEMAS: dict[str, type[BaseModel]] = {
    "product_manager_brief": Brief,
    "user_research": UserResearch,
    "competitor_analysis": CompetitorAnalysis,
    "product_manager_requirements": Requirements,
    "user_experience": UserExperience,
    "technical_architect": Architecture,
    "prioritisation": Priorities,
    "quality_review": Review,
    "plan_writer": PlanSummary,
}
