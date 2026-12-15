"""Slack Bolt (Socket Mode) handlers: ack fast, ignore bot messages, dedupe events, run the work
in the background.

The bot reads every upload in a channel it is in, but answers text only when it is spoken to: a
mention, a direct message, or a reply in a thread the bot started. It replies where the user
wrote (in the thread, or in the channel).

Bolt's default (process_before_response=False) acks every event before the listener runs and then
runs the listener as a background task, so Slack's 3-second deadline is met however long the work
takes (slack_bolt/listener/asyncio_runner.py).
"""

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple
from uuid import UUID

from psycopg_pool import AsyncConnectionPool
from slack_bolt.async_app import AsyncAck, AsyncApp, AsyncBoltContext, AsyncSay
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from app import llm
from app.config import settings
from app.db import repo
from app.graph import build_graph
from app.models import RequestKind
from app.rag import ingest
from app.slack import files, messages

logger = logging.getLogger(__name__)

MessageKind = Literal["file", "text", "ignore"]

# Slack shows an uploaded file a moment after the upload call returns; wait up to 5 s for it.
SHARE_CHECK_SECONDS = 0.5
SHARE_CHECKS = 10


class SavedTranscript(NamedTuple):
    session_id: UUID
    transcript_id: UUID
    text: str


@dataclass
class Reply:
    """Where answers go: the thread the user wrote in, or the channel."""

    say: AsyncSay
    channel_id: str
    thread_ts: str | None = None

    async def __call__(self, text: str, blocks: list[dict[str, Any]] | None = None) -> None:
        await self.say(text=text, blocks=blocks, thread_ts=self.thread_ts)


def classify_message(event: dict[str, Any], bot_user_id: str | None) -> MessageKind:
    """Decide from the raw event whether to handle it. Pure, so it is unit-tested."""
    # Any bot, not only this one: another bot posting files must not trigger paid LLM work,
    # and our own DOCX uploads must not loop back in.
    if event.get("bot_id") or event.get("subtype") == "bot_message":
        return "ignore"
    if not event.get("channel") or not event.get("user"):
        return "ignore"
    subtype = event.get("subtype")
    if subtype == "file_share" and event.get("files"):
        return "file" if files_to_read(event, bot_user_id) else "ignore"
    if subtype is None and request_text(event, bot_user_id):
        return "text" if is_addressed_to_bot(event, bot_user_id) else "ignore"
    # Edits, deletions, joins and other subtypes are not requests.
    return "ignore"


def files_to_read(event: dict[str, Any], bot_user_id: str | None) -> list[dict[str, Any]]:
    """The uploaded files the bot should look at. A photo or PDF shared in the channel without
    addressing the bot is people talking to each other: skip it silently. Addressed to the bot,
    every file is read, so an unsupported one gets the "I can't read it" reply. A file without
    a name (Slack sometimes sends only a stub) is kept; its details are fetched later."""
    uploaded = event.get("files", [])
    if is_addressed_to_bot(event, bot_user_id):
        return uploaded
    return [f for f in uploaded if "name" not in f or files.is_supported(f["name"])]


def is_addressed_to_bot(event: dict[str, Any], bot_user_id: str | None) -> bool:
    """A direct message, a mention, or a reply in a thread the bot started. Everything else in a
    busy channel is people talking to each other."""
    if event.get("channel_type") == "im":
        return True
    if not bot_user_id:
        return False
    if f"<@{bot_user_id}>" in event.get("text", ""):
        return True
    return bool(event.get("thread_ts")) and event.get("parent_user_id") == bot_user_id


def request_text(event: dict[str, Any], bot_user_id: str | None) -> str:
    """The message without the bot's mention."""
    text = event.get("text", "")
    if bot_user_id:
        text = re.sub(rf"<@{re.escape(bot_user_id)}>", " ", text)
    return " ".join(text.split())


def is_shared_in(file_info: dict[str, Any], channel_id: str) -> bool:
    shares = file_info.get("shares", {})
    return any(channel_id in shares.get(kind, {}) for kind in ("public", "private"))


