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
from app.models import (
    Answer,
    ClientProfile,
    Proposal,
    RequestKind,
    ResearchResult,
    Route,
    SectionRef,
    StoredVersion,
)
from app.rag import ingest
from app.slack import files

logger = logging.getLogger(__name__)

MessageKind = Literal["file", "text", "ignore"]

FAILURE_REPLY = "Sorry, something went wrong on my side while reading that. Please try again."
# Failure replies per request kind: (AI unavailable, anything else).
FAILURE_REPLIES: dict[RequestKind, tuple[str, str]] = {
    # A failed upload is not kept (see process_upload), so uploading it again really works.
    "upload": (
        "I couldn't finish reading the transcript right now (the AI service is busy or "
        "unavailable), so I haven't kept it. Please upload it again in a few minutes.",
        "Something went wrong on my side while working on the transcript, so I haven't kept it. "
        "Please upload it again.",
    ),
    "text": (
        "Sorry, I couldn't do that right now (the AI service is busy or unavailable). Please try "
        "again in a few minutes.",
        "Sorry, something went wrong on my side. Please try again.",
    ),
    "regenerate": (
        "Sorry, I couldn't write the new draft right now (the AI service is busy or "
        "unavailable). Try again in a few minutes.",
        "Sorry, something went wrong on my side while writing the new draft. Please try again.",
    ),
}
DUPLICATE_REPLY = "I already have this transcript (`{filename}`), so I didn't add it again."
NO_TRANSCRIPT_REPLY = (
    "Upload a discovery-call transcript (.txt, .md or .docx) in this channel first. Then I can "
    "write a proposal, answer questions about the call and change the draft."
)
NO_DRAFT_REPLY = (
    "There is no proposal draft to change yet. Upload the transcript again and I'll write one."
)
HELP_REPLY = (
    'I can answer questions about the call ("what did the client say about their deadline?") '
    'and change sections of the draft ("make the timeline section more detailed").'
)
APPROVE_FAILURE_REPLY = "Sorry, something went wrong on my side while approving. Please try again."
APPROVE_ACTION_ID = "approve_proposal"
REGENERATE_ACTION_ID = "regenerate_proposal"
# Slack shows an uploaded file a moment after the upload call returns; wait up to 5 s for it.
SHARE_CHECK_SECONDS = 0.5
SHARE_CHECKS = 10
# Slack's limit for one text block is 3,000 characters.
MAX_BLOCK_TEXT = 2_900
REASON_LABELS = {"conflicting": "Conflicting", "missing": "Missing", "unverified": "Unverified"}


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
        return "file"
    if subtype is None and request_text(event, bot_user_id):
        return "text" if is_addressed_to_bot(event, bot_user_id) else "ignore"
    # Edits, deletions, joins and other subtypes are not requests.
    return "ignore"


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


ROUTE_PROGRESS = {
    "new_proposal": "Reading the call for client facts…",
    "transcript_update": "Reading all the calls again for client facts…",
    "regenerate": "Writing a new draft from the client facts. Searching past proposals…",
    "question": "Searching the call…",
}


def progress_message(node: str, state: dict[str, Any]) -> str | None:
    """What to post when a graph step finishes, given the state so far (None: nothing to say)."""
    route = state["route"]
    if node == "router" and route.kind == "change_request":
        return f"Revising {section_titles(state['sections'], route.section_ids)}…"
    if node == "router":
        return ROUTE_PROGRESS.get(route.kind)
    if node == "intake" and route.kind == "new_proposal":
        return f"{intake_summary(state['profile'])}\nSearching past proposals…"
    if node == "research":
        return f"{research_summary(state['research'])}\nWriting the proposal…"
    return None


def route_reply(route: Route, sections: list[SectionRef]) -> str:
    """The answer for a route that ends without a document."""
    if route.kind == "no_transcript":
        return NO_TRANSCRIPT_REPLY
    if route.kind == "no_draft":
        return NO_DRAFT_REPLY
    if route.kind == "clarify":
        titles = ", ".join(f"*{escape_slack(section.title)}*" for section in sections)
        return (
            f"Which section should I change? The draft has: {titles}. "
            "Reply to this message in a thread, naming the section."
        )
    return HELP_REPLY


