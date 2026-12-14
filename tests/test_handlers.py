import pytest

from app.slack.handlers import classify_message, upload_receipt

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
