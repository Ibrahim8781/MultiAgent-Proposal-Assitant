"""Shared Pydantic models: ClientProfile, Field status, ProposalSection, Block, Proposal, Intent.
The contracts between agents.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

# One fixed list, used by proposal metadata, Intake and search filters, so an industry filter
# always matches ("Retail" vs "retail & e-commerce" would silently return nothing).
Industry = Literal[
    "retail",
    "logistics",
    "healthcare",
    "manufacturing",
    "fintech",
    "construction",
    "consulting",
    "distribution",
]

SectionType = Literal[
    "executive_summary",
    "solution",
    "deliverables",
    "integrations",
    "timeline",
    "budget",
    "next_steps",
    "assumptions",
    "compliance",
    "technical_approach",
    "other",
]

ChunkSource = Literal["proposal", "transcript"]


class ProposalMetadata(BaseModel):
    """One entry of data/proposals/metadata.json."""

    client: str
    industry: Industry


class Chunk(BaseModel):
    """A piece of text ready to embed and store. `id` is deterministic (uuid5), so re-ingesting
    the same section updates its row instead of adding a duplicate."""

    id: UUID
    source: ChunkSource
    text: str
    content_hash: str
    heading: str | None = None
    section_types: list[SectionType] = []
    client: str | None = None
    industry: Industry | None = None
    session_id: UUID | None = None


class RetrievedChunk(BaseModel):
    """A search hit. `similarity` is 1 - cosine distance (1.0 = same meaning)."""

    id: UUID
    source: ChunkSource
    text: str
    heading: str | None
    section_types: list[SectionType]
    client: str | None
    industry: Industry | None
    similarity: float


# --- Intake: client facts -------------------------------------------------------------------
# These models are sent to the LLM as a strict JSON schema, so every field is required and
# "may be empty" is written as `X | None` (Groq strict mode rejects optional fields and defaults).

FactStatus = Literal["present", "missing", "conflicting"]


class Quote(BaseModel):
    speaker: str = Field(description="Who said it, as named in the transcript.")
    text: str = Field(
        description="The speaker's exact words, copied verbatim. One sentence or less."
    )


class Fact(BaseModel):
    value: str | None = Field(
        description="Short summary of the fact. For conflicting, state every version and who "
        "said it. Null when missing."
    )
    status: FactStatus
    quotes: list[Quote] = Field(
        description="Verbatim quotes that support the value. For conflicting, one quote per "
        "version. Empty when missing."
    )
    note: str | None = Field(
        description="Anything the consultant should know: uncertainty, what is still unknown, "
        "or how the speakers left it. Null if nothing to add."
    )


class NamedFact(Fact):
    name: str = Field(description="What this item is, e.g. 'QuickBooks' or 'Shipping software'.")


class Stakeholder(BaseModel):
    name: str
    role: str | None = Field(description="Job title or role, as stated. Null if not stated.")


class OpenQuestion(BaseModel):
    """Something the consultant must confirm before the proposal can be final."""

    topic: str
    reason: Literal["missing", "conflicting", "unverified"]
    detail: str


class ClientProfile(BaseModel):
    company: Fact
    industries: list[Industry] = Field(
        description="From the fixed list only. Primary industry first, then related ones. "
        "Empty if the transcript does not show the industry."
    )
    problem: Fact
    goals: Fact
    budget: Fact
    timeline: Fact
    stakeholders: list[Stakeholder] = Field(description="Client-side people and their roles.")
    integrations: list[NamedFact] = Field(
        description="One item per system the solution must connect to, including ones that are "
        "wanted but not chosen yet (status missing)."
    )
    constraints: list[NamedFact] = Field(
        description="Limits and must-haves: in-house skills, systems to keep, usability needs."
    )

    def facts(self) -> list[tuple[str, Fact]]:
        """Every fact with a human-readable label, in display order."""
        labelled: list[tuple[str, Fact]] = [
            ("Company", self.company),
            ("Problem", self.problem),
            ("Goals", self.goals),
            ("Budget", self.budget),
            ("Timeline", self.timeline),
        ]
        labelled += [(item.name, item) for item in self.integrations]
        labelled += [(item.name, item) for item in self.constraints]
        return labelled

    def open_questions(self) -> list[OpenQuestion]:
        """Missing, conflicting and unverified facts, built by code so none can be skipped."""
        questions = [
            question
            for topic, fact in self.facts()
            if (question := _open_question_for(topic, fact)) is not None
        ]
        if not self.industries:
            questions.append(
                OpenQuestion(topic="Industry", reason="missing", detail="Not clear from the call.")
            )
        return questions


NO_QUOTE_NOTE = "no supporting quote found in the transcript"


def _open_question_for(topic: str, fact: Fact) -> OpenQuestion | None:
    if fact.status == "missing":
        return OpenQuestion(topic=topic, reason="missing", detail=fact.note or "Not covered.")
    if fact.status == "conflicting":
        detail = fact.value or fact.note or "Speakers disagreed."
        if not fact.quotes:
            detail = f"{detail} ({NO_QUOTE_NOTE})"
        return OpenQuestion(topic=topic, reason="conflicting", detail=detail)
    if not fact.quotes:
        return OpenQuestion(
            topic=topic, reason="unverified", detail=f"{fact.value} ({NO_QUOTE_NOTE})"
        )
    return None


class TranscriptText(BaseModel):
    filename: str
    text: str


class IntakeInput(BaseModel):
    session_id: UUID | None
    transcripts: list[TranscriptText]
