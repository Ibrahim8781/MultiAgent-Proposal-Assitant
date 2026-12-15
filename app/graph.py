"""LangGraph wiring: one graph run per request, state kept in Postgres (no checkpointer).

    router ─ new_proposal ──────► intake -> research -> writer ─┬─► save -> render
           ├ regenerate ────────────────► research ─┘          │
           ├ change_request ────► revise ──────────────────────┘
           ├ transcript_update ─► intake ─► END (summary + [Regenerate proposal])
           │   (intake ─► END also when a call is with a different company: nothing is saved)
           ├ question ──────────► answer (Research in question mode) ─► END
           └ anything else ─────► END (the Slack handler replies from the route)

A revision reuses the evidence saved with the version it changes (no new searches). Regenerate
uses the client facts already stored (no new Intake call).

Each node loads what it needs and returns only the state keys it adds. Nodes close over the
database pool, so the state holds plain data only.
"""

import logging
import re
from typing import Any, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from psycopg_pool import AsyncConnectionPool

from app.agents import intake, research, router, writer
from app.db import repo
from app.models import (
    Answer,
    ClientProfile,
    IntakeInput,
    Proposal,
    RequestKind,
    ResearchInput,
    ResearchResult,
    RetrievedChunk,
    RevisionRequest,
    Route,
    RouterInput,
    SectionRef,
    StoredVersion,
    WriterInput,
    WriterResult,
)
from app.rag import store
from app.render import docx_renderer

logger = logging.getLogger(__name__)

# How much conversation the Router sees, so "do the same for budget" can be understood.
ROUTER_HISTORY = 4
# Words that don't tell companies apart: "Brightline" and "Brightline Retail Group Inc." match.
GENERIC_COMPANY_WORDS = frozenset(
    {"the", "inc", "ltd", "llc", "plc", "co", "corp", "corporation", "company", "group", "limited"}
)


class RunState(TypedDict, total=False):
    session_id: UUID
    kind: RequestKind
    text: str
    route: Route
    sections: list[SectionRef]
    latest_version: int | None  # the newest version when the request arrived
    previous_profile: ClientProfile | None  # the client facts before a new transcript
    profile: ClientProfile
    research: ResearchResult
    previous: StoredVersion  # the version a revision starts from
    proposal: Proposal
    changed_section_ids: list[str]
    check_also: list[str]
    answer: Answer
    version: int
    approved_version: int | None  # an earlier version that stays approved, if any
    different_company: str  # set: a call is with another client; nothing was saved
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
        return {
            "route": await router.run(router_input),
            "sections": sections,
            "latest_version": latest.version if latest else None,
        }

    async def intake_node(state: RunState) -> RunState:
        session_id = state["session_id"]
        previous = await repo.load_client_profile(pool, session_id)
        transcripts = await repo.list_transcripts(pool, session_id)
        profile = await intake.run(IntakeInput(session_id=session_id, transcripts=transcripts))
        if other := different_company(previous, profile):
            logger.info("session=%s call with a different company: %r", session_id, other)
            return {"different_company": other, "previous_profile": previous}
        await repo.save_client_profile(pool, session_id, profile)
        logger.info(
            "session=%s intake saved (%d open questions)",
            session_id,
            len(profile.open_questions()),
        )
        return {"profile": profile, "previous_profile": previous}

    async def research_node(state: RunState) -> RunState:
        # Regenerate starts here, without Intake: use the stored client facts.
        profile = state.get("profile") or await repo.load_client_profile(pool, state["session_id"])
        if profile is None:
            raise RuntimeError("no client profile to research for")
        research_input = ResearchInput(session_id=state["session_id"], profile=profile)
        return {"research": await research.run(research_input, pool), "profile": profile}

    async def writer_node(state: RunState) -> RunState:
        writer_input = WriterInput(
            session_id=state["session_id"], profile=state["profile"], research=state["research"]
        )
        return _writer_output(await writer.run(writer_input))

    async def revise_node(state: RunState) -> RunState:
        session_id, route = state["session_id"], state["route"]
        latest = await repo.latest_version(pool, session_id)
        profile = await repo.load_client_profile(pool, session_id)
        if latest is None or profile is None:
            raise RuntimeError("change request routed without a draft and a client profile")
        evidence = _saved_evidence(await store.get_chunks(pool, latest.chunk_ids))
        revision = RevisionRequest(
            current=latest.proposal, request=route.request, section_ids=route.section_ids
        )
        writer_input = WriterInput(
            session_id=session_id, profile=profile, research=evidence, revision=revision
        )
        result = await writer.run(writer_input)
        return {"profile": profile, "research": evidence, "previous": latest} | _writer_output(
            result
        )

    async def answer_node(state: RunState) -> RunState:
        latest = await repo.latest_version(pool, state["session_id"])
        question = ResearchInput(
            session_id=state["session_id"],
            question=state["route"].request,
            profile=await repo.load_client_profile(pool, state["session_id"]),
            draft=latest.proposal if latest else None,
        )
        result = await research.run(question, pool)
        assert result.answer is not None  # question mode always answers
        return {"answer": result.answer}

    async def save_node(state: RunState) -> RunState:
        route = state["route"]
        version = await repo.save_proposal_version(
            pool,
            state["session_id"],
            state["proposal"],
            state["research"].chunk_ids(),
            change_note=route.request if route.kind == "change_request" else None,
        )
        logger.info("session=%s saved proposal version %d", state["session_id"], version)
        approved = await repo.latest_approved_version(pool, state["session_id"])
        return {"version": version, "approved_version": approved}

    async def render_node(state: RunState) -> RunState:
        return {"docx": docx_renderer.render_proposal(state["proposal"], state["version"])}

    graph = StateGraph(RunState)
    graph.add_node("router", router_node)
    graph.add_node("intake", intake_node)
    graph.add_node("research", research_node)
    graph.add_node("writer", writer_node)
    graph.add_node("revise", revise_node)
    graph.add_node("answer", answer_node)
    graph.add_node("save", save_node)
    graph.add_node("render", render_node)
    graph.add_edge(START, "router")
    graph.add_conditional_edges(
        "router", next_after_router, ["intake", "research", "revise", "answer", END]
    )
    graph.add_conditional_edges("intake", next_after_intake, ["research", END])
    graph.add_edge("research", "writer")
    graph.add_edge("writer", "save")
    graph.add_edge("revise", "save")
    graph.add_edge("save", "render")
    graph.add_edge("render", END)
    graph.add_edge("answer", END)
    return graph.compile()


