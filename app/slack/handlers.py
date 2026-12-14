"""Slack Bolt (Socket Mode) handlers: ack fast, ignore bot messages, dedupe events, run the work
in the background.

Bolt's default (process_before_response=False) acks every event before the listener runs and then
runs the listener as a background task, so Slack's 3-second deadline is met however long the work
takes (slack_bolt/listener/asyncio_runner.py).
"""

import asyncio
import logging
from typing import Any, Literal
from uuid import UUID

from psycopg_pool import AsyncConnectionPool
from slack_bolt.async_app import AsyncAck, AsyncApp, AsyncSay
from slack_sdk.web.async_client import AsyncWebClient

from app import llm
from app.config import settings
from app.db import repo
from app.graph import build_proposal_graph
from app.models import ClientProfile, Proposal, ResearchResult
from app.rag import ingest
from app.slack import files

logger = logging.getLogger(__name__)

MessageKind = Literal["file", "text", "ignore"]

UPLOAD_HINT = "To start, upload a discovery-call transcript (.txt, .md or .docx) in this channel."
FAILURE_REPLY = "Sorry, something went wrong on my side while reading that. Please try again."
AI_UNAVAILABLE_REPLY = (
    "I saved the transcript, but couldn't finish the proposal right now (the AI service is busy "
    "or unavailable). Please upload it again in a few minutes."
)
PROPOSAL_FAILURE_REPLY = (
    "I saved the transcript, but something went wrong on my side while writing the proposal. "
    "Please try again."
)
APPROVE_NOT_READY_REPLY = "Thanks! Approving drafts arrives in the next version of the bot."
APPROVE_ACTION_ID = "approve_proposal"
# Slack shows an uploaded file a moment after the upload call returns; wait up to 5 s for it.
SHARE_CHECK_SECONDS = 0.5
SHARE_CHECKS = 10
# Slack's limit for one text block is 3,000 characters.
MAX_BLOCK_TEXT = 2_900
REASON_LABELS = {"conflicting": "Conflicting", "missing": "Missing", "unverified": "Unverified"}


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


