# Decision log

README §8 lists the final decisions. This file records **how and why they changed** during the build, which is material for the decision doc and the interview.
Format: date, decision, why, what we gave up.

---

### 2026-12-14: Vector DB: Qdrant + Postgres → pgvector only
- **Why:** with ~100 chunks, a second database means sync work and no shared transactions, for no benefit. Filters become plain SQL.
- **Gave up:** Qdrant's scale features and the team's prior familiarity with it. Revisit at millions of vectors.

### 2026-12-14: Memory: LangGraph checkpointer → our own Postgres tables
- **Why:** one queryable source of truth, and proposal version history. The checkpointer would be a second, opaque copy of state.
- **Gave up:** LangGraph's automatic pause/resume.

### 2026-12-14: Human in the loop: `interrupt()` → draft-until-approved
- **Why:** in Slack the next message can be anything (a question, a new upload). A graph frozen waiting for one specific reply is fragile across days.
- **Gave up:** a "textbook" interrupt demo.

### 2026-12-14: Reviewer agent → future work
- **Why:** extra LLM calls against the free-tier token budget (~200K tokens/day on Groq) and limited time. Required sections are checked by code instead.

### 2026-12-14: Research agent uses tool calling
- **Why:** meets the tool-calling requirement where it adds value: the LLM decides what to search and with which filters; the code executes the searches.

### 2026-12-14: Session = Slack channel
- **Why:** consultants naturally use one channel per deal; prevents mixing clients. A different-company upload triggers a warning.

### 2026-12-14: Industry metadata from a fixed list
- **Why:** free-text industries break exact-match filters silently ("Retail" vs "retail & e-commerce").

### 2026-12-14: LLM: Groq gpt-oss-120b (router gpt-oss-20b) + Gemini fallback
- **Why:** free and fast; rate limits are per model, so the router uses a different model. Gemini covers 429s and outages. Llama chat models are no longer on Groq's free list.
- **Risk:** 8K tokens/min, 200K tokens/day. Measure real usage in M4.

### 2026-12-14: Linting at wrap-up instead of an auto-format hook
- **Why:** a hook that rewrites files after every edit can surprise the session and adds Windows path fragility. Running ruff in the wrap-up step is explicit and visible.

### 2026-12-14: Duplicate Slack events: claimed in Postgres, at most once
- **Why:** one `INSERT … ON CONFLICT DO NOTHING RETURNING` checks and records the event ID atomically, and survives restarts (an in-memory set would not). The ID is claimed *before* the work, so a retry never runs a job twice.
- **Gave up:** if the app crashes mid-job the event is already claimed; the user has to upload again. Two proposals for one upload would be worse.

### 2026-12-14: Ignore every bot, not only our own
- **Why:** Bolt already drops the bot's own events, but another bot posting files could start paid LLM work. Any `bot_id` or `bot_message` event is ignored.

### 2026-12-14: Schema applied with `CREATE … IF NOT EXISTS` on startup, no migration tool
- **Why:** no ORM, so Alembic would be a heavy extra dependency; idempotent DDL is enough while the schema is new.
- **Gave up:** a column added to an existing table needs a hand-written `ALTER` (already needed for the planned transcript fingerprint). Next step in README §9.

### 2026-12-14: Windows event loop forced to `SelectorEventLoop`
- **Why:** psycopg's async mode does not support the Proactor loop that uvicorn (and pytest-asyncio) use on Windows; the app would crash on startup. Set via `uvicorn.run(loop="asyncio:SelectorEventLoop")` and a `pytest_asyncio_loop_factories` hook in `tests/conftest.py`.
- **Gave up:** the app must be started with `python -m app.main`, not the `uvicorn` CLI (documented in README §10).

### 2026-12-14: Upload receipt names the company from the `Company:` header line
- **Why:** the M1 acceptance wanted "Brightline" in the reply, but extracting the client is Intake's job (M3). A best-effort read of the header (first 15 lines only) gives a useful receipt; it falls back to the filename. `sessions.client_name` is left for Intake to set.
- **Gave up:** the exact PLAN wording; the reply is "Got the Brightline Retail Group transcript (1,038 words)."

### 2026-12-14: Slack file download and text extraction live in `app/slack/files.py`
- **Why:** they deal with Slack's file objects, so they belong at the Slack boundary; the pure parts are unit-tested and the handler stays thin. Rejected: inside the handler (breaks "handlers only") or a new top-level module (outside the agreed layout). CLAUDE.md layout updated.

### 2026-12-14: Upload gaps found in testing are documented, not built
- **Why:** user decision. Testing found that identical content uploaded twice is stored twice and that a 1-word file is accepted; a review found 12 more (unescaped transcript text echoed into Slack is the riskiest). All are listed with fixes in README §9 so M2 can start on time.

### 2026-12-14: A chunk carries a list of section labels (`section_types text[]`)
- **Why:** `proposal_retail.txt` has one section, "TIMELINE AND COST", covering two topics. With a single label, budget searches would never find it. Search uses `'budget' = ANY(section_types)`.
- **Gave up:** nothing real. The schema changed; the dev `chunks` table was empty and was dropped so startup recreates it (no migration tool, see above).

### 2026-12-14: Past-proposal industry and client from `data/proposals/metadata.json`
- **Why:** the files don't state an industry. A hand-written data file is free, repeatable and checked against the fixed industry list at startup (a typo fails loudly instead of silently breaking filters). Data, not code, so adding a proposal needs no code change. The client name is copied from each file's own header.
- **Rejected:** LLM tagging (costs tokens, can answer differently each run; listed as future work in README §9); a dict in Python (mixes data into code).

