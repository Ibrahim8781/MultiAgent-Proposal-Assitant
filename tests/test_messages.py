"""What the bot says in Slack: reply texts, Block Kit, and escaping of outside text."""

import pytest

from app.agents.writer import assign_section_ids
from app.models import Answer, NamedFact, Quote, Route, SectionRef, StoredVersion
from app.slack.messages import (
    HELP_REPLY,
    NO_TRANSCRIPT_REPLY,
    answer_message,
    approval_note,
    approval_reply,
    approved_note,
    buttons_replaced,
    delivery_comment,
    different_company_reply,
    duplicate_reply,
    escape,
    intake_summary,
    open_questions_text,
    progress_message,
    proposal_filename,
    regenerate_blocks,
    regenerating_note,
    rejection_reply,
    review_blocks,
    revision_comment,
    route_reply,
    update_message,
    upload_receipt,
)
from tests.proposal_fixtures import chunk, make_proposal, research_result, section
from tests.test_intake import fact, make_profile


def test_route_replies():
    sections = [SectionRef(id="timeline", title="Timeline <draft>")]
    assert route_reply(Route(kind="no_transcript"), []) == NO_TRANSCRIPT_REPLY
    assert route_reply(Route(kind="other"), sections) == HELP_REPLY
    clarify = route_reply(Route(kind="clarify"), sections)
    assert clarify.startswith("Which section") and "*Timeline &lt;draft&gt;*" in clarify
    assert clarify.endswith(
        "I can change existing sections; adding or removing a section isn't supported yet."
    )


def test_upload_receipt_with_company():
    receipt = upload_receipt("client_transcript.txt", "Brightline Retail Group", 1038)
    assert receipt == "Got the Brightline Retail Group transcript (1,038 words)."


def test_upload_receipt_falls_back_to_filename():
    assert upload_receipt("call.txt", None, 12) == "Got transcript `call.txt` (12 words)."


def test_upload_receipt_singular_word():
    assert upload_receipt("call.txt", None, 1) == "Got transcript `call.txt` (1 word)."


def test_escape_neutralises_mentions():
    assert escape("<!channel> & co") == "&lt;!channel&gt; &amp; co"


def profile_with_open_questions():
    return make_profile(
        company=fact(value="<!channel> Corp", quotes=[Quote(speaker="-", text="x")]),
        budget=fact(
            "conflicting", "$50k (Marcus) vs $120k (Jenny)", [Quote(speaker="J", text="x")]
        ),
        integrations=[
            NamedFact(
                name="Shipping software",
                value=None,
                status="missing",
                quotes=[],
                note="Not chosen yet.",
            )
        ],
    )


def test_intake_summary_counts_and_escapes_client_text():
    assert intake_summary(profile_with_open_questions()).splitlines() == [
        "*Client facts for &lt;!channel&gt; Corp*: 4 confirmed, 2 to check.",
        "Industry: retail, distribution",
    ]


def test_open_questions_text_lists_each_question():
    assert open_questions_text(profile_with_open_questions()).splitlines()[1:] == [
        "• Conflicting: *Budget*: $50k (Marcus) vs $120k (Jenny)",
        "• Missing: *Shipping software*: Not chosen yet.",
    ]


def test_open_questions_text_when_none():
    assert open_questions_text(make_profile()).startswith("No open questions")


def test_progress_messages_for_intake_and_research_only():
    research = research_result(chunk(client="A"), chunk(client="B"), chunk(source="transcript"))
    research.searches = []
    new = {"route": Route(kind="new_proposal"), "profile": make_profile()}
    assert "Searching past proposals" in progress_message("intake", new)
    update = {"route": Route(kind="transcript_update"), "profile": make_profile()}
    assert progress_message("intake", update) is None  # the summary comes at the end
    assert progress_message("research", new | {"research": research}) == (
        "Ran 0 searches: 2 relevant sections from 2 past proposals, 1 parts of the call.\n"
        "Writing the proposal…"
    )
    assert progress_message("render", new) is None
    assert "Reading the call" in progress_message("router", {"route": Route(kind="new_proposal")})
    assert progress_message("router", {"route": Route(kind="question")}) == "Searching the call…"
    assert progress_message("router", {"route": Route(kind="other")}) is None


def test_proposal_filename_is_safe():
    assert (
        proposal_filename("Brightline Retail Group", 1)
        == "Brightline_Retail_Group_Proposal_v1.docx"
    )
    assert proposal_filename("A/B & Co.", 2) == "A_B_Co_Proposal_v2.docx"
    assert proposal_filename("!!!", 1) == "Client_Proposal_v1.docx"


def test_delivery_comment_names_the_source_proposals():
    research = research_result(chunk(client="Northgate"), chunk(client="<Cornerstone>"))
    comment = delivery_comment(make_proposal(), 1, research)
    assert comment == (
        "Draft v1 of the proposal for Brightline Retail Group.\n"
        "Based on: Northgate, &lt;Cornerstone&gt;."
    )


def test_review_blocks_have_questions_and_approve_button():
    blocks = review_blocks(profile_with_open_questions(), 2)
    assert "Shipping software" in blocks[0]["text"]["text"]
    button = blocks[1]["elements"][0]
    assert button["action_id"] == "approve_proposal" and button["value"] == "2"


def test_revision_comment_names_changed_and_related_sections():
    proposal = make_proposal(
        *assign_section_ids(
            [section("Timeline <v2>", "timeline"), section("Next Steps", "next_steps")]
        )
    )
    assert revision_comment(proposal, 3, 2, ["timeline-v2"], ["next-steps"]) == (
        "Draft v3 of the proposal for Brightline Retail Group. Changed: *Timeline &lt;v2&gt;*. "
        "Every other section is as in v2.\nYou may also want to update: *Next Steps*."
    )
    assert "also want" not in revision_comment(proposal, 3, 2, ["timeline-v2"], [])


