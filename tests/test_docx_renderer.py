"""Renderer: Proposal JSON -> DOCX bytes, re-opened with python-docx to check the content."""

from io import BytesIO

from docx import Document
from docx.enum.text import WD_COLOR_INDEX

from app.models import Block, ProposalSection
from app.render.docx_renderer import render_proposal
from tests.proposal_fixtures import make_proposal, paragraph


def render(*sections: ProposalSection):
    return Document(BytesIO(render_proposal(make_proposal(*sections), version=2)))


def test_cover_has_title_client_and_draft_version():
    document = render()
    text = "\n".join(p.text for p in document.paragraphs)
    assert document.paragraphs[0].text == "Proposal: Inventory Platform"
    assert "Prepared for: Brightline Retail Group" in text
    assert "Prepared by: empowrd.ai" in text
    assert "Status: Draft, version 2" in text


def test_sections_become_headings_with_bullets_and_tables():
    document = render(
        ProposalSection(
            id="timeline",
            title="Timeline",
            section_types=["timeline"],
            blocks=[
                Block(kind="bullets", text=None, items=["Phase one", "Phase two"], rows=[]),
                # A ragged row is padded, not an error.
                Block(kind="table", text=None, items=[], rows=[["Phase", "Weeks"], ["Build"]]),
            ],
        )
    )
    headings = [p.text for p in document.paragraphs if p.style.name == "Heading 1"]
    bullets = [p.text for p in document.paragraphs if p.style.name == "List Bullet"]
    assert headings == ["Timeline"]
    assert bullets == ["Phase one", "Phase two"]
    table = document.tables[0]
    assert [cell.text for cell in table.rows[0].cells] == ["Phase", "Weeks"]
    assert [cell.text for cell in table.rows[1].cells] == ["Build", ""]


def test_tbc_marker_is_highlighted_as_to_be_confirmed():
    document = render(
        ProposalSection(
            id="budget",
            title="Budget",
            section_types=["budget"],
            blocks=[paragraph("Core scope $50k. [TBC: final budget, $50k or $120k] Sign [TBC].")],
        )
    )
    body = next(p for p in document.paragraphs if p.text.startswith("Core scope"))
    expected = "Core scope $50k. To be confirmed: final budget, $50k or $120k Sign To be confirmed."
    assert body.text == expected
    highlighted = [r.text for r in body.runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW]
    # The bare [TBC] the Writer sometimes writes is highlighted too.
    assert highlighted == ["To be confirmed: final budget, $50k or $120k", "To be confirmed"]
