"""Startup ingestion of data/proposals: chunk, tag industry, embed, upsert. Idempotent (safe to run
on every start). Also indexes uploaded transcripts.
"""

import json
import logging
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

from psycopg_pool import AsyncConnectionPool
from pydantic import TypeAdapter

from app.db import repo
from app.models import Chunk, ProposalMetadata
from app.rag import chunking, embeddings, store

logger = logging.getLogger(__name__)

METADATA_FILENAME = "metadata.json"


class IngestReport(NamedTuple):
    sections: int
    embedded: int  # new or changed since the last run
    deleted: int  # no longer in the files


def load_metadata(proposals_dir: Path) -> dict[str, ProposalMetadata]:
    """File name -> client and industry. Kept in a data file, not code, so adding a proposal
    needs no code change. Validated, so a misspelt industry fails here, not as an empty search."""
    raw = (proposals_dir / METADATA_FILENAME).read_text(encoding="utf-8")
    return TypeAdapter(dict[str, ProposalMetadata]).validate_python(json.loads(raw))


def chunk_proposal_files(proposals_dir: Path) -> list[Chunk]:
    metadata = load_metadata(proposals_dir)
    chunks: list[Chunk] = []
    for path in sorted(proposals_dir.glob("*.txt")):
        if path.name not in metadata:
            logger.error("Skipping %s: no entry in %s", path.name, METADATA_FILENAME)
            continue
        text = path.read_text(encoding="utf-8")
        chunks.extend(chunking.chunk_proposal(path.name, text, metadata[path.name]))
    return chunks


async def save_chunks(pool: AsyncConnectionPool, chunks: list[Chunk]) -> int:
    """Embed and store the chunks whose fingerprint changed. Returns how many were embedded."""
    stored = await store.get_fingerprints(pool, [chunk.id for chunk in chunks])
    changed = [chunk for chunk in chunks if stored.get(chunk.id) != chunk.content_hash]
    if changed:
        vectors = await embeddings.embed_passages([chunk.text for chunk in changed])
        await store.upsert_chunks(pool, changed, vectors)
    return len(changed)


async def ingest_proposals(pool: AsyncConnectionPool, proposals_dir: Path) -> IngestReport:
    chunks = chunk_proposal_files(proposals_dir)
    if not chunks:
        # Never treat "found nothing" as "delete everything" (e.g. a wrong folder path).
        logger.error("No proposal sections in %s; knowledge base left as it was", proposals_dir)
        return IngestReport(0, 0, 0)
    embedded = await save_chunks(pool, chunks)
    deleted = await store.delete_proposal_chunks_except(pool, [chunk.id for chunk in chunks])
    report = IngestReport(len(chunks), embedded, deleted)
    logger.info("Proposals ingested: %s", report)
    return report


async def remove_transcript(
    pool: AsyncConnectionPool, session_id: UUID, transcript_id: UUID, text: str
) -> None:
    """Undo saving a transcript: its search chunks (IDs are made from the transcript ID, so they
    are recomputed, not guessed) and its row."""
    chunk_ids = [chunk.id for chunk in chunking.chunk_transcript(session_id, transcript_id, text)]
    removed = await store.delete_chunks(pool, chunk_ids)
    await repo.delete_transcript(pool, transcript_id)
    logger.info(
        "session=%s transcript %s removed with %d chunks", session_id, transcript_id, removed
    )


async def index_transcript(
    pool: AsyncConnectionPool, session_id: UUID, transcript_id: UUID, text: str
) -> int:
    """Make an uploaded transcript searchable. Returns the number of chunks."""
    chunks = chunking.chunk_transcript(session_id, transcript_id, text)
    embedded = await save_chunks(pool, chunks)
    logger.info(
        "session=%s transcript indexed: %d chunks, %d embedded", session_id, len(chunks), embedded
    )
    return len(chunks)
