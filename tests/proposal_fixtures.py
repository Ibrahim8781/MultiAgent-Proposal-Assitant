"""Small builders shared by the proposal tests (Research, Writer, renderer, handlers, graph)."""

import uuid
from datetime import date

from app.models import (
    Block,
    DraftSection,
    Proposal,
    ProposalSection,
    ResearchResult,
    RetrievedChunk,
)


def paragraph(text: str) -> Block:
    return Block(kind="paragraph", text=text, items=[], rows=[])


def section(title: str, *types: str, text: str = "Body.") -> DraftSection:
    return DraftSection(title=title, section_types=list(types), blocks=[paragraph(text)])


def required_sections() -> list[DraftSection]:
    return [
        section("Executive Summary", "executive_summary"),
        section("Proposed Solution", "solution"),
        section("Timeline and Cost", "timeline", "budget"),
        section("Next Steps", "next_steps"),
    ]


def chunk(
    client: str = "Northgate Sporting Goods",
    heading: str = "TIMELINE",
    similarity: float = 0.7,
    source: str = "proposal",
    text: str = "Week 1-2: discovery.",
) -> RetrievedChunk:
    return RetrievedChunk(
        id=uuid.uuid4(),
        source=source,
        text=text,
        heading=heading if source == "proposal" else None,
        section_types=["timeline"] if source == "proposal" else [],
        client=client if source == "proposal" else None,
        industry="retail" if source == "proposal" else None,
        similarity=similarity,
    )


def research_result(*chunks: RetrievedChunk) -> ResearchResult:
    return ResearchResult(
        searches=[],
        proposal_chunks=[c for c in chunks if c.source == "proposal"],
        transcript_chunks=[c for c in chunks if c.source == "transcript"],
    )


def make_proposal(*sections: ProposalSection, client: str = "Brightline Retail Group") -> Proposal:
    return Proposal(
        title="Proposal: Inventory Platform",
        client=client,
        prepared_by="empowrd.ai",
        prepared_on=date(2026, 12, 14),
        sections=list(sections),
    )
