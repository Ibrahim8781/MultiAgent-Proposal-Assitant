# Requirements: where each one is met

Every requirement from the brief, where it is built and how it was checked. "Live" means seen working in Slack.

| Requirement | Where | Checked by |
|---|---|---|
| Accept a transcript upload in Slack | `app/slack/handlers.py`, `files.py` | Live |
| Extract company, industry, problem, goals, budget, timeline, stakeholders | `app/agents/intake.py` | Live, on the sample call |
| Flag what is missing or unclear; don't guess | Fact statuses and quote check (`intake.py`, `models.py`) → "To be confirmed" in the DOCX | Live: budget and timeline conflicting, shipping software missing. Known limits: decision document §3 |
| Retrieve relevant sections by industry and problem | `app/agents/research.py`, `app/rag/store.py` | Live (searches are logged with their filters); `scripts/eval_retrieval.py` |
| Vector database, meaning-based | pgvector, cosine distance | Evaluation query with no shared words finds the right section |
| Load past proposals at startup | `app/rag/ingest.py` | Started twice: no duplicates |
| Structured proposal as DOCX, delivered in Slack | `app/agents/writer.py`, `app/render/docx_renderer.py` | Live |
| Cover, summary, solution, timeline, budget, next steps | Cover by code; the rest checked by `ProposalDraft` with one retry | Unit tests; live |
| Answer questions about the call | Research agent, question mode | Live |
| Change only the relevant section; send the revised DOCX | `merge_sections` in `writer.py` | Unit test; live: the other sections were identical in the database |
| Remember everything across sessions | PostgreSQL tables (`app/db/`) | Live: question and change after a restart |
| New uploads join the existing session | `app/graph.py`, follow-up branch | Live |
| At least three agents, one clear job each | `app/agents/`: Router, Intake, Research, Writer | — |
| Two RAG sources, metadata filtering | `chunks` table; section, industry and session filters | Database tests |
| Tool calling | Research agent's two search tools | Live; limits unit-tested |
| Human in the loop | Draft → [Approve]; change requests; [Regenerate proposal] | Live |
| Stack: Python 3.11+, LLM API, Slack SDK bot, vector DB, PostgreSQL, FastAPI, python-docx | `pyproject.toml`; reasons in the decision document | — |
| **Not permitted:** one LLM call for everything | A proposal takes 1 Intake, up to 5 Research and 1 Writer call | Logged per call |
| **Not permitted:** keyword matching as vector search | Filters only narrow; `embedding <=> query` ranks | Evaluation script |
| **Not permitted:** proposal structure in the prompt | The Writer's prompt names no required sections | Unit test; see decision document §2 for what the schema and the retry do contain |
