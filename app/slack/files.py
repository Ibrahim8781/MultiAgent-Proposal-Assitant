"""Slack file uploads: download with the bot token, then pure checks and text extraction.
The pure functions raise UploadRejected with a message that is safe to show the user.
"""

import logging
import re
import zipfile
from io import BytesIO
from pathlib import PurePath
from urllib.parse import urlsplit

import aiohttp
from docx import Document
from docx.opc.exceptions import PackageNotFoundError

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = (".txt", ".md", ".docx")
# Only the header block is searched, so a speaker saying "Company: ..." mid-call is not picked up.
HEADER_LINES = 15
COMPANY_LINE = re.compile(r"^\s*company\s*:\s*(?P<name>\S.*?)\s*$", re.IGNORECASE)
# The bot token only ever goes to Slack's own file host. (aiohttp drops it on a redirect elsewhere.)
SLACK_FILE_HOST = "files.slack.com"
# A .docx is a zip file: a few KB can unpack to gigabytes. A real transcript is far below this.
MAX_DOCX_UNZIPPED_BYTES = 20_000_000


class UploadRejected(Exception):
    """The upload cannot be used as a transcript. str(error) is shown to the user."""


def is_supported(filename: str) -> bool:
    return PurePath(filename).suffix.lower() in ALLOWED_EXTENSIONS


def check_upload(filename: str, size_bytes: int, max_bytes: int) -> None:
    if not is_supported(filename):
        raise UploadRejected(
            f"I can't read `{filename}`. Please upload the transcript as .txt, .md or .docx."
        )
    if size_bytes == 0:
        raise UploadRejected(f"`{filename}` is empty.")
    if size_bytes > max_bytes:
        raise UploadRejected(
            f"`{filename}` is {size_bytes / 1_000_000:.1f} MB; the limit is "
            f"{max_bytes / 1_000_000:.1f} MB. Is this really a call transcript?"
        )


def extract_text(filename: str, content: bytes) -> str:
    if PurePath(filename).suffix.lower() == ".docx":
        text = _docx_text(filename, content)
    else:
        text = _plain_text(filename, content)
    if not text.strip():
        raise UploadRejected(f"`{filename}` has no text in it.")
    # Windows files end lines with \r\n (old Mac files with \r); store plain \n only.
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _plain_text(filename: str, content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")  # -sig strips the BOM Windows editors add
    except UnicodeDecodeError as error:
        raise UploadRejected(
            f"`{filename}` is not UTF-8 text. Please re-save it as UTF-8."
        ) from error


def _docx_text(filename: str, content: bytes) -> str:
    try:
        _check_unzipped_size(filename, content)
        document = Document(BytesIO(content))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as error:
        raise UploadRejected(f"`{filename}` is not a valid Word document.") from error
    return "\n".join(paragraph.text for paragraph in document.paragraphs)


def _check_unzipped_size(filename: str, content: bytes) -> None:
    """Refuse a .docx that would unpack too large. The sizes come from the zip's own index;
    Python's zipfile never unpacks more than the size it lists, so a false index can't get past."""
    with zipfile.ZipFile(BytesIO(content)) as archive:
        unzipped = sum(entry.file_size for entry in archive.infolist())
    if unzipped > MAX_DOCX_UNZIPPED_BYTES:
        raise UploadRejected(
            f"`{filename}` unpacks to {unzipped / 1_000_000:.0f} MB, which is far too big for a "
            "call transcript."
        )


def count_words(text: str) -> int:
    return len(text.split())


def find_company_name(text: str) -> str | None:
    """Best-effort read of a 'Company:' header line, for the upload receipt only.
    The Intake agent extracts the real client profile."""
    for line in text.splitlines()[:HEADER_LINES]:
        match = COMPANY_LINE.match(line)
        if match:
            return match.group("name")
    return None


async def download_file(url: str, bot_token: str, max_bytes: int) -> bytes:
    """Download a private Slack file. Without a valid token Slack answers 200 with an HTML login
    page, so the content type is checked as well as the status."""
    link = urlsplit(url)
    if link.scheme != "https" or link.hostname != SLACK_FILE_HOST:
        raise UploadRejected("That file link doesn't point to Slack, so I won't download it.")
    headers = {"Authorization": f"Bearer {bot_token}"}
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        async with http.get(url, headers=headers) as response:
            response.raise_for_status()
            if response.content_type == "text/html":
                raise UploadRejected("I don't have access to that file (is `files:read` granted?).")
            blocks: list[bytes] = []
            received = 0
            async for block in response.content.iter_chunked(64 * 1024):
                received += len(block)
                if received > max_bytes:
                    raise UploadRejected("That file is larger than the upload limit.")
                blocks.append(block)
    return b"".join(blocks)