def answer_message(answer: Answer) -> str:
    """The answer, then each verified quote as a Slack block quote."""
    lines = [escape_slack(answer.text)]
    for quote in answer.quotes:
        lines.append(f"> “{escape_slack(quote.text)}” ({escape_slack(quote.speaker)})")
    text = "\n".join(lines)
    return text if len(text) <= MAX_BLOCK_TEXT else text[:MAX_BLOCK_TEXT] + "…"


def proposal_filename(client: str, version: int) -> str:
    name = "_".join("".join(c if c.isalnum() else " " for c in client).split()) or "Client"
    return f"{name}_Proposal_v{version}.docx"


def delivery_comment(proposal: Proposal, version: int, research: ResearchResult) -> str:
    """The message on the uploaded DOCX; names the past proposals it was based on (the RAG)."""
    text = f"Draft v{version} of the proposal for {proposal.client}."
    if sources := research.source_proposals():
        text += f"\nBased on: {', '.join(sources)}."
    return escape_slack(text)


def revision_comment(
    proposal: Proposal, version: int, previous: int, changed: list[str], check_also: list[str]
) -> str:
    """The message on a revised DOCX: what changed, and what else may need a look."""
    sections = [SectionRef(id=s.id, title=s.title) for s in proposal.sections]
    text = (
        f"Draft v{version} of the proposal for {escape_slack(proposal.client)}. "
        f"Changed: {section_titles(sections, changed)}. Every other section is as in v{previous}."
    )
    if check_also:
        text += f"\nYou may also want to update: {section_titles(sections, check_also)}."
    return text


def approval_note(version: int, approved_version: int | None) -> str:
    """Said with every new draft once an earlier version was approved."""
    if approved_version is None:
        return ""
    return (
        f"\nv{version} is a new draft; v{approved_version} stays the approved version until you "
        f"approve v{version}."
    )


def approval_reply(clicked: int, approved: bool, latest: StoredVersion | None) -> str:
    if approved:
        return f"Draft v{clicked} approved. Any later change will create a new draft."
    if latest is None or latest.version < clicked:
        return f"I can't find v{clicked} of the proposal."
    if latest.version > clicked and latest.status == "approved":
        return (
            f"v{clicked} is outdated; the latest version, v{latest.version}, is already approved."
        )
    if latest.version > clicked:
        return f"v{clicked} is outdated; the latest draft is v{latest.version}. Approve that one."
    return f"v{clicked} is already approved."


def buttons_replaced(message: dict[str, Any], note: str) -> list[dict[str, Any]]:
    """A message's blocks with its buttons replaced by a note, so they can't be clicked twice."""
    kept = [block for block in message.get("blocks", []) if block.get("type") != "actions"]
    return kept + [{"type": "context", "elements": [{"type": "mrkdwn", "text": note}]}]


def update_message(previous: ClientProfile | None, profile: ClientProfile, version: int) -> str:
    """After a transcript is added to a session with a draft: what changed, and the choice."""
    lines = [f"*Client facts updated from all transcripts.* Draft v{version} is unchanged."]
    changes = profile.changes_since(previous) if previous else []
    lines += ["What changed:", *(f"• {change}" for change in changes)] if changes else []
    lines += [] if changes else ["No change in the client facts."]
    count = f"Open questions: {len(profile.open_questions())}"
    if previous is not None:
        count += f" (was {len(previous.open_questions())})"
    lines.append(f"{count}. Regenerate the proposal to use the new information.")
    text = "\n".join(escape_slack(line) for line in lines)
    return text if len(text) <= MAX_BLOCK_TEXT else text[:MAX_BLOCK_TEXT] + "…"


def regenerate_blocks(text: str) -> list[dict[str, Any]]:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Regenerate proposal"},
                    "action_id": REGENERATE_ACTION_ID,
                }
            ],
        },
    ]


