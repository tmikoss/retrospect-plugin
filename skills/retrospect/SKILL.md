---
name: retrospect
description: Review recent Claude Code sessions and propose improvements to global instructions, memory files, and skills so future sessions run smoother. Use at the end of a session or a workday/week to capture corrections, standing preferences, and repeated workflows.
disable-model-invocation: true
argument-hint: "[today | yesterday | this week | past working week | YYYY-MM-DD | --from DATE --to DATE] [--repo PATH]"
allowed-tools: Bash(*bin/extract-sessions.py *), Read, Grep, Glob, Edit, Write, AskUserQuestion, Task
---

# Session Retrospective

You are reviewing recent Claude Code sessions to find improvements that make future sessions
smoother, then proposing them for the user's approval. You **never** apply a change the user has not
approved, and you **never** create a git commit (the user commits changes themselves).

**Extractor path:** `${CLAUDE_SKILL_DIR}/../../bin/extract-sessions.py`

## Phase 0: Determine date range

The user's arguments: `$ARGUMENTS`
Today's date is available in the system context as `currentDate`. Use it directly — do not shell out
for the date.

Interpret the arguments into `--from` and `--to` (YYYY-MM-DD):
- No arguments: today only.
- `today` / `yesterday`: self-explanatory.
- `this week`: Monday through today.
- `past working week` / `last week`: Monday through Friday of the most recent completed week.
- A single date like `2026-06-17`: that day only.
- `--from YYYY-MM-DD --to YYYY-MM-DD`: use as-is.

If the arguments contain `--repo PATH`, pass it through to scope the review to a single project.
Otherwise the review spans all projects.

## Phase 1: Extract the digest

Run the extractor for the determined range:
```bash
${CLAUDE_SKILL_DIR}/../../bin/extract-sessions.py --from <FROM> --to <TO> [--repo <PATH>]
```

The digest groups sessions by project and tags each line:
- `[PROMPT]` — a human-typed prompt (what the user actually asked for).
- `[CORRECTION]` — a turn where the user pushed back on what you did. **Highest signal.**
- `[DIRECTIVE]` — a standing instruction ("always…", "never…", "remember…", "prefer…").
- `[FRICTION:error]` — a tool error.
- `[FRICTION:denied]` — a denied/interrupted tool call (note: plan-mode clarifications also show up
  here — judge whether it reflects real friction or just normal back-and-forth).
- `[FRICTION:repeat]` — a command run 3+ times identically (candidate for a skill or alias).

If the digest is empty, tell the user there was nothing to review for that window and stop.

If the window is large (many projects/sessions), dispatch one subagent **per project** via the Task
tool to mine that project's slice of the digest into structured candidates, so your main context
stays lean. For a small window, analyze the digest directly.

## Phase 2: Load current state, dedup, and tier

Before proposing anything, load what already exists so you don't duplicate or contradict it:
- Global instructions: `~/.claude/CLAUDE.md`.
- File-based memory: the memory directory and its `MEMORY.md` index for this session (the memory
  system surfaced in your context). Read `MEMORY.md`, then any entries that look related.
- Existing skills: list `~/.claude/skills/`.
- For a repo-specific candidate: that repo's `CLAUDE.md`, if any.

Then, for each candidate learning:
1. **Generalize** a one-off correction into a reusable rule (abstract the lesson, don't transcribe
   the incident).
2. **Dedup**: drop anything already covered by the files above.
3. **Tier the confidence**:
   - HIGH — an explicit correction or a `remember/always/never` directive. Propose by default.
   - MEDIUM — an endorsed approach or a repeated workflow. Propose.
   - LOW — a suggestion or a one-time question. Mark optional.
4. **Contradiction check**: if a candidate conflicts with an existing rule, do **not** silently add
   it — flag the conflict and let the user resolve.
5. **Route** to exactly one target:
   - **Memory file** — a durable fact/preference about the user or a project (who they are, how they
     like things done). Follow the memory frontmatter spec; add a one-line pointer to `MEMORY.md`.
   - **Global CLAUDE.md** — a rule that generalizes to all projects and all tools.
   - **Per-project CLAUDE.md** — a rule that only makes sense inside one repo.
   - **New skill** — a repeated multi-step workflow worth packaging. Offer to invoke the
     `superpowers:writing-skills` skill to author it properly.

## Phase 3: Present and get approval

Present a numbered report grouped by target. For each item show:
- the **evidence** (project + a short quote from the digest, with its tier),
- the **proposed change** as a concrete diff or draft, and
- the **target file**.

Then use `AskUserQuestion` (multiSelect, grouped by target) to let the user approve, skip, or request
edits per item. Default-select HIGH items; leave LOW unselected.

## Phase 4: Apply approved items only

For each approved item:
- **Memory file** — `Write` a new file per the memory frontmatter spec (`name`, `description`,
  `metadata.type`), then add its one-line pointer to `MEMORY.md`. If an existing file overlaps,
  update it instead of creating a duplicate.
- **Global / per-project CLAUDE.md** — `Edit` a minimal addition under the appropriate section.
- **New skill** — scaffold `skills/<name>/SKILL.md` (use `superpowers:writing-skills` if available).

Do **not** create a git commit. Leave all changes in the working tree for the user to review and
commit themselves.

## Phase 5: Summary

Report what was applied and where, and what was skipped (with the reason). Note any flagged
contradictions the user still needs to resolve.
