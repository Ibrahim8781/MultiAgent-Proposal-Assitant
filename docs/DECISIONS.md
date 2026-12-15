# Decision log

What was decided during the build, why, and what was given up, in the order it happened. Later entries can replace earlier ones. The short version is in [DECISION_DOC.md](DECISION_DOC.md). "M1" to "M6" are the build steps: Slack and database, retrieval, Intake, Research and Writer, questions and changes, hardening.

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

### 2026-12-14: Duplicate Slack events: claimed in Postgres, at most once
- **Why:** one `INSERT … ON CONFLICT DO NOTHING RETURNING` checks and records the event ID atomically, and survives restarts (an in-memory set would not). The ID is claimed *before* the work, so a retry never runs a job twice.
- **Gave up:** if the app crashes mid-job the event is already claimed; the user has to upload again. Two proposals for one upload would be worse.

### 2026-12-14: Ignore every bot, not only our own
- **Why:** Bolt already drops the bot's own events, but another bot posting files could start paid LLM work. Any `bot_id` or `bot_message` event is ignored.

### 2026-12-14: Schema applied with `CREATE … IF NOT EXISTS` on startup, no migration tool
- **Why:** no ORM, so Alembic would be a heavy extra dependency; idempotent DDL is enough while the schema is new.
- **Gave up:** a column added to an existing table needs a hand-written `ALTER` (already needed for the planned transcript fingerprint). Next step in the decision document.

### 2026-12-14: Windows event loop forced to `SelectorEventLoop`
- **Why:** psycopg's async mode does not support the Proactor loop that uvicorn (and pytest-asyncio) use on Windows; the app would crash on startup. Set via `uvicorn.run(loop="asyncio:SelectorEventLoop")` and a `pytest_asyncio_loop_factories` hook in `tests/conftest.py`.
- **Gave up:** the app must be started with `python -m app.main`, not the `uvicorn` CLI (documented in the README).

### 2026-12-14: Upload receipt names the company from the `Company:` header line
- **Why:** the M1 acceptance wanted "Brightline" in the reply, but extracting the client is Intake's job (M3). A best-effort read of the header (first 15 lines only) gives a useful receipt; it falls back to the filename. `sessions.client_name` is left for Intake to set.
- **Gave up:** the exact PLAN wording; the reply is "Got the Brightline Retail Group transcript (1,038 words)."

### 2026-12-14: Slack file download and text extraction live in `app/slack/files.py`
- **Why:** they deal with Slack's file objects, so they belong at the Slack boundary; the pure parts are unit-tested and the handler stays thin. Rejected: inside the handler (breaks "handlers only") or a new top-level module (outside the agreed layout). CLAUDE.md layout updated.

### 2026-12-14: Upload gaps found in testing are documented, not built
- **Why:** my decision. Testing found that identical content uploaded twice is stored twice and that a 1-word file is accepted; a review found 12 more (unescaped transcript text echoed into Slack is the riskiest). All are listed with fixes in the decision document so M2 can start on time.

### 2026-12-14: A chunk carries a list of section labels (`section_types text[]`)
- **Why:** `proposal_retail.txt` has one section, "TIMELINE AND COST", covering two topics. With a single label, budget searches would never find it. Search uses `'budget' = ANY(section_types)`.
- **Gave up:** nothing real. The schema changed; the dev `chunks` table was empty and was dropped so startup recreates it (no migration tool, see above).

### 2026-12-14: Past-proposal industry and client from `data/proposals/metadata.json`
- **Why:** the files don't state an industry. A hand-written data file is free, repeatable and checked against the fixed industry list at startup (a typo fails loudly instead of silently breaking filters). Data, not code, so adding a proposal needs no code change. The client name is copied from each file's own header.
- **Rejected:** LLM tagging (costs tokens, can answer differently each run; listed as future work in the decision document); a dict in Python (mixes data into code).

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
- **Why:** an LLM can invent a quote and still sound confident. Matching ignores case, punctuation and spacing, and needs whole words. A fact left with no quote stays in the profile but becomes an open question ("unverified"), so it is checked by a person, not silently trusted or silently lost. My choice over retrying the LLM (costs tokens; a paraphrase is not a reason to fail).
- **Seen live:** the model paraphrased some quotes on early runs; the check dropped them. Prompt now says quotes are checked word for word and header facts quote the header ("Transcript header" as speaker). After that, 0 drops.
- **Gave up:** the speaker name is not verified, only the words.

