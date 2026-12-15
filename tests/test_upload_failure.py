"""A failed upload does not count as received (seen live in M5: Intake failed, the user was told to
upload again, and the duplicate check refused the re-upload). Against the dev database."""

import asyncio
import uuid

import numpy as np
import pytest

from app import llm
from app.db import repo
from app.models import Route
from app.rag import chunking, ingest, store
from app.slack import files
from app.slack.handlers import (
    Reply,
    SavedTranscript,
    process_upload,
    receive_transcript,
    regenerate,
    run_request,
)
from app.slack.messages import FAILURE_REPLIES, FAILURE_REPLY
from tests.proposal_fixtures import make_proposal, research_result
from tests.test_intake import make_profile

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


async def test_failed_request_removes_the_version_it_saved(pool, uploaded):
    """Seen in review: a version saved before rendering or delivery failed stayed as the
    "latest draft", which the user never received."""
    channel_id, saved = uploaded
    reply, posted = collecting_reply(channel_id)
    graph = FakeGraph(updates=[{"save": {"version": 1}}], error=ValueError("render failed"))
    await repo.save_proposal_version(pool, saved.session_id, make_proposal(), [])

    assert not await run_request(pool, graph, None, reply, "text", "make it shorter")

    assert await repo.latest_version(pool, saved.session_id) is None
    assert posted == [FAILURE_REPLIES["text"][1]]


async def test_transcript_that_could_not_be_indexed_is_not_kept(pool, monkeypatch):
    """Seen in review: indexing failed after the transcript was saved, so the re-upload was
    refused as a duplicate."""
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"

    async def fake_download(url, token, max_bytes):
        return TEXT.encode()

    async def failing_index(*args):
        raise RuntimeError("embedding model download timed out")

    monkeypatch.setattr(files, "download_file", fake_download)
    monkeypatch.setattr(ingest, "index_transcript", failing_index)
    slack_file = {"id": "F9", "name": "call.txt", "size": 80, "url_private_download": "u"}
    try:
        receipt, saved = await receive_transcript(pool, None, channel_id, slack_file)
        assert saved is None and receipt == FAILURE_REPLY
        session_id = await repo.get_or_create_session(pool, channel_id)
        again = await repo.save_transcript(pool, session_id, "F9", "call.txt", TEXT, 12)
        assert again is not None
    finally:
        async with pool.connection() as conn:
            await conn.execute("DELETE FROM sessions WHERE slack_channel_id = %s", (channel_id,))


async def test_interrupted_first_upload_can_be_uploaded_again(pool, uploaded, monkeypatch):
    """Found in review: the bot restarted after saving the transcript but before the draft, and
    the re-upload was refused as a duplicate, so the channel could never get a proposal."""
    channel_id, saved = uploaded

    async def fake_download(url, token, max_bytes):
        return TEXT.encode()

    async def fake_index(*args):
        return 1

    monkeypatch.setattr(files, "download_file", fake_download)
    monkeypatch.setattr(ingest, "index_transcript", fake_index)
    slack_file = {"id": "F2", "name": "call.txt", "size": 80, "url_private_download": "u"}

    _, resumed = await receive_transcript(pool, None, channel_id, slack_file)
    assert resumed == saved

    await repo.save_proposal_version(pool, saved.session_id, make_proposal(), [])
    receipt, again = await receive_transcript(pool, None, channel_id, slack_file)
    assert again is None and receipt.startswith("I already have this transcript")


@pytest.mark.parametrize("previous", [None, make_profile()])
async def test_failed_upload_puts_the_earlier_client_facts_back(pool, uploaded, previous):
    channel_id, saved = uploaded
    reply, _ = collecting_reply(channel_id)
    new = make_profile(industries=["fintech"])
    await repo.save_client_profile(pool, saved.session_id, new)
    graph = FakeGraph(
        updates=[
            {"router": {"route": Route(kind="new_proposal"), "sections": []}},
            {"intake": {"profile": new, "previous_profile": previous}},
        ],
        error=llm.LLMError("writer failed"),
    )
    await process_upload(pool, graph, None, reply, [saved])
    assert await repo.load_client_profile(pool, saved.session_id) == previous


