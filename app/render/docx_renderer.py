"""Pure function: Proposal (JSON sections) -> DOCX bytes with python-docx. No LLM, no I/O.

Anything the Writer marked `[TBC: ...]` is shown as a yellow-highlighted "To be confirmed: ...",
so a reader cannot miss what still has to be checked with the client.
"""

import re
from io import BytesIO

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_BREAK, WD_COLOR_INDEX
from docx.text.paragraph import Paragraph

from app.models import Block, Proposal

# "[TBC: detail]", and the bare "[TBC]" the Writer sometimes writes.
TBC_SPLIT = re.compile(r"(\[TBC(?::[^\]]*)?\])")
TBC_LABEL = "To be confirmed"


def render_proposal(proposal: Proposal, version: int) -> bytes:
    document = Document()
    _add_cover(document, proposal, version)
    for section in proposal.sections:
        document.add_heading(section.title, level=1)
        for block in section.blocks:
            _add_block(document, block)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _add_cover(document: DocumentObject, proposal: Proposal, version: int) -> None:
    document.add_heading(proposal.title, level=0)
    for label, value in (
        ("Prepared for", proposal.client),
        ("Prepared by", proposal.prepared_by),
        ("Date", proposal.prepared_on.strftime("%d %B %Y")),
        ("Status", f"Draft, version {version}"),
    ):
        paragraph = document.add_paragraph()
        paragraph.add_run(f"{label}: ").bold = True
        paragraph.add_run(value)
    document.paragraphs[-1].add_run().add_break(WD_BREAK.PAGE)


def _add_block(document: DocumentObject, block: Block) -> None:
    if block.kind == "paragraph":
        add_marked_text(document.add_paragraph(), block.text or "")
    elif block.kind == "bullets":
        for item in block.items:
            add_marked_text(document.add_paragraph(style="List Bullet"), item)
    else:
        _add_table(document, block.rows)


def _add_table(document: DocumentObject, rows: list[list[str]]) -> None:
    columns = max(len(row) for row in rows)
    table = document.add_table(rows=len(rows), cols=columns)
    table.style = "Table Grid"
    for row_index, row in enumerate(rows):
        # Pad short rows: an LLM table can be ragged, and python-docx needs a full grid.
        for column_index, value in enumerate(row + [""] * (columns - len(row))):
            paragraph = table.cell(row_index, column_index).paragraphs[0]
            add_marked_text(paragraph, value, bold=row_index == 0)
    document.add_paragraph()  # space after the table


def add_marked_text(paragraph: Paragraph, text: str, bold: bool = False) -> None:
    """Add text to a paragraph, turning each [TBC: ...] into a highlighted run."""
    for piece in TBC_SPLIT.split(text):
        if not piece:
            continue
        if TBC_SPLIT.fullmatch(piece):
            detail = piece[len("[TBC") : -1].lstrip(":").strip()
            run = paragraph.add_run(f"{TBC_LABEL}: {detail}" if detail else TBC_LABEL)
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
            run.bold = True
        else:
            run = paragraph.add_run(piece)
            run.bold = bold or None