### 2026-12-14: Open questions built by code, not by the LLM
- **Why:** derived from the statuses (missing, conflicting, unverified, empty industry), so none can be skipped or invented. Free and unit-tested.

### 2026-12-14: Industry is a list from the fixed vocabulary, primary first
- **Why:** my choice. A company can span two (Brightline: retail, distribution); the list can be passed straight into the search's `industries` filter, which already uses `industry = ANY(...)`.

### 2026-12-14: Groq strict JSON schema; one validation retry; Gemini only on "unavailable"
- **Why:** strict mode makes Groq generate only schema-shaped output (constrained decoding, gpt-oss models). Pydantic still validates everything, because the Gemini fallback has no strict mode. Groq's own client already retries 429/5xx twice, honouring `retry-after` up to 60 s, so we don't write backoff ourselves. Gemini is tried only for rate limit, connection and server errors; a 400 (bad request) is a bug and is raised, not hidden.
- **Gave up:** a daily-limit 429 waits longer than 60 s, so it goes straight to Gemini.

### 2026-12-14: Intake runs on upload in M3 and posts a summary
- **Why:** my choice. The milestone is visible in Slack now (receipt → "Reading the call…" → facts + open questions) instead of only in a test. Costs one LLM call per upload (~4–5K tokens). The summary escapes `&`, `<`, `>` now, because it repeats client text; the older replies are escaped in M6.

### 2026-12-14: Research is a capped tool-calling loop, not one call
- **Why:** Groq's docs list no parallel tool calls for gpt-oss-120b/20b, so one reply can ask for only one search. My choice over "one tool taking a list of searches" (really structured output wearing a tool's name) and "Research on Gemini" (backup provider on the normal path).
- **Guards (in code):** at most 5 searches, then continue with what was found (never fail on the cap); a repeated search (same tool, query, filters, ignoring case and spacing) is skipped and counted; invalid tool arguments are validated with Pydantic, skipped and counted. If no past-proposal section was found at all, one fallback search by the client's problem runs, so the Writer always has examples.
- **Small turns:** between searches the model sees only a short summary (client, heading, score, first 120 characters). The full text of the best hits goes to the Writer, not back into the loop.
- **Model:** `gpt-oss-20b`, which has its own rate limit, so Research doesn't eat the Writer's tokens per minute.
- **Measured:** 5 searches, 1.0–1.9K tokens per turn, ~6.5K in total, ~5 s.
- **Gave up:** the README's "1 LLM call" for Research.

### 2026-12-14: The new-proposal path is a LangGraph StateGraph already in M4
- **Why:** my choice. If M5 is cut, the submission must still use LangGraph as the README promises. A straight line: intake → research → writer → save → render; M5 only adds the Router in front. Nodes close over the database pool, so the state holds plain data, and there is no checkpointer (see "Memory" above).
- **Slack progress:** the handler streams the graph (`stream_mode="updates"`) and posts a message as each step finishes.

### 2026-12-14: Required sections live in code only; the Writer plans the outline
- **Why:** the brief forbids a hardcoded structure. The Writer's prompt names no sections (a unit test checks this); it plans the outline from the past proposals it is shown. `ProposalDraft` checks that the sections' `section_types` cover executive summary, solution, timeline, budget and next steps. A missing one is a validation error, which LangChain reports as a parsing error, so the usual single retry (with the error naming what is missing) applies.
- **A section can cover several types** ("Timeline and Cost" → timeline + budget), as in the chunks. The cover page is built by code.
- **Section IDs come from code** (slug of the title, made unique), not from the LLM, because M5 replaces sections by ID.

### 2026-12-14: Gemini also takes the request when Groq rejects its own JSON (400 json_validate_failed)
- **Found live:** in strict mode Groq checks the answer itself. About 3 in 8 Writer answers (and one Intake answer) came back as a 400 `json_validate_failed`; the rejected text had broken quote escaping. It is not size: successful Writer calls use ~4.7K tokens.
- **Why Gemini, not a second Groq try:** with a ~35% rejection rate, two Groq tries would both fail about 1 time in 7. Tested by forcing it: Gemini wrote a valid 6-section proposal in 6 s.
- **Rule now:** Gemini gets the request when Groq is unavailable (429/5xx/connection), the request is too large on its own (413, decided in planning), or Groq rejects its own answer. Every other 400 is still raised as a bug.
- **Gave up:** a proposal is sometimes written by the backup model.

