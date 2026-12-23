---
name: retrospect
description: Review recent Claude Code sessions and propose improvements to global instructions, memory files, and skills so future sessions run smoother. Use at the end of a session or a workday/week to capture corrections, standing preferences, and repeated workflows.
disable-model-invocation: true
argument-hint: "[today | yesterday | this week | past working week | YYYY-MM-DD | --from DATE --to DATE] [--repo PATH]"
allowed-tools: Bash(*bin/extract-sessions.py *), Bash(grep:*), Read, Grep, Glob, Edit, Write, AskUserQuestion, Task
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

## Phase 1: Extract transcripts and fingerprint them (the map step)

Run the extractor for the determined range, pointing `--out-dir` at the session scratchpad
directory listed in your system prompt:
```bash
${CLAUDE_SKILL_DIR}/../../bin/extract-sessions.py --from <FROM> --to <TO> [--repo <PATH>] --out-dir <SCRATCHPAD>/transcripts
```

The extractor makes **no LLM calls** and judges nothing. It enumerates the in-range sessions, trims
each transcript cheaply (noise stripped, long messages truncated, the middle of huge sessions
elided), writes one transcript file per session, and prints an **index**: `## <project>` /
`### session …` headers with metadata and each session's transcript path. Sessions with fewer than
`--min-turns` human turns (default 2 — spawned agent runs leave one-turn transcript shells with
nothing to learn) and sessions with empty transcripts are listed but get no transcript file.

What's worth learning from a session (a correction, a friction point, a standing preference, a
repeatable workflow) is a semantic call only an LLM makes — so **you** run the map step, with
subagents. First seed a **digest file** at `<SCRATCHPAD>/digest.md` with the index the extractor
printed. Then dispatch **one fingerprint subagent per transcript file** via the Task tool, using
the `haiku` model (the task is extraction, not reasoning) — in **waves of ~10 Task calls per
message** so they run concurrently without flooding the session. Each agent's prompt:

> Read the instructions in `${CLAUDE_SKILL_DIR}/fingerprint-prompt.md` and follow them exactly
> against the transcript file `<PATH>`. Your final message must be ONLY the fingerprint block those
> instructions define — no preamble, no commentary.

After each wave, `Edit` the returned fingerprint blocks into the digest file, each under its
session's `### session …` header. If an agent fails or returns something that isn't the block
format, retry it once; if it fails again, record `(fingerprint unavailable)` for that session and
move on. Sessions the index marked skipped or empty get no agent.

The digest file is the durable product of this phase — Phase 2 works from it (and can `grep` it),
and it survives context compaction on a long run.

Each fingerprint block carries the high-value signals:

- `INTENT:` — what the user was ultimately trying to accomplish (one line; a context anchor).
- `CORRECTIONS:` — every push-back, redirect, or sign of dissatisfaction (explicit *or* implicit),
  each with a verbatim quote and what the assistant had done to trigger it. **Highest-value signal.**
- `FRICTION:` — anything that wasted effort or went wrong (tool errors, denied actions, wrong turns
  backed out of, repeated manual steps, environment/config problems), regardless of how it'd be
  fixed. Not pre-judged as a skill.
- `PREFERENCES:` — standing always/never/prefer rules the user stated, each with a verbatim quote.
- `WORKFLOW:` — the work as a generic arrow-joined verb sequence, abstract enough to cluster across
  repos. The field for detecting a repeated workflow worth a skill.

Fingerprint **every eligible session in the window** (the waves keep it fast), so the digest is
always complete — no paging, nothing to stitch together.

Flags: `--repo PATH` scopes to one project; `--min-turns N` (default 2) skips trivial sessions;
`--max-sessions N` (default 200) is only a **runaway guard** — each eligible session becomes one
subagent, so the run aborts rather than silently set up hundreds of dispatches on an accidentally
huge range.

If there are no sessions in range, tell the user there was nothing to review and stop.

**If the extractor aborts on the `--max-sessions` guard**, the window is large (one subagent per
session — a big window takes a while). Either **narrow the date range**, or re-run with
`--max-sessions` raised to the count it reported to fingerprint them all. Don't raise it blindly on a
huge all-projects range without telling the user it's a sizeable batch of agents.

**If the fingerprints read thin** — `CORRECTIONS`/`FRICTION` mostly "none" in sessions you remember
being bumpy, or `WORKFLOW` lines too vague to cluster — re-dispatch those sessions' agents with the
`sonnet` model; haiku can under-report implicit corrections and nuanced friction.

