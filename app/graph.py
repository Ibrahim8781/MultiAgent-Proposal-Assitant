"""LangGraph wiring: one graph run per request, state kept in Postgres (no checkpointer).

    router ─ new_proposal ──► intake -> research -> writer -> save -> render
           └ anything else ─► END (the Slack handler replies from the route)

Each node loads what it needs and returns only the state keys it adds. Nodes close over the
database pool, so the state holds plain data only.
"""

import logging
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from psycopg_pool import AsyncConnectionPool

from app.agents import intake, research, router, writer
from app.db import repo
from app.models import (
    ClientProfile,
    IntakeInput,
    Proposal,
    RequestKind,
    ResearchInput,
    ResearchResult,
    Route,
    RouterInput,
    SectionRef,
    WriterInput,
)
from app.render import docx_renderer

logger = logging.getLogger(__name__)

# How much conversation the Router sees, so "do the same for budget" can be understood.
ROUTER_HISTORY = 4


class RunState(TypedDict, total=False):
    session_id: UUID
    kind: RequestKind
    text: str
    route: Route
    sections: list[SectionRef]
    profile: ClientProfile
    research: ResearchResult
    proposal: Proposal
    version: int
    docx: bytes


def build_graph(pool: AsyncConnectionPool) -> Any:
    """Compile the graph. Stream it with
    `graph.astream({"session_id": ..., "kind": ..., "text": ...}, stream_mode="updates")`
    to see each node finish."""

    async def router_node(state: RunState) -> RunState:
        session_id = state["session_id"]
        latest = await repo.latest_version(pool, session_id)
        sections = (
            [SectionRef(id=s.id, title=s.title) for s in latest.proposal.sections] if latest else []
        )
        router_input = RouterInput(
            session_id=session_id,
            kind=state["kind"],
            text=state.get("text", ""),
            has_transcript=await repo.has_transcripts(pool, session_id),
            sections=sections,
            # The newest message is the request itself (already saved): leave it out.
            recent_messages=(await repo.recent_messages(pool, session_id, ROUTER_HISTORY + 1))[:-1],
        )
        return {"route": await router.run(router_input), "sections": sections}

    async def intake_node(state: RunState) -> RunState:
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

    async def research_node(state: RunState) -> RunState:
        research_input = ResearchInput(session_id=state["session_id"], profile=state["profile"])
        return {"research": await research.run(research_input, pool)}

    async def writer_node(state: RunState) -> RunState:
        writer_input = WriterInput(
            session_id=state["session_id"], profile=state["profile"], research=state["research"]
        )
        return {"proposal": await writer.run(writer_input)}

    async def save_node(state: RunState) -> RunState:
        version = await repo.save_proposal_version(
            pool, state["session_id"], state["proposal"], state["research"].chunk_ids()
        )
        logger.info("session=%s saved proposal version %d", state["session_id"], version)
        return {"version": version}

    async def render_node(state: RunState) -> RunState:
        return {"docx": docx_renderer.render_proposal(state["proposal"], state["version"])}

    graph = StateGraph(RunState)
    graph.add_node("router", router_node)
    graph.add_node("intake", intake_node)
    graph.add_node("research", research_node)
    graph.add_node("writer", writer_node)
    graph.add_node("save", save_node)
    graph.add_node("render", render_node)
    graph.add_edge(START, "router")
    graph.add_conditional_edges("router", next_after_router, ["intake", END])
    graph.add_edge("intake", "research")
    graph.add_edge("research", "writer")
    graph.add_edge("writer", "save")
    graph.add_edge("save", "render")
    graph.add_edge("render", END)
    return graph.compile()


def next_after_router(state: RunState) -> str:
    if state["route"].kind == "new_proposal":
        return "intake"
    return END
