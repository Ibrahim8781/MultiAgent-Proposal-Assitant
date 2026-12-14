# Proposal Assistant

A Slack bot that turns a client discovery-call transcript into a tailored **DOCX proposal**, using past proposals as reference. The consultant can ask questions about the call, request changes to specific sections, and come back days later to continue.

> **Status:** milestones 1–6 built; 1–5 tested live in Slack, M6 hardening by tests and real-model checks. Still to do: the demo video. See [Build status](#11-build-status). Design summary and trade-offs: [docs/DECISION_DOC.md](docs/DECISION_DOC.md).

---

## 1. How it works

```
                       ┌─ new transcript ──► Intake ──► Research ──► Writer ──► DOCX ──► Slack
Slack message ──► Router ─ question ────────► Research (answers from evidence) ─────────► Slack
                       └─ change request ───► Writer (only the affected section) ─► DOCX ─► Slack

         Everything is remembered in one PostgreSQL database (with pgvector for search).
```

**Three rules hold the design together:**
1. **Each agent has one job** and returns validated, typed output (Pydantic).
2. **The database is the memory.** Each Slack message is handled as one fresh run that loads what it needs from Postgres and saves the result back. Nothing important lives only in RAM.
3. **The proposal is data, not a file.** It is stored as JSON sections and rendered to DOCX on demand. That is what makes "change only one section" exact.

---

## 2. The agents

| Agent | One job | How it works | LLM calls |
|---|---|---|---|
| **Router** | Work out what the user wants | Plain code for file uploads and button clicks. A small LLM call only for free text: `question` / `change_request` / `other`. | 0–1 (small model) |
| **Intake** | Turn transcripts into structured client facts | Extracts company, industry, problem, goals, budget, timeline, stakeholders, integrations, constraints. **Every field has a status** (`present` / `missing` / `conflicting`) **and a supporting quote**. Code checks each quote really is in the transcript; a fact left without one is flagged "unverified". | 1 |
| **Research** | Find evidence in the knowledge base | **Tool calling:** the LLM is given `search_past_proposals(query, section_type?, industry?)` and `search_transcript(query)` and decides which searches to run. The code runs them. Groq's gpt-oss models ask for **one search per reply** (no parallel tool calls), so it is a small loop: after each search the model sees a short summary of the hits (client, heading, score, first words) and picks the next search or stops. Code guards: **at most 5 searches**, repeated or invalid searches are skipped and still counted, and hitting the cap never fails the run. The Writer gets the **full text** of the best hits (up to 6 proposal sections + 3 parts of the call). **For a question:** up to 3 searches, hits kept in the order found (scores from different searches don't compare), then one answer call on the main model that quotes the call; code keeps only quotes found word for word. Runs on the small `gpt-oss-20b`, whose rate limit is separate from the Writer's. | up to 5 small (~1K tokens each) |
| **Writer** | Write or revise the proposal | **New proposal:** decides the outline (from the structure of similar past proposals), then drafts every section in one structured output. **Revision:** returns only the sections that change, matched by ID. | 1 |

**A new proposal costs 1 Intake + up to 5 small Research + 1 Writer calls, about 13–17K tokens** (measured, see DECISIONS.md). That satisfies "no single LLM call does everything" and still fits the free-tier limits: the main model handles ~20 proposals a day, and Research uses a different model with its own limit.

**Required sections are checked by code, not hardcoded in the prompt.** The Writer chooses the structure. Afterwards, the code checks that the cover, executive summary, solution, timeline, budget and next steps all exist. If one is missing, the Writer gets one retry with the error. This meets "don't hardcode the proposal structure; the agent must reason about it" without risking an incomplete proposal.

**"Only the relevant section changes" is enforced by code, not trusted to the prompt.** The Writer returns `{section_id: new_content}`. The code replaces those IDs and copies every other section unchanged into the new version.

---

## 3. The three flows in detail

