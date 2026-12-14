import pytest

from app.models import NamedFact, Quote
from app.slack.handlers import (
    classify_message,
    delivery_comment,
    escape_slack,
    intake_summary,
    is_shared_in,
    open_questions_text,
    progress_message,
    proposal_filename,
    review_blocks,
    upload_receipt,
)
from tests.proposal_fixtures import chunk, make_proposal, research_result
from tests.test_intake import fact, make_profile

HUMAN = {"channel": "C1", "user": "U1"}


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({**HUMAN, "text": "hello"}, "text"),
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
    assert classify_message(event) == expected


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
    assert "Searching past proposals" in progress_message("intake", {"profile": make_profile()})
    assert progress_message("research", {"research": research}) == (
        "Ran 0 searches: 2 relevant sections from 2 past proposals, 1 parts of the call.\n"
        "Writing the proposal…"
    )
    assert progress_message("render", {"docx": b""}) is None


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
