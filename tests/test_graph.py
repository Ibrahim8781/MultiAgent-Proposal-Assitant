"""The LangGraph wiring with fake agents and repo: steps run in order and hand state along."""

import uuid

import pytest

from app import graph
from app.agents import intake, research, writer
from app.db import repo
from tests.proposal_fixtures import make_proposal, research_result
from tests.test_intake import make_profile


@pytest.fixture
def fakes(monkeypatch):
    calls: list[str] = []
    profile, evidence, proposal = make_profile(), research_result(), make_proposal()

    async def fake_list_transcripts(pool, session_id):
        calls.append("load transcripts")
        return []

    async def fake_intake(intake_input):
        calls.append("intake")
        return profile

    async def fake_save_profile(pool, session_id, saved):
        calls.append("save profile")

    async def fake_research(research_input, pool):
        calls.append("research")
        assert research_input.profile is profile
        return evidence

    async def fake_writer(writer_input):
        calls.append("writer")
        assert writer_input.research is evidence
        return proposal

    async def fake_save_version(pool, session_id, saved, chunk_ids):
        calls.append("save version")
        return 3

    monkeypatch.setattr(repo, "list_transcripts", fake_list_transcripts)
    monkeypatch.setattr(intake, "run", fake_intake)
    monkeypatch.setattr(repo, "save_client_profile", fake_save_profile)
    monkeypatch.setattr(research, "run", fake_research)
    monkeypatch.setattr(writer, "run", fake_writer)
    monkeypatch.setattr(repo, "save_proposal_version", fake_save_version)
    return calls


async def test_new_proposal_graph_runs_every_step_in_order(fakes):
    proposal_graph = graph.build_proposal_graph(pool=None)
    nodes = []
    final = {}
    async for update in proposal_graph.astream({"session_id": uuid.uuid4()}, stream_mode="updates"):
        for node, output in update.items():
            nodes.append(node)
            final.update(output)
    assert nodes == ["intake", "research", "writer", "save", "render"]
    assert fakes == [
        "load transcripts",
        "intake",
        "save profile",
        "research",
        "writer",
        "save version",
    ]
    assert final["version"] == 3
    assert final["docx"].startswith(b"PK")  # a DOCX is a zip file
