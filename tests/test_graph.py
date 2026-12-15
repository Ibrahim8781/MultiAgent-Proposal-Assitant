"""The LangGraph wiring with fake agents and repo: steps run in order and hand state along."""

import uuid

import pytest

from app import graph
from app.agents import intake, research, router, writer
from app.db import repo
from app.models import Answer, Route, StoredVersion, TranscriptCompany, WriterResult
from app.rag import store
from tests.proposal_fixtures import make_proposal, research_result
from tests.test_intake import fact, make_profile


@pytest.fixture
def fakes(monkeypatch):
    calls: list[str] = []
    profile, evidence, proposal = make_profile(), research_result(), make_proposal()
    route = {"value": Route(kind="new_proposal")}
    stored = {"value": None}

    async def fake_latest_version(pool, session_id):
        return stored["value"]

    async def fake_load_profile(pool, session_id):
        calls.append("load profile")
        return profile

    async def fake_latest_approved(pool, session_id):
        return stored["value"].version if stored["value"] else None

    async def fake_get_chunks(pool, ids):
        calls.append("load evidence")
        return []

    async def fake_has_transcripts(pool, session_id):
        return True

    async def fake_recent_messages(pool, session_id, limit):
        return []

    async def fake_router(router_input):
        calls.append("router")
        return route["value"]

    async def fake_list_transcripts(pool, session_id):
        calls.append("load transcripts")
        return []

    async def fake_intake(intake_input):
        calls.append("intake")
        return profile

    async def fake_save_profile(pool, session_id, saved):
        calls.append("save profile")

    async def fake_research(research_input, pool):
        if research_input.question:
            calls.append(f"research question: {research_input.question}")
            return evidence.model_copy(update={"answer": Answer(text="Q3", quotes=[])})
        calls.append("research")
        assert research_input.profile is profile
        return evidence

    async def fake_writer(writer_input):
        if writer_input.revision is not None:
            calls.append("writer revise")
            assert writer_input.revision.section_ids == ["timeline"]
            return WriterResult(proposal=proposal, changed_section_ids=["timeline"])
        calls.append("writer")
        assert writer_input.research is evidence
        return WriterResult(proposal=proposal, changed_section_ids=[])

    async def fake_save_version(pool, session_id, saved, chunk_ids, change_note=None):
        calls.append(f"save version (note: {change_note})")
        return 3

    monkeypatch.setattr(repo, "latest_version", fake_latest_version)
    monkeypatch.setattr(repo, "has_transcripts", fake_has_transcripts)
    monkeypatch.setattr(repo, "recent_messages", fake_recent_messages)
    monkeypatch.setattr(router, "run", fake_router)
    monkeypatch.setattr(repo, "load_client_profile", fake_load_profile)
    monkeypatch.setattr(store, "get_chunks", fake_get_chunks)
    monkeypatch.setattr(repo, "latest_approved_version", fake_latest_approved)
    monkeypatch.setattr(repo, "list_transcripts", fake_list_transcripts)
    monkeypatch.setattr(intake, "run", fake_intake)
    monkeypatch.setattr(repo, "save_client_profile", fake_save_profile)
    monkeypatch.setattr(research, "run", fake_research)
    monkeypatch.setattr(writer, "run", fake_writer)
    monkeypatch.setattr(repo, "save_proposal_version", fake_save_version)
    return calls, route, stored


async def run_graph(kind: str, text: str = "") -> tuple[list[str], dict]:
    nodes, final = [], {}
    request = {"session_id": uuid.uuid4(), "kind": kind, "text": text}
    async for update in graph.build_graph(pool=None).astream(request, stream_mode="updates"):
        for node, output in update.items():
            nodes.append(node)
            final.update(output)
    return nodes, final


async def test_upload_runs_every_proposal_step_in_order(fakes):
    calls, _, _ = fakes
    nodes, final = await run_graph("upload")
    assert nodes == ["router", "intake", "research", "writer", "save", "render"]
    assert calls == [
        "router",
        "load profile",
        "load transcripts",
        "intake",
        "save profile",
        "research",
        "writer",
        "save version (note: None)",
    ]
    assert final["version"] == 3
    assert final["docx"].startswith(b"PK")  # a DOCX is a zip file


async def test_routes_without_a_document_end_after_the_router(fakes):
    calls, route, _ = fakes
    route["value"] = Route(kind="clarify", request="change it")
    nodes, final = await run_graph("text", "change it")
    assert nodes == ["router"] and calls == ["router"]
    assert final["route"].kind == "clarify" and final["sections"] == []