### 2026-12-14: The Writer gets the profile without the evidence quotes
- **Why:** keeps the Writer's request small (~1.7–2.4K tokens in), well under Groq's 8K tokens per minute. The quotes are already verified by code and stored.
- **Gave up:** the Writer can't quote the client word for word (the question flow in M5 can).

### 2026-12-14: "To be confirmed" is an inline `[TBC: …]` marker, highlighted yellow by the renderer
- **Why:** the Writer marks unknowns where they occur; the renderer (pure code) turns each marker into a bold, yellow "To be confirmed: …", the look of a reviewer's highlighter (my choice). The bare `[TBC]` the Writer sometimes writes is caught too.
- **Gave up:** a marker written another way ("TBC" without brackets) is not highlighted.

### 2026-12-14: Delivery waits until Slack shows the file
- **Found live:** `files_upload_v2` returns before Slack posts the file, so the open questions appeared above the document. The handler now checks `files.info` every 0.5 s (up to 5 s) until the file is shared in the channel, then posts the questions and the [Approve] button.

### 2026-12-14: Tokens per proposal (measured, M4)
- **Slack run (sample transcript):** Intake 3.0K (Gemini, after Groq rejected its JSON), Research 6.5K over 5 turns (gpt-oss-20b), Writer 3.9K. **About 13.5K tokens**, plus the rejected Groq attempt, which Groq doesn't report. Upload → DOCX in **30 s**.
- **Test run:** Intake 6.5K (2.9K out, mostly reasoning), Research 6.2K, Writer 4.6K: **about 17K**, 69 s.
- **Budget:** gpt-oss-120b's 200K tokens a day covers about 20 proposals (Intake + Writer ≈ 7–11K each); Research uses gpt-oss-20b's separate budget.

