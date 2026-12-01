---
name: okf-curator
description: Curate OKF v0.3 docs in place, record numbered D-XX decisions, and run wave-boundary syncs after parallel agent worktree merges.
---

# OKF Curator

Keep living knowledge under `okf/` accurate without bloating context or causing merge storms.

## In-Place Curation Rules

1. **Edit living truth in place.** Update the canonical `okf/` doc directly instead of appending chronological "Update:" notes.
2. **Keep frontmatter minimal.** Root `okf/index.md` requires `okf_version: "0.3"` and `title` (`<= 10 KB`, linking every doc under `okf/`). Leaf docs require `title` and `status` (`active`, `proposed`, or `frozen`). Use narrow public-contract `covers:` globs only — never blanket `src/**`.
3. **Keep active vs. historical clean.** Never put living specs in `archive/` or `okf/history/`, and never add stray `.md` files outside allowlisted paths. Move machine-specific paths to gitignored `.agents.local.md`.

## Decision Records (`D-XX`)

Record durable architectural choices, scope boundaries, and client sign-offs in `okf/decisions.md` using unique sequential `### D-XX: Short Title` headings:

- Include **Status** (`Proposed` | `Needs Client Sign-Off` | `Accepted` | `Deferred` | `Superseded by D-YY`), **Date**, **Owner / Sign-Off**, **Context**, **Decision**, and **Consequences**.
- Never reuse or delete accepted IDs — mark the old entry `Superseded by D-YY` and add a new `### D-YY:` entry.
- For client sign-offs, summarize options, recommended default, and user-facing impact in plain language.

## Wave-Boundary Curation (Parallel Worktrees)

- During single-branch work, update affected `okf/` docs in the same commit as the code change.
- During **parallel multi-agent worktree waves**, do **not** have every worker branch edit shared `okf/index.md` or `okf/decisions.md` (which causes merge conflicts and `D-XX` ID collisions). Defer shared OKF updates to **one dedicated post-merge curation pass** at the wave boundary.

## Verification

```bash
python3 scripts/check-okf.py
python3 scripts/check-okf.py --diff-base origin/main
```
