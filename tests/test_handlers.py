"""Slack event handling: which messages the bot answers, and where it replies."""

import asyncio

import pytest

from app.slack.handlers import (
    Reply,
    classify_message,
    is_shared_in,
    one_at_a_time,
    request_text,
)
from app.slack.messages import BUSY_REPLY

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


def test_is_shared_in_public_or_private_channel():
    assert is_shared_in({"shares": {"public": {"C1": [{"ts": "1"}]}}}, "C1")
    assert is_shared_in({"shares": {"private": {"D1": [{"ts": "1"}]}}}, "D1")
    assert not is_shared_in({"shares": {"public": {"C2": []}}}, "C1")
    assert not is_shared_in({}, "C1")


async def test_a_second_request_in_the_channel_waits_and_is_told_so():
    lock, posted, order = asyncio.Lock(), [], []

    async def fake_say(text, blocks=None, thread_ts=None):
        posted.append(text)

    reply = Reply(fake_say, "C1")

    async def request(name: str, pause: float) -> None:
        async with one_at_a_time(lock, reply):
            order.append(f"{name} start")
            await asyncio.sleep(pause)
            order.append(f"{name} end")

    first = asyncio.create_task(request("first", 0.05))
    await asyncio.sleep(0.01)
    await request("second", 0)
    await first
    assert order == ["first start", "first end", "second start", "second end"]
    assert posted == [BUSY_REPLY]
