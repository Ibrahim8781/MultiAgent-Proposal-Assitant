---
name: start-milestone
description: Start a development session on the next milestone of the Proposal Assistant. Reads the design and plan, then proposes a plan for the current milestone before writing any code. Use at the start of every build session.
---

# Start milestone

1. Read `README.md`, `CLAUDE.md`, `docs/PLAN.md`, `docs/DECISIONS.md` and `docs/REQUIREMENTS.md`.
2. Find the **current milestone** in `docs/PLAN.md` (or the one the user named) and the last session-log entry.
3. Run `git status` and `git log --oneline -5` to confirm a clean starting point. Report anything uncommitted.
4. Check prerequisites for this milestone (for example, `docker compose ps` shows the DB as healthy, and `.env` exists). Never print the contents of `.env`.
5. Present a **short plan** to the user:
   - the requirement IDs from `docs/REQUIREMENTS.md` this milestone covers
   - the files you will create or change (only within the existing layout), and confirmation that no new library is needed
   - each non-obvious choice explained as: chose X because Y, rejected Z because W (the user must be able to defend it in an interview)
   - the order of work and how each part will be tested
   - the exact acceptance check from PLAN.md and how you will demonstrate it
   - anything unclear, or any decision that would change the README design (flag it; do not decide silently)
6. Wait for the user's approval before writing code.
