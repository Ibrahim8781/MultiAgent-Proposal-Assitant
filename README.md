# Proposal Assistant

A Slack bot that turns a client discovery-call transcript into a tailored **DOCX proposal**, using past proposals as reference. The consultant can ask questions about the call, change one section at a time, approve a draft, and come back days later to continue.

- **Architecture, trade-offs and what is unfinished (2 pages):** [docs/DECISION_DOC.md](docs/DECISION_DOC.md)
- **Where each requirement is met:** [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md)
- **Decision log kept during the build:** [docs/DECISIONS.md](docs/DECISIONS.md)

## 1. Run it locally

About 15 minutes, most of it creating the Slack app. Checked from a fresh clone on Windows 10.

**You need:** [uv](https://docs.astral.sh/uv/) (it installs Python if needed), Docker Desktop, and a Slack workspace where you can install apps.

1. **Get the keys.**
   - Slack bot and app tokens: follow [docs/SLACK_SETUP.md](docs/SLACK_SETUP.md) (a manifest sets everything up).
   - Groq API key (free): https://console.groq.com/keys
   - Gemini API key (free, strongly recommended: it takes over when Groq fails): https://aistudio.google.com/apikey
2. **Copy `.env.example` to `.env`** and fill in the keys.

   | Variable | Purpose |
   |---|---|
   | `SLACK_BOT_TOKEN` | Bot token (`xoxb-…`) |
   | `SLACK_APP_TOKEN` | App-level token for Socket Mode (`xapp-…`) |
   | `GROQ_API_KEY` | Main LLM provider |
   | `GEMINI_API_KEY` | Backup LLM provider |
   | `LLM_MAIN_MODEL`, `LLM_ROUTER_MODEL`, `LLM_FALLBACK_MODEL` | Already set: which models to use |
   | `DATABASE_URL`, `EMBEDDING_MODEL`, `LOG_LEVEL` | Already set: working defaults |

3. **Start it.**
   ```bash
   docker compose up -d        # Postgres + pgvector on port 5434
   uv sync                     # exact versions from uv.lock
   uv run python -m app.main   # creates tables, loads the past proposals, connects to Slack
   ```
   The first start also downloads a ~70 MB embedding model. It is ready when the log says `Slack Socket Mode connected; app ready`. Use this command, not the `uvicorn` one: on Windows, uvicorn's default event loop doesn't work with the async Postgres driver.
4. **Try it.** In Slack, `/invite @Proposal Assistant` to a channel and upload `data/sample/client_transcript.txt`. The proposal arrives in about 30 seconds. Then try:
   - `@Proposal Assistant what did the client say about their deadline?`
   - `@Proposal Assistant make the timeline section more detailed`
   - upload `data/sample/client_followup.txt` (a **fictional** follow-up call written for testing)
5. **Tests** (they need the database running and `.env` filled in, and use the same local database, so don't run them during a demo).
   ```bash
   uv run pytest                            # 227 tests, no LLM calls
   uv run pytest -m llm                     # the few that call the real models
   uv run python -m scripts.eval_retrieval  # retrieval check
   ```

## 2. How it works

```
                       ┌─ new transcript ──► Intake ──► Research ──► Writer ──► DOCX ──► Slack
Slack message ──► Router ─ question ────────► Research (answers from evidence) ─────────► Slack
                       └─ change request ───► Writer (only the named section) ──► DOCX ──► Slack

         Everything is remembered in one PostgreSQL database (pgvector for the search).
```

1. **Each agent has one job** and returns a typed, validated answer (Pydantic).
2. **The database is the memory.** Each Slack message is one fresh LangGraph run that loads what it needs and saves the result.
3. **The proposal is data, not a file.** It is stored as sections and rendered to DOCX on demand, which is what makes "change only this section" exact.

| Agent | Job | How |
|---|---|---|
| **Router** | Decide what the user wants | Code for uploads and buttons; a small LLM call only for free text |
| **Intake** | Transcript → client facts | Each fact is `present`, `missing` or `conflicting`, with a quote. Code checks that the quote is in the call; if not, the fact becomes "unverified". Stakeholder names are checked against the call too |
| **Research** | Find evidence | **Tool calling:** the LLM chooses up to 5 searches and their filters; code runs them. For a question, it answers from what it found |
| **Writer** | Write or revise | Plans the outline from similar past proposals. For a change, it returns only the named sections |

**A new upload never overwrites a draft.** In a channel that already has one, the bot lists what the new call changed and offers **[Regenerate proposal]**. Every document is a draft until someone clicks **[Approve]**.

### Where to look in the code

| Path | What |
|---|---|
| `app/graph.py` | The whole flow; start here |
| `app/agents/` | One file per agent, prompt included |
| `app/models.py` | The typed contracts between agents |
| `app/rag/` | Chunking, embeddings, vector search, loading past proposals |
| `app/slack/` | Event handling, file checks, all message text |
| `app/llm.py` | The only place that calls an LLM: retries, validation, fallback |
| `app/db/` | Schema and SQL |
| `app/render/` | Proposal data → DOCX |

## 3. Retrieval

| Source | Chunking | Why |
|---|---|---|
| 10 past proposals (loaded at startup) | One chunk per section: 70 chunks, the largest 220 tokens | A section is one complete idea, and the Writer works section by section |
| Uploaded transcripts | Windows of 5 speaker turns, overlapping by 1 | Keeps a question and its answer together |

- **Metadata:** source, session, client, industry (a fixed list of 8) and section types. A heading like `TIMELINE AND COST` gets two types, so either search finds it.
- **Search = filter, then rank by meaning** (`ORDER BY embedding <=> query`, cosine distance). The Research agent picks the filters. If an industry filter leaves fewer than 2 results, the search widens to all industries.
- **Transcript search always needs a session**, so one client's call can't appear in another client's channel.
- **The Writer gets the best hit of every search first**, not the highest scores overall: scores from different searches don't compare.
- **Reloading is safe:** fixed chunk IDs and fingerprints mean nothing is duplicated and unchanged text isn't embedded again.

**Check** (`scripts/eval_retrieval.py`, 10 hand-written queries, top 3): ranking found the right chunk in **7 of 8** cases, where picking at random would find about 31%. The other 2 queries only test the filter, since everything left after filtering is right. This is a sanity check, not a benchmark. The miss is instructive: "what did the client say about their deadline?" resembles every part of a call, so the Research agent writes its own search phrases instead of using the user's words.

## 4. Edge cases handled

| Situation | What happens |
|---|---|
| Slack wants an answer within 3 seconds | Acknowledged at once; the work runs in the background with progress messages |
| Slack sends an event twice, or the bot sees its own upload | Event IDs are stored; messages from bots are ignored |
| Speakers disagree (budget $50k or $120k; Q3 or Q4) | Both versions are kept and shown as "To be confirmed", highlighted yellow in the DOCX |
| The same transcript again | "I already have this transcript" |
| A call with a different client | Not added; the bot asks for a new channel |
| A second request while one is running | It waits its turn, and the user is told |
| An unclear change request | The bot asks which section |
| Wrong type, empty, too big, or a Word file that unpacks to over 20 MB | Refused with a reason |
| Invalid LLM answer | One retry with the error, then a polite failure message |
| Groq is down, rate-limited, or rejects its own output | The same request goes to Gemini |
| A request fails halfway | Its saved transcript, facts and undelivered version are undone, so trying again works |
| The bot restarts during a first upload | Uploading the file again picks the work up |
| Instructions hidden in a transcript | Transcripts are fenced as data and the answer must fit a fixed form; this reduces the risk but can't remove it |

**Known gaps** (very short files accepted, Word tables ignored, no data-deletion command, and others) are in the [decision document](docs/DECISION_DOC.md#3-what-is-unfinished-and-why).
