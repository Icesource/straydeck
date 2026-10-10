---
name: stray-subcards
description: >
  Split explicitly requested parallel work into real Stray sub-cards from a
  Claude Code or Codex conversation, or relay an authorized message to a child.
  Use for "拆成几张子卡", "并行子卡", or "fan out sub-cards". For one task
  use stray-subcard; for a progress summary use stray-progress.
---

# Parallel Stray sub-cards

A sub-card owns an isolated worktree, Agent session and visible dashboard Card.
Built-in Task/sub-agent tools and Agent background jobs are not Stray sub-cards.
A fork tab shares the existing Card's workspace and is a different operation.

## Workflow

1. Establish the split: Card names, independent scopes, shared contracts and
   acceptance criteria. If the user already approved this split, proceed. If the
   split is still undecided, show a short proposal and obtain their decision.
   Do not proactively spawn merely because work could be parallelized.
2. Seed each child with the context it needs, including confirmed decisions,
   relevant paths and findings, validation and commit requirements. Carry forward
   implementation authorization already given in this conversation.
3. Run one `stray spawn "<task>" --name <slug>` per approved task from the parent
   session in the relevant repo. The CLI uses `CLAUDE_CODE_SESSION_ID`,
   `CLAUDE_SESSION_ID`, or `CODEX_THREAD_ID`; the server resolves the immediate
   parent's worktree and fork branch. Never guess an identity or fall back to main.
4. Report created Cards, and any specific failed creation, without automatically
   retrying an ambiguous timeout. Check whether that Card exists first.

## On-demand coordination

- `stray subtasks`: read this parent's child status and progress once.
- `stray send <session_id> "<text>"`: relay an explicitly authorized message to
  the exact child session. Use its returned identity, not a title guess.
- The dashboard opens a child's existing terminal; do not launch a second Driver.

Do not run an autonomous supervision/polling loop. A sub-card may be merged back
through Stray or pushed to an explicit remote/source branch when the user asks.
Parent/child does not imply either delivery action, and never authorizes pushing
main by default. Missing Agent identity or a stopped server is a reported setup
problem, not permission to substitute invisible built-in agents.
