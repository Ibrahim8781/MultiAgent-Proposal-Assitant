"""A failed upload does not count as received (seen live in M5: Intake failed, the user was told to
upload again, and the duplicate check refused the re-upload). Against the dev database."""

import uuid

import numpy as np
import pytest

from app import llm
from app.db import repo
from app.models import Route
from app.rag import chunking, store
from app.slack.handlers import Reply, SavedTranscript, process_upload
from app.slack.messages import FAILURE_REPLIES

pytestmark = pytest.mark.db

TEXT = "Company: Brightline\n\nMarcus: We need this by Q3.\n\nJenny: Q4 is more realistic."


class FakeGraph:
    """Streams the given updates, then raises `error` if one is set."""

    def __init__(self, updates=(), error=None):
        self.updates, self.error = list(updates), error

    async def astream(self, request, stream_mode):
        for update in self.updates:
            yield update
        if self.error:
            raise self.error


@pytest.fixture
async def uploaded(pool):
    """A session with one saved, indexed transcript (hand-made vectors, no embedding model)."""
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    session_id = await repo.get_or_create_session(pool, channel_id)
    transcript_id = await repo.save_transcript(pool, session_id, "F1", "call.txt", TEXT, 12)
    chunks = chunking.chunk_transcript(session_id, transcript_id, TEXT)
    await store.upsert_chunks(pool, chunks, [np.ones(384, dtype=np.float32)] * len(chunks))
    yield channel_id, SavedTranscript(session_id, transcript_id, TEXT)
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM sessions WHERE slack_channel_id = %s", (channel_id,))


def collecting_reply(channel_id: str) -> tuple[Reply, list[str]]:
    posted: list[str] = []

    async def fake_say(text, blocks=None, thread_ts=None):
        posted.append(text)

    return Reply(fake_say, channel_id), posted


async def count(pool, sql: str, session_id) -> int:
    async with pool.connection() as conn:
        return (await (await conn.execute(sql, (session_id,))).fetchone())[0]


async def test_failed_upload_is_removed_so_uploading_it_again_works(pool, uploaded):
    channel_id, saved = uploaded
    reply, posted = collecting_reply(channel_id)
    graph = FakeGraph(error=llm.LLMError("both LLM providers unavailable"))

    await process_upload(pool, graph, None, reply, [saved])

    assert posted == [FAILURE_REPLIES["upload"][0]]
    assert "haven't kept it" in posted[0] and "upload it again" in posted[0]
    sql = "SELECT count(*) FROM transcripts WHERE session_id = %s"
    assert await count(pool, sql, saved.session_id) == 0
    assert (
        await count(pool, "SELECT count(*) FROM chunks WHERE session_id = %s", saved.session_id)
        == 0
    )
    # What the message promises: the same file is accepted again.
    again = await repo.save_transcript(pool, saved.session_id, "F2", "call.txt", TEXT, 12)
    assert again is not None


async def test_successful_upload_is_kept(pool, uploaded):
    channel_id, saved = uploaded
    reply, posted = collecting_reply(channel_id)
    graph = FakeGraph(updates=[{"router": {"route": Route(kind="other"), "sections": []}}])

    await process_upload(pool, graph, None, reply, [saved])

    sql = "SELECT count(*) FROM transcripts WHERE session_id = %s"
    assert await count(pool, sql, saved.session_id) == 1
    assert await repo.save_transcript(pool, saved.session_id, "F2", "x.txt", TEXT, 12) is None