def build_app(pool: AsyncConnectionPool) -> AsyncApp:
    app = AsyncApp(token=settings.slack_bot_token.get_secret_value())
    graph = build_graph(pool)
    # One request at a time per channel (= session). In-process is enough: the bot runs as one
    # process (Socket Mode). Without it, two revisions could both start from vN and the later one
    # would silently drop the other's change.
    locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @app.event("message")
    async def on_message(
        body: dict[str, Any],
        event: dict[str, Any],
        say: AsyncSay,
        client: AsyncWebClient,
        context: AsyncBoltContext,
    ) -> None:
        kind = classify_message(event, context.bot_user_id)
        if kind == "ignore":
            return
        if not await repo.claim_event(pool, body["event_id"]):
            logger.info("Duplicate Slack event %s ignored", body["event_id"])
            return
        reply = Reply(say, event["channel"], event.get("thread_ts"))
        async with one_at_a_time(locks[event["channel"]], reply):
            if kind == "text":
                text = request_text(event, context.bot_user_id)
                await run_request(pool, graph, client, reply, "text", text)
                return
            saved = []
            for slack_file in files_to_read(event, context.bot_user_id):
                receipt, transcript = await receive_transcript(
                    pool, client, event["channel"], slack_file
                )
                await post_progress(reply, receipt)
                saved += [transcript] if transcript else []
            if saved:
                await process_upload(pool, graph, client, reply, saved)

    @app.action(messages.APPROVE_ACTION_ID)
    async def on_approve(
        ack: AsyncAck, body: dict[str, Any], say: AsyncSay, client: AsyncWebClient
    ) -> None:
        await ack()
        await approve(pool, client, say, body)

    @app.action(messages.REGENERATE_ACTION_ID)
    async def on_regenerate(
        ack: AsyncAck, body: dict[str, Any], say: AsyncSay, client: AsyncWebClient
    ) -> None:
        await ack()
        await regenerate(pool, graph, client, say, body, locks[body["channel"]["id"]])

    @app.event("app_mention")
    async def on_mention() -> None:
        # A mention also arrives as a message event, which handles it; this only stops Bolt
        # logging the mention as unhandled.
        return

    return app


@asynccontextmanager
async def one_at_a_time(lock: asyncio.Lock, reply: Reply) -> AsyncIterator[None]:
    """Wait for the channel's previous request to finish, telling the user if they must wait."""
    if lock.locked():
        await post_progress(reply, messages.BUSY_REPLY)
    async with lock:
        yield


async def post_progress(reply: Reply, text: str) -> None:
    """Post a status line. The work matters more than the status: if Slack refuses the message
    (a rate limit, say), log it and carry on."""
    try:
        await reply(text)
    except Exception:
        logger.exception("channel=%s could not post progress: %r", reply.channel_id, text)


async def receive_transcript(
    pool: AsyncConnectionPool, client: AsyncWebClient, channel_id: str, slack_file: dict[str, Any]
) -> tuple[str, SavedTranscript | None]:
    """Download, validate and store one uploaded transcript. Returns the reply for the user, and
    what was saved (None if nothing was)."""
    session_id = transcript_id = None
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        if "url_private_download" not in slack_file:
            # Slack sometimes sends only a stub ("file_access": "check_file_info").
            slack_file = (await client.files_info(file=slack_file["id"]))["file"]
        filename = slack_file.get("name") or slack_file["id"]
        files.check_upload(filename, slack_file.get("size", 0), settings.max_upload_bytes)
        content = await files.download_file(
            slack_file["url_private_download"],
            settings.slack_bot_token.get_secret_value(),
            settings.max_upload_bytes,
        )
        text = files.extract_text(filename, content)
        word_count = files.count_words(text)
        transcript_id = await repo.save_transcript(
            pool, session_id, slack_file["id"], filename, text, word_count
        )
        if transcript_id is None:
            if await repo.latest_version(pool, session_id) is not None:
                logger.info("session=%s duplicate transcript %s skipped", session_id, filename)
                return messages.duplicate_reply(filename), None
            # Already saved, yet no draft: the bot stopped in the middle of the first upload. Pick
            # the saved copy up again, or this channel could never get its proposal.
            transcript_id = await repo.find_transcript(pool, session_id, slack_file["id"], text)
            logger.info("session=%s resuming interrupted upload %s", session_id, filename)
        await ingest.index_transcript(pool, session_id, transcript_id, text)
    except files.UploadRejected as rejection:
        logger.info("session=%s upload rejected: %s", session_id, rejection)
        return messages.rejection_reply(rejection), None
    except Exception:
        # Boundary: Slack, HTTP and DB errors all end here, logged with the session.
        logger.exception("session=%s failed to receive transcript", session_id)
        if transcript_id is not None:
            # Saved but not indexed: forget it, or the re-upload is refused as a duplicate.
            await forget_transcripts(pool, [SavedTranscript(session_id, transcript_id, text)])
        return messages.FAILURE_REPLY, None
    logger.info("session=%s saved transcript %s (%d words)", session_id, filename, word_count)
    receipt = messages.upload_receipt(filename, files.find_company_name(text), word_count)
    return receipt, SavedTranscript(session_id, transcript_id, text)