For a genuinely huge window (many projects), dispatch one subagent **per project** via the Task tool
to cluster that project's fingerprints into candidates so your main context stays lean — point each
at the digest file path and its project's `## <project>` header. For a small window, analyze the
digest directly.

## Phase 2: Cluster, load current state, dedup, and tier (the reduce step)

**First, reduce the fingerprints into candidates.** Read the digest file across all sessions and
group the signals — most of the value is in the aggregate, where a one-off becomes a pattern. Work the signal types in
value order:

- **Correction candidates (highest value)** — collect every `CORRECTIONS` line; each generalizes
  into a rule. A correction that recurs across sessions, or that restates something already in
  CLAUDE.md/memory, is the strongest signal there is — an existing rule that isn't landing (route via
  the *violated* case below) or a missing one. Carry the verbatim quote as evidence.
- **Friction candidates** — collect every `FRICTION` line and cluster recurrences. Route by what
  would actually fix it, not by reflex: a repeated manual sequence → maybe a skill; a recurring wrong
  assumption → a CLAUDE.md rule; a tool-/path-scoped issue → a hook; an environment problem → a
  config or tooling fix. Don't force friction into a skill.
- **Preference candidates** — collect every `PREFERENCES` line; merge near-duplicates across sessions
  into one generalized rule, keeping a representative verbatim quote.
- **Workflow-skill candidates** — cluster sessions by `INTENT` + `WORKFLOW` similarity (semantic, not
  string-exact: different repos and commands, same SHAPE). A cluster of **≥3 similar sessions** is a
  strong candidate for a packaged multi-step skill; 2 is worth noting as MEDIUM. Name the workflow
  from the shared shape and carry the contributing sessions as evidence.

Before proposing anything, load what already exists so you don't duplicate or contradict it:
- Global instructions: `~/.claude/CLAUDE.md`.
- File-based memory: the memory directory and its `MEMORY.md` index for this session (the memory
  system surfaced in your context). Read `MEMORY.md`, then any entries that look related.
- Existing skills: list `~/.claude/skills/`.
- Scoped conventions docs and their dispatcher: list `~/.claude/conventions/` and read the `case`
  arms in `~/.claude/conventions/dispatch.sh` (a `PostToolUse` hook in `~/.claude/settings.json` runs
  it). Each arm maps a file glob to a doc injected as context when a matching file is touched (at
  most once per TTL window per session) — so a path-/tool-scoped rule may already live here rather
  than in any CLAUDE.md. Check the
  docs **and** the dispatcher's arms before proposing a new scoped rule.
- For a repo-specific candidate: that repo's `CLAUDE.md`, if any.

Then, for each candidate:
1. **Generalize** a one-off correction into a reusable rule (abstract the lesson, don't transcribe
   the incident).
2. **Match against what exists** — compare the candidate to every loaded source (CLAUDE.md files,
   memory entries, and the existing skills in `~/.claude/skills/`). For a workflow candidate,
   explicitly check whether a skill already covers it before proposing a new one. One of four
   outcomes:
   - **New** — nothing covers it. Propose normally.
   - **Already covered, and being followed** — a rule/skill/memory already says this and the sessions
     show it working. Drop it (true dedup).
   - **Already covered, but violated** — a rule/skill/memory already says this, yet the digest shows
     it was ignored or re-corrected in this window. Do **not** drop it as a duplicate — this is the
     highest-value signal. Surface it as an *existing rule that isn't working* and propose a fix to
     the rule itself, not a new copy: reword for clarity, relocate to a more-read file (e.g. global
     → per-project, or memory → CLAUDE.md), strengthen the phrasing, or merge duplicates. Cite where
     the rule already lives and quote the violation.
   - **Contradicts an existing rule** — the candidate conflicts with something already written. Do
     **not** silently add it; flag the conflict, cite both sides, and let the user resolve which wins.
3. **Tier the confidence**:
   - HIGH — an explicit correction, a `remember/always/never` directive, or an existing rule that was
     violated. Propose by default.
   - MEDIUM — an endorsed approach or a repeated workflow. Propose.
   - LOW — a suggestion or a one-time question. Mark optional.