def section_titles(sections: list[SectionRef], section_ids: list[str]) -> str:
    """'*Timeline*, *Investment*' for these IDs, in order. Escaped: titles are LLM text."""
    by_id = {section.id: section.title for section in sections}
    return ", ".join(f"*{escape_slack(by_id.get(i, i))}*" for i in section_ids)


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
    graph = build_graph(pool)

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
        if kind == "text":
            text = request_text(event, context.bot_user_id)
            await run_request(pool, graph, client, reply, "text", text)
            return
        saved = []
        for slack_file in event["files"]:
            receipt, transcript = await receive_transcript(
                pool, client, event["channel"], slack_file
            )
            await reply(receipt)
            saved += [transcript] if transcript else []
        if saved:
            await process_upload(pool, graph, client, reply, saved)

    @app.action(APPROVE_ACTION_ID)
    async def on_approve(
        ack: AsyncAck, body: dict[str, Any], say: AsyncSay, client: AsyncWebClient
    ) -> None:
        await ack()
        await approve(pool, client, say, body)

    @app.action(REGENERATE_ACTION_ID)
    async def on_regenerate(
        ack: AsyncAck, body: dict[str, Any], say: AsyncSay, client: AsyncWebClient
    ) -> None:
        await ack()
        channel_id, message = body["channel"]["id"], body.get("message", {})
        note = f"Regenerating, requested by <@{body['user']['id']}>…"
        try:
            # First, so a double click can't start two drafts.
            await client.chat_update(
                channel=channel_id,
                ts=message["ts"],
                text=note,
                blocks=buttons_replaced(message, note),
            )
        except (KeyError, SlackApiError):
            # Boundary: the draft still gets written; only the button stays clickable.
            logger.exception("channel=%s could not replace the Regenerate button", channel_id)
        reply = Reply(say, channel_id, message.get("thread_ts"))
        await run_request(pool, graph, client, reply, "regenerate")

    @app.event("app_mention")
    async def on_mention() -> None:
        # A mention also arrives as a message event, which handles it; this only stops Bolt
        # logging the mention as unhandled.
        return

    return app


async def receive_transcript(
    pool: AsyncConnectionPool, client: AsyncWebClient, channel_id: str, slack_file: dict[str, Any]
) -> tuple[str, SavedTranscript | None]:
    """Download, validate and store one uploaded transcript. Returns the reply for the user, and
    what was saved (None if nothing was)."""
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
        if transcript_id is None:
            logger.info("session=%s duplicate transcript %s skipped", session_id, filename)
            return DUPLICATE_REPLY.format(filename=escape_slack(filename)), None
        await ingest.index_transcript(pool, session_id, transcript_id, text)
    except files.UploadRejected as rejection:
        logger.info("session=%s upload rejected: %s", session_id, rejection)
        return str(rejection), None
    except Exception:
        # Boundary: Slack, HTTP and DB errors all end here, logged with the session.
        logger.exception("session=%s failed to receive transcript", session_id)
        return FAILURE_REPLY, None
    logger.info("session=%s saved transcript %s (%d words)", session_id, filename, word_count)
    receipt = upload_receipt(filename, files.find_company_name(text), word_count)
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
    if await run_request(pool, graph, client, reply, "upload"):
        return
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
        answer = approval_reply(version, approved, latest)
        if approved and message.get("ts"):
            await client.chat_update(
                channel=channel_id,
                ts=message["ts"],
                text=answer,
                blocks=buttons_replaced(
                    message, f":white_check_mark: v{version} approved by <@{body['user']['id']}>"
                ),
            )
        await reply(answer)
        await repo.save_message(pool, session_id, "assistant", answer)
        logger.info("session=%s approve v%d: %s", session_id, version, answer)
    except Exception:
        # Boundary: DB and Slack errors end here.
        logger.exception("session=%s approve failed", session_id)
        await reply(APPROVE_FAILURE_REPLY)


