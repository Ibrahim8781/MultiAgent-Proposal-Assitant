import pytest

from app.agents.writer import assign_section_ids
from app.models import Answer, NamedFact, Quote, Route, SectionRef, StoredVersion
from app.slack.handlers import (
    HELP_REPLY,
    NO_TRANSCRIPT_REPLY,
    Reply,
    answer_message,
    approval_note,
    approval_reply,
    buttons_replaced,
    classify_message,
    delivery_comment,
    escape_slack,
    intake_summary,
    is_shared_in,
    open_questions_text,
    progress_message,
    proposal_filename,
    regenerate_blocks,
    request_text,
    review_blocks,
    revision_comment,
    route_reply,
    update_message,
    upload_receipt,
)
from tests.proposal_fixtures import chunk, make_proposal, research_result, section
from tests.test_intake import fact, make_profile

HUMAN = {"channel": "C1", "user": "U1"}
BOT = "UBOT"


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        # Text is answered only when it is meant for the bot.
        ({**HUMAN, "text": "<@UBOT> what about the deadline?"}, "text"),
        ({**HUMAN, "channel_type": "im", "text": "hello"}, "text"),
        ({**HUMAN, "text": "the timeline one", "thread_ts": "1.0", "parent_user_id": BOT}, "text"),
        ({**HUMAN, "text": "hello team"}, "ignore"),
        ({**HUMAN, "text": "reply", "thread_ts": "1.0", "parent_user_id": "U2"}, "ignore"),
        ({**HUMAN, "text": "<@U2> can you check this?"}, "ignore"),
        ({**HUMAN, "text": "<@UBOT>"}, "ignore"),  # a bare mention asks nothing
        # Uploads in the channel are always read.
        ({**HUMAN, "subtype": "file_share", "files": [{"id": "F1"}], "text": ""}, "file"),
        # Bots, including our own DOCX uploads, never trigger work.
        ({**HUMAN, "bot_id": "B1", "subtype": "file_share", "files": [{"id": "F1"}]}, "ignore"),
        ({"channel": "C1", "subtype": "bot_message", "text": "hi"}, "ignore"),
        # Not requests.
        ({**HUMAN, "subtype": "message_changed", "text": "edited"}, "ignore"),
        ({**HUMAN, "subtype": "channel_join", "text": "joined"}, "ignore"),
        ({**HUMAN, "text": "   "}, "ignore"),
        ({**HUMAN, "subtype": "file_share", "files": []}, "ignore"),
        ({"user": "U1", "text": "no channel"}, "ignore"),
    ],
)
def test_classify_message(event, expected):
    assert classify_message(event, BOT) == expected


def test_without_a_bot_id_only_direct_messages_are_answered():
    assert classify_message({**HUMAN, "text": "<@UBOT> hi"}, None) == "ignore"
    assert classify_message({**HUMAN, "channel_type": "im", "text": "hi"}, None) == "text"


def test_request_text_drops_the_mention():
    event = {"text": "<@UBOT>  make the timeline\nmore detailed <@U2>"}
    assert request_text(event, BOT) == "make the timeline more detailed <@U2>"


async def test_reply_posts_in_the_users_thread():
    posted = []

    async def fake_say(**kwargs):
        posted.append(kwargs)

    await Reply(fake_say, "C1", "1.0")("hi")
    await Reply(fake_say, "C1")("there")
    assert [p["thread_ts"] for p in posted] == ["1.0", None]


def test_route_replies():
    sections = [SectionRef(id="timeline", title="Timeline <draft>")]
    assert route_reply(Route(kind="no_transcript"), []) == NO_TRANSCRIPT_REPLY
    assert route_reply(Route(kind="other"), sections) == HELP_REPLY
    clarify = route_reply(Route(kind="clarify"), sections)
    assert clarify.startswith("Which section") and "*Timeline &lt;draft&gt;*" in clarify


def test_upload_receipt_with_company():
    receipt = upload_receipt("client_transcript.txt", "Brightline Retail Group", 1038)
    assert receipt == "Got the Brightline Retail Group transcript (1,038 words)."


def test_upload_receipt_falls_back_to_filename():
    assert upload_receipt("call.txt", None, 12) == "Got transcript `call.txt` (12 words)."


def test_upload_receipt_singular_word():
    assert upload_receipt("call.txt", None, 1) == "Got transcript `call.txt` (1 word)."


def test_escape_slack_neutralises_mentions():
    assert escape_slack("<!channel> & co") == "&lt;!channel&gt; &amp; co"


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


def test_is_shared_in_public_or_private_channel():
    assert is_shared_in({"shares": {"public": {"C1": [{"ts": "1"}]}}}, "C1")
    assert is_shared_in({"shares": {"private": {"D1": [{"ts": "1"}]}}}, "D1")
    assert not is_shared_in({"shares": {"public": {"C2": []}}}, "C1")
    assert not is_shared_in({}, "C1")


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