async def test_failed_progress_message_does_not_stop_the_work(pool, uploaded):
    channel_id, saved = uploaded
    posted = []

    async def fake_say(text, blocks=None, thread_ts=None):
        if text.startswith("Reading the call"):
            raise RuntimeError("ratelimited")
        posted.append(text)

    graph = FakeGraph(updates=[{"router": {"route": Route(kind="new_proposal"), "sections": []}}])
    await run_request(pool, graph, None, Reply(fake_say, channel_id), "upload")
    assert posted and FAILURE_REPLIES["upload"][1] not in posted


async def test_double_click_on_regenerate_runs_once(pool, uploaded):
    channel_id, _ = uploaded
    runs = []

    class CountingGraph:
        async def astream(self, request, stream_mode):
            runs.append(request["kind"])
            yield {"router": {"route": Route(kind="other"), "sections": []}}

    class Client:
        async def chat_update(self, **kwargs):
            pass

    async def fake_say(text, blocks=None, thread_ts=None):
        pass

    body = {"channel": {"id": channel_id}, "user": {"id": "U1"}, "message": {"ts": "1.0"}}
    lock = asyncio.Lock()
    clicks = [regenerate(pool, CountingGraph(), Client(), fake_say, body, lock) for _ in range(2)]
    await asyncio.gather(*clicks)
    assert runs == ["regenerate"]


async def test_call_with_another_company_is_not_kept(pool, uploaded):
    channel_id, saved = uploaded
    reply, posted = collecting_reply(channel_id)
    graph = FakeGraph(
        updates=[
            {"router": {"route": Route(kind="transcript_update"), "sections": []}},
            {"intake": {"different_company": "Northstar", "previous_profile": make_profile()}},
        ]
    )

    await process_upload(pool, graph, None, reply, [saved])

    assert posted[-1].startswith("This looks like a call with Northstar, but this channel is for")
    sql = "SELECT count(*) FROM transcripts WHERE session_id = %s"
    assert await count(pool, sql, saved.session_id) == 0
    sql = "SELECT count(*) FROM chunks WHERE session_id = %s"
    assert await count(pool, sql, saved.session_id) == 0


class DeliveringClient:
    """Slack accepts the DOCX upload and shows it in the channel."""

    def __init__(self, channel_id: str):
        self.channel_id, self.uploads = channel_id, 0

    async def files_upload_v2(self, **kwargs):
        self.uploads += 1
        return {"files": [{"id": "FDOC"}]}

    async def files_info(self, file):
        return {"file": {"shares": {"public": {self.channel_id: []}}}}


def reply_failing_on_buttons(channel_id: str) -> tuple[Reply, list[str]]:
    posted: list[str] = []

    async def fake_say(text, blocks=None, thread_ts=None):
        if blocks:
            raise RuntimeError("Slack rejected the blocks")
        posted.append(text)

    return Reply(fake_say, channel_id), posted


async def test_delivered_version_is_kept_when_the_buttons_fail(pool, uploaded):
    channel_id, saved = uploaded
    reply, posted = reply_failing_on_buttons(channel_id)
    client = DeliveringClient(channel_id)
    proposal = make_proposal()
    version = await repo.save_proposal_version(pool, saved.session_id, proposal, [])
    graph = FakeGraph(
        updates=[
            {"router": {"route": Route(kind="new_proposal"), "sections": []}},
            {"intake": {"profile": make_profile()}},
            {"research": {"research": research_result()}},
            {"save": {"proposal": proposal, "version": version, "approved_version": None}},
            {"render": {"docx": b"PK fake docx"}},
        ]
    )

    await process_upload(pool, graph, client, reply, [saved])

    assert client.uploads == 1
    assert (await repo.latest_version(pool, saved.session_id)).version == version
    assert posted[-1].startswith(f"Draft v{version} is above and saved")
    # The transcripts the delivered version was written from are kept too.
    sql = "SELECT count(*) FROM transcripts WHERE session_id = %s"
    assert await count(pool, sql, saved.session_id) == 1
