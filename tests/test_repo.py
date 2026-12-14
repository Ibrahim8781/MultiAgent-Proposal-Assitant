"""Repository tests against the dev database (docker compose). Skipped if it is not running.
Every test uses random IDs and removes what it created."""

import uuid

import pytest

from app.db import repo
from app.models import Proposal
from tests.proposal_fixtures import make_proposal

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


async def test_save_proposal_version_numbers_versions_and_keeps_json(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    chunk_id = uuid.uuid4()
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        proposal = make_proposal()
        assert await repo.save_proposal_version(pool, session_id, proposal, [chunk_id]) == 1
        assert await repo.save_proposal_version(pool, session_id, proposal, []) == 2
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT sections, chunk_ids, status FROM proposal_versions "
                "WHERE session_id = %s AND version = 1",
                (session_id,),
            )
            sections, chunk_ids, status = await cursor.fetchone()
        assert Proposal.model_validate(sections) == proposal
        assert chunk_ids == [chunk_id] and status == "draft"
    finally:
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)


async def test_latest_version_and_has_transcripts(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        assert await repo.has_transcripts(pool, session_id) is False
        assert await repo.latest_version(pool, session_id) is None
        await repo.save_transcript(pool, session_id, "F1", "call.txt", "a b", 2)
        assert await repo.has_transcripts(pool, session_id) is True

        chunk_id = uuid.uuid4()
        await repo.save_proposal_version(pool, session_id, make_proposal(), [])
        await repo.save_proposal_version(pool, session_id, make_proposal(), [chunk_id])
        latest = await repo.latest_version(pool, session_id)
        assert (latest.version, latest.status, latest.chunk_ids) == (2, "draft", [chunk_id])
        assert latest.proposal == make_proposal()
    finally:
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)


async def test_recent_messages_are_the_last_n_oldest_first(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        assert await repo.recent_messages(pool, session_id, 2) == []
        await repo.save_message(pool, session_id, "user", "one")
        await repo.save_message(pool, session_id, "assistant", "two")
        await repo.save_message(pool, session_id, "user", "three")
        assert await repo.recent_messages(pool, session_id, 2) == ["assistant: two", "user: three"]
    finally:
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)


async def test_only_the_latest_draft_can_be_approved(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        assert await repo.approve_version(pool, session_id, 1) is False  # no versions yet
        await repo.save_proposal_version(pool, session_id, make_proposal(), [])
        await repo.save_proposal_version(pool, session_id, make_proposal(), [])
        assert await repo.latest_approved_version(pool, session_id) is None

        assert await repo.approve_version(pool, session_id, 1) is False  # outdated
        assert await repo.approve_version(pool, session_id, 2) is True
        assert await repo.approve_version(pool, session_id, 2) is False  # double click
        assert (await repo.latest_version(pool, session_id)).status == "approved"
        assert await repo.latest_approved_version(pool, session_id) == 2

        # A later change is a new draft; v2 stays approved.
        await repo.save_proposal_version(pool, session_id, make_proposal(), [], "More detail")
        latest = await repo.latest_version(pool, session_id)
        assert (latest.version, latest.status) == (3, "draft")
        assert await repo.latest_approved_version(pool, session_id) == 2
    finally:
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)
