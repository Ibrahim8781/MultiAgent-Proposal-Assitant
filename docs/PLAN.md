# Build plan

Total budget: ~14 hours. **Cut line: hour 10.5.** Anything not working by then goes into the decision doc as "not finished".
Rule: every milestone ends with a working app, passing tests and a git commit.

**Current milestone: 6**

---

## M0: Setup (≈1h) ✅
- [x] uv, project layout, dependencies, docker-compose, .env.example
- [x] CLAUDE.md, README (design), PLAN, DECISIONS, LEARNING, SLACK_SETUP
- [x] User: Slack app created, tokens in `.env`, GitHub remote added

## M1: Slack round trip + DB schema (≈1.5h) ✅
- [x] `config.py` settings; `main.py` FastAPI with lifespan + `/health`
- [x] `schema.sql` (sessions, transcripts, proposal_versions, messages, chunks, processed_events) applied on startup; `CREATE EXTENSION vector`
- [x] Socket Mode handler started from the FastAPI lifespan
- [x] Handler: ignore bot messages, dedupe event IDs, ack fast; reply to a text message; detect a file upload and download its text
- **Accept:** upload `client_transcript.txt` in a channel → bot replies "Got Brightline transcript (1,038 words)" and the transcript row exists in the DB.

## M2: Ingestion + retrieval (≈2h) ✅
- [x] Normalise `\r\n` → `\n` before chunking (done where uploaded text is extracted)
- [x] `chunking.py`: proposals by ALL-CAPS heading → `section_types` list; transcript turn windows (5 turns, overlap 1)
- [x] `embeddings.py` (fastembed, model cached in `.cache/`; query prefix dropped after measuring)
- [x] `store.py`: upsert with `uuid5` IDs + content hash; `search(query, source, filters, k)` with industry fallback
- [x] `ingest.py`: runs at startup, idempotent, deletes removed proposals; industry + client from `data/proposals/metadata.json`; transcripts indexed on upload
- [x] `scripts/eval_retrieval.py`: 10 labelled queries → hit rate 90%, MRR 0.73
- Skipped (not needed): splitting sections over ~400 tokens. Largest measured chunk is 236 tokens
- **Accept:** unit tests for chunking; eval script shows the right sections for "retail inventory timeline" etc.; restarting does not duplicate chunks.

## M3: Intake agent (≈1.5h) ✅
- [x] `models.ClientProfile` (field value + status + evidence quotes; industries: a list from the fixed vocabulary, primary first)
- [x] `llm.py`: Groq structured output, retry on validation error, Gemini fallback
- [x] `intake.py` (+ code-side quote check; open questions built by code)
- [x] Slack: Intake runs after upload, profile saved, short summary posted
- **Accept:** on the sample transcript, budget and timeline are `conflicting` with both quotes; shipping software is `missing`.

## M4: Research + Writer + DOCX → Slack (≈2.5h): MINIMUM WORKING SYSTEM ✅
- [x] `research.py` with tool calling (`search_past_proposals`, `search_transcript`): a loop capped at 5 searches (gpt-oss has no parallel tool calls)
- [x] `writer.py`: outline + sections (blocks: paragraph/bullets/table); code validates required sections, one retry
- [x] `docx_renderer.py`: cover, headings, bullets, tables, "To be confirmed" styling
- [x] Save proposal_version v1; upload DOCX via `files_upload_v2`; post open questions + [Approve] button (button is a stub until M5)
- [x] `graph.py`: LangGraph StateGraph, intake → research → writer → save → render (pulled forward from M5; M5 adds the Router in front)
- **Accept:** upload transcript → DOCX arrives in Slack in < ~3 min. Measure tokens used per proposal (record in DECISIONS). Done: 30 s, ~13–17K tokens.

## M5: Router, questions, revisions, approval, new uploads (≈2h) ✅
- [x] `router.py` (code rules + small LLM classifier) in front of the existing graph, with branches for questions and change requests
- [x] Question flow (answer with quotes; searches on gpt-oss-20b, answer on the main model)
- [x] Revision flow: Writer returns changed sections only; code merges by ID → v(N+1) → DOCX
- [x] Approve button; new upload in a session with a draft → summary + [Regenerate]
- [x] Skip a transcript already in the session (SHA-256 fingerprint of the text), reply "I already have this transcript" (README §9); old rows fingerprinted at startup
- [x] Router: reply only to mentions, DMs and the bot's own threads, not to every message (README §9)
- [x] Found in the live demo and fixed: a failed upload is not kept (re-upload works); Intake answer made smaller (Groq cut it off for two calls); approval wording
- **Accept:** "make the timeline section more detailed" → v2 DOCX; a test proves the other sections are byte-identical. Done: live v3 had 7/8 sections identical to v2 (checked in the DB), `test_merge_changes_only_the_revised_section_and_keeps_the_rest_identical`; still worked after a restart.