def escape_slack(text: str) -> str:
    """Slack's own escaping rule: stops transcript text like `<!channel>` pinging everyone."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def intake_summary(profile: ClientProfile) -> str:
    """Progress line after Intake: how many facts are confirmed and how many to check."""
    questions = profile.open_questions()
    confirmed = sum(1 for _, fact in profile.facts() if fact.status == "present" and fact.quotes)
    company = profile.company.value if profile.company.status == "present" else "the client"
    lines = [f"*Client facts for {company}*: {confirmed} confirmed, {len(questions)} to check."]
    if profile.industries:
        lines.append(f"Industry: {', '.join(profile.industries)}")
    return "\n".join(escape_slack(line) for line in lines)


def open_questions_text(profile: ClientProfile) -> str:
    """One line per open question, shown under the delivered proposal."""
    questions = profile.open_questions()
    if not questions:
        return "No open questions: every fact is confirmed by the call."
    lines = ["*To confirm with the client* (marked “To be confirmed” in the document):"]
    for question in questions:
        lines.append(f"• {REASON_LABELS[question.reason]}: *{question.topic}*: {question.detail}")
    text = "\n".join(escape_slack(line) for line in lines)
    return text if len(text) <= MAX_BLOCK_TEXT else text[:MAX_BLOCK_TEXT] + "…"


def research_summary(research: ResearchResult) -> str:
    sources = research.source_proposals()
    return (
        f"Ran {len(research.searches)} searches: {len(research.proposal_chunks)} relevant sections "
        f"from {len(sources)} past proposals, {len(research.transcript_chunks)} parts of the call."
    )


def progress_message(node: str, output: dict[str, Any]) -> str | None:
    """What to post when a graph step finishes (None: nothing to say)."""
    if node == "intake":
        return f"{intake_summary(output['profile'])}\nSearching past proposals…"
    if node == "research":
        return f"{research_summary(output['research'])}\nWriting the proposal…"
    return None


def proposal_filename(client: str, version: int) -> str:
    name = "_".join("".join(c if c.isalnum() else " " for c in client).split()) or "Client"
    return f"{name}_Proposal_v{version}.docx"


def delivery_comment(proposal: Proposal, version: int, research: ResearchResult) -> str:
    """The message on the uploaded DOCX; names the past proposals it was based on (the RAG)."""
    text = f"Draft v{version} of the proposal for {proposal.client}."
    if sources := research.source_proposals():
        text += f"\nBased on: {', '.join(sources)}."
    return escape_slack(text)


def is_shared_in(file_info: dict[str, Any], channel_id: str) -> bool:
    shares = file_info.get("shares", {})
    return any(channel_id in shares.get(kind, {}) for kind in ("public", "private"))


def review_blocks(profile: ClientProfile, version: int) -> list[dict[str, Any]]:
    """Open questions plus an [Approve] button (Block Kit)."""
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": open_questions_text(profile)}},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": f"Approve v{version}"},
                    "style": "primary",
                    "action_id": APPROVE_ACTION_ID,
                    "value": str(version),
                }
            ],
        },
    ]


def build_app(pool: AsyncConnectionPool) -> AsyncApp:
    app = AsyncApp(token=settings.slack_bot_token.get_secret_value())
    proposal_graph = build_proposal_graph(pool)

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
        saved_in_session = None
        for slack_file in event["files"]:
            reply, session_id = await receive_transcript(pool, client, event["channel"], slack_file)
            await say(reply)
            saved_in_session = session_id or saved_in_session
        if saved_in_session is not None:
            await draft_proposal(proposal_graph, client, say, event["channel"], saved_in_session)

    @app.action(APPROVE_ACTION_ID)
    async def on_approve(ack: AsyncAck, say: AsyncSay) -> None:
        # Stub until M5: acknowledged so Slack shows no error on the button.
        await ack()
        await say(APPROVE_NOT_READY_REPLY)

    @app.event("app_mention")
    async def on_mention() -> None:
        # A mention also arrives as a message event, which handles it; this only stops Bolt
        # logging the mention as unhandled.
        return

    return app


async def receive_transcript(
    pool: AsyncConnectionPool, client: AsyncWebClient, channel_id: str, slack_file: dict[str, Any]
) -> tuple[str, UUID | None]:
    """Download, validate and store one uploaded transcript. Returns the reply for the user, and
    the session ID if the transcript was saved."""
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
        return str(rejection), None
    except Exception:
        # Boundary: Slack, HTTP and DB errors all end here, logged with the session.
        logger.exception("session=%s failed to receive transcript", session_id)
        return FAILURE_REPLY, None
    logger.info("session=%s saved transcript %s (%d words)", session_id, filename, word_count)
    return upload_receipt(filename, files.find_company_name(text), word_count), session_id


async def draft_proposal(
    proposal_graph: Any,
    client: AsyncWebClient,
    say: AsyncSay,
    channel_id: str,
    session_id: UUID,
) -> None:
    """Run the new-proposal graph, posting progress after each step, then deliver the DOCX."""
    await say("Reading the call for client facts…")
    try:
        state = await _run_with_progress(proposal_graph, say, session_id)
        await _deliver(client, say, channel_id, state)
    except llm.LLMError:
        logger.exception("session=%s proposal: no valid LLM answer", session_id)
        await say(AI_UNAVAILABLE_REPLY)
    except Exception:
        # Boundary: agent, DB, rendering and Slack upload errors all end here.
        logger.exception("session=%s proposal failed", session_id)
        await say(PROPOSAL_FAILURE_REPLY)


async def _run_with_progress(proposal_graph: Any, say: AsyncSay, session_id: UUID) -> dict:
    # "updates" mode yields only what each node returned, so start from the input.
    state: dict[str, Any] = {"session_id": session_id}
    async for update in proposal_graph.astream({"session_id": session_id}, stream_mode="updates"):
        for node, output in update.items():
            state.update(output)
            if message := progress_message(node, output):
                await say(message)
    return state


async def _deliver(
    client: AsyncWebClient, say: AsyncSay, channel_id: str, state: dict[str, Any]
) -> None:
    proposal, version = state["proposal"], state["version"]
    upload = await client.files_upload_v2(
        channel=channel_id,
        content=state["docx"],
        filename=proposal_filename(proposal.client, version),
        title=proposal.title,
        initial_comment=delivery_comment(proposal, version, state["research"]),
    )
    await _wait_until_shared(client, upload["files"][0]["id"], channel_id, state["session_id"])
    await say(
        text=open_questions_text(state["profile"]),
        blocks=review_blocks(state["profile"], version),
    )
    logger.info("session=%s delivered proposal v%d", state["session_id"], version)


async def _wait_until_shared(
    client: AsyncWebClient, file_id: str, channel_id: str, session_id: UUID
) -> None:
    """So the open questions and [Approve] appear below the document, not above it."""
    for _ in range(SHARE_CHECKS):
        if is_shared_in((await client.files_info(file=file_id))["file"], channel_id):
            return
        await asyncio.sleep(SHARE_CHECK_SECONDS)
    logger.warning("session=%s file %s not shown yet; posting anyway", session_id, file_id)
