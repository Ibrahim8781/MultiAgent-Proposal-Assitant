"""Everything the bot says in Slack: reply texts and Block Kit builders, in one place.

Escaping rule (Slack docs, "Formatting text"): `&`, `<` and `>` are control characters, so every
value that comes from outside (transcript text, filenames, AI output, what users typed) is
escaped where it is inserted, with `escape()`. Our own text is not: the docs say not to encode
the whole message, because that would also break the bot's own `<@user>` mentions. Escaping
stops a transcript line like `Company: <!channel>` pinging the whole channel or posting a link.
"""

from typing import Any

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

FAILURE_REPLY = "Sorry, something went wrong on my side while reading that. Please try again."
# Failure replies per request kind: (AI unavailable, anything else).
FAILURE_REPLIES: dict[RequestKind, tuple[str, str]] = {
    # A failed upload is not kept (handlers.process_upload), so uploading it again really works.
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
BUSY_REPLY = (
    "I'm still working on the previous request in this channel; I'll start yours right after."
)
APPROVE_FAILURE_REPLY = "Sorry, something went wrong on my side while approving. Please try again."
APPROVE_ACTION_ID = "approve_proposal"
REGENERATE_ACTION_ID = "regenerate_proposal"
# Slack's limit for one text block is 3,000 characters.
MAX_BLOCK_TEXT = 2_900
REASON_LABELS = {"conflicting": "Conflicting", "missing": "Missing", "unverified": "Unverified"}
ROUTE_PROGRESS = {
    "new_proposal": "Reading the call for client facts…",
    "transcript_update": "Reading all the calls again for client facts…",
    "regenerate": "Writing a new draft from the client facts. Searching past proposals…",
    "question": "Searching the call…",
}


def escape(text: str) -> str:
    """Slack's escaping for a value from outside (see the module docstring)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fit_block(text: str) -> str:
    return text if len(text) <= MAX_BLOCK_TEXT else text[:MAX_BLOCK_TEXT] + "…"


# --- Uploads ---


def upload_receipt(filename: str, company_name: str | None, word_count: int) -> str:
    words = f"{word_count:,} word{'' if word_count == 1 else 's'}"
    if company_name:
        return f"Got the {escape(company_name)} transcript ({words})."
    return f"Got transcript `{escape(filename)}` ({words})."


def duplicate_reply(filename: str) -> str:
    return f"I already have this transcript (`{escape(filename)}`), so I didn't add it again."


def rejection_reply(rejection: Exception) -> str:
    """An upload check's message (files.UploadRejected). Its wording stays next to the check that
    raises it; it is escaped here because it quotes the filename."""
    return escape(str(rejection))


# --- Progress while the graph runs ---


def intake_summary(profile: ClientProfile) -> str:
    """Progress line after Intake: how many facts are confirmed and how many to check."""
    questions = profile.open_questions()
    confirmed = sum(1 for _, fact in profile.facts() if fact.status == "present" and fact.quotes)
    company = profile.company.value if profile.company.status == "present" else "the client"
    text = f"*Client facts for {escape(company)}*: {confirmed} confirmed, "
    text += f"{len(questions)} to check."
    if profile.industries:
        text += f"\nIndustry: {escape(', '.join(profile.industries))}"
    return text


def research_summary(research: ResearchResult) -> str:
    sources = research.source_proposals()
    return (
        f"Ran {len(research.searches)} searches: {len(research.proposal_chunks)} relevant sections "
        f"from {len(sources)} past proposals, {len(research.transcript_chunks)} parts of the call."
    )


def progress_message(node: str, state: dict[str, Any]) -> str | None:
    """What to post when a graph step finishes, given the state so far (None: nothing to say)."""
    route = state["route"]
    if node == "router" and route.kind == "change_request":
        return f"Revising {section_titles(state['sections'], route.section_ids)}…"
    if node == "router":
        return ROUTE_PROGRESS.get(route.kind)
    if node == "intake" and "different_company" in state:
        return None
    if node == "intake" and route.kind == "new_proposal":
        return f"{intake_summary(state['profile'])}\nSearching past proposals…"
    if node == "research":
        return f"{research_summary(state['research'])}\nWriting the proposal…"
    return None


# --- Answers that end without a document ---


def route_reply(route: Route, sections: list[SectionRef]) -> str:
    """The answer for a route that ends without a document."""
    if route.kind == "no_transcript":
        return NO_TRANSCRIPT_REPLY
    if route.kind == "no_draft":
        return NO_DRAFT_REPLY
    if route.kind == "clarify":
        titles = ", ".join(f"*{escape(section.title)}*" for section in sections)
        return (
            f"Which section should I change? The draft has: {titles}. "
            "Reply to this message in a thread, naming the section. "
            # "Add a risks section" also lands here: say so, rather than seem not to understand.
            "I can change existing sections; adding or removing a section isn't supported yet."
        )
    return HELP_REPLY


def answer_message(answer: Answer) -> str:
    """The answer, then each verified quote as a Slack block quote."""
    lines = [escape(answer.text)]
    for quote in answer.quotes:
        lines.append(f"> “{escape(quote.text)}” ({escape(quote.speaker)})")
    return _fit_block("\n".join(lines))


def delivered_but_incomplete(version: int) -> str:
    """The DOCX was sent, then posting what follows it failed."""
    return (
        f"Draft v{version} is above and saved, but something went wrong after I sent it, so its "
        "open questions and [Approve] button may be missing."
    )


def different_company_reply(other: str, previous: ClientProfile) -> str:
    """A call with another client was uploaded here; it was not added."""
    return (
        f"This looks like a call with {escape(other)}, but this channel is for "
        f"{escape(previous.company.value or 'another client')}. "
        "Please use a new channel for a new client."
    )


def update_message(previous: ClientProfile | None, profile: ClientProfile, version: int) -> str:
    """After a transcript is added to a session with a draft: what changed, and the choice."""
    lines = [f"*Client facts updated from all transcripts.* Draft v{version} is unchanged."]
    changes = profile.changes_since(previous) if previous else []
    lines += ["What changed:", *(f"• {escape(change)}" for change in changes)] if changes else []
    lines += [] if changes else ["No change in the client facts."]
    count = f"Open questions: {len(profile.open_questions())}"
    if previous is not None:
        count += f" (was {len(previous.open_questions())})"
    lines.append(f"{count}. Regenerate the proposal to use the new information.")
    return _fit_block("\n".join(lines))


# --- Delivered documents ---


def proposal_filename(client: str, version: int) -> str:
    name = "_".join("".join(c if c.isalnum() else " " for c in client).split()) or "Client"
    return f"{name}_Proposal_v{version}.docx"


def document_comment(state: dict[str, Any]) -> str:
    """The message on an uploaded DOCX: a first draft or a revision, plus the approval note."""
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


def delivery_comment(proposal: Proposal, version: int, research: ResearchResult) -> str:
    """Names the past proposals the draft was based on (the RAG)."""
    text = f"Draft v{version} of the proposal for {escape(proposal.client)}."
    if sources := research.source_proposals():
        text += f"\nBased on: {escape(', '.join(sources))}."
    return text


def revision_comment(
    proposal: Proposal, version: int, previous: int, changed: list[str], check_also: list[str]
) -> str:
    """What changed, and what else may need a look."""
    sections = [SectionRef(id=s.id, title=s.title) for s in proposal.sections]
    text = (
        f"Draft v{version} of the proposal for {escape(proposal.client)}. "
        f"Changed: {section_titles(sections, changed)}. Every other section is as in v{previous}."
    )
    if check_also:
        text += f"\nYou may also want to update: {section_titles(sections, check_also)}."
    return text


def section_titles(sections: list[SectionRef], section_ids: list[str]) -> str:
    """'*Timeline*, *Investment*' for these IDs, in order. Escaped: titles are AI text."""
    by_id = {section.id: section.title for section in sections}
    return ", ".join(f"*{escape(by_id.get(i, i))}*" for i in section_ids)


def open_questions_text(profile: ClientProfile) -> str:
    """One line per open question, shown under the delivered proposal."""
    questions = profile.open_questions()
    if not questions:
        return "No open questions: every fact is confirmed by the call."
    lines = ["*To confirm with the client* (marked “To be confirmed” in the document):"]
    for question in questions:
        label = REASON_LABELS[question.reason]
        lines.append(f"• {label}: *{escape(question.topic)}*: {escape(question.detail)}")
    return _fit_block("\n".join(lines))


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


def regenerate_blocks(text: str) -> list[dict[str, Any]]:
    """`text` (already built by this module) plus a [Regenerate proposal] button."""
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


# --- Approval and buttons ---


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


def approved_note(version: int, user_id: str) -> str:
    # A Slack user ID is not free text; the <@…> form is Slack's own mention syntax.
    return f":white_check_mark: v{version} approved by <@{user_id}>"


def regenerating_note(user_id: str) -> str:
    return f"Regenerating, requested by <@{user_id}>…"


def buttons_replaced(message: dict[str, Any], note: str) -> list[dict[str, Any]]:
    """A message's blocks with its buttons replaced by a note, so they can't be clicked twice."""
    kept = [block for block in message.get("blocks", []) if block.get("type") != "actions"]
    return kept + [{"type": "context", "elements": [{"type": "mrkdwn", "text": note}]}]