def next_after_router(state: RunState) -> str:
    kind = state["route"].kind
    if kind in ("new_proposal", "transcript_update"):
        return "intake"
    if kind == "regenerate":
        return "research"
    if kind == "change_request":
        return "revise"
    if kind == "question":
        return "answer"
    return END


def next_after_intake(state: RunState) -> str:
    # A new transcript in a session with a draft: stop here; the user decides about a new draft.
    if "different_company" in state or state["route"].kind == "transcript_update":
        return END
    return "research"


def different_company(previous: ClientProfile | None, profile: ClientProfile) -> str | None:
    """The company a call is with, if it is not this channel's client (known from earlier
    transcripts). None when they match or either side is unknown."""
    if previous is None or previous.company.status != "present" or not previous.company.value:
        return None
    for transcript in profile.transcript_companies:
        if transcript.company and not same_company(transcript.company, previous.company.value):
            return transcript.company
    return None


def same_company(first: str, second: str) -> bool:
    """Loose match: one name's words contain the other's, ignoring case, punctuation and words
    like "Inc" or "Group". Unclear names count as the same, so a real follow-up isn't refused."""
    first_words, second_words = _company_words(first), _company_words(second)
    if not first_words or not second_words:
        return True
    return first_words <= second_words or second_words <= first_words


def _company_words(name: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", name.lower())) - GENERIC_COMPANY_WORDS


def _writer_output(result: WriterResult) -> RunState:
    return {
        "proposal": result.proposal,
        "changed_section_ids": result.changed_section_ids,
        "check_also": result.check_also,
    }


def _saved_evidence(chunks: list[RetrievedChunk]) -> ResearchResult:
    """The evidence a version was written from, loaded by ID (no searches re-run)."""
    return ResearchResult(
        searches=[],
        proposal_chunks=[chunk for chunk in chunks if chunk.source == "proposal"],
        transcript_chunks=[chunk for chunk in chunks if chunk.source == "transcript"],
    )
