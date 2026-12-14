"""The proposal contract: block content per kind, and the code-side required-section check."""

import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import PydanticOutputParser
from pydantic import ValidationError

from app.models import Block, ProposalDraft
from tests.proposal_fixtures import chunk, required_sections, research_result, section


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "paragraph", "text": "  ", "items": [], "rows": []},
        {"kind": "bullets", "text": None, "items": [], "rows": []},
        {"kind": "table", "text": None, "items": [], "rows": [["Phase", "Weeks"]]},
    ],
)
def test_block_without_content_for_its_kind_is_rejected(fields):
    with pytest.raises(ValidationError):
        Block(**fields)


def test_draft_with_all_required_types_is_valid():
    ProposalDraft(title="P", sections=required_sections())


def test_one_section_can_cover_two_required_types():
    sections = required_sections()  # "Timeline and Cost" covers timeline and budget
    assert not any(s.section_types == ["budget"] for s in sections)
    ProposalDraft(title="P", sections=sections)


def test_draft_missing_a_required_type_names_it():
    sections = [s for s in required_sections() if "next_steps" not in s.section_types]
    with pytest.raises(ValidationError, match="next_steps"):
        ProposalDraft(title="P", sections=sections)


def test_missing_section_becomes_a_parsing_error_so_llm_call_retries():
    """llm.structured_call retries when LangChain reports a parsing error. This proves the
    required-section check surfaces that way (PydanticOutputParser is what Groq's json_schema
    mode uses), not as a crash."""
    sections = [s for s in required_sections() if "budget" not in s.section_types]
    sections.append(section("Timeline", "timeline"))
    raw = AIMessage(ProposalDraft.model_construct(title="P", sections=sections).model_dump_json())
    with pytest.raises(OutputParserException, match="budget"):
        PydanticOutputParser(pydantic_object=ProposalDraft).invoke(raw)


def test_source_proposals_are_unique_in_order():
    research = research_result(
        chunk(client="Northgate"), chunk(client="Cornerstone"), chunk(client="Northgate")
    )
    assert research.source_proposals() == ["Northgate", "Cornerstone"]
