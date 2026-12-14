"""Repository tests against the dev database (docker compose). Skipped if it is not running.
Every test uses random IDs and removes what it created."""

import uuid

import psycopg
import pytest

from app.config import settings
from app.db import repo

pytestmark = pytest.mark.db


@pytest.fixture
async def pool():
    try:
        await repo.apply_schema(settings.database_url)
    except psycopg.OperationalError:
        pytest.skip("database not reachable (run `docker compose up -d`)")
    db_pool = await repo.open_pool(settings.database_url)
    yield db_pool
    await db_pool.close()


async def delete_rows(pool, sql: str, value: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(sql, (value,))


async def test_claim_event_only_first_time(pool):
    event_id = f"test-{uuid.uuid4()}"
    try:
        assert await repo.claim_event(pool, event_id) is True
        assert await repo.claim_event(pool, event_id) is False
    finally:
        await delete_rows(pool, "DELETE FROM processed_events WHERE event_id = %s", event_id)


async def test_get_or_create_session_is_idempotent(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        first = await repo.get_or_create_session(pool, channel_id)
        assert await repo.get_or_create_session(pool, channel_id) == first
    finally:
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)


async def test_save_transcript_same_file_keeps_one_row(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        first = await repo.save_transcript(pool, session_id, "F1", "call.txt", "a b c", 3)
        second = await repo.save_transcript(pool, session_id, "F1", "call.txt", "a b c d", 4)
        assert first == second
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT text, word_count FROM transcripts WHERE session_id = %s", (session_id,)
            )
            assert await cursor.fetchall() == [("a b c d", 4)]
    finally:
        # ON DELETE CASCADE removes the transcript too.
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)
