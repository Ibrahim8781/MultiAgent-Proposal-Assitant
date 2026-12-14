---
name: wrap-up
description: Finish a development session on the Proposal Assistant. Verifies tests and lint, updates PLAN/DECISIONS/LEARNING docs, explains the work for interview prep, and commits. Use when a milestone (or a session) is done.
---

# Wrap up

1. **Verify.** Run `uv run ruff check --fix .`, `uv run ruff format .` and `uv run pytest`. Show the results. If anything fails, stop and report it; do not commit broken work.
2. **Demonstrate** the milestone's acceptance check from `docs/PLAN.md` (or state clearly what is not done yet).
3. **Update docs:**
   - `docs/PLAN.md`: tick finished items, set "Current milestone", and add one line to the session log (date, what was done, what's next).
   - `docs/DECISIONS.md`: add an entry for any decision made or changed this session (why, and what was given up).
   - `docs/LEARNING.md`: under this milestone, explain in plain language what was built and how the data flows, plus 3–5 likely interview questions with short answers. Write it for someone who did not write the code and is not an expert: simple words, short sentences, an everyday analogy where it helps, and jargon explained.
   - `docs/REQUIREMENTS.md`: update the status of every row this session touched. Only mark ✅ when the proof column was actually demonstrated.
   - `README.md`: update only if the design or the "Build status" changed.
4. **Self-check** before committing: no unused code or files, no new dependency added without approval, conventions in CLAUDE.md followed. Report anything that drifted.
5. **List assumptions** you made that the user should know about.
6. **Commit** with a clear message (`M<n>: <what>`). Never commit `.env`. Push only if the user asks.
7. **End with a 5-line plain-language summary** for the user: what works now, what they can try themselves, and what's next.
