# Proposal Assistant: decision document

A Slack bot that turns a discovery-call transcript into a tailored DOCX proposal, using ten past proposals as reference. The consultant can ask questions about the call, change one section at a time, approve a draft, and add a follow-up call days later. Full design: [README.md](../README.md). Every decision as it was made, with measurements: [DECISIONS.md](DECISIONS.md).

## 1. Architecture

```
Slack (Socket Mode) ─► handler: is it for me? duplicate event? ─► one LangGraph run per message
   Router ─┬─ new transcript ─► Intake ─► Research ─► Writer ─► save vN ─► DOCX ─► Slack
           ├─ follow-up call  ─► Intake ─► "what changed" + [Regenerate]
           │                        └─► another client's call? not added; "use a new channel"
           ├─ question        ─► Research (question mode) ─► answer with checked quotes
           └─ change request  ─► Writer (named sections only) ─► merge by ID ─► vN+1 ─► DOCX
PostgreSQL + pgvector: sessions, transcripts, client profile, proposal versions, messages, chunks
```

Three rules hold it together:
1. **Each agent has one job** and returns typed output that is validated with Pydantic, retried once with the error, then fails politely.
2. **The database is the memory.** Each Slack message is a fresh run that loads what it needs from Postgres and saves the result. Restarting the bot loses nothing (shown live: a question and a revision worked after a restart).
3. **The proposal is data, not a file.** JSON sections are stored per version and rendered to DOCX on demand. That is what makes "change only this section" exact.

**Agents.** *Router*: code for uploads, buttons and "no transcript yet"; a small model only for free text. *Intake*: client facts, each with a status (`present` / `missing` / `conflicting`) and verbatim quotes. *Research*: tool calling over pgvector; the model picks searches and filters, code runs them, capped at 5. *Writer*: plans the outline from similar past proposals and writes it; for a revision, rewrites only the named sections.

## 2. Key decisions and trade-offs

| Decision | Why | What we gave up |
|---|---|---|
| **LangGraph, one run per message; our own Postgres tables as memory** (not the LangGraph checkpointer) | One queryable source of truth with version history; the graph is easy to draw and test | Automatic pause and resume |
| **Draft until approved** (not a graph paused with `interrupt()`) | In Slack the next message can be anything, days later; a graph waiting for one reply is fragile | The textbook interrupt demo |
| **pgvector only** (not Qdrant + Postgres) | ~100 chunks; one database, filters in plain SQL, shared transactions | Scale features we don't need |
| **"Only that section changes" enforced by code** | The Router names the sections and code checks they exist; the Writer sees only those sections; code merges by ID and copies the rest. A test proves the others are byte-identical | A request that needs another section's text can't see it; the bot suggests related sections instead |
| **"Don't guess" enforced by code** | Every quote is checked word for word against the transcript; a fact without one becomes "unverified". Open questions are built by code from the statuses, and unknowns appear in the DOCX as yellow "To be confirmed" | Some correct facts are flagged when the model misquotes |
| **Structure reasoned, completeness checked** | The Writer's prompt never names the required sections; code checks the result has a summary, solution, timeline, budget and next steps, and retries once | One extra call when a section is missing |
| **Free models: Groq gpt-oss-120b, gpt-oss-20b for routing and search, Gemini fallback** | No cost; Research uses a separate rate limit. Measured: ~13–17K tokens per proposal, ~4K per revision | Groq's strict JSON mode failed in about 3 of 8 Writer calls in testing, so the fallback matters |
| **Local embeddings (fastembed bge-small)** | Free, no rate limit, client text stays on the machine | Slightly weaker retrieval than large API models |
| **Socket Mode, single process, work in an in-process task; one request at a time per channel** | No public URL, so setup and the demo are reliable; an in-process lock stops two revisions starting from the same version | Horizontal scaling; a crash loses the request in flight |

**Security, in one line:** transcripts are fenced as data in every prompt; outside text posted to Slack is escaped (a transcript can't `@channel`); the bot token goes only to `files.slack.com`; a Word file that would unpack past 20 MB is refused; the database listens on this computer only.

**A failed request leaves nothing half-done:** a version saved before rendering or delivery failed is removed (once the DOCX has reached the user, it is kept), and so is a transcript from a failed upload, so "try again" always works. Two lessons from live testing changed the design. **Search scores from different queries don't compare:** an off-topic search scored 0.73 and beat the right answer at 0.59, so question evidence is kept in the order found. **A safety check can trap the user:** after a failed upload, the duplicate check refused the re-upload, so a failed upload is now not kept.

## 3. What's unfinished, and why

| Not done | Why | Effect today |
|---|---|---|
| **Reviewer agent** (fact-check the draft) | Extra calls against a ~200K tokens/day free budget | The Writer sometimes copies a past client's price without a "To be confirmed" mark. Code logs each one; it does not block |
| **Quote speaker check** | Found in the last demo | A quote's words are verified, not who said them. Live, Marcus's words were credited to Jenny once |
| **Renamed items in "what changed"** | Found in the last demo | "Shipping software" (missing) renamed "ShipStation" shows as *new* instead of *missing → present* |
| **Adding or removing a section** | A revision rewrites existing sections by ID; a new section needs a place in the outline and a new ID, and removal must keep the required ones | "Add a risks section" gets the "which section?" reply, which now says adding or removing isn't supported yet |
| **Different companies in the very first upload** | The warning compares each call with the channel's saved client; before the first proposal there is none | Two clients' calls uploaded together at the start are read as one client |
| **Upload checks:** minimum length, "is this a conversation?", NUL characters, old Windows encodings, Word tables | Found by testing; each documented with a fix in the README | Bad files get a generic error or go through |
| **Crash recovery, several instances, deleting a client's data** | Need a job queue, HTTP mode and a deletion command; out of scope for a single-instance demo | A crash mid-request needs the user to ask again; deletion is manual SQL |

## 4. What I'd do next

1. **Reviewer agent**: check every number and name in the draft against the client facts, and add "To be confirmed" in code instead of logging.
2. **Trust fixes from the demo**: check the speaker of each quote; match renamed items in "what changed".
3. **A per-channel lock in the database** (today it is in-process, which is right for one process but not for several), and the different-company check for calls uploaded together at the start.
4. **Production shape**: Slack HTTP mode behind a load balancer, a Postgres-backed job queue (so a crash resumes), secrets from a manager, `/health` that also checks Slack.
5. **Quality measurement**: a small set of transcripts with expected facts, run on every prompt change, so prompt edits are judged by numbers (in this build, a prompt edit that made quotes shorter broke quote checking, and only a live run caught it).
