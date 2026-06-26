# retrospect-plugin

A Claude Code plugin that reviews your recent sessions and proposes improvements to your **global
instructions**, **memory files**, and **skills** — so future sessions repeat fewer mistakes and need
less hand-holding.

## What it does

At the end of a session (or a workday/week), invoke the `retrospect` skill to:

1. Mine your Claude Code transcripts for a date range across all projects (or one repo)
2. Surface the high-signal moments — corrections, standing directives ("always…", "never…"),
   tool errors, denied actions, and repeated workflows
3. Generalize each into a reusable lesson, dedup against what you already have, and tier it by
   confidence
4. Propose concrete edits — routed to the right home: a memory file, global `CLAUDE.md`, a
   project `CLAUDE.md`, or a brand-new skill
5. Apply only what you approve. It never commits to git — you do that yourself.

It mirrors the [harvest-annotate-plugin](https://github.com/tmikoss/harvest-annotate-plugin) layout
and its arbitrary-time-window ergonomics.

## Usage

```
/retrospect                       # today, all projects
/retrospect yesterday
/retrospect this week
/retrospect past working week
/retrospect 2026-06-17
/retrospect --from 2026-06-15 --to 2026-06-20
/retrospect today --repo /Users/me/code/myapp
```

## How it works

The bundled `bin/extract-sessions.py` reads
`~/.claude/projects/<encoded-cwd>/<session>.jsonl` transcripts, keeps the turns inside the requested
date range, and prints a compact, tagged digest. The skill then reasons over that digest, compares it
against your existing `~/.claude/CLAUDE.md`, file-based memory (`MEMORY.md` + entries), and installed
skills, and presents proposals for your approval.

Signal tags in the digest:

| Tag | Meaning |
|---|---|
| `PROMPT` | A human-typed prompt |
| `CORRECTION` | You pushed back on what Claude did (highest signal) |
| `DIRECTIVE` | A standing instruction — always/never/remember/prefer |
| `FRICTION:error` | A tool error |
| `FRICTION:denied` | A denied or interrupted tool call |
| `FRICTION:repeat` | A command run 3+ times identically |

## Installation

1. Run `/plugin` in Claude Code
2. Go to the **Marketplaces** tab
3. **Add Marketplace** and enter `tmikoss/retrospect-plugin`
4. Install the `retrospect` plugin

## Requirements

- **Claude Code** with plugin support
- **Python 3** (ships with macOS; no third-party packages)

## Design notes

Prior art — [claude-reflect](https://github.com/BayramAnnakov/claude-reflect),
[claude-reflect-system](https://github.com/haddock-development/claude-reflect-system),
[claude-meta](https://github.com/aviadr1/claude-meta) — mostly analyzes a **single session** and
writes learnings **into skill files**, often auto-committing. This plugin differs deliberately:

- **One run covers an arbitrary window across all projects**, not a single transcript.
- **Each lesson is routed to its real home** — global/project `CLAUDE.md`, the file-based memory
  store, or a new skill — instead of being stuffed into a skill file.
- **No auto-commit.** Every change is left in the working tree for you to review and commit.

It borrows their good ideas — confidence tiers and cross-learning contradiction checks.
```
