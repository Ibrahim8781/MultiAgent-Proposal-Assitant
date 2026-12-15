"""Pure functions: split proposals by section (with heading -> section_type mapping) and
transcripts by speaker-turn windows.
"""

import hashlib
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from app.models import Chunk, ProposalMetadata, SectionType

# A heading is a line of capitals only, e.g. "TIMELINE AND COST". The document title
# ("PROPOSAL — ...") is excluded because the em dash is not in the character set.
HEADING_PATTERN = re.compile(r"^[A-Z][A-Z &/-]{2,}$")

# Normalised headings -> section labels. A heading can carry two labels ("TIMELINE AND COST").
# Unknown headings get "other" and can still be found by meaning.
HEADING_TO_SECTION_TYPES: dict[str, tuple[SectionType, ...]] = {
    "EXECUTIVE SUMMARY": ("executive_summary",),
    "OVERVIEW": ("executive_summary",),
    "PROPOSED SOLUTION": ("solution",),
    "WHAT WE WILL BUILD": ("solution",),
    "DELIVERABLES": ("deliverables",),
    "TEAM AND DELIVERABLES": ("deliverables",),
    "INTEGRATIONS": ("integrations",),
    "TIMELINE": ("timeline",),
    "BUDGET": ("budget",),
    "TIMELINE AND COST": ("timeline", "budget"),
    "NEXT STEPS": ("next_steps",),
    "ASSUMPTIONS": ("assumptions",),
    "ASSUMPTIONS AND CONSTRAINTS": ("assumptions",),
    "IMPORTANT CONSTRAINT": ("assumptions",),
    "DATA PRIVACY AND COMPLIANCE": ("compliance",),
    "COMPLIANCE AND AUDIT": ("compliance",),
    "DATA CONSIDERATIONS": ("compliance",),
    "TECHNICAL APPROACH": ("technical_approach",),
    "KEY DESIGN DECISIONS": ("technical_approach",),
    "OFFLINE CAPABILITY": ("technical_approach",),
}

TURNS_PER_WINDOW = 5
TURN_OVERLAP = 1
# A longer block is several turns with no blank line between them, not one person speaking.
MAX_TURN_WORDS = 150


def section_types_for(heading: str) -> list[SectionType]:
    return list(HEADING_TO_SECTION_TYPES.get(heading, ("other",)))


def chunk_id(key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"proposal-assistant:{key}")


def fingerprint(chunk: Chunk) -> str:
    """SHA-256 of everything stored with the chunk (text and metadata). If it is unchanged, the
    stored embedding is still valid. Metadata is included so a fixed industry tag is saved too;
    re-embedding one section for that is cheap."""
    payload = chunk.model_dump_json(exclude={"content_hash"})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def with_fingerprint(chunk: Chunk) -> Chunk:
    return chunk.model_copy(update={"content_hash": fingerprint(chunk)})


def split_sections(text: str) -> list[tuple[str, str]]:
    """(heading, body) pairs. Text before the first heading (title, client, date) is the
    document header, not a section, and is dropped; "---" separator lines are dropped."""
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if HEADING_PATTERN.match(stripped):
            sections.append((stripped, []))
        elif sections and stripped != "---":
            sections[-1][1].append(line.rstrip())
    return [(heading, "\n".join(lines).strip()) for heading, lines in sections]


def chunk_proposal(filename: str, text: str, metadata: ProposalMetadata) -> list[Chunk]:
    """One chunk per section. A section is one complete idea, and the Writer works section by
    section, so what we search for matches what we write."""
    chunks = []
    seen: dict[str, int] = {}
    for heading, body in split_sections(text):
        if not body:
            continue
        seen[heading] = seen.get(heading, 0) + 1
        # A repeated heading in one file gets its own ID instead of overwriting the first.
        key = f"{filename}#{heading}#{seen[heading]}"
        chunk = Chunk(
            id=chunk_id(f"proposal:{key}"),
            source="proposal",
            text=f"{heading}\n\n{body}",
            content_hash="",
            heading=heading,
            section_types=section_types_for(heading),
            client=metadata.client,
            industry=metadata.industry,
        )
        chunks.append(with_fingerprint(chunk))
    return chunks


def split_turns(text: str) -> list[str]:
    """Speaker turns. Turns are blank-line-separated blocks; a file with no blank lines (some
    exports), or a very long block inside one, is read as one turn per line. The header block
    (company, participants) becomes the first turn, so the first window knows who is speaking."""
    blocks = [block.strip() for block in re.split(r"\n\s*\n", "\n".join(text.splitlines()))]
    turns = [block for block in blocks if block and block != "---"]
    if len(turns) == 1:
        return _lines(turns[0])
    result = []
    for turn in turns:
        result += _lines(turn) if len(turn.split()) > MAX_TURN_WORDS else [turn]
    return result


def _lines(block: str) -> list[str]:
    return [line.strip() for line in block.splitlines() if line.strip()]


def window_turns(turns: list[str], size: int, overlap: int) -> list[list[str]]:
    """Windows of `size` turns, each sharing `overlap` turns with the previous one, so a
    question and its answer always appear together in at least one window."""
    if size <= overlap:
        raise ValueError("window size must be larger than the overlap")
    step = size - overlap
    windows = []
    for start in range(0, len(turns), step):
        windows.append(turns[start : start + size])
        if start + size >= len(turns):
            break
    return windows


def chunk_transcript(session_id: UUID, transcript_id: UUID, text: str) -> list[Chunk]:
    windows = window_turns(split_turns(text), TURNS_PER_WINDOW, TURN_OVERLAP)
    chunks = []
    for index, window in enumerate(windows):
        chunk = Chunk(
            id=chunk_id(f"transcript:{transcript_id}#{index}"),
            source="transcript",
            text="\n\n".join(window),
            content_hash="",
            session_id=session_id,
        )
        chunks.append(with_fingerprint(chunk))
    return chunks
