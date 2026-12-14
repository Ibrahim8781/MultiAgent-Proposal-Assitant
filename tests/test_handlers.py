import pytest

from app.models import NamedFact, Quote
from app.slack.handlers import classify_message, escape_slack, intake_summary, upload_receipt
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


def test_intake_summary_lists_open_questions_and_escapes_client_text():
    profile = make_profile(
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
    summary = intake_summary(profile)
    assert summary.splitlines() == [
        "*Client facts for &lt;!channel&gt; Corp*: 4 confirmed, 2 to check.",
        "Industry: retail, distribution",
        "• Conflicting: *Budget*: $50k (Marcus) vs $120k (Jenny)",
        "• Missing: *Shipping software*: Not chosen yet.",
    ]
