"""Repository tests against the dev database (docker compose). Skipped if it is not running.
Every test uses random IDs and removes what it created."""

import uuid

import pytest

from app.db import repo

pytestmark = pytest.mark.db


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


async def test_client_profile_round_trip_sets_client_name(pool):
    from tests.test_intake import make_profile

    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        await repo.save_transcript(pool, session_id, "F1", "one.txt", "first", 1)
        await repo.save_transcript(pool, session_id, "F2", "two.txt", "second", 1)
        assert [t.filename for t in await repo.list_transcripts(pool, session_id)] == [
            "one.txt",
            "two.txt",
        ]
        assert await repo.load_client_profile(pool, session_id) is None

        profile = make_profile()
        await repo.save_client_profile(pool, session_id, profile)
        assert await repo.load_client_profile(pool, session_id) == profile
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT client_name FROM sessions WHERE id = %s", (session_id,)
            )
            assert await cursor.fetchone() == ("Brightline",)
    finally:
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)