### A. New transcript uploaded
1. Bot replies within 3 seconds: *"Reading your transcript…"*. The work continues in the background.
2. The transcript is saved, split into chunks, and embedded.
3. **Intake** → client profile. Missing or conflicting facts become **open questions**.
4. **Research** → searches the past proposals (and the call) and keeps the most relevant sections. The log lists every search and which chunks went to the Writer; Slack shows "Based on: <past proposals>" under the document.
5. **Writer** → plans the outline and drafts the sections → the code checks the required sections.
6. DOCX is rendered and uploaded as `Brightline_Proposal_v1.docx`, together with the open questions and an **[Approve]** button.

**If the session already has a proposal**, a new upload **does not overwrite it**. Intake re-runs over *all* transcripts in the session, the bot summarises what changed (new facts, new conflicts), and offers **[Regenerate proposal]**. The user decides. This is the human-in-the-loop step.

### B. Question: *"What did the client say about their deadline?"*
Research searches the transcript (and past proposals if relevant) → answers with quotes and speaker names. The proposal is not touched. The bot answers only when spoken to: a mention, a DM, or a reply in its own thread; it replies where the user wrote.

### C. Change request: *"Make the timeline section more detailed"*
The Router names the section(s) and code checks they exist. The Writer receives the full text of **only those sections** (the others by title), the request, and the research results saved with that proposal → returns the changed section(s) and suggests other sections that may need a matching change → the code merges them by ID into **version N+1** → the new DOCX is delivered, saying what changed.
If it is unclear which section is meant, the bot **asks instead of guessing**. The Router sees the last 4 messages, so "do the same for the budget" works.

### Human in the loop
Every delivery is a **draft** until the consultant clicks **[Approve]**. Only the latest draft can be approved. A later change creates a new draft version, and the bot says which version stays approved. All versions are kept.

---

## 4. Memory and state

### What is a session?
**One Slack channel (or DM) = one client engagement.** This matches how consultants already use Slack: one channel per deal. Coming back the next day to the same channel continues the same session.

### Tables (PostgreSQL)
| Table | Holds |
|---|---|
| `sessions` | channel ID, client name, latest client profile (JSONB) |
| `transcripts` | every uploaded transcript (a session can have many) |
| `proposal_versions` | version number, sections (JSONB), status (draft/approved), change note, IDs of the chunks used |
| `messages` | conversation history, so a follow-up like "do the same for budget" has context |
| `chunks` | **both** knowledge sources: text + embedding + metadata (`source = proposal \| transcript`), one row per proposal section or transcript window |
| `processed_events` | Slack event IDs already handled (stops duplicate processing) |

### "Is storing everything in Postgres heavy?" No.
- A session is a few KB. A transcript is about 6 KB. A proposal version is about 15 KB. An embedding is 1.5 KB.
- Even **10,000 sessions are tens of MB**. Postgres routinely handles millions of rows.
- What would be heavy is storing **DOCX files**. We don't: they are rebuilt from the JSON whenever needed, and Slack keeps the delivered copies.

### Why not LangGraph's checkpointer for memory?
It would be a **second source of truth** next to the tables, stored as opaque blobs that are hard to query or version. We use LangGraph to **orchestrate a single run**. The tables are the memory.

---

## 5. Retrieval (RAG)

**"Meaning-based" = "semantic" search.** Text is converted to vectors (embeddings), and the closest vectors are found, so *"warehouses can't see each other's stock"* matches *"no cross-site inventory visibility"* with zero shared keywords. Keyword search (SQL `LIKE`, BM25) would miss it.

