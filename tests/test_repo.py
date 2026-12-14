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


async def test_save_transcript_skips_the_same_file_or_the_same_text(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        first = await repo.save_transcript(pool, session_id, "F1", "call.txt", "Marcus: a b c", 4)
        assert first is not None
        # The same Slack file again, or the same text in a new file (other line breaks too).
        assert await repo.save_transcript(pool, session_id, "F1", "call.txt", "other", 1) is None
        same_text = "Marcus:  a\nb c\n"
        assert await repo.save_transcript(pool, session_id, "F2", "copy.txt", same_text, 4) is None
        # New text is a new transcript.
        assert await repo.save_transcript(pool, session_id, "F3", "two.txt", "Jenny: d", 2)
        assert [t.filename for t in await repo.list_transcripts(pool, session_id)] == [
            "call.txt",
            "two.txt",
        ]
        # Another session may hold the same call.
        other_channel = f"{channel_id}-2"
        other = await repo.get_or_create_session(pool, other_channel)
        assert await repo.save_transcript(pool, other, "F1", "call.txt", "Marcus: a b c", 4)
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", other_channel)
    finally:
        # ON DELETE CASCADE removes the transcripts too.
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


async def test_backfill_fingerprints_old_rows_and_leaves_old_duplicates_empty(pool):
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        async with pool.connection() as conn:
            # Rows as saved before fingerprints existed: the same call twice, and another call.
            for file_id, text in (
                ("F1", "Marcus: a b"),
                ("F2", "Marcus:  a b"),
                ("F3", "Jenny: c"),
            ):
                await conn.execute(
                    "INSERT INTO transcripts (session_id, slack_file_id, filename, text, "
                    "word_count) VALUES (%s, %s, 'call.txt', %s, 2)",
                    (session_id, file_id, text),
                )
        filled, duplicates = await repo.backfill_transcript_fingerprints(pool)
        assert filled >= 2 and duplicates >= 1  # other dev rows may be counted too
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT slack_file_id, content_hash IS NOT NULL FROM transcripts "
                "WHERE session_id = %s ORDER BY slack_file_id",
                (session_id,),
            )
            has_hash = dict(await cursor.fetchall())
        # Exactly one copy of the duplicated call keeps a fingerprint (which one doesn't matter:
        # rows inserted in one transaction share created_at).
        assert has_hash["F1"] != has_hash["F2"] and has_hash["F3"]
        # Now an upload of the same call is caught.
        assert await repo.save_transcript(pool, session_id, "F4", "x.txt", "Marcus: a b", 2) is None
        assert await repo.backfill_transcript_fingerprints(pool) == (0, duplicates)
    finally:
        await delete_rows(pool, "DELETE FROM sessions WHERE slack_channel_id = %s", channel_id)