def test_progress_message_for_a_change_request_names_the_sections():
    output = {
        "route": Route(kind="change_request", section_ids=["timeline"]),
        "sections": [SectionRef(id="timeline", title="Timeline & Phases")],
    }
    assert progress_message("router", output) == "Revising *Timeline &amp; Phases*…"


def stored(version: int, status: str = "draft") -> StoredVersion:
    return StoredVersion(version=version, status=status, proposal=make_proposal(), chunk_ids=[])


@pytest.mark.parametrize(
    ("clicked", "approved", "latest", "expected"),
    [
        (2, True, None, "Draft v2 approved. Any later change will create a new draft."),
        (1, False, stored(2), "v1 is outdated; the latest draft is v2. Approve that one."),
        # Seen live: the latest version was already approved, so "approve that one" was wrong.
        (
            2,
            False,
            stored(3, "approved"),
            "v2 is outdated; the latest version, v3, is already approved.",
        ),
        (2, False, stored(2, "approved"), "v2 is already approved."),
        (3, False, stored(2), "I can't find v3 of the proposal."),
        (1, False, None, "I can't find v1 of the proposal."),
    ],
)
def test_approval_reply(clicked, approved, latest, expected):
    assert approval_reply(clicked, approved, latest) == expected


def test_buttons_replaced_by_a_note():
    message = {"blocks": review_blocks(make_profile(), 2)}
    blocks = buttons_replaced(message, "v2 approved")
    assert [b["type"] for b in blocks] == ["section", "context"]
    assert blocks[1]["elements"][0]["text"] == "v2 approved"


def test_approval_note_only_when_an_earlier_version_is_approved():
    assert approval_note(3, None) == ""
    assert approval_note(3, 2) == (
        "\nv3 is a new draft; v2 stays the approved version until you approve v3."
    )


def test_answer_message_quotes_each_verified_quote_escaped():
    answer = Answer(
        text="Marcus wants Q3 <soon>.",
        quotes=[Quote(speaker="Marcus", text="We need this live by Q3 & no later")],
    )
    assert answer_message(answer) == (
        "Marcus wants Q3 &lt;soon&gt;.\n> “We need this live by Q3 &amp; no later” (Marcus)"
    )


def test_update_message_lists_changes_and_offers_regenerate():
    before = make_profile(budget=fact("conflicting", "$50k vs $120k"))
    after = make_profile(budget=fact("present", "<$120k>", [Quote(speaker="J", text="x")]))
    text = update_message(before, after, 2)
    assert text.splitlines() == [
        "*Client facts updated from all transcripts.* Draft v2 is unchanged.",
        "What changed:",
        "• Budget: conflicting → present: &lt;$120k&gt;",
        "Open questions: 0 (was 1). Regenerate the proposal to use the new information.",
    ]
    assert "No change in the client facts." in update_message(after, after, 2)
    blocks = regenerate_blocks(text)
    assert blocks[1]["elements"][0]["action_id"] == "regenerate_proposal"


PING = "<!channel>"


def injected_profile():
    """The free-text fields of a profile carry a Slack ping (industries are a fixed list)."""
    return make_profile(
        company=fact(value=f"{PING} Corp", quotes=[Quote(speaker="-", text="x")]),
        budget=fact("conflicting", f"{PING} $50k vs $120k", [Quote(speaker="J", text="x")]),
    )


def injected_proposal():
    titled = [section(f"Timeline {PING}", "timeline"), section(f"Budget {PING}", "budget")]
    return make_proposal(*assign_section_ids(titled), client=f"{PING} Corp")


@pytest.mark.parametrize(
    "build",
    [
        lambda: upload_receipt("call.txt", f"{PING} Corp", 10),
        lambda: upload_receipt(f"{PING}.txt", None, 10),
        lambda: duplicate_reply(f"{PING}.txt"),
        lambda: different_company_reply(f"{PING} Logistics", make_profile()),
        lambda: different_company_reply(
            "Northstar", make_profile(company=fact(value=PING, quotes=[]))
        ),
        lambda: rejection_reply(ValueError(f"I can't read `{PING}.exe`.")),
        lambda: intake_summary(injected_profile()),
        lambda: open_questions_text(injected_profile()),
        lambda: update_message(make_profile(), injected_profile(), 2),
        lambda: route_reply(Route(kind="clarify"), [SectionRef(id="t", title=PING)]),
        lambda: answer_message(Answer(text=PING, quotes=[Quote(speaker=PING, text=PING)])),
        lambda: delivery_comment(
            injected_proposal(), 1, research_result(chunk(f"{PING} Ltd", "Budget"))
        ),
        lambda: revision_comment(
            injected_proposal(),
            2,
            1,
            [injected_proposal().sections[0].id],
            [injected_proposal().sections[1].id],
        ),
    ],
)
def test_outside_text_is_escaped_in_every_message(build):
    """A transcript, filename or AI answer containing <!channel> must not ping the channel."""
    text = build()
    assert PING not in text
    assert "&lt;!channel&gt;" in text


def test_own_mentions_are_not_escaped():
    assert approved_note(3, "U123") == ":white_check_mark: v3 approved by <@U123>"
    assert regenerating_note("U123") == "Regenerating, requested by <@U123>…"


def test_different_company_reply_names_both_companies():
    assert different_company_reply("Northstar Logistics", make_profile()) == (
        "This looks like a call with Northstar Logistics, but this channel is for Brightline. "
        "Please use a new channel for a new client."
    )


def test_no_intake_summary_when_the_call_is_with_another_company():
    state = {"route": Route(kind="new_proposal"), "different_company": "Northstar"}
    assert progress_message("intake", state) is None