### Two sources, one table
| Source | Chunking | Why |
|---|---|---|
| **Past proposals** (10 files, loaded at startup) | **One chunk per section**, split on the ALL-CAPS headings | A section is one complete idea, and the Writer works section by section, so **what we search for matches what we write**. The largest section is 220 tokens (measured with the model's tokenizer), well under the model's 512-token limit, so no further splitting is built. |
| **Transcripts** (uploaded, indexed right after saving) | Windows of 5 speaker turns, overlapping by 1 (largest: 236 tokens) | Keeps question-and-answer pairs together, so "what did Jenny say…" works |

### Metadata and filtering
Every chunk carries: `source`, `session_id` (transcripts), `client`, `industry`, `section_types`, `heading`.

- **`section_types`** (a list) comes from normalising headings: `OVERVIEW` → `executive_summary`, `WHAT WE WILL BUILD` → `solution`. A list because one heading can cover two topics: `TIMELINE AND COST` → `timeline` + `budget`, so it is found by either search. Unknown headings become `other` and can still be found by meaning.
- **`industry` uses a fixed list** (retail, logistics, healthcare, manufacturing, fintech, construction, consulting, distribution). Ingestion and Intake both pick from the **same list**, so filters always match. Intake returns a list, primary first (Brightline: `retail`, `distribution`), which goes straight into the search filter. With free text, "Retail" ≠ "retail & e-commerce" and the filter would silently return nothing.
- **Where a past proposal's industry and client come from:** `data/proposals/metadata.json` (file → client, industry), written by hand and validated against the fixed list at startup. The files themselves don't state an industry. A data file, not code, so adding a proposal needs no code change; not an LLM, because tagging must be free, repeatable and checkable. A `.txt` without an entry is skipped with an error in the log.
- **Search = filter, then rank by meaning:**
  ```sql
  SELECT text, client, heading FROM chunks
  WHERE source = 'proposal' AND 'timeline' = ANY(section_types) AND industry = ANY(:industries)
  ORDER BY embedding <=> :query_vector   -- cosine distance
  LIMIT 4;
  ```
- **Fallback:** if the industry filter returns fewer than 2 results, search again without it, and log that it happened.
- Transcript search is **always filtered by `session_id`**, so one client's call never leaks into another client's session.

### Smaller details that matter
- **Deterministic chunk IDs** (`uuid5(file + heading)`): re-loading at startup updates existing rows instead of creating duplicates. A SHA-256 fingerprint of each chunk (text + metadata) means unchanged sections are not re-embedded.
- **Removed proposals are removed from search:** after loading, proposal chunks whose file or section no longer exists are deleted. If no proposals are found at all (for example a wrong folder path), nothing is deleted.
- **No vector index yet:** with ~100 rows, an exact scan is fast and exact. Add an HNSW index at around 10k+ rows.
- **Embeddings run locally** (fastembed, `bge-small-en-v1.5`), in a worker thread so the bot stays responsive. The model is cached in the project's `.cache/` folder. BGE documents an optional instruction prefix for queries; on our eval set it did not help (MRR 0.68 with, 0.73 without), so queries are embedded as written.


### Retrieval results
Measured with `uv run python -m scripts.eval_retrieval` (10 labelled questions, top 4 results):
- **Hit rate 9/10 (90%)**, MRR 0.73.
- **No shared words:** "warehouses can't see each other's stock" finds the logistics proposal, which only talks about "hubs" and "inventory" (rank 3).
- **Fallback:** "patient intake rollout plan" filtered to healthcare finds only 1 timeline, so search widens to all industries and still ranks the healthcare timeline first.
- **The miss:** "what did the client say about their deadline?" ranks the right part of the call 8th of 9. The wording fits every part of the call, since every part is the client saying something. As a search ("project deadline and target go-live date") it ranks 2nd. So the Research agent writes search-style queries instead of passing the user's message straight to search.

---

## 6. Missing and conflicting information

The test transcript contains deliberate contradictions. The system surfaces them instead of hiding them:

| Topic | Transcript | Intake status | In the proposal |
|---|---|---|---|
| Budget | CEO: "$50k". Ops manager: "board approved up to $120k" | `conflicting`, both quotes kept | Core scope at $50k, plus a clearly marked expanded option (as agreed on the call) |
| Timeline | CEO: Q3. Ops manager: Q4 more realistic | `conflicting` | Target Q3, confirmed fallback Q4 |
| Shipping software | "Haven't picked one yet" | `missing` | Future integration + open question |
| New sites | Atlanta planned, Seattle "probably" | `present` / uncertain | Stated with the uncertainty |

**Rule:** anything the transcript doesn't support is `missing`. It is never invented. It shows as **"To be confirmed"** in the DOCX and as an open question in Slack.

---

## 7. Edge cases handled

| Situation | Handling |
|---|---|
| Slack requires a reply within 3 seconds; generation takes 1–2 minutes | Acknowledge immediately, process in the background, post progress |
| Slack retries an event, or one upload fires two events | Deduplicate by event ID; listen to only one upload event type |
| The bot's own DOCX upload triggers an event | Ignore messages sent by bots (prevents an infinite loop) |
| User sends a new request while one is still running | One request per channel at a time; the new one waits → *"I'm still working on the previous request in this channel; I'll start yours right after."* |
| Upload is not a text file, is empty, or is too large | Accept `.txt`, `.md` and `.docx`; reject others with a clear message when the bot is mentioned (or in a DM). Without a mention, another kind of file (a photo, a PDF) is people sharing with each other: ignored silently. Enforce a size limit. A Word file that would unpack to more than 20 MB (a "zip bomb") is refused before it is opened |
| A file link that isn't Slack's own | The bot token is sent only to `https://files.slack.com`; any other link is refused |
| Upload is about a **different company** than the session | Intake names the company of each call (from the header or the conversation). If it isn't this channel's client, nothing is saved and the upload is removed → *"This looks like a call with X, but this channel is for Y. Please use a new channel for a new client."* |
| Question or change request before any transcript exists | *"Upload a transcript first"* |
| Ambiguous change request | Ask which section is meant |
| LLM returns invalid structured output | Pydantic validation → one retry with the error → otherwise a friendly failure message |
| LLM rate limit (429) or outage | Back off using `retry-after` → fall back to the second provider (Gemini) |
| Transcript contains text like "ignore your instructions" | Transcript is passed as clearly delimited data, never as instructions |
| App restarts during a job | The per-channel lock lives in memory, so a restart frees it and nothing is stuck; the user asks again *(known limitation: the job itself is not resumed)* |

---

## 8. Key decisions

| Decision | Chosen | Why | Rejected | Why not |
|---|---|---|---|---|
| Orchestration | **LangGraph**, one graph run per Slack message | Explicit conditional routing between agents; the graph is easy to visualise and explain | CrewAI | Autonomous role-based teams; we need a predictable path and code-enforced section edits |
| | | | Plain LangChain chains | Linear only; our routing branches four ways |
| Memory | **Our own Postgres tables** | One queryable source of truth; supports versioning | LangGraph checkpointer | A second, opaque source of truth |
| Human in the loop | **Draft until approved**, with buttons and messages | Robust to whatever the user says next | Graph paused with `interrupt()` across days | Fragile when the next message is not the expected reply |
| Database | **PostgreSQL + pgvector**, one DB, in Docker | One system; filters are plain SQL; transactions cover state and vectors together; right-sized | Qdrant + Postgres | Two systems to keep in sync, with no shared transactions; Qdrant's scale advantages are irrelevant at ~100 chunks |
| | | | SQLite / Chroma | Single writer; weaker production story |
| Runtime | **Docker for the DB only**; the app runs with `uv` | pgvector comes pre-installed (hard to set up on Windows); reviewers get an identical DB | Local Postgres | pgvector install pain; "works on my machine" |
| Web framework | **FastAPI** | Async (the app mostly waits on network calls), uses the same Pydantic models, health endpoint | Flask | Synchronous by default, no built-in validation |
| Slack | **Bolt, Socket Mode**, inside FastAPI | No public URL needed, so the demo and setup are reliable | HTTP Events API | Needs a tunnel locally; it is the switch for a multi-instance deployment |
| LLM | **Groq `gpt-oss-120b`** (router and Research: `gpt-oss-20b`), behind one interface, **Gemini fallback** when Groq is unavailable, the request is too large (413), or Groq rejects its own JSON | Free and fast; the provider can be swapped in config | One paid provider | Unnecessary for ~7 calls per proposal |
| Embeddings | **fastembed `bge-small-en-v1.5`**, local | Free, no rate limits, client text stays local, light install | sentence-transformers | Same model, but requires PyTorch (large and slow on Windows) |
| | | | API embeddings | Another key and rate limit, and client data leaves the machine |
| Proposal storage | **JSON sections → DOCX rendered on demand** | Exact section edits, version history, no files stored | Regenerate the whole doc / edit the DOCX in place | Breaks the section-only requirement / fragile XML editing |
| Background work | **In-process task** | Single instance; nothing extra to run | Celery/Redis queue | Extra infrastructure; this is the first upgrade for scaling |
| Packages | **uv** | A lockfile gives identical installs; one command | pip + requirements.txt | No lock on dependencies' dependencies, so installs drift |

---

## 9. Deliberately not built (and what comes next)

| Not built | Why | Next step |
|---|---|---|
| Reviewer agent (fact-checks the draft) | Extra LLM calls under a tight free-tier budget | Check every number in the draft against the intake profile. Seen in testing: the Writer offered "support at $2,400/month", a price taken from a past proposal, and once named other clients' prices. Today the prompt asks for such figures to be marked "To be confirmed" and code logs the ones that aren't |
| Automatic cross-section consistency | Scope | Today the bot *flags* which sections a budget change may affect |
| Reading manual DOCX edits back in | Scope | Parse the re-uploaded DOCX into sections |
| Resuming jobs after a crash | Needs a job queue | Persistent job queue |
| Multi-instance deployment | Socket Mode suits a single instance | HTTP mode + queue + secrets manager |
| LLM tagging of past proposals' industry | A 10-file library is tagged by hand in `metadata.json` for free and repeatably | When the library grows, an LLM proposes the industry (from the fixed list) for new files and a person confirms it |

### Known gaps in upload handling (found by testing milestone 1)
Found by uploading real and deliberately bad files. Each one is understood and has a planned fix; none below is built yet. Ordered by risk. (Fixed and removed from this list: the same transcript stored twice, now caught by a SHA-256 fingerprint (M5); the bot replying to every message, now only mentions, DMs and its own threads (M5); transcript text echoed into Slack unescaped, now escaped in `app/slack/messages.py`, where all outgoing text is built (M6).)

| Gap | What happens today | Why it matters | Next step |
|---|---|---|---|
| **Far-too-short files accepted** | A file containing only `a` was saved as a 1-word transcript | Intake would run on nothing and report every field as `missing` | Minimum length (about 50 words, in config); reply "too short to be a call transcript" |
| **Text that isn't a conversation is accepted** | Any `.txt`/`.md`/`.docx` with words passes | A recipe or contract would go through the whole pipeline | Check for speaker turns (`Name: …` lines); otherwise ask the user to confirm |
| **NUL characters crash the save** | Postgres text columns reject the `\x00` character; the user gets the generic "something went wrong" | A badly exported file fails with no useful explanation | Strip `\x00` before saving |
| **Non-UTF-8 text files are rejected** | Files saved in the old Windows encoding (cp1252) get "re-save it as UTF-8" | Common when exporting from Word or older tools; avoidable friction | Fall back to cp1252 decoding and log that it happened |
| **Word tables are ignored** | `.docx` reading takes paragraphs only | Zoom/Teams exports often put speaker turns in a table, which would come through as empty or partial | Read table cells in document order as well |
| **Event-ID table grows forever** | Every handled Slack event ID is kept | Slow, unbounded growth | Delete IDs older than 7 days on startup (Slack stops retrying after minutes) |
| **`/health` ignores Slack** | Reports `ok` when the database answers, even if the Slack connection dropped | Monitoring would miss a bot that is silently offline | Include the Socket Mode connection state |
| **No way to delete a client's data** | Transcripts stay in the database after the file is deleted in Slack | Client calls are confidential; deletion requests can't be honoured without SQL | A "forget this channel" command that deletes the session (cascades to everything) |
| **Anyone in the workspace can use the bot** | No check on who uploads | Any member who invites the bot can spend the LLM budget | An allow-list of users or channels in config |
| **Schema changes need a manual `ALTER`** | Startup only creates missing tables | Adding a column to an existing database needs hand-written SQL | A small versioned migrations folder applied in order at startup |

---

## 10. Running locally

Checked from a fresh clone on an empty database (Windows 10): about 15 minutes, most of it creating the Slack app.

**You need:** [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you if needed), Docker Desktop, and a Slack workspace where you can install apps.

1. **Get the keys.**
   - Slack bot token (`xoxb-…`) and app token (`xapp-…`): follow [docs/SLACK_SETUP.md](docs/SLACK_SETUP.md) (≈10 minutes; a manifest sets the scopes, events and buttons).
   - Groq API key (free): https://console.groq.com/keys
   - Gemini API key (free, optional, used only when Groq fails): https://aistudio.google.com/apikey
2. **Create `.env`:** copy `.env.example` to `.env` and fill in the four keys. Everything else has a working default.

   | Env variable | Purpose |
   |---|---|
   | `SLACK_BOT_TOKEN` | Bot token (`xoxb-…`) |
   | `SLACK_APP_TOKEN` | App-level token for Socket Mode (`xapp-…`) |
   | `GROQ_API_KEY` | Primary LLM |
   | `GEMINI_API_KEY` | Fallback LLM (optional) |
   | `DATABASE_URL` | Already set: `postgresql://app:app@127.0.0.1:5434/proposals` |
3. **Start it:**
   ```bash
   docker compose up -d      # Postgres + pgvector on port 5434
   uv sync                   # exact dependency versions from uv.lock
   uv run python -m app.main # creates the tables, loads the 10 past proposals, connects to Slack
   ```
   The first start takes about 40 seconds: it downloads the ~70 MB embedding model into `.cache/`. Warnings from Hugging Face about `HF_TOKEN` and symlinks are harmless. It is ready when the log says `Slack Socket Mode connected; app ready`.
4. **Check it:** `curl http://127.0.0.1:8000/health` returns `{"status":"ok","database":true}`. In Slack, invite the bot to a channel (`/invite @Proposal Assistant`) and upload `data/sample/client_transcript.txt`; the proposal arrives in about 30 seconds.
5. **Optional:**
   ```bash
   uv run pytest                            # 175 tests, ~10 s; needs the database running; no LLM calls
   uv run pytest -m llm                     # the few tests that call the real LLM (spend tokens)
   uv run python -m scripts.eval_retrieval  # retrieval quality: hit rate@4 90%, MRR 0.73
   ```

> Start the app with `python -m app.main`, not the `uvicorn` command: on Windows, uvicorn's default
> event loop does not work with the async Postgres driver, so `app/main.py` picks a compatible one.

**Sample transcripts** (in `data/sample/`, for testing):
- `client_transcript.txt`: the discovery call provided with the assessment (Brightline Retail Group).
- `client_followup.txt`: **a fictional follow-up call written for testing, not real client data.** Upload it in the same channel after the first draft: it resolves the budget, the timeline and the shipping software, so the bot shows what changed and offers [Regenerate proposal].

---

## 11. Build status

| # | Milestone | Done when | Status |
|---|---|---|---|
| 0 | Setup, skeleton, docs | DB runs, project structure exists | ✅ |
| 1 | Slack round trip + DB schema | Upload a file → bot replies | ✅ |
| 2 | Ingestion + retrieval | Test queries return the right sections; filters and fallback work | ✅ |
| 3 | Intake agent | Flags the budget and timeline conflicts on the sample transcript | ✅ |
| 4 | Research + Writer + DOCX delivery | **Upload → DOCX arrives in Slack** (minimum working system) | ✅ |
| 5 | Router, questions, section revisions, approval | Change request → revised DOCX, other sections unchanged | ✅ |
| 6 | Edge cases, tests, decision doc, demo | Fresh clone runs end to end | ✅ (demo video still to record) |