4. **Route** to exactly one target:
   - **Memory file** — a durable fact/preference about the user or a project (who they are, how they
     like things done). Follow the memory frontmatter spec; add a one-line pointer to `MEMORY.md`.
   - **Global CLAUDE.md** — a rule that generalizes to all projects and all tools.
   - **Per-project CLAUDE.md** — a rule that only makes sense inside one repo.
   - **New skill** — a repeated multi-step workflow worth packaging. Offer to invoke the
     `superpowers:writing-skills` skill to author it properly.
   - **Scoped conventions doc** — guidance that should apply only when a particular kind of
     file is touched (a language like `*.ts`, a tool, a filename like `Gemfile`), where a global
     CLAUDE.md entry would pollute unrelated work. The mechanism is a markdown file at
     `~/.claude/conventions/<topic>.md` dispatched by `~/.claude/conventions/dispatch.sh`, a
     `PostToolUse` hook that maps the touched file to its doc(s) via a `case` block and injects each
     **at most once per TTL window per session** (so long sessions see the doc again). Prefer this
     over a global rule for anything language-/tool-/path-scoped.

   **Scope before routing to global.** A rule that applies only to one language, tool, or path does
   **not** belong in global CLAUDE.md. Prefer a per-project CLAUDE.md or a scoped conventions doc +
   hook. Treat "where/how to store this" as a real decision — when it isn't obvious, offer the user
   the scoping options rather than defaulting to global.

## Phase 3: Review and apply, one item at a time

Do **not** dump a tickbox list of short descriptions — the user cannot read a real proposal from a
checkbox label. Instead, walk the candidates **one by one**, ordered by tier (HIGH first, then
MEDIUM, then LOW). For each item:

1. **Present the full proposal** in the conversation so the user can actually read it:
   - a header with the item number, total count, target file, and tier (e.g. `Item 2/7 · ~/.claude/CLAUDE.md · HIGH`),
   - the **evidence** (project + a short quote from the digest),
   - the **reasoning** (the generalized lesson, and why it routes to this target),
   - the **proposed change** as a concrete diff or full draft of the text to add/edit, in a fenced
     code block.

   The proposal — including the full fenced diff/draft — must be **printed as a plain text message
   before the `AskUserQuestion` call**. Never put the proposed text only inside the question or
   option fields: the question UI truncates long text, and the user must be able to read the exact
   text they are approving.
2. **Ask confirmation for that one item** with `AskUserQuestion` (single-select, not multiSelect),
   offering: **Apply**, **Skip**, **Edit** (revise wording/target before applying). Surface any
   contradiction with an existing rule here and let the user resolve it.
   The dialog can hide the text that you printed before it, so the question must stand on its own.
   Name the target file, and repeat the exact text to add when it is short. When it is long,
   summarize every rule that it adds or removes. Never write "as shown above".
3. **Act immediately** on the answer (see Phase 4) before moving to the next item.
   - If **Edit**, revise per the user's input, then **print the full revised draft** (the complete
     text, not a summary of what changed) and confirm again with `AskUserQuestion`. Never re-ask on
     a revised item before its full revised text has been printed.
   - If the user accepts the *content* but raises a question about scope, target, or mechanism
     (e.g. "good rule, but only for TypeScript"), **don't re-confirm the content** — resolve only the
     open question (global vs per-project vs hook, wording, etc.), then apply.
4. Only then advance to the next item.

Keep the per-item exchange tight: one proposal, one question, one action. Do not batch.

## Phase 4: Apply each approved item

When the user approves an item, apply it right away, then continue to the next item:
- **Memory file** — `Write` a new file per the memory frontmatter spec (`name`, `description`,
  `metadata.type`), then add its one-line pointer to `MEMORY.md`. If an existing file overlaps,
  update it instead of creating a duplicate.
- **Global / per-project CLAUDE.md** — `Edit` a minimal addition under the appropriate section.
- **Scoped conventions doc** — two steps:
  1. `Write` the guidance to `~/.claude/conventions/<topic>.md`.
  2. Add one arm to `~/.claude/conventions/dispatch.sh`:
     `case "$f" in <glob>) docs="$docs <topic>.md";; esac` (mirror the existing arms). The hook runs
     every arm, so `settings.json` needs no edit.
  - **If `~/.claude/conventions/dispatch.sh` doesn't exist:** copy the template from
    `${CLAUDE_SKILL_DIR}/../../bin/conventions-dispatch.sh` to `~/.claude/conventions/dispatch.sh`
    (`chmod +x`), then add the hook to `~/.claude/settings.json` under a `PostToolUse` matcher
    `Read|Edit|Write`: `{"type":"command","command":"bash
    ~/.claude/conventions/dispatch.sh","timeout":5,"statusMessage":"Loading conventions"}`. Validate
    with `jq empty` after editing.
- **New skill** — scaffold `skills/<name>/SKILL.md` (use `superpowers:writing-skills` if available).

Do **not** create a git commit. Leave all changes in the working tree for the user to review and
commit themselves.

## Phase 5: Summary

Report what was applied and where, and what was skipped (with the reason). Note any flagged
contradictions the user still needs to resolve.
