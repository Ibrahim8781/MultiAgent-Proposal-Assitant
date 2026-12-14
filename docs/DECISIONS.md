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
