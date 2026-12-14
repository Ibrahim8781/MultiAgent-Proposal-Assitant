---
name: start-milestone
description: Start a development session on the next milestone of the Proposal Assistant. Reads the design and plan, then proposes a plan for the current milestone before writing any code. Use at the start of every build session.
---

# Start milestone

1. Read `README.md`, `CLAUDE.md`, `docs/PLAN.md`, `docs/DECISIONS.md` and `docs/REQUIREMENTS.md`.
2. Find the **current milestone** in `docs/PLAN.md` (or the one the user named) and the last session-log entry.
3. Run `git status` and `git log --oneline -5` to confirm a clean starting point. Report anything uncommitted.
4. Check prerequisites for this milestone (for example, `docker compose ps` shows the DB as healthy, and `.env` exists). Never print the contents of `.env`.
5. Present the plan **for a reader who is not a developer**. Use simple words and short sentences. Explain any technical term in brackets the first time it is used. Use this exact structure:
   - **The problem (2–3 lines):** what this milestone makes possible, in everyday words.
   - **How we solve it (3–6 numbered steps):** the flow in plain language, like describing it to a friend. No function names.
   - **The 3 most important decisions:** one line each: "We do X, because Y. We don't do Z, because W." Only decisions the user might be asked about in an interview.
   - **How we'll know it works:** what the user will see with their own eyes.
   - **Questions for you:** only real choices, each with a recommended answer.
   - **Technical details:** files, functions and requirement IDs in a short list at the very end, under this heading, so the user can skip it.
   Keep the whole plan under about 40 lines.
6. Wait for the user's approval before writing code.