async def test_change_request_revises_saves_and_renders(fakes):
    calls, route, stored = fakes
    route["value"] = Route(kind="change_request", request="More detail", section_ids=["timeline"])
    stored["value"] = StoredVersion(
        version=2, status="approved", proposal=make_proposal(), chunk_ids=[]
    )
    nodes, final = await run_graph("text", "make the timeline more detailed")
    assert nodes == ["router", "revise", "save", "render"]
    assert calls == [
        "router",
        "load profile",
        "load evidence",
        "writer revise",
        "save version (note: More detail)",
    ]
    assert final["previous"].version == 2 and final["changed_section_ids"] == ["timeline"]
    assert final["approved_version"] == 2
    assert final["docx"].startswith(b"PK")


async def test_question_is_answered_by_research_without_a_new_version(fakes):
    calls, route, _ = fakes
    route["value"] = Route(kind="question", request="What did the client say about the deadline?")
    nodes, final = await run_graph("text", "deadline?")
    assert nodes == ["router", "answer"]
    assert calls == [
        "router",
        "load profile",
        "research question: What did the client say about the deadline?",
    ]
    assert final["answer"].text == "Q3" and "version" not in final


async def test_transcript_update_stops_after_intake(fakes):
    calls, route, _ = fakes
    route["value"] = Route(kind="transcript_update")
    nodes, final = await run_graph("upload")
    assert nodes == ["router", "intake"]
    assert calls == ["router", "load profile", "load transcripts", "intake", "save profile"]
    assert final["previous_profile"] is not None and "version" not in final


async def test_regenerate_uses_the_stored_profile_without_intake(fakes):
    calls, route, _ = fakes
    route["value"] = Route(kind="regenerate")
    nodes, final = await run_graph("regenerate")
    assert nodes == ["router", "research", "writer", "save", "render"]
    assert calls == ["router", "load profile", "research", "writer", "save version (note: None)"]
    assert final["profile"] is not None


def intake_finds(monkeypatch, profile) -> None:
    async def fake_intake(intake_input):
        return profile

    monkeypatch.setattr(intake, "run", fake_intake)


def calls_with(*companies: str | None):
    return make_profile(
        transcript_companies=[
            TranscriptCompany(file=f"call{n}.txt", company=company)
            for n, company in enumerate(companies)
        ]
    )


async def test_call_with_another_company_stops_after_intake_and_saves_nothing(fakes, monkeypatch):
    calls, route, _ = fakes
    route["value"] = Route(kind="transcript_update")
    intake_finds(monkeypatch, calls_with("Brightline Retail Group", "Northstar Logistics"))
    nodes, final = await run_graph("upload")
    assert nodes == ["router", "intake"]
    assert "save profile" not in calls
    assert final["different_company"] == "Northstar Logistics"
    assert "profile" not in final and final["previous_profile"] is not None


async def test_new_proposal_with_another_company_writes_nothing(fakes, monkeypatch):
    calls, _, _ = fakes
    intake_finds(monkeypatch, calls_with("Northstar Logistics"))
    nodes, final = await run_graph("upload")
    assert nodes == ["router", "intake"]
    assert calls == ["router", "load profile", "load transcripts"]
    assert final["different_company"] == "Northstar Logistics"


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("Brightline", "Brightline Retail Group", True),
        ("Brightline Retail Group Inc.", "brightline retail", True),
        ("The Acme Company", "ACME", True),
        ("Brightline Retail Group", "Northstar Logistics", False),
        ("Acme Retail", "Acme Logistics", False),
        ("Group", "Northstar", True),  # nothing but generic words: can't tell, so not refused
    ],
)
def test_same_company(first, second, same):
    assert graph.same_company(first, second) is same


@pytest.mark.parametrize(
    ("previous", "profile", "expected"),
    [
        (None, calls_with("Northstar"), None),  # first upload: nothing to compare with
        (make_profile(), calls_with("Brightline Retail Group"), None),
        (make_profile(), calls_with("Brightline", None), None),  # a call that doesn't say
        (make_profile(), calls_with("Brightline", "Northstar"), "Northstar"),
        (make_profile(company=fact(value=None, quotes=[])), calls_with("Northstar"), None),
    ],
)
def test_different_company(previous, profile, expected):
    assert graph.different_company(previous, profile) == expected


async def test_question_gets_the_latest_draft_and_the_client_facts(fakes, monkeypatch):
    _, route, stored = fakes
    route["value"] = Route(kind="question", request="What budget did we propose?")
    stored["value"] = StoredVersion(
        version=2, status="draft", proposal=make_proposal(), chunk_ids=[]
    )
    seen = []

    async def fake_research(research_input, pool):
        seen.append((research_input.draft, research_input.profile))
        return research_result().model_copy(update={"answer": Answer(text="$48k", quotes=[])})

    monkeypatch.setattr(research, "run", fake_research)
    await run_graph("text", "what budget did we propose?")
    assert seen == [(stored["value"].proposal, make_profile())]
