# Design docs

中文版：[../zh-CN/design/README.md](../zh-CN/design/README.md)

Each non-trivial change gets a numbered design doc here BEFORE the code
lands. See [../CONTRIBUTING.md](../CONTRIBUTING.md#design-docs-dd-nnn)
for when to write one.

## Index

Visual companions for the runtime model:

- [Card / Session identity map](../architecture-diagrams/card-session-identity-model.html)
- [Card runtime state model](../architecture-diagrams/card-runtime-state-model.html)

| ID | Title | Status |
|---|---|---|
| [DD-001](DD-001-two-pass-classification.md) | Two-pass classification: per-session AI summaries replace hard compression | Superseded by DD-002 |
| [DD-002](DD-002-ai-pipeline-redesign.md) | AI Pipeline redesign (three layers + hot/cold + dirty tracking + coalesce) | Implemented (P14) |
| [DD-003](DD-003-card-detail-and-artifacts.md) | Card detail modal: artifact extraction (CR/issue/branch) + blocker tracking | Implemented (P15) |
| [DD-004](DD-004-circuit-breaker-and-alarm.md) | Cost circuit breaker + runaway alarm (daily cap, rate watchdog, dashboard banner) | **Proposed** |
| [DD-005](DD-005-lifecycle.md) | Lifecycle / opt-in operation model (pause/resume, serve-only mode) | **Proposed** |
| [DD-006](DD-006-card-derived-ai-features.md) | Card-derived AI features (weekly report, next-steps, tips, wellness) | **Proposed** |
| [DD-007](DD-007-agent-auto-runner.md) | Card-driven AI agent auto-runner | **Idea-stage, needs POC** |
| [DD-008](DD-008-task-aggregation-and-archive.md) | Task aggregation, dedup by slug, cap + archive | Superseded by DD-011 |
| [DD-009](DD-009-task-ownership-and-completion.md) | Session-bound task ownership + semantic dedup + AI-assisted completion | Superseded by DD-011 |
| [DD-010](DD-010-tasks-additive-only.md) | Tasks are AI-additive-only, user-deletable-only (post-2026-05-18 data-loss incident) | Superseded by DD-011 |
| [DD-011](DD-011-task-model-final.md) | Final task model: tri-state status (pending/done/cancelled), drop archive directory, AI may cancel with evidence | Accepted |
| [DD-012](DD-012-task-wording-stability.md) | Task wording stability (prompt-enforced id/title reuse) | Accepted |
| [DD-013](DD-013-status-is-not-frozen.md) | Initiative status is mechanically derived, not a sticky flag | Accepted |
| [DD-014](DD-014-three-tier-work-items.md) | Three-tier work items (thread / card / chip) + hero layout | Accepted (V1) · Deferred (V2) · superseded as primary direction by DD-015 |
| [DD-015](DD-015-attention-cockpit.md) | Attention cockpit: live session telemetry + interactive web terminal | **Proposed — top priority** |
| [DD-016](DD-016-identity-model.md) | Stable initiative identity: session_id atom + persisted membership; AI as labeler | **Proposed — design-stage** (after DD-015 Stage 1) |
| [DD-017](DD-017-cr-watcher.md) | CR/MR watcher: poll review state → tasks, auto-triage new comments to AI | **Proposed — idea-stage** (good first POC for DD-007) |
| [DD-018](DD-018-session-interaction-model.md) | Session interaction: companion (observe/inject/jump) vs host (cockpit-native terminal) | **Accepted** (companion) · **Proposed** (host, long-term) |
| [DD-048](DD-048-card-runtime-lifecycle.md) | Card runtime lifecycle and user flow | **Implemented — production cut over on 2026-07-24** |
| [DD-049](DD-049-card-resource-intelligence.md) | Card resource collection and asynchronous AI-friendly presentation | **Implemented — accepted on isolated port 19876** |
| [DD-050](DD-050-technical-debt-convergence.md) | Technical-debt convergence and feature freeze | **Accepted — in progress** |
| [DD-051](DD-051-macos-dual-desktop-hosts.md) | Split the macOS board and overlay into independent activation domains | **Isolated implementation complete — unlocked macOS acceptance pending** |
| [DD-052](DD-052-workbench-performance.md) | Workbench terminal performance budgets and refresh strategy | **Accepted** |
| [DD-053](DD-053-portable-export-and-remote-source.md) | Portable `.straypack` export/import and remote data-source selection | **Implemented (format v1)** |
| [DD-054](DD-054-mobile-attention-inbox.md) | Mobile `/m` one-handed attention inbox | **Implemented** |
| [DD-055](DD-055-task-map.md) | AI-derived task map for cross-card, cross-repository delivery context | Superseded by DD-058 |
| [DD-056](DD-056-context-snapshot.md) | Summary-Agent ContextSnapshot for the current resource context | **Proposed for prototype acceptance** |
| [DD-057](DD-057-day-zero-onboarding.md) | Day-zero installation, recent-session sync and first-card bootstrap | **Implemented** |
| [DD-058](DD-058-delivery-dependency-map.md) | Delivery dependency map with an MR merge spine and scoped resource attachments | **Implemented on feature worktree** |

## Template

Copy this skeleton into `DD-NNN-<slug>.md` and fill in:

```markdown
# DD-NNN: <title>

**Status**: Proposed | Accepted | Implemented | Rejected | Superseded by DD-MMM
**Author**: <name>
**Date**: YYYY-MM-DD

## Problem

What's wrong today. Ground in concrete evidence: a failing case, a
metric, a user quote. Not "wouldn't it be nice if".

## Goals / non-goals

What success looks like. Bullets. What's explicitly out of scope.

## Proposal

The actual design. Diagrams welcome (text-based ASCII boxes).
Component-by-component. Be specific about file paths, function names,
schema fields.

## Changes by component

A table or list of every file that gets touched, with one-line summary
of what changes. Makes review tractable.

## Migration

If schemas change or invariants change, how do existing installs move
from old to new.

## Cost / risk

Token cost, latency, failure modes. Honest about what could go wrong.

## Alternatives considered

What you also looked at and why you rejected each. Future-you will
thank present-you for this section.
```

## Conventions

- **Numbers are monotone.** Don't recycle slots when a DD is rejected.
- **Status moves forward.** When a DD lands, change Status to
  `Implemented` and add a `commit: <sha>` line. Don't delete the doc.
- **Rejected DDs stay.** They're the institutional memory of "why we
  didn't do X."
- **No line limit.** Length is not the smell — *speculation* is. A DD packed
  with measured evidence (real payloads, `file:line` citations, source enums)
  earns every line; one that's long because it argues with itself in the
  abstract doesn't. If a DD is longer than the implementation because it
  *reasons* a lot, cut the reasoning. If it's longer because it *proves* a
  lot, leave it.
- **One DD, one decision.** Split when a doc starts carrying two independent
  decisions — that's the real reason to break something up, not page count.
