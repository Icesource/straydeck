# claude-stray docs

Internal documentation plus the user onboarding guide. User-facing overview
and install commands live in the top-level [`README.md`](../README.md); the
verified first-run flow lives in [GETTING_STARTED.md](GETTING_STARTED.md). The
Chinese mirrors are [README.zh-CN.md](README.zh-CN.md) and
[GETTING_STARTED.zh-CN.md](GETTING_STARTED.zh-CN.md).

中文版本：[zh-CN/](zh-CN/README.md)

| Doc | What it's for |
|---|---|
| [GETTING_STARTED.md](GETTING_STARTED.md) | Verified source-first desktop setup, first run, service ownership, browser compatibility and uninstall flow |
| [ARCHITECTURE.md](ARCHITECTURE.md) | How the system actually works: pipeline stages, cache file shapes, concurrency, invariants |
| [TESTING.md](TESTING.md) | Canonical test gate, layer boundaries, quality and removal policy |
| [PROTOTYPING.md](PROTOTYPING.md) | Product prototype modes, realistic fixtures, real-surface workflow and safeguards for radical redesigns |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Commit/PR conventions, doc conventions, when to write a design doc |
| [RELEASE.md](RELEASE.md) | Branch model (`main` / `stable` / topic), SemVer rules, release checklist, hotfix path |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Decision trees for "card didn't update", "hook didn't fire", "AI gave wrong output" — backed by `stray --diagnose` |
| [ROADMAP.md](ROADMAP.md) | Planned but not yet implemented work, with design rationale |
| [design/](design/) | Design documents (DD-NNN) for non-trivial changes. See [design/README.md](design/README.md) for the template |
| [../CHANGELOG.md](../CHANGELOG.md) | Per-release user-visible summary, Keep-a-Changelog format |
| [history/PLAN-v0.md](history/PLAN-v0.md) | Historical design notes (frozen — pre-v1 thinking) |

## Reading order

- New user → GETTING_STARTED.md
- New contributor → ../AGENTS.md → ARCHITECTURE.md → DD-050 → CONTRIBUTING.md
- Debugging a stuck card → TROUBLESHOOTING.md
- Changing code during the debt freeze → DD-050 → TESTING.md
- Prototyping a product surface → PROTOTYPING.md → relevant DD → TESTING.md
- Adding a feature (after the freeze) → ROADMAP.md → design/README.md (write a DD if non-trivial)
