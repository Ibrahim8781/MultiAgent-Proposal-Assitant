"""Shared Pydantic models: ClientProfile, Field status, ProposalSection, Block, Proposal, Intent.
The contracts between agents.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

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
