"""Vector store and ingestion tests against the dev database (docker compose). Skipped if it is
not running. Search tests use hand-made vectors so the expected ranking is exact; every test
removes the rows it created."""

import shutil
import uuid

import numpy as np
import pytest

from app.config import settings
from app.db import repo
from app.models import Chunk
from app.rag import ingest, store

pytestmark = pytest.mark.db

DIMENSIONS = 384


def direction(index: int) -> np.ndarray:
    """A unit vector along one axis: two different axes are unrelated in meaning."""
    vector = np.zeros(DIMENSIONS, dtype=np.float32)
    vector[index] = 1.0
    return vector


def make_chunk(**fields) -> Chunk:
    return Chunk(id=uuid.uuid4(), text="test chunk", content_hash="test", **fields)


async def delete_chunks(pool, ids) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM chunks WHERE id = ANY(%s)", (ids,))


async def new_session(pool) -> uuid.UUID:
    return await repo.get_or_create_session(pool, f"CTEST{uuid.uuid4().hex[:8]}")


async def delete_session(pool, session_id) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM sessions WHERE id = %s", (session_id,))


async def test_transcript_search_ranks_by_meaning_within_one_session(pool):
    own, other = await new_session(pool), await new_session(pool)
    close = make_chunk(source="transcript", session_id=own)
    far = make_chunk(source="transcript", session_id=own)
    leaked = make_chunk(source="transcript", session_id=other)
    try:
        await store.upsert_chunks(
            pool, [close, far, leaked], [direction(0), direction(1), direction(0)]
        )
        hits = await store.search(pool, direction(0), "transcript", session_id=own)
        assert [hit.id for hit in hits] == [close.id, far.id]
        assert hits[0].similarity == pytest.approx(1.0)
    finally:
        await delete_session(pool, own)
        await delete_session(pool, other)


async def test_transcript_search_without_a_session_is_refused(pool):
    with pytest.raises(ValueError):
        await store.search(pool, direction(0), "transcript")


async def test_industry_filter_falls_back_when_it_finds_too_little(pool):
    # The seed proposals have no "other" sections, so only these three rows match the label.
    fintech = make_chunk(source="proposal", industry="fintech", section_types=["other"])
    retail = [
        make_chunk(source="proposal", industry="retail", section_types=["other"]) for _ in range(2)
    ]
    rows = [fintech, *retail]
    try:
        await store.upsert_chunks(pool, rows, [direction(2), direction(3), direction(4)])
        enough = await store.search(
            pool, direction(3), "proposal", section_type="other", industries=["retail"]
        )
        assert {hit.id for hit in enough} == {chunk.id for chunk in retail}
        fallback = await store.search(
            pool, direction(2), "proposal", section_type="other", industries=["fintech"]
        )
        assert fallback[0].id == fintech.id
        assert {hit.id for hit in fallback} == {chunk.id for chunk in rows}
    finally:
        await delete_chunks(pool, [chunk.id for chunk in rows])


async def test_section_label_list_matches_either_label(pool):
    combined = make_chunk(
        source="proposal", industry="retail", section_types=["timeline", "budget"]
    )
    try:
        await store.upsert_chunks(pool, [combined], [direction(5)])
        for label in ("timeline", "budget"):
            hits = await store.search(pool, direction(5), "proposal", section_type=label, limit=1)
            assert hits[0].id == combined.id
    finally:
        await delete_chunks(pool, [combined.id])


async def count_proposal_chunks(pool) -> int:
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT count(*) FROM chunks WHERE source = 'proposal'")
        row = await cursor.fetchone()
        return row[0]


async def test_ingest_is_idempotent_and_removes_deleted_proposals(pool, tmp_path):
    """Uses the real embedding model and seed files, and leaves the knowledge base complete."""
    real_dir = settings.proposals_dir
    first = await ingest.ingest_proposals(pool, real_dir)
    again = await ingest.ingest_proposals(pool, real_dir)
    assert (again.sections, again.embedded, again.deleted) == (first.sections, 0, 0)
    assert await count_proposal_chunks(pool) == first.sections

    # Same folder without one proposal: its sections must disappear from the store.
    for path in real_dir.iterdir():
        if path.name != "proposal_fintech.txt":
            shutil.copy(path, tmp_path / path.name)
    removed = await ingest.ingest_proposals(pool, tmp_path)
    try:
        assert removed.deleted == first.sections - removed.sections > 0
        assert removed.embedded == 0
    finally:
        restored = await ingest.ingest_proposals(pool, real_dir)
    assert restored.embedded == removed.deleted
    assert await count_proposal_chunks(pool) == first.sections


async def test_ingest_of_an_empty_folder_deletes_nothing(pool, tmp_path):
    (tmp_path / "metadata.json").write_text("{}", encoding="utf-8")
    before = await count_proposal_chunks(pool)
    assert await ingest.ingest_proposals(pool, tmp_path) == (0, 0, 0)
    assert await count_proposal_chunks(pool) == before


async def test_get_chunks_keeps_the_given_order_and_skips_removed_ones(pool):
    first = make_chunk(source="proposal", heading="BUDGET", client="A", industry="retail")
    second = make_chunk(source="proposal", heading="TIMELINE", client="B", industry="retail")
    await store.upsert_chunks(pool, [first, second], [direction(0), direction(1)])
    try:
        found = await store.get_chunks(pool, [second.id, uuid.uuid4(), first.id])
        assert [c.id for c in found] == [second.id, first.id]
        assert found[0].heading == "TIMELINE" and found[0].similarity is None
    finally:
        await delete_chunks(pool, [first.id, second.id])
