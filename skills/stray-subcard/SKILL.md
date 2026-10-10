---
name: stray-subcard
description: >
  Delegate one requested task from the current Claude Code or Codex conversation
  to a real Stray sub-card with its own worktree and Agent session. Use for
  /stray-subcard, "开张子卡做这个", or "派一张子卡完成". Built-in sub-agents
  do not create dashboard Cards and must not substitute for this workflow.
---

# Delegate one Stray sub-card

A request naming the task authorizes creating one sub-card. Do not repeat the
permission question. If the task is missing, ask what to delegate.

1. Write a self-contained seed: goal, relevant context and files, confirmed
   decisions, known findings, scope and observable acceptance criteria. The child
   does not inherit the parent conversation. Include the instruction to commit
   its coherent work after proportionate validation.
2. Carry forward the user's authorization. If implementation is already agreed,
   instruct the child to implement and verify it. If a material product decision
   remains open, ask for a brief proposal focused on that decision; do not add
   another generic "may I continue" checkpoint.
3. From the relevant repository in the parent Agent session, run:

   ```bash
   stray spawn "<self-contained task>" --name <short-slug>
   ```

   The CLI resolves the parent from `CLAUDE_CODE_SESSION_ID`,
   `CLAUDE_SESSION_ID`, or `CODEX_THREAD_ID`. Do not invent a parent ID or unset
   the current identity to force creation. Missing parent context must be fixed
   before retrying. The server resolves the parent Card's actual worktree and
   records its branch as the merge-back target.
4. Report the created Card and return to the main conversation. Progress is
   available through the dashboard or an on-demand `stray subtasks`; do not
   create an autonomous polling loop.

Parent/child is task organization, not Git delivery permission. A later explicit
instruction can merge back through Stray or push to a confirmed MR/source branch.
Do not infer a remote target, default to pushing main, or prohibit a user-authorized
push merely because the work lives in a sub-card.

If spawn fails, report its actual error. Use `stray doctor` for runtime diagnosis;
do not silently create a built-in background agent or a second server instead.
