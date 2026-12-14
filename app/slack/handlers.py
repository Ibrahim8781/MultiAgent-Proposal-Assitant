"""Slack Bolt (Socket Mode) handlers: ack fast, ignore bot messages, dedupe events, run the work
in the background.

Bolt's default (process_before_response=False) acks every event before the listener runs and then
runs the listener as a background task, so Slack's 3-second deadline is met however long the work
takes (slack_bolt/listener/asyncio_runner.py).
"""

import logging
from typing import Any, Literal

from psycopg_pool import AsyncConnectionPool
from slack_bolt.async_app import AsyncApp, AsyncSay
from slack_sdk.web.async_client import AsyncWebClient

from app.config import settings
from app.db import repo
from app.rag import ingest
from app.slack import files

logger = logging.getLogger(__name__)

MessageKind = Literal["file", "text", "ignore"]

UPLOAD_HINT = "To start, upload a discovery-call transcript (.txt, .md or .docx) in this channel."
FAILURE_REPLY = "Sorry, something went wrong on my side while reading that. Please try again."


def classify_message(event: dict[str, Any]) -> MessageKind:
    """Decide from the raw event whether to handle it. Pure, so it is unit-tested."""
    # Any bot, not only this one: another bot posting files must not trigger paid LLM work,
    # and our own DOCX uploads must not loop back in.
    if event.get("bot_id") or event.get("subtype") == "bot_message":
        return "ignore"
    if not event.get("channel") or not event.get("user"):
        return "ignore"
    subtype = event.get("subtype")
    if subtype == "file_share" and event.get("files"):
        return "file"
    if subtype is None and event.get("text", "").strip():
        return "text"
    # Edits, deletions, joins and other subtypes are not requests.
    return "ignore"


def upload_receipt(filename: str, company_name: str | None, word_count: int) -> str:
    words = f"{word_count:,} word{'' if word_count == 1 else 's'}"
    if company_name:
        return f"Got the {company_name} transcript ({words})."
    return f"Got transcript `{filename}` ({words})."


def build_app(pool: AsyncConnectionPool) -> AsyncApp:
    app = AsyncApp(token=settings.slack_bot_token.get_secret_value())

    @app.event("message")
    async def on_message(
        body: dict[str, Any], event: dict[str, Any], say: AsyncSay, client: AsyncWebClient
    ) -> None:
        kind = classify_message(event)
        if kind == "ignore":
            return
        if not await repo.claim_event(pool, body["event_id"]):
            logger.info("Duplicate Slack event %s ignored", body["event_id"])
            return
        if kind == "text":
            await say(UPLOAD_HINT)
            return
        for slack_file in event["files"]:
            await say(await receive_transcript(pool, client, event["channel"], slack_file))

    @app.event("app_mention")
    async def on_mention() -> None:
        # A mention also arrives as a message event, which handles it; this only stops Bolt
        # logging the mention as unhandled.
        return

    return app


async def receive_transcript(
    pool: AsyncConnectionPool, client: AsyncWebClient, channel_id: str, slack_file: dict[str, Any]
) -> str:
    """Download, validate and store one uploaded transcript. Returns the reply for the user."""
    session_id = None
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
        await ingest.index_transcript(pool, session_id, transcript_id, text)
    except files.UploadRejected as rejection:
        logger.info("session=%s upload rejected: %s", session_id, rejection)
        return str(rejection)
    except Exception:
        # Boundary: Slack, HTTP and DB errors all end here, logged with the session.
        logger.exception("session=%s failed to receive transcript", session_id)
        return FAILURE_REPLY
    logger.info("session=%s saved transcript %s (%d words)", session_id, filename, word_count)
    return upload_receipt(filename, files.find_company_name(text), word_count)
