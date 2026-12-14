"""Vector store on pgvector: upsert chunks (deterministic IDs) and filtered similarity search with
fallback.
"""

import logging
from uuid import UUID

import numpy as np
from psycopg_pool import AsyncConnectionPool

from app.models import Chunk, ChunkSource, Industry, RetrievedChunk, SectionType

logger = logging.getLogger(__name__)

# Below this many hits with the industry filter, search again without it.
MIN_FILTERED_HITS = 2

UPSERT_SQL = """
INSERT INTO chunks (id, source, session_id, client, industry, section_types, heading, text,
                    content_hash, embedding)
VALUES (%(id)s, %(source)s, %(session_id)s, %(client)s, %(industry)s, %(section_types)s,
        %(heading)s, %(text)s, %(content_hash)s, %(embedding)s)
ON CONFLICT (id) DO UPDATE SET
    session_id = EXCLUDED.session_id, client = EXCLUDED.client, industry = EXCLUDED.industry,
    section_types = EXCLUDED.section_types, heading = EXCLUDED.heading, text = EXCLUDED.text,
    content_hash = EXCLUDED.content_hash, embedding = EXCLUDED.embedding
"""

# Filter first (plain SQL), then rank by meaning only: `<=>` is pgvector's cosine distance.
# Each filter is skipped when its parameter is NULL, so the statement is fixed (no SQL built
# from strings).
SEARCH_SQL = """
SELECT id, source, text, heading, section_types, client, industry,
       1 - (embedding <=> %(query)s) AS similarity
FROM chunks
WHERE source = %(source)s
  AND (%(section_type)s::text IS NULL OR %(section_type)s = ANY(section_types))
  AND (%(industries)s::text[] IS NULL OR industry = ANY(%(industries)s))
  AND (%(session_id)s::uuid IS NULL OR session_id = %(session_id)s)
ORDER BY embedding <=> %(query)s
LIMIT %(limit)s
"""


async def get_fingerprints(pool: AsyncConnectionPool, ids: list[UUID]) -> dict[UUID, str]:
    """Stored content hashes for these chunk IDs, to skip re-embedding unchanged text."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT id, content_hash FROM chunks WHERE id = ANY(%s)", (ids,)
        )
        return {row[0]: row[1] for row in await cursor.fetchall()}


async def upsert_chunks(
    pool: AsyncConnectionPool, chunks: list[Chunk], embeddings: list[np.ndarray]
) -> None:
    if len(chunks) != len(embeddings):
        raise ValueError("one embedding per chunk is required")
    rows = [
        chunk.model_dump() | {"embedding": embedding}
        for chunk, embedding in zip(chunks, embeddings, strict=True)
    ]
    async with pool.connection() as conn, conn.cursor() as cursor:
        await cursor.executemany(UPSERT_SQL, rows)


async def delete_proposal_chunks_except(pool: AsyncConnectionPool, keep_ids: list[UUID]) -> int:
    """Remove proposal chunks whose section or file no longer exists. Returns rows deleted."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "DELETE FROM chunks WHERE source = 'proposal' AND NOT (id = ANY(%s))", (keep_ids,)
        )
        return cursor.rowcount


async def run_search(
    pool: AsyncConnectionPool, query_vector: np.ndarray, parameters: dict
) -> list[RetrievedChunk]:
    async with pool.connection() as conn:
        cursor = await conn.execute(SEARCH_SQL, parameters | {"query": query_vector})
        columns = [column.name for column in cursor.description or []]
        return [
            RetrievedChunk(**dict(zip(columns, row, strict=True)))
            for row in await cursor.fetchall()
        ]


async def search(
    pool: AsyncConnectionPool,
    query_vector: np.ndarray,
    source: ChunkSource,
    limit: int = 4,
    section_type: SectionType | None = None,
    industries: list[Industry] | None = None,
    session_id: UUID | None = None,
) -> list[RetrievedChunk]:
    """Filtered similarity search. If the industry filter leaves fewer than MIN_FILTERED_HITS
    results, search again without it (and log that it happened)."""
    if source == "transcript" and session_id is None:
        # Transcript search is always per session: one client's call must not leak into another.
        raise ValueError("transcript search needs a session_id")
    parameters = {
        "source": source,
        "section_type": section_type,
        "industries": industries or None,
        "session_id": session_id,
        "limit": limit,
    }
    hits = await run_search(pool, query_vector, parameters)
    if industries and len(hits) < MIN_FILTERED_HITS:
        logger.info(
            "session=%s industry filter %s gave %d hit(s); searching all industries",
            session_id,
            industries,
            len(hits),
        )
        hits = await run_search(pool, query_vector, parameters | {"industries": None})
    return hits


async def get_chunks(pool: AsyncConnectionPool, ids: list[UUID]) -> list[RetrievedChunk]:
    """Chunks by ID, in the order given (the evidence saved with a proposal version). IDs that no
    longer exist (a removed past proposal) are skipped."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT id, source, text, heading, section_types, client, industry, "
            "NULL::float AS similarity FROM chunks WHERE id = ANY(%s)",
            (ids,),
        )
        columns = [column.name for column in cursor.description or []]
        found = {
            row[0]: RetrievedChunk(**dict(zip(columns, row, strict=True)))
            for row in await cursor.fetchall()
        }
    return [found[chunk_id] for chunk_id in ids if chunk_id in found]


async def delete_chunks(pool: AsyncConnectionPool, ids: list[UUID]) -> int:
    """Delete chunks by ID. Returns rows deleted."""
    async with pool.connection() as conn:
        cursor = await conn.execute("DELETE FROM chunks WHERE id = ANY(%s)", (ids,))
        return cursor.rowcount