### 2026-12-14: Prices and durations from past proposals are marked "To be confirmed"; code logs the ones that aren't
- **Why:** in the first live draft the Writer offered "support at $2,400/month", Northgate's price, as if it were quoted for this client. The Writer's prompt now requires `[TBC: estimate based on similar past projects]` after any price, rate or duration taken from a past proposal, so it is highlighted in the DOCX.
- **Check in code (log only):** any dollar figure in the draft that also appears in a past-proposal section the Writer was shown, in a paragraph, bullet or table cell with no `[TBC]`, is logged as a warning. Unit-tested on the $2,400 case.
- **Measured live (2 Writer runs, Northgate's budget in the evidence):** run 1 marked the $2,400/month and every cost line; run 2 marked only the total, and the check logged 5 unmarked figures. The model follows the rule only some of the time.
- **Also seen in run 2:** the Writer named other clients' prices ("Northgate – $54k, Cornerstone – $48.5k") despite the "never copy another client's name" rule. Another job for the Reviewer agent (future work).
- **Gave up:** a guarantee. Making the check a validation error (retry) or having code add the marker would enforce it; not done, to keep this fix small.

### 2026-12-14: Router = code rules first, small LLM only for free text; the Router picks the sections
- **Why:** uploads, buttons and "no transcript yet" are decided by code (free, can't be misread). Free text goes to `gpt-oss-20b`, which labels it (question / change_request / other) and names the section IDs a change is about. Code drops IDs the draft doesn't have; none left → the bot asks "which section?" (E8), never guesses.
- **Rejected:** letting the Writer decide which sections to touch. Then "only that section changes" would depend on the model obeying. Now the Writer is only *shown* the target sections in full.
- **Measured:** ~0.7–0.9K small-model tokens per message; live, 5/5 test messages routed right, including "do the same for the budget" (resolved from the last 4 messages, which the Router sees).
- **Approve is not routed:** Slack already says which button was clicked, and approving needs no agent, so the handler does it directly.

### 2026-12-14: The bot answers text only when spoken to; it replies where the user wrote
- **Why:** known gap: it answered every message in the channel. Now: a mention, a DM, or a reply in a thread the bot started. Uploads in the channel are always read (since M6: only `.txt`/`.md`/`.docx` ones; another kind of file without a mention is ignored silently). Replies go in the user's thread (Bolt's `say` does not do this by itself; checked in its source).
- **Gave up:** a thread the *user* started under their own message is not followed unless they mention the bot again.

### 2026-12-14: A revision shows the Writer only the target sections; code merges by ID; evidence is reused
- **Why:** the Writer gets the full JSON of the sections to change and only the *titles* of the others, returns those sections, and `merge_sections` (pure, tested) replaces them by ID and copies every other section unchanged. `section_types` and position are kept by code. The evidence is the chunks saved with the version (`chunk_ids`), loaded by ID: no new searches.
- **Related sections are suggested, not changed** (my choice): the Writer lists `check_also` IDs ("you may also want to update: Next Steps").
- **Measured live:** 3.3–4.3K main-model tokens, 5–9 s; untouched sections byte-identical (checked in the DB for v2→v3 and v3→v4).
- **Gave up:** a request that needs another section's content ("make the timeline match the budget") can't see it; adding a new section isn't supported (the Router asks which section).

### 2026-12-14: Only the latest draft can be approved; a later change is a new draft
- **Why:** one `UPDATE … WHERE version = latest AND status = 'draft'` (double clicks and old buttons can't approve). After approval the button becomes "vN approved by @user". Every new draft after an approval says "vN is a new draft; vM stays the approved version until you approve vN" (user's rule).
- **Fixed after the demo:** an old button when the latest version is already approved said "approve that one"; it now says it is already approved.

### 2026-12-14: Questions: Research in question mode; evidence in the order found; answer on the main model
- **How:** up to 3 searches on `gpt-oss-20b`, then one answer call that must quote the call word for word; quotes not found are dropped (the check moved to `Quote.appears_in`, shared with Intake).
- **Found live:** hits ranked by score across searches pushed the right excerpt out: an off-topic search scored 0.73, the first search's right answer 0.59. Question evidence now keeps hits in the order found (up to 5 call excerpts). The model also once searched for a label copied from the hit summary; summaries were relabelled.
- **Answer on the main model (my choice):** the small model, live, answered the deadline question without Jenny's Q4. Main model: both Q3 and Q4, ~2.2K main tokens per question.
- **Still open (M6):** the speaker of a quote is not checked; live, Marcus's words were credited to Jenny.

### 2026-12-14: Duplicate transcripts caught by a SHA-256 fingerprint; old rows filled at startup
- **Why:** known gap. The text (whitespace collapsed) is hashed; a unique index on (session, hash) plus `INSERT … ON CONFLICT DO NOTHING` makes "already have it" one atomic statement. The column was added with an idempotent `ALTER TABLE … ADD COLUMN IF NOT EXISTS` (no migration tool).
- **Backfill in code at startup :** rows saved before fingerprints get one, so it works for anyone who runs the project. An old duplicate upload is left without one (the unique index allows one copy).

### 2026-12-14: A new upload into a session with a draft: Intake only, "what changed", [Regenerate proposal]
- **Why:** the draft is never overwritten without asking (human in the loop). Regenerate reruns Research + Writer from the stored client facts (no second Intake call).
- **"What changed" compares statuses only** (new topics, status changes, new people). Each Intake run rewords values, so comparing text would report changes that aren't there.
- **Found live (M6):** a renamed item ("Shipping software" → "ShipStation") shows as "New" instead of "missing → present", because items are matched by name.

### 2026-12-14: A failed upload is not kept
- **Found live:** Intake failed (Groq cut off, Gemini 503), the bot said "upload it again", and the re-upload was refused as a duplicate. Now any failure while processing an upload removes the transcripts it saved (row + chunk IDs recomputed from the transcript ID), so the message is true. DB test with a failing graph.
- **Rejected:** a [Try again] button (my choice: simpler to not count a failed upload as received).
- **Gave up:** if the Writer fails after Intake saved new facts, the profile keeps them until the re-upload rewrites it.

### 2026-12-14: Intake answers smaller: low reasoning effort, 1 quote per fact (2 for a conflict)
- **Found live:** with two transcripts, Groq stopped at the output limit before the last field (`json_validate_failed`, "max completion tokens reached").
- **Checked the docs first:** Groq does not document the default `max_completion_tokens` for gpt-oss-120b, whether reasoning counts toward it, or whether a high limit is reserved against the 8K tokens/minute. So the limit was not raised blindly. Documented: `reasoning_effort` low/medium/high, default medium.
- **Chosen:** `reasoning_effort="low"` for Intake (extraction needs little reasoning) and at most 1 short quote per fact, **2 for a conflicting fact (one per side)**, capped in code after verification. The 2 for conflicts deviates from the user's "1 per fact" on purpose, to keep R3's "both quotes" (flagged to the user). Live: 5.6K tokens, 1.5K out, no cut-off.
- **Regression found and fixed:** "keep quotes short" made the model cut quotes with "…", and 3 were dropped. The prompt now says to pick a shorter continuous piece. Not re-run live (token budget).

### 2026-12-14: Tokens (measured, M5)
- Router ~0.8K (small model) per message. Question: ~3K small + ~2.2K main. Revision: 3.3–4.3K main. New upload with a draft: Intake ~5.6K main. Regenerate: Research ~5.8K small + Writer ~4.9K main. The whole M5 session used about 25K main-model tokens, plus one failed Groq call Groq doesn't report.

### 2026-12-14: All outgoing Slack text in `app/slack/messages.py`; outside values escaped where inserted
- **Why:** `handlers.py` had grown to 621 lines of event handling mixed with reply wording, and escaping was applied in some builders but not others. The upload receipt posted the transcript's `Company:` line and the filename as written, so `Company: <!channel>` would ping the whole channel (README known gap). Now handlers decide *what* happens (358 lines) and `messages.py` decides *what is said*.
- **Rule (from Slack's formatting docs, checked):** `&`, `<`, `>` are control characters; escape them in values from outside (transcript text, filenames, AI output, user text), not in the whole message, which would break the bot's own `<@user>` mentions. The docs don't say whether mentions inside backticks are parsed, so filenames in backticks are escaped too. Plain "@channel" doesn't notify unless `link_names` is passed; we never pass it.
- **Proof:** one parametrised test sends `<!channel>` through every builder that takes outside text and checks it comes out escaped; another checks the bot's own mentions are not.
- **Gave up:** the wording of upload-check errors (`files.UploadRejected`) stays next to the check that raises it; `messages.rejection_reply` escapes it. Moving it would separate each check from its message.

### 2026-12-14: Code review and security review fixes (M6 step 4)
The review ran over all of `app/` at high effort; every finding was checked against the code before fixing. The security review was done by hand, because the security-review command only looks at unpushed changes (and failed: `origin/HEAD` is not set).
- **A failed request leaves no version behind.** A version was saved before it was rendered and delivered, so a render or Slack failure left an unseen "latest draft" (the visible [Approve v1] then said "v2 is the latest"). Rather than reorder the graph, a failed request now deletes the version it saved. The same rule fixes a second finding: a failed upload removed its transcript even when a draft had been saved from it.
- **A transcript that could not be indexed is not kept.** Indexing failed after the row was saved → "try again" → refused as a duplicate. The same trap as the M5 failed-upload bug, through a different path.
- **One request at a time per channel (E9).** Two change requests at once both started from vN; the later save silently dropped the other's change, or the two hit the same version number. Now an `asyncio.Lock` per channel queues them, and the second gets "I'm still working on the previous request…". In-process is enough because the bot is one process (Socket Mode); several processes would need a database lock. The planned `sessions.locked_at` column was never used and is dropped at startup.
- **Prompt fences hardened (E11).** The tag check was case-sensitive (`</TRANSCRIPT>` closed the fence) and the filename went into the Intake prompt unescaped. Four copies of the helper became one, `llm.fenced()`.
- **Security: Postgres was reachable from the network.** Docker published port 5434 on all interfaces with the password `app`; on shared Wi-Fi anyone could read the transcripts. Now bound to `127.0.0.1`, and the database address is `127.0.0.1` instead of `localhost`: Windows tries `localhost` as IPv6 first, Docker Desktop doesn't publish on IPv6, and each connection then waited ~2 s (measured 2.06 s vs 0.02 s; the test suite went from 10 s to 97 s until this was found). Checked and fine: SQL is fixed and parameterised; `.env` never committed and no keys in tracked files; tokens never logged; FastAPI on 127.0.0.1; transcript search refuses to run without a session ID, so one client's call can't reach another's proposal.
- **Not fixed at first (low risk):** the bot token was sent to the download URL from Slack's file event without checking it is `files.slack.com`; a `.docx` zip bomb could use a lot of memory. Both fixed afterwards at the user's request (next entry). Still open: transcript snippets appear in the logs when a quote is dropped (local logs only).

### 2026-12-14: Two security guards on uploads 
- **Bot token only to `files.slack.com`.** Before downloading, code checks the link is `https` on `files.slack.com`; anything else is refused with a message, before the token is sent. Checked in the installed aiohttp (3.14): a redirect to another host already drops the `Authorization` header, so checking the first link is enough. Tests use links like `files.slack.com.attacker.example` and fail if any network call is made.
- **Word zip-bomb guard.** A `.docx` is a zip file; a few KB can unpack to gigabytes. Before opening one, code adds up the unpacked sizes listed in the zip's index with the standard `zipfile` module and refuses anything over 20 MB (a real transcript is well under 1 MB). A false index can't get past: checked in Python's `zipfile` source, it never unpacks more than the listed size. No new library.
- **Gave up:** a module constant, not a setting (nobody needs to tune it).

### 2026-12-14: Different-company warning (E10): another client's call is not added
- **Rule:** if Intake's company differs from the session's, don't merge; reply "This looks like a call with X, but this channel is for Y. Please use a new channel for a new client." This replaces README §7's earlier "warn and ask before merging": refusing is simpler and needs no extra button.
- **Problem:** Intake reads every call in the channel together, and its one `company` answer follows the first client (seen live in M4: a Northstar call was blended into Brightline's profile). So Intake now also returns `transcript_companies`: the company of **each** call, from its header or what the speakers say. Code compares each with the channel's saved company.
- **Chosen:** no extra LLM call (it is one more field in the same Intake answer). A loose name match (case, punctuation and words like "Inc"/"Group" ignored; one name's words inside the other's), so "Brightline" and "Brightline Retail Group" match. Unclear or unstated names count as the same, so a real follow-up is never refused. On a mismatch the graph stops after Intake without saving the profile, and the handler removes the uploaded transcript (the same clean-up as a failed upload).
- **Rejected:** a second Intake call on only the new file (twice the tokens for every follow-up); comparing the `Company:` header line in code (calls without a header would slip through).
- **Checked with the real model:** at first Groq gave `null` for a Northstar call with no header. The prompt now says to take the name from the header *or the conversation*; then Groq named all three calls correctly on 2 of 2 runs (two Brightline calls + Northstar).
- **Schema note:** Groq strict mode rejects fields with defaults, so the field is required for the model. Profiles saved before M6 lack it; a small validator fills in an empty list when loading them.
- **Gave up:** different companies inside the very first upload are not compared (there is no saved client yet).

### 2026-12-15: Fixes from a last independent review
- **Unverified facts reach the Writer as "unverified", not "present".** Slack said "unverified", but the Writer was told the fact was confirmed.
- **Stakeholders are checked too:** a name that isn't in a call is dropped and logged; no names at all becomes an open question.
- **The Writer's evidence takes the best hit of every search first.** It was sorted by score across searches, which the question flow had already shown to be wrong.
- **The retrieval check reports the random baseline** and uses the same top 3 as the agent. The earlier 9 of 10 included two queries that could not fail.
- **An interrupted first upload can be sent again.** It was refused as a duplicate, so the channel could never get a proposal.
- **A failed upload also restores the earlier client facts**, so a channel never keeps facts from a call it no longer has.
- **Also:** Gemini takes over when Groq rejects a malformed tool call, and has a 60-second timeout; a failed progress message no longer stops the work; one [Regenerate] button starts one draft; a long transcript block without blank lines is split by line.
- **A question also sees the saved client facts.** Asked about the deadline, the bot twice gave only Marcus's Q3: the search hits missed Jenny's Q4. The saved facts hold every side and every call. Checked live on both test channels: both dates every time, and the later call's Q4 is recognised.
- **The reused-price check also reads amounts without a dollar sign** ("8,000" in a "Cost (USD)" table passed silently).
