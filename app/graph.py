"""LangGraph wiring: one graph run per request, state kept in Postgres (no checkpointer).

Today the graph is the new-proposal path, a straight line:
    intake -> research -> writer -> save -> render
M5 adds the Router in front, with branches for questions and change requests.

Each node loads what it needs and returns only the state keys it adds. Nodes close over the
database pool, so the state holds plain data only.
"""

import logging
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from psycopg_pool import AsyncConnectionPool

from app.agents import intake, research, writer
from app.db import repo
from app.models import (
    ClientProfile,
    IntakeInput,
    Proposal,
    ResearchInput,
    ResearchResult,
    WriterInput,
)
from app.render import docx_renderer

logger = logging.getLogger(__name__)


class ProposalState(TypedDict, total=False):
    session_id: UUID
    profile: ClientProfile
    research: ResearchResult
    proposal: Proposal
    version: int
    docx: bytes


def build_proposal_graph(pool: AsyncConnectionPool) -> Any:
    """Compile the new-proposal graph. Stream it with
    `graph.astream({"session_id": ...}, stream_mode="updates")` to see each node finish."""

    async def intake_node(state: ProposalState) -> ProposalState:
        session_id = state["session_id"]
        transcripts = await repo.list_transcripts(pool, session_id)
        profile = await intake.run(IntakeInput(session_id=session_id, transcripts=transcripts))
        await repo.save_client_profile(pool, session_id, profile)
        logger.info(
            "session=%s intake saved (%d open questions)",
            session_id,
            len(profile.open_questions()),
        )
        return {"profile": profile}

    async def research_node(state: ProposalState) -> ProposalState:
        research_input = ResearchInput(session_id=state["session_id"], profile=state["profile"])
        return {"research": await research.run(research_input, pool)}

    async def writer_node(state: ProposalState) -> ProposalState:
        writer_input = WriterInput(
            session_id=state["session_id"], profile=state["profile"], research=state["research"]
        )
        return {"proposal": await writer.run(writer_input)}

    async def save_node(state: ProposalState) -> ProposalState:
        version = await repo.save_proposal_version(
            pool, state["session_id"], state["proposal"], state["research"].chunk_ids()
        )
        logger.info("session=%s saved proposal version %d", state["session_id"], version)
        return {"version": version}

    async def render_node(state: ProposalState) -> ProposalState:
        return {"docx": docx_renderer.render_proposal(state["proposal"], state["version"])}

    graph = StateGraph(ProposalState)
    graph.add_node("intake", intake_node)
    graph.add_node("research", research_node)
    graph.add_node("writer", writer_node)
    graph.add_node("save", save_node)
    graph.add_node("render", render_node)
    graph.add_edge(START, "intake")
    graph.add_edge("intake", "research")
    graph.add_edge("research", "writer")
    graph.add_edge("writer", "save")
    graph.add_edge("save", "render")
    graph.add_edge("render", END)
    return graph.compile()