async def process_upload(
    pool: AsyncConnectionPool,
    graph: Any,
    client: AsyncWebClient,
    reply: Reply,
    saved: list[SavedTranscript],
) -> None:
    """Run the upload request. If it fails, the transcripts it saved are removed: a failed upload
    does not count as received, so the duplicate check doesn't block uploading it again (seen
    live: Intake failed, the user was told to re-upload, and the re-upload was refused)."""
    state = await run_request(pool, graph, client, reply, "upload")
    if state is None or "different_company" in state:
        # A call with another client is not kept either: this channel stays one client's.
        await forget_transcripts(pool, saved)


async def forget_transcripts(pool: AsyncConnectionPool, saved: list[SavedTranscript]) -> None:
    for transcript in saved:
        try:
            await ingest.remove_transcript(pool, *transcript)
        except Exception:
            # Boundary: log it; the user can still ask for help, but say what happened here.
            logger.exception(
                "session=%s could not remove failed transcript %s",
                transcript.session_id,
                transcript.transcript_id,
            )


async def regenerate(
    pool: AsyncConnectionPool,
    graph: Any,
    client: AsyncWebClient,
    say: AsyncSay,
    body: dict[str, Any],
    lock: asyncio.Lock,
) -> None:
    """[Regenerate proposal] clicked: write a new draft, once per button."""
    channel_id, message = body["channel"]["id"], body["message"]
    if not await repo.claim_event(pool, f"regenerate:{channel_id}:{message['ts']}"):
        logger.info("channel=%s second click on Regenerate ignored", channel_id)
        return
    note = messages.regenerating_note(body["user"]["id"])
    try:
        await client.chat_update(
            channel=channel_id,
            ts=message["ts"],
            text=note,
            blocks=messages.buttons_replaced(message, note),
        )
    except SlackApiError:
        # Boundary: the draft still gets written; only the button stays visible.
        logger.exception("channel=%s could not replace the Regenerate button", channel_id)
    reply = Reply(say, channel_id, message.get("thread_ts"))
    async with one_at_a_time(lock, reply):
        await run_request(pool, graph, client, reply, "regenerate")


async def approve(
    pool: AsyncConnectionPool, client: AsyncWebClient, say: AsyncSay, body: dict[str, Any]
) -> None:
    """[Approve vN] clicked: approve it if it is the latest draft, otherwise say why not."""
    channel_id, message = body["channel"]["id"], body.get("message", {})
    reply = Reply(say, channel_id, message.get("thread_ts"))
    session_id = None
    try:
        version = int(body["actions"][0]["value"])
        session_id = await repo.get_or_create_session(pool, channel_id)
        approved = await repo.approve_version(pool, session_id, version)
        latest = None if approved else await repo.latest_version(pool, session_id)
        answer = messages.approval_reply(version, approved, latest)
        if approved and message.get("ts"):
            await client.chat_update(
                channel=channel_id,
                ts=message["ts"],
                text=answer,
                blocks=messages.buttons_replaced(
                    message, messages.approved_note(version, body["user"]["id"])
                ),
            )
        await reply(answer)
        await repo.save_message(pool, session_id, "assistant", answer)
        logger.info("session=%s approve v%d: %s", session_id, version, answer)
    except Exception:
        # Boundary: DB and Slack errors end here.
        logger.exception("session=%s approve failed", session_id)
        await reply(messages.APPROVE_FAILURE_REPLY)


async def run_request(
    pool: AsyncConnectionPool,
    graph: Any,
    client: AsyncWebClient,
    reply: Reply,
    kind: RequestKind,
    text: str = "",
) -> dict[str, Any] | None:
    """Run the graph for one request (upload, text or regenerate), posting progress after each
    step, then deliver the DOCX or answer from the route. Returns the final state, or None if it
    failed before the document reached the user (the user has been told)."""
    session_id = None
    state: dict[str, Any] = {}
    try:
        session_id = await repo.get_or_create_session(pool, reply.channel_id)
        if text:
            await repo.save_message(pool, session_id, "user", text)
        state.update(session_id=session_id, kind=kind, text=text)
        await _run_with_progress(graph, reply, state)
        answer = await _respond(client, reply, state)
        await repo.save_message(pool, session_id, "assistant", answer)
        return state
    except llm.LLMError:
        logger.exception("session=%s %s request: no valid LLM answer", session_id, kind)
        failure = messages.FAILURE_REPLIES[kind][0]
    except Exception:
        # Boundary: agent, DB, rendering and Slack upload errors all end here.
        logger.exception("session=%s %s request failed", session_id, kind)
        failure = messages.FAILURE_REPLIES[kind][1]
    if state.get("delivered"):
        return await _report_partial_delivery(pool, reply, state)
    await _undo_new_version(pool, state)
    await _undo_new_client_facts(pool, state)
    await _reply_failure(reply, kind, failure)
    return None


