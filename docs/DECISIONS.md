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