async def run_request(
    pool: AsyncConnectionPool,
    graph: Any,
    client: AsyncWebClient,
    reply: Reply,
    kind: RequestKind,
    text: str = "",
) -> bool:
    """Run the graph for one request (upload, text or regenerate), posting progress after each
    step, then deliver the DOCX or answer from the route. False if it failed (the user has been
    told)."""
    session_id = None
    try:
        session_id = await repo.get_or_create_session(pool, reply.channel_id)
        if text:
            await repo.save_message(pool, session_id, "user", text)
        request = {"session_id": session_id, "kind": kind, "text": text}
        state = await _run_with_progress(graph, reply, request)
        if "docx" in state:
            answer = await _deliver(client, reply, state)
        elif "answer" in state:
            answer = answer_message(state["answer"])
            await reply(answer)
        elif state["route"].kind == "transcript_update":
            answer = update_message(
                state.get("previous_profile"), state["profile"], state["latest_version"]
            )
            await reply(answer, blocks=regenerate_blocks(answer))
        else:
            answer = route_reply(state["route"], state.get("sections", []))
            await reply(answer)
        await repo.save_message(pool, session_id, "assistant", answer)
        return True
    except llm.LLMError:
        logger.exception("session=%s %s request: no valid LLM answer", session_id, kind)
        await _reply_failure(reply, kind, FAILURE_REPLIES[kind][0])
    except Exception:
        # Boundary: agent, DB, rendering and Slack upload errors all end here.
        logger.exception("session=%s %s request failed", session_id, kind)
        await _reply_failure(reply, kind, FAILURE_REPLIES[kind][1])
    return False


async def _reply_failure(reply: Reply, kind: RequestKind, text: str) -> None:
    # The clicked button was replaced, so a failed regeneration offers a fresh one.
    await reply(text, blocks=regenerate_blocks(text) if kind == "regenerate" else None)


async def _run_with_progress(graph: Any, reply: Reply, request: dict[str, Any]) -> dict:
    # "updates" mode yields only what each node returned, so start from the input.
    state: dict[str, Any] = dict(request)
    async for update in graph.astream(request, stream_mode="updates"):
        for node, output in update.items():
            state.update(output)
            if message := progress_message(node, state):
                await reply(message)
    return state


async def _deliver(client: AsyncWebClient, reply: Reply, state: dict[str, Any]) -> str:
    """Upload the DOCX, then the open questions and [Approve]. Returns a note for the history."""
    proposal, version = state["proposal"], state["version"]
    upload = await client.files_upload_v2(
        channel=reply.channel_id,
        thread_ts=reply.thread_ts,
        content=state["docx"],
        filename=proposal_filename(proposal.client, version),
        title=proposal.title,
        initial_comment=_comment_for(state),
    )
    await _wait_until_shared(
        client, upload["files"][0]["id"], reply.channel_id, state["session_id"]
    )
    await reply(
        open_questions_text(state["profile"]), blocks=review_blocks(state["profile"], version)
    )
    logger.info("session=%s delivered proposal v%d", state["session_id"], version)
    if "previous" in state:
        changed = ", ".join(state["changed_section_ids"])
        return f"Delivered draft v{version}: revised {changed} ({state['route'].request})"
    return f"Delivered draft v{version} of the proposal."


def _comment_for(state: dict[str, Any]) -> str:
    proposal, version = state["proposal"], state["version"]
    if "previous" not in state:
        comment = delivery_comment(proposal, version, state["research"])
    else:
        comment = revision_comment(
            proposal,
            version,
            state["previous"].version,
            state["changed_section_ids"],
            state["check_also"],
        )
    return comment + approval_note(version, state.get("approved_version"))


async def _wait_until_shared(
    client: AsyncWebClient, file_id: str, channel_id: str, session_id: UUID
) -> None:
    """So the open questions and [Approve] appear below the document, not above it."""
    for _ in range(SHARE_CHECKS):
        if is_shared_in((await client.files_info(file=file_id))["file"], channel_id):
            return
        await asyncio.sleep(SHARE_CHECK_SECONDS)
    logger.warning("session=%s file %s not shown yet; posting anyway", session_id, file_id)
