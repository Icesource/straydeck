---
name: stray-progress
description: >
  Read and summarize the current parent Card's Stray sub-card progress once.
  Use for /stray-progress, "子卡们怎么样了", "同步子卡进展", or "how are my
  sub-cards doing" in Claude Code or Codex. No autonomous polling.
---

# Stray child progress

Run `stray subtasks` once through the shell in the parent conversation. The CLI
uses `CLAUDE_CODE_SESSION_ID`, `CLAUDE_SESSION_ID`, or `CODEX_THREAD_ID` to resolve
that parent. If none is present, report the missing context rather than guessing.

Summarize by the next useful action:

- **Needs the user**: concrete question, permission request, error or unreviewed
  result, with an appropriate next action.
- **Running**: one short progress line per active child.
- **Finished**: completed outcome and delivery status supported by evidence.

An idle Agent or `needs_user` status alone does not prove that the assigned work
is finished. A local commit, delivered remote branch and merge into the recorded
parent target are different outcomes. Report only the one established by the
returned progress; do not automatically merge, archive or delete a child.

Omit empty groups. If no children exist, say so briefly. For more detail, open the
child in the dashboard or read its relevant record; relay a message with
`stray send <session_id> "<text>"` only when the user requests it. The lightweight
child-change Hook is a notification, not an instruction to resume or supervise
children automatically.