## M6: Hardening + submission (≈3h)
- [x] **First step (user decision, M5):** move all reply text and Block Kit builders from `slack/handlers.py` (~580 lines) into `app/slack/messages.py`, and escape `&`, `<`, `>` there, so every outgoing text is built and escaped in one place (security, README §9). Update CLAUDE.md's layout list
- [ ] **Quote speaker check (found in the M5 demo):** a quote's words are verified but not who said them; live, Marcus's "Q4 is where we'd actually land" was credited to Jenny. Check the quote sits in a turn that starts with that speaker's name (Intake and question answers)
- [ ] **Renamed items in "what changed" (found in the M5 demo):** `changes_since` matches integrations/constraints by name, so "Shipping software" (missing) re-named "ShipStation" (present) shows as "New" instead of "missing → present"
- [x] Code review + security review (M6 step 4): 6 review findings and 1 security finding fixed (see DECISIONS)
- [ ] Edge cases from README §7: ~~per-session lock~~ (done in step 4), file type/size checks, different-company warning, friendly errors
- [ ] Reject files under ~50 words; strip `\x00` before saving (README §9)
- [x] README "Running locally" verified from a fresh clone (empty DB, no model cache): tables created, 70 sections embedded, Slack connected, health ok, 175 tests pass, eval 90%; added the missing steps (copy `.env`, where to get the keys, link to Slack setup, how to run tests)
- [x] `docs/DECISION_DOC.md` (1–2 pages, honest about what is unfinished); update §3 if the M6 extras get built
- [ ] Demo video (3–5 min): upload → proposal → change request → revised DOCX
- [ ] `/code-review`, `/security-review`; final commit and push

---

## Session log
_One line per session: date, milestone, what was done, what is next._

- 2026-12-14: M0: project scaffolded, design finalised in README.
- 2026-12-14: M1: Slack round trip + schema done. Live check passed ("Got the Brightline Retail Group transcript (1,038 words)" + DB row). User testing found duplicate-content and too-short uploads; these and 12 more gaps are listed in README §9 (not built). Next: M2 ingestion + retrieval.
- 2026-12-14: M2: ingestion + retrieval done. 70 proposal sections indexed; second start embeds 0, no duplicates; eval hit rate 9/10 (miss: chat-style question, so Research must write search queries). Transcripts indexed on upload. Next: M3 Intake agent.
- 2026-12-14: M3: Intake agent done. Live in Slack: budget + timeline conflicting with both quotes, shipping software missing, industry [retail, distribution], one Groq call (~7 s). Quote check caught paraphrased quotes on early runs; prompt fixed. Gemini fallback tested live. Next: M4 Research + Writer + DOCX.
- 2026-12-14: M4: Research + Writer + DOCX done, wired as a LangGraph graph. Live in Slack: upload → DOCX in 30 s, "Based on: Northgate, Cornerstone", 3 yellow "To be confirmed" (budget, go-live, shipping), ~13.5K tokens. Found: gpt-oss has no parallel tool calls (Research became a capped loop); Groq rejects ~3/8 strict-JSON answers (now → Gemini); Slack posts files late (bot waits). A Northstar upload in Brightline's channel was ignored and Brightline v2 drafted: the planned M5/M6 items, kept where they are (user's choice). Next: M5 Router, questions, revisions, approval.
- 2026-12-14: M5: Router, questions, revisions, approval, duplicate check, new upload + [Regenerate], built in 5 committed steps. Live 8-step demo in Slack passed, including a restart (question + revision from the DB alone): revisions 7–9 s, ~3–4K tokens each, other sections byte-identical. The demo found 6 problems; fixed now: failed upload blocked its own re-upload, Intake cut off for two calls (+ the "…" quote regression of that fix), small-model answer missing Q4, approval wording. Moved to M6: quote speaker check, renamed items in "what changed". Next: M6 (starts with the messages.py split + escaping).