### 2026-12-14: Ingestion re-embeds only what changed, and removes what is gone
- **Why:** a SHA-256 fingerprint per chunk (text + metadata) is compared with the stored one; unchanged chunks are skipped (verified: second start embeds 0 of 70). Proposal chunks whose file or section disappeared are deleted, so search never returns a proposal that no longer exists.
- **Safety rule:** if no proposals are found at all (wrong folder), nothing is deleted.
- **Gave up:** fixing only an industry tag re-embeds that section too (fingerprint includes metadata). Simpler than a separate metadata-only update; costs milliseconds.

### 2026-12-14: No splitting of long sections
- **Why:** measured with the model's own tokenizer, the largest proposal section is 220 tokens and the largest transcript window 236, both far below the 512-token limit. The planned "split above ~400 tokens" would be code with no current use.
- **Revisit:** if new seed proposals have much longer sections.

### 2026-12-14: Queries embedded as written (no BGE query instruction)
- **Why:** measured on the eval set: MRR 0.68 with BGE's "Represent this sentence…" prefix, 0.73 without, same hit rate. fastembed also notes the prefix is "not so necessary" for v1.5.

### 2026-12-14: Chat-style questions are not search queries
- **Finding:** "what did the client say about their deadline?" ranks the right transcript window 8th of 9: the wording describes every window. "project deadline and target go-live date" ranks it 2nd. Changing the window size (3, 4, 5 turns; overlap 1 or 2) did not fix the chat-style question.
- **Decision:** keep 5 turns / overlap 1 (tuning on 6 questions would be overfitting). The Research agent (M4) writes search-style queries; the eval keeps the chat-style question as a documented miss.

### 2026-12-14: Transcripts indexed at upload time (M2, not M4)
- **Why:** README flow A says the transcript is saved, chunked and embedded; doing it now lets the eval test transcript search. Transcript search refuses to run without a `session_id`, so one client's call cannot leak into another session.
- **Gave up:** transcripts uploaded during M1 testing are not indexed (dev data only). If indexing fails, the user gets the generic failure reply although the text was saved.

### 2026-12-14: Transcript turns are blank-line-separated blocks
- **Why:** the sample (and most exports) separate turns with blank lines, and a turn can span several lines. The header block (company, participants with roles) becomes the first turn, so the first window knows who is who. A file with no blank lines falls back to one turn per line.

### 2026-12-14: Startup stops if proposal ingestion fails; model cached in `.cache/`
- **Why:** without the knowledge base the bot cannot write proposals, so failing loudly at startup beats a bot that looks healthy but can't work. The model is downloaded once into the project's `.cache/fastembed` (git-ignored) instead of a Windows temp folder that gets cleaned.

### 2026-12-14: Every client fact = value + status + verbatim quotes + note
- **Why:** "don't guess" becomes checkable. A conflict keeps every version with who said it (budget: $50k CEO vs $120k ops manager) instead of collapsing into one number. Integrations and constraints are lists of named facts, so "shipping software: missing" sits next to "QuickBooks: present".
- **Gave up:** a flatter, smaller profile. The schema is ~2K tokens of every Intake call.

### 2026-12-14: Quotes verified by code; unverifiable quotes dropped, fact kept as "unverified"
- **Why:** an LLM can invent a quote and still sound confident. Matching ignores case, punctuation and spacing, and needs whole words. A fact left with no quote stays in the profile but becomes an open question ("unverified"), so it is checked by a person, not silently trusted or silently lost. User's choice over retrying the LLM (costs tokens; a paraphrase is not a reason to fail).
- **Seen live:** the model paraphrased some quotes on early runs; the check dropped them. Prompt now says quotes are checked word for word and header facts quote the header ("Transcript header" as speaker). After that, 0 drops.
- **Gave up:** the speaker name is not verified, only the words.

### 2026-12-14: Open questions built by code, not by the LLM
- **Why:** derived from the statuses (missing, conflicting, unverified, empty industry), so none can be skipped or invented. Free and unit-tested.

### 2026-12-14: Industry is a list from the fixed vocabulary, primary first
- **Why:** user's choice. A company can span two (Brightline: retail, distribution); the list can be passed straight into the search's `industries` filter, which already uses `industry = ANY(...)`.

### 2026-12-14: Groq strict JSON schema; one validation retry; Gemini only on "unavailable"
- **Why:** strict mode makes Groq generate only schema-shaped output (constrained decoding, gpt-oss models). Pydantic still validates everything, because the Gemini fallback has no strict mode. Groq's own client already retries 429/5xx twice, honouring `retry-after` up to 60 s, so we don't write backoff ourselves. Gemini is tried only for rate limit, connection and server errors; a 400 (bad request) is a bug and is raised, not hidden.
- **Gave up:** a daily-limit 429 waits longer than 60 s, so it goes straight to Gemini.

### 2026-12-14: Intake runs on upload in M3 and posts a summary
- **Why:** user's choice. The milestone is visible in Slack now (receipt → "Reading the call…" → facts + open questions) instead of only in a test. Costs one LLM call per upload (~4–5K tokens). The summary escapes `&`, `<`, `>` now, because it repeats client text; the older replies are escaped in M6.
