"""Unit tests for the pure chunking functions, plus checks on the real seed proposals."""

import uuid

import pytest

from app.config import settings
from app.models import ProposalMetadata
from app.rag import chunking, ingest

META = ProposalMetadata(client="Acme", industry="retail")

PROPOSAL = """PROPOSAL — INVENTORY SYSTEM
Prepared for: Acme
Date: May 2026

---

EXECUTIVE SUMMARY

Acme has three warehouses that cannot see each other's stock.

---

TIMELINE AND COST

Week 1-2: Discovery
Total cost: $48,500

---

FUN FACTS

Something unusual.
"""


def test_split_sections_drops_header_and_separators():
    sections = chunking.split_sections(PROPOSAL)
    assert [heading for heading, _ in sections] == [
        "EXECUTIVE SUMMARY",
        "TIMELINE AND COST",
        "FUN FACTS",
    ]
    assert sections[1][1] == "Week 1-2: Discovery\nTotal cost: $48,500"


def test_combined_heading_gets_both_labels_and_unknown_gets_other():
    chunks = chunking.chunk_proposal("p.txt", PROPOSAL, META)
    labels = {chunk.heading: chunk.section_types for chunk in chunks}
    assert labels["TIMELINE AND COST"] == ["timeline", "budget"]
    assert labels["FUN FACTS"] == ["other"]
    assert labels["EXECUTIVE SUMMARY"] == ["executive_summary"]


def test_proposal_chunk_carries_heading_text_and_metadata():
    chunk = chunking.chunk_proposal("p.txt", PROPOSAL, META)[0]
    assert chunk.text.startswith("EXECUTIVE SUMMARY\n\nAcme has three warehouses")
    assert (chunk.source, chunk.client, chunk.industry) == ("proposal", "Acme", "retail")


def test_ids_are_stable_and_edits_change_only_the_fingerprint():
    first = chunking.chunk_proposal("p.txt", PROPOSAL, META)
    again = chunking.chunk_proposal("p.txt", PROPOSAL, META)
    edited = chunking.chunk_proposal("p.txt", PROPOSAL.replace("$48,500", "$50,000"), META)
    assert [c.id for c in first] == [c.id for c in again] == [c.id for c in edited]
    assert [c.content_hash for c in first] == [c.content_hash for c in again]
    assert first[1].content_hash != edited[1].content_hash
    assert first[0].content_hash == edited[0].content_hash


def test_metadata_change_changes_the_fingerprint():
    retail = chunking.chunk_proposal("p.txt", PROPOSAL, META)[0]
    fintech = chunking.chunk_proposal(
        "p.txt", PROPOSAL, ProposalMetadata(client="Acme", industry="fintech")
    )[0]
    assert retail.content_hash != fintech.content_hash


def test_repeated_heading_gets_its_own_id():
    text = "BUDGET\n\nPhase one.\n\nBUDGET\n\nPhase two.\n"
    chunks = chunking.chunk_proposal("p.txt", text, META)
    assert len({chunk.id for chunk in chunks}) == 2


def test_split_turns_uses_blank_lines_and_keeps_header_first():
    text = "CALL\nCompany: Acme\n\n---\n\nSarah: Hi.\n\nMarcus: Hello,\nsecond line.\n"
    assert chunking.split_turns(text) == [
        "CALL\nCompany: Acme",
        "Sarah: Hi.",
        "Marcus: Hello,\nsecond line.",
    ]


def test_split_turns_without_blank_lines_is_one_turn_per_line():
    assert chunking.split_turns("Sarah: Hi.\r\nMarcus: Hello.\r\n") == [
        "Sarah: Hi.",
        "Marcus: Hello.",
    ]


def test_split_turns_breaks_up_a_long_block_after_a_header():
    """Found in review: one blank line after the header made the rest a single huge turn."""
    call = [f"Speaker: turn {n} " + "word " * 20 for n in range(30)]
    turns = chunking.split_turns("Company: Acme\n\n" + "\n".join(call))
    assert len(turns) == 31 and turns[0] == "Company: Acme"


def test_window_turns_overlaps_by_one_and_covers_the_end():
    turns = [str(n) for n in range(10)]
    assert chunking.window_turns(turns, 5, 1) == [
        ["0", "1", "2", "3", "4"],
        ["4", "5", "6", "7", "8"],
        ["8", "9"],
    ]


def test_window_turns_short_transcript_is_one_window():
    assert chunking.window_turns(["a", "b"], 5, 1) == [["a", "b"]]


def test_window_turns_rejects_overlap_not_smaller_than_size():
    with pytest.raises(ValueError):
        chunking.window_turns(["a"], 2, 2)


def test_transcript_chunks_are_per_transcript_and_session():
    session_id, transcript_a, transcript_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    text = "\n\n".join(f"Speaker: turn {n}" for n in range(7))
    chunks_a = chunking.chunk_transcript(session_id, transcript_a, text)
    chunks_b = chunking.chunk_transcript(session_id, transcript_b, text)
    assert len(chunks_a) == 2
    assert all(c.session_id == session_id and c.source == "transcript" for c in chunks_a)
    assert not {c.id for c in chunks_a} & {c.id for c in chunks_b}


# --- The real seed data -------------------------------------------------------------------


def test_every_seed_proposal_has_metadata_and_the_core_sections():
    metadata = ingest.load_metadata(settings.proposals_dir)
    files = sorted(path.name for path in settings.proposals_dir.glob("*.txt"))
    assert files == sorted(metadata)
    for chunks in (
        [c for c in ingest.chunk_proposal_files(settings.proposals_dir) if c.client == m.client]
        for m in metadata.values()
    ):
        labels = {label for chunk in chunks for label in chunk.section_types}
        assert {"executive_summary", "solution", "timeline", "budget"} <= labels


def test_load_metadata_rejects_an_industry_outside_the_fixed_list(tmp_path):
    (tmp_path / "metadata.json").write_text(
        '{"p.txt": {"client": "Acme", "industry": "Retail & E-commerce"}}', encoding="utf-8"
    )
    with pytest.raises(ValueError):
        ingest.load_metadata(tmp_path)
