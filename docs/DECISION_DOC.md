# Decision document

A Slack bot that turns a discovery-call transcript into a tailored DOCX proposal, using ten past proposals as reference. Setup and usage: [README](../README.md).

## 1. Architecture

```
Router ─┬─ new transcript ─► Intake ─► Research ─► Writer ─► save ─► DOCX ─► Slack
        ├─ follow-up call ─► Intake ─► "what changed" + [Regenerate]
        ├─ question ───────► Research ─► answer with checked quotes
        └─ change request ─► Writer (named sections only) ─► merge by ID ─► DOCX
```

**Four agents, one job each.** *Router* decides what the user wants (code for uploads and buttons, a small model for free text). *Intake* extracts client facts with a status and a quote. *Research* chooses its own searches through tool calling. *Writer* plans the outline and writes, or rewrites only the named sections. They never talk freely: each returns a typed answer that code validates. Only Research acts in a loop; Intake and Writer are single calls on purpose, because that is cheaper and easier to test.

**The database is the memory.** Each message is a fresh run that loads from and saves to Postgres, so a restart loses no saved work. **The proposal is stored as data**, not as a file, so one section can change while code copies the rest.

## 2. Key decisions

| Decision | Why | What I gave up |
|---|---|---|
| **LangGraph**, not CrewAI | Fixed, testable paths instead of agents deciding freely | Some setup code |
| **Own Postgres tables** as memory, not LangGraph's checkpointer | One readable source of truth, with version history | Automatic pause and resume |
| **pgvector only**, not Qdrant + Postgres | About 100 chunks: one database, filters in plain SQL | Features for very large scale |
| **One chunk per proposal section**; 5-turn windows for calls | A section is a complete idea; a question stays with its answer | Very long sections would need splitting |
| **Code enforces the rules that matter** | Quotes must exist in the call, open questions are built from statuses, untouched sections are copied | Some correct facts are flagged when the model misquotes |
| **Structure planned by the Writer, completeness checked by code** | The prompt doesn't list required sections. The answer format has a general list of section labels, and a retry names what is missing | One extra call when a section is missing |
| **Groq (gpt-oss) with Gemini as backup** | Free and fast; about 13–17K tokens per proposal | Groq rejected its own JSON in about 3 of 8 Writer calls in testing, so the backup matters |
| **Local embeddings** | Free, no rate limit. (Transcripts still go to Groq or Gemini for extraction and writing) | Slightly weaker search than large paid models |
| **Socket Mode, one process** | No public URL; a simple lock keeps one request per channel | Running several copies |

**What testing changed**
- **Scores from different searches don't compare.** An off-topic search scored 0.73 and beat the right answer at 0.59. Evidence now takes the best hit of each search first.
- **A safety check trapped the user.** After a failed upload, the duplicate check refused the same file. A failed upload is now undone completely.
- **My first retrieval score was flattering.** It said 90%, but picking at random would have scored 52% on the same test. The check now reports both: 7 of 8 against 31% at random, on a very small set.

## 3. What is unfinished, and why

| Not done | Why | Effect today |
|---|---|---|
| **Reviewer agent** that fact-checks the draft | Time and the free token limit | The Writer's own text is not checked. Seen in one test draft: a budget total $10,000 too high, an unmarked past price, and "a newly opened fifth location" that doesn't exist. Code only logs reused prices, so a person must review every draft |
| **Checking who said a quote**, and that it supports the fact | Found late | Only the words are checked |
| **Adding or removing sections** | The change flow works on existing sections | The bot says so |
| **Renamed items** in "what changed" | Needs matching by meaning | "Shipping software" → "ShipStation" shows as new |
| **More upload checks:** very short files, Word tables, old text encodings | Lower risk than the core flow | Such files are accepted, read partly, or refused |
| **Resuming a job after a crash** | Needs a job queue | A first upload can be sent again. A follow-up call interrupted mid-way is refused as a duplicate |
| **Access control and deleting a client's data** | Out of scope for a demo | Anyone in the workspace can use the bot; deletion is manual |
| **Hour-long calls** | The sample call is short | They may exceed Groq's free per-minute limit and go to Gemini; not tested |

## 4. What I would do next

1. The Reviewer agent, and "To be confirmed" added by code to any copied price.
2. A larger test set with expected facts, run on every prompt change.
3. Production shape: a job queue, HTTP mode with several instances, access control, data deletion, and alerts when the backup model is used often.
