"""The orchestrator: an ADK Workflow graph. Code, not a model, decides what runs next.

    input_guard -> brief -> [user research | competitor analysis] -> requirements
        -> [user experience | technical architect] -> prioritisation -> quality review -> plan writer

The bracketed pairs run in parallel. Quality review can route back once to an earlier node.
"""
from __future__ import annotations

from google.adk import Context, Workflow
from google.adk.workflow import FunctionNode, JoinNode

from . import steps


def build_workflow(run: steps.Run) -> Workflow:
    def node(name: str, step) -> FunctionNode:
        async def call(ctx: Context):
            return await step(run, ctx)

        # rerun_on_resume is required for a node that starts agents with ctx.run_node.
        return FunctionNode(func=call, name=name, rerun_on_resume=True)

    def marker(name: str) -> FunctionNode:
        def pass_through():
            return {"at": name}

        return FunctionNode(func=pass_through, name=name)

    input_guard = node("input_guard", steps.input_guard)
    brief = node("product_manager_brief", steps.product_manager_brief)
    research_start = marker("research_start")
    user_research = node("user_research", steps.user_research)
    competitor_analysis = node("competitor_analysis", steps.competitor_analysis)
    research_join = JoinNode(name="research_join")
    requirements = node("product_manager_requirements", steps.product_manager_requirements)
    design_start = marker("design_start")
    user_experience = node("user_experience", steps.user_experience)
    technical_architect = node("technical_architect", steps.technical_architect)
    design_join = JoinNode(name="design_join")
    prioritisation = node("prioritisation", steps.prioritisation)
    quality_review = node("quality_review", steps.quality_review)
    plan_writer = node("plan_writer", steps.plan_writer)

    return Workflow(name="product_crew", edges=[
        ("START", input_guard),
        (input_guard, {"accepted": brief, "refused": marker("refused")}),
        (brief, research_start, (user_research, competitor_analysis), research_join, requirements,
         design_start, (user_experience, technical_architect), design_join, prioritisation, quality_review),
        (quality_review, {"brief": brief, "research": research_start, "requirements": requirements,
                          "design": design_start, "prioritisation": prioritisation, "finish": plan_writer}),
    ])
