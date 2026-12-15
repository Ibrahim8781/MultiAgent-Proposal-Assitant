"""Shared Pydantic models: ClientProfile, Field status, ProposalSection, Block, Proposal, Route.
The contracts between agents.
"""

import re
from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    """A search hit. `similarity` is 1 - cosine distance (1.0 = same meaning); None for a chunk
    loaded by ID (the evidence saved with a proposal version), which had no query."""

    id: UUID
    source: ChunkSource
    text: str
    heading: str | None
    section_types: list[SectionType]
    client: str | None
    industry: Industry | None
    similarity: float | None


# --- Intake: client facts -------------------------------------------------------------------
# These models are sent to the LLM as a strict JSON schema, so every field is required and
# "may be empty" is written as `X | None` (Groq strict mode rejects optional fields and defaults).

FactStatus = Literal["present", "missing", "conflicting"]


class Quote(BaseModel):
    speaker: str = Field(description="Who said it, as named in the transcript.")
    text: str = Field(description="The speaker's exact words, copied verbatim. Under 25 words.")

    def appears_in(self, normalised_source: str) -> bool:
        """True if these words are in the source (made with `normalise_for_quotes`). Padded with
        spaces so a quote must match whole words ("fifty", not "ift"). An LLM can invent a quote
        and still sound confident, so every agent that quotes the call checks its quotes here."""
        normalised = normalise_for_quotes(self.text)
        return bool(normalised) and f" {normalised} " in f" {normalised_source} "


def normalise_for_quotes(text: str) -> str:
    """Lowercase, punctuation to spaces, whitespace collapsed: so a quote still matches when the
    model changes a dash, a comma or a line break."""
    without_punctuation = re.sub(r"[^\w\s]|_", " ", text.lower())
    return " ".join(without_punctuation.split())


