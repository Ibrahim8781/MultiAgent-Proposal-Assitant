import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document

from app.slack import files
from app.slack.files import (
    UploadRejected,
    check_upload,
    count_words,
    extract_text,
    find_company_name,
)

SAMPLE_TRANSCRIPT = Path(__file__).parents[1] / "data" / "sample" / "client_transcript.txt"
MAX_BYTES = 1_000_000


def docx_bytes(*paragraphs: str) -> bytes:
    document = Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize("filename", ["call.txt", "call.md", "CALL.DOCX"])
def test_check_upload_accepts_supported_types(filename):
    check_upload(filename, 5_000, MAX_BYTES)


@pytest.mark.parametrize(
    ("filename", "size", "message"),
    [
        ("call.pdf", 5_000, ".txt, .md or .docx"),
        ("call", 5_000, ".txt, .md or .docx"),
        ("call.txt", 0, "empty"),
        ("call.txt", MAX_BYTES + 1, "limit"),
    ],
)
def test_check_upload_rejects(filename, size, message):
    with pytest.raises(UploadRejected, match=message):
        check_upload(filename, size, MAX_BYTES)


def test_extract_text_plain_strips_bom():
    assert extract_text("call.txt", "﻿Marcus: hello".encode()) == "Marcus: hello"


def test_extract_text_rejects_non_utf8():
    with pytest.raises(UploadRejected, match="UTF-8"):
        extract_text("call.txt", b"\xff\xfe\x00bad")


def test_extract_text_rejects_whitespace_only():
    with pytest.raises(UploadRejected, match="no text"):
        extract_text("call.md", b"  \n\t ")


def test_extract_text_reads_docx_paragraphs():
    content = docx_bytes("Company: Acme", "Jenny: we need inventory visibility")
    assert (
        extract_text("call.docx", content) == "Company: Acme\nJenny: we need inventory visibility"
    )


def test_extract_text_rejects_corrupt_docx():
    with pytest.raises(UploadRejected, match="valid Word document"):
        extract_text("call.docx", b"not a zip file")


def test_sample_transcript_word_count_and_company():
    text = extract_text("client_transcript.txt", SAMPLE_TRANSCRIPT.read_bytes())
    assert count_words(text) == 1038
    assert find_company_name(text) == "Brightline Retail Group"


def test_find_company_name_absent():
    assert find_company_name("Sarah: hi\nMarcus: hello") is None


def test_find_company_name_ignores_dialogue_after_header():
    lines = ["Sarah: hi"] * 20 + ["Company: Not A Header Inc"]
    assert find_company_name("\n".join(lines)) is None


def test_extract_text_normalises_windows_line_endings():
    assert extract_text("call.txt", b"Sarah: Hi.\r\nMarcus: Hello.\rJenny: Hey.") == (
        "Sarah: Hi.\nMarcus: Hello.\nJenny: Hey."
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://attacker.example/files/call.txt",
        "http://files.slack.com/files-pri/T1-F1/download/call.txt",
        "https://files.slack.com.attacker.example/call.txt",
        "https://user@attacker.example/?files.slack.com",
    ],
)
async def test_download_refuses_links_outside_slack_before_sending_the_token(monkeypatch, url):
    def no_network(*args, **kwargs):
        raise AssertionError("the token must not be sent anywhere")

    monkeypatch.setattr(files.aiohttp, "ClientSession", no_network)
    with pytest.raises(UploadRejected, match="doesn't point to Slack"):
        await files.download_file(url, "xoxb-secret", MAX_BYTES)


def test_extract_text_refuses_a_docx_that_unpacks_too_large():
    # 25 MB of zeros squeezes to a few KB: the shape of a zip bomb.
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"\0" * 25_000_000)
    content = buffer.getvalue()
    assert len(content) < 100_000
    with pytest.raises(UploadRejected, match="far too big"):
        extract_text("call.docx", content)
