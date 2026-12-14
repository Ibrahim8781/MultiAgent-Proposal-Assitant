"""The M4 pipeline end to end against the real LLMs and the dev database (no Slack).
Spends about one proposal's worth of tokens, so it is marked llm and skipped by default."""

import re
import time
import uuid
from io import BytesIO

import pytest
from docx import Document

from app.config import PROJECT_ROOT
from app.db import repo
from app.graph import build_graph
from app.models import REQUIRED_SECTION_TYPES
from app.rag import ingest

pytestmark = [pytest.mark.llm, pytest.mark.db]


async def test_sample_transcript_becomes_a_complete_docx(pool):
    text = (PROJECT_ROOT / "data" / "sample" / "client_transcript.txt").read_text(encoding="utf-8")
    channel_id = f"CTEST{uuid.uuid4().hex[:8]}"
    try:
        session_id = await repo.get_or_create_session(pool, channel_id)
        transcript_id = await repo.save_transcript(pool, session_id, "F1", "call.txt", text, 1038)
        await ingest.index_transcript(pool, session_id, transcript_id, text)

        started = time.monotonic()
        request = {"session_id": session_id, "kind": "upload", "text": ""}
        state = await build_graph(pool).ainvoke(request)
        print(f"\npipeline took {time.monotonic() - started:.0f} s")

        proposal, research = state["proposal"], state["research"]
        print("searches:", [(s.tool, s.query, s.hit_count) for s in research.searches])
        print("based on:", research.source_proposals())
        print("sections:", [(s.title, s.section_types) for s in proposal.sections])
        covered = {t for s in proposal.sections for t in s.section_types}
        assert set(REQUIRED_SECTION_TYPES) <= covered
        assert research.source_proposals()
        assert state["version"] == 1

        document = Document(BytesIO(state["docx"]))
        body = "\n".join(p.text for p in document.paragraphs)
        body += "\n".join(c.text for t in document.tables for r in t.rows for c in r.cells)
        tbc = re.findall(r"To be confirmed[^\n]*", body)
        print("to be confirmed:", tbc)
        assert tbc, "conflicting budget/timeline and missing shipping software must be marked"
        (PROJECT_ROOT / ".cache" / "m4_sample_proposal.docx").write_bytes(state["docx"])
    finally:
        async with pool.connection() as conn:
            await conn.execute("DELETE FROM sessions WHERE slack_channel_id = %s", (channel_id,))