class Fact(BaseModel):
    value: str | None = Field(
        description="Short summary of the fact. For conflicting, state every version and who "
        "said it. Null when missing."
    )
    status: FactStatus
    quotes: list[Quote] = Field(
        description="At most one short verbatim quote that supports the value. For conflicting, "
        "one quote per side, at most two. Empty when missing."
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


class TranscriptCompany(BaseModel):
    file: str = Field(description="The transcript's file name, from its `file` attribute.")
    company: str | None = Field(
        description="The client company this one call is with. Null if the call doesn't say."
    )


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
    # Per call, so a different client's call in this channel is noticed: read together, the
    # calls blend into one profile (seen live: a Northstar call was silently ignored).
    transcript_companies: list[TranscriptCompany] = Field(
        description="One item per transcript: which client company that call is with."
    )

    @model_validator(mode="before")
    @classmethod
    def _fill_in_older_profiles(cls, data: object) -> object:
        """Older stored profiles have no transcript_companies. (Not a field default: Groq
        strict mode rejects those, and the LLM must always fill it in.)"""
        if isinstance(data, dict) and "transcript_companies" not in data:
            data = {**data, "transcript_companies": []}
        return data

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

    def summary_text(self) -> str:
        """Compact text for agent prompts: values, statuses and notes, without the evidence
        quotes (verified and stored already; leaving them out keeps requests small)."""
        lines = [f"Industries: {', '.join(self.industries) or 'unknown'}"]
        for topic, fact in self.facts():
            # A fact whose quote failed the check must not reach the Writer looking confirmed.
            status = "unverified" if fact.status == "present" and not fact.quotes else fact.status
            line = f"{topic} [{status}]: {fact.value or 'not stated'}"
            if fact.note:
                line += f" (note: {fact.note})"
            lines.append(line)
        people = [f"{p.name} ({p.role or 'role not stated'})" for p in self.stakeholders]
        lines.append(f"Stakeholders: {', '.join(people) or 'not stated'}")
        return "\n".join(lines)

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
        if not self.stakeholders:
            questions.append(
                OpenQuestion(topic="Stakeholders", reason="missing", detail="Nobody is named.")
            )
        return questions

    def changes_since(self, previous: "ClientProfile") -> list[str]:
        """What a new transcript changed: new topics, status changes and new people. A value
        reworded under the same status is not reported: every Intake run words values a little
        differently, so comparing text would report changes that aren't there."""
        before = dict(previous.facts())
        changes = []
        for topic, fact in self.facts():
            value = fact.value or "not stated"
            if topic not in before:
                changes.append(f"New: {topic} ({fact.status}): {value}")
            elif before[topic].status != fact.status:
                changes.append(f"{topic}: {before[topic].status} → {fact.status}: {value}")
        known_people = {person.name for person in previous.stakeholders}
        if new_people := [p.name for p in self.stakeholders if p.name not in known_people]:
            changes.append(f"New people: {', '.join(new_people)}")
        return changes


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


# --- Research: tool arguments and evidence ----------------------------------------------------
# The tool argument models double as tool definitions for the LLM: the title is the tool name,
# the docstring its description.


class SearchPastProposals(BaseModel):
    """Search sections of past proposals by meaning. Use it to see how similar problems were
    solved, scoped, scheduled and priced."""

    model_config = ConfigDict(title="search_past_proposals")

    query: str = Field(
        description="A short search phrase describing the content wanted, not a question."
    )
    section_type: SectionType | None = Field(
        default=None, description="Only sections of this type. Leave empty to search all."
    )
    industry: Industry | None = Field(
        default=None, description="Only proposals from this industry. Leave empty for all."
    )


class SearchTranscript(BaseModel):
    """Search this client's discovery-call transcripts by meaning."""

    model_config = ConfigDict(title="search_transcript")

    query: str = Field(
        description="A short search phrase describing the content wanted, not a question."
    )


class SearchRecord(BaseModel):
    """One search the Research agent asked for: what it ran and how many hits it got."""

    tool: str
    query: str
    section_type: SectionType | None = None
    industry: Industry | None = None
    hit_count: int


class ResearchInput(BaseModel):
    session_id: UUID
    profile: ClientProfile | None = None  # required for a new proposal; context for a question
    question: str | None = None  # set: answer this question instead
    draft: "Proposal | None" = None  # the latest draft, so a question can be about it


class Answer(BaseModel):
    """The Research agent's answer to a question (strict schema: every field required)."""

    text: str = Field(
        description="The answer in 1-4 plain sentences, saying who said what. If the evidence "
        "does not answer the question, say so."
    )
    quotes: list[Quote] = Field(
        description="Verbatim quotes from <call_excerpt> that support the answer. Empty if none."
    )


class ResearchResult(BaseModel):
    """The evidence handed to the Writer: full chunk text, best first, plus the search trail."""

    searches: list[SearchRecord]
    proposal_chunks: list[RetrievedChunk]
    transcript_chunks: list[RetrievedChunk]
    answer: Answer | None = None  # set when the input was a question

    def source_proposals(self) -> list[str]:
        """Past-proposal clients the evidence came from, in order of first appearance."""
        return list(dict.fromkeys(chunk.client or "unknown" for chunk in self.proposal_chunks))

    def chunk_ids(self) -> list[UUID]:
        return [chunk.id for chunk in self.proposal_chunks + self.transcript_chunks]


# --- Writer: the proposal as data ------------------------------------------------------------
# Sent to the LLM as a strict JSON schema (all fields required, "may be empty" = None or []).
# One flat Block model instead of a union of three: simpler for strict structured output.

# Checked by code after the Writer answers; deliberately not listed in the Writer's prompt, so
# the agent plans the outline itself (the brief forbids a hardcoded structure). The cover page is
# rendered by code from the proposal's title and client.
REQUIRED_SECTION_TYPES: tuple[SectionType, ...] = (
    "executive_summary",
    "solution",
    "timeline",
    "budget",
    "next_steps",
)

BlockKind = Literal["paragraph", "bullets", "table"]


class Block(BaseModel):
    kind: BlockKind
    text: str | None = Field(description="The paragraph text. Null unless kind is paragraph.")
    items: list[str] = Field(description="Bullet points. Empty unless kind is bullets.")
    rows: list[list[str]] = Field(
        description="Table rows, the first row is the header. Empty unless kind is table."
    )

    @model_validator(mode="after")
    def has_content_for_kind(self) -> Self:
        if self.kind == "paragraph" and not (self.text or "").strip():
            raise ValueError("a paragraph block needs text")
        if self.kind == "bullets" and not self.items:
            raise ValueError("a bullets block needs items")
        if self.kind == "table" and len(self.rows) < 2:
            raise ValueError("a table block needs a header row and at least one data row")
        return self


class DraftSection(BaseModel):
    title: str
    section_types: list[SectionType] = Field(
        description="What the section covers; a section may cover several topics."
    )
    blocks: list[Block]


class ProposalDraft(BaseModel):
    """What the Writer returns. Section IDs are added by code afterwards."""

    title: str = Field(description="The proposal title, e.g. 'Proposal: Inventory Platform'.")
    sections: list[DraftSection]

    @model_validator(mode="after")
    def has_required_sections(self) -> Self:
        covered = {section_type for s in self.sections for section_type in s.section_types}
        missing = [t for t in REQUIRED_SECTION_TYPES if t not in covered]
        if missing:
            raise ValueError(
                f"no section has section_types {missing}. Every proposal must include sections "
                f"covering: {', '.join(REQUIRED_SECTION_TYPES)}. Add the missing sections."
            )
        empty = [s.title for s in self.sections if not s.blocks]
        if empty:
            raise ValueError(f"sections without content: {empty}")
        return self


class ProposalSection(DraftSection):
    id: str


class Proposal(BaseModel):
    """A proposal as stored in proposal_versions.sections and rendered to DOCX."""

    title: str
    client: str
    prepared_by: str
    prepared_on: date
    sections: list[ProposalSection]


class RevisionRequest(BaseModel):
    """A change request for an existing proposal: which sections, and what to change."""

    current: Proposal
    request: str
    section_ids: list[str]


class WriterInput(BaseModel):
    session_id: UUID
    profile: ClientProfile
    research: ResearchResult
    revision: RevisionRequest | None = None  # None: write a new proposal


class RevisedSection(BaseModel):
    id: str = Field(description="The ID of the section being revised, exactly as given.")
    title: str
    blocks: list[Block]


class RevisionDraft(BaseModel):
    """What the Writer returns for a change request (strict schema: every field required)."""

    sections: list[RevisedSection] = Field(
        description="Only the sections you were asked to revise."
    )
    check_also: list[str] = Field(
        description="IDs of other sections that may need a matching change because of this one. "
        "Empty if none."
    )


class WriterResult(BaseModel):
    proposal: Proposal
    changed_section_ids: list[str]  # every section for a new proposal
    check_also: list[str] = []  # other sections the user may want to update too


class StoredVersion(BaseModel):
    """A proposal version as loaded from proposal_versions."""

    version: int
    status: Literal["draft", "approved"]
    proposal: Proposal
    chunk_ids: list[UUID]


# --- Router: what the user wants ---------------------------------------------------------------

RequestKind = Literal["upload", "text", "regenerate"]
RouteKind = Literal[
    "new_proposal",  # a transcript was uploaded and there is no draft yet: draft one
    "transcript_update",  # a transcript was added to a session with a draft: summarise, offer
    "regenerate",  # [Regenerate proposal] clicked: a new draft from the stored client facts
    "question",  # answer from the call and past proposals
    "change_request",  # revise the named sections of the latest draft
    "clarify",  # a change request, but which section is unclear: ask
    "no_transcript",  # text before any transcript: ask for one
    "no_draft",  # a change request before any draft exists
    "other",  # greetings, thanks, anything else: say what the bot can do
]


class SectionRef(BaseModel):
    id: str
    title: str


class RouterInput(BaseModel):
    session_id: UUID
    kind: RequestKind
    text: str
    has_transcript: bool
    sections: list[SectionRef] = Field(description="Sections of the latest draft; empty if none.")
    recent_messages: list[str] = Field(description="'user: …' / 'assistant: …', oldest first.")


class RouterDecision(BaseModel):
    """What the router's LLM returns (strict schema: every field required)."""

    intent: Literal["question", "change_request", "other"]
    section_ids: list[str] = Field(
        description="For change_request: IDs of the sections the request is clearly about, from "
        "the list given. Empty if it is unclear which section is meant, and for other intents."
    )
    request: str = Field(
        description="The user's request rewritten to stand alone, resolving words like 'that' or "
        "'the same' from the recent messages. Keep the meaning; add nothing."
    )


class Route(BaseModel):
    kind: RouteKind
    request: str = ""
    section_ids: list[str] = []