async def _respond(client: AsyncWebClient, reply: Reply, state: dict[str, Any]) -> str:
    """Deliver the DOCX or post the answer for the route. Returns the text for the history."""
    if "docx" in state:
        return await _deliver(client, reply, state)
    if "answer" in state:
        answer = messages.answer_message(state["answer"])
        await reply(answer)
    elif "different_company" in state:
        answer = messages.different_company_reply(
            state["different_company"], state["previous_profile"]
        )
        await reply(answer)
    elif state["route"].kind == "transcript_update":
        answer = messages.update_message(
            state.get("previous_profile"), state["profile"], state["latest_version"]
        )
        await reply(answer, blocks=messages.regenerate_blocks(answer))
    else:
        answer = messages.route_reply(state["route"], state.get("sections", []))
        await reply(answer)
    return answer


async def _report_partial_delivery(
    pool: AsyncConnectionPool, reply: Reply, state: dict[str, Any]
) -> dict[str, Any]:
    """The DOCX reached the user, then a later step failed (the open questions or buttons). The
    version stays, and so do the transcripts it was written from: the user has the document."""
    answer = messages.delivered_but_incomplete(state["version"])
    try:
        await reply(answer)
        await repo.save_message(pool, state["session_id"], "assistant", answer)
    except Exception:
        # Boundary: Slack or the DB is failing; the document is already with the user.
        logger.exception("session=%s could not report the partial delivery", state["session_id"])
    return state


async def _undo_new_version(pool: AsyncConnectionPool, state: dict[str, Any]) -> None:
    """A failed request leaves no undelivered version behind: one saved but never rendered or
    delivered would become the "latest draft" the user has never seen. (A delivered one is kept:
    see _report_partial_delivery.)"""
    if "version" not in state:
        return
    try:
        await repo.delete_version(pool, state["session_id"], state["version"])
        logger.info("session=%s removed undelivered v%d", state["session_id"], state["version"])
    except Exception:
        # Boundary: the user is told about the failure either way.
        logger.exception("session=%s could not remove undelivered version", state["session_id"])


async def _undo_new_client_facts(pool: AsyncConnectionPool, state: dict[str, Any]) -> None:
    """Intake saved facts from an upload that then failed and is removed: put the earlier facts
    back, or the channel would keep facts from a call it no longer has."""
    if "previous_profile" not in state or "profile" not in state:
        return
    try:
        await repo.restore_client_profile(pool, state["session_id"], state["previous_profile"])
    except Exception:
        # Boundary: the user is told about the failure either way.
        logger.exception("session=%s could not restore the client facts", state["session_id"])


async def _reply_failure(reply: Reply, kind: RequestKind, text: str) -> None:
    # The clicked button was replaced, so a failed regeneration offers a fresh one.
    await reply(text, blocks=messages.regenerate_blocks(text) if kind == "regenerate" else None)


async def _run_with_progress(graph: Any, reply: Reply, state: dict[str, Any]) -> None:
    """Run the graph from `state`, adding each step's output to it as it finishes (so after a
    failure, the caller still sees what was saved)."""
    # "updates" mode yields only what each node returned, so state starts from the input.
    async for update in graph.astream(dict(state), stream_mode="updates"):
        for node, output in update.items():
            state.update(output)
            if message := messages.progress_message(node, state):
                await post_progress(reply, message)


async def _deliver(client: AsyncWebClient, reply: Reply, state: dict[str, Any]) -> str:
    """Upload the DOCX, then the open questions and [Approve]. Returns a note for the history."""
    proposal, version = state["proposal"], state["version"]
    upload = await client.files_upload_v2(
        channel=reply.channel_id,
        thread_ts=reply.thread_ts,
        content=state["docx"],
        filename=messages.proposal_filename(proposal.client, version),
        title=proposal.title,
        initial_comment=messages.document_comment(state),
    )
    state["delivered"] = True  # from here on, a failure must not undo this version
    await _wait_until_shared(
        client, upload["files"][0]["id"], reply.channel_id, state["session_id"]
    )
    await reply(
        messages.open_questions_text(state["profile"]),
        blocks=messages.review_blocks(state["profile"], version),
    )
    logger.info("session=%s delivered proposal v%d", state["session_id"], version)
    if "previous" in state:
        changed = ", ".join(state["changed_section_ids"])
        return f"Delivered draft v{version}: revised {changed} ({state['route'].request})"
    return f"Delivered draft v{version} of the proposal."


async def _wait_until_shared(
    client: AsyncWebClient, file_id: str, channel_id: str, session_id: UUID
) -> None:
    """So the open questions and [Approve] appear below the document, not above it."""
    for _ in range(SHARE_CHECKS):
        if is_shared_in((await client.files_info(file=file_id))["file"], channel_id):
            return
        await asyncio.sleep(SHARE_CHECK_SECONDS)
    logger.warning("session=%s file %s not shown yet; posting anyway", session_id, file_id)
