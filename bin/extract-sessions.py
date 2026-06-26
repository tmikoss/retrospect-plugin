#!/usr/bin/env python3
"""
extract-sessions.py — cross-project Claude Code transcript miner for the
retrospect skill.

Scans ~/.claude/projects/<encoded-cwd>/<session>.jsonl transcripts, keeps the
user/assistant turns whose timestamp falls inside a date range, and emits a
compact digest that surfaces the high-value "learning signals" a retrospective
cares about: human prompts, corrections, standing directives, and friction
(tool errors, denied permissions, repeated commands).

The digest is meant to be read by Claude, which does the actual reasoning and
proposes improvements. This script only does the cheap, deterministic
extraction so the model spends its context on judgement, not parsing.

Usage:
    extract-sessions.py --from YYYY-MM-DD --to YYYY-MM-DD [--repo /abs/path]
                        [--max-sessions N] [--max-signals N]

  --from/--to   inclusive local-date range (default: today..today)
  --repo PATH   limit to one project (its absolute cwd); default = all projects
  --max-sessions  cap sessions in output (default 60)
  --max-signals   cap signal lines per session (default 40)
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

PROJECTS_DIR = Path.home() / ".claude" / "projects"

# --- signal patterns -------------------------------------------------------
# A human turn that pushes back on what Claude just did.
CORRECTION_RE = re.compile(
    r"(?i)^\s*("
    r"no\b|nope|wrong|stop\b|don'?t\b|actually\b|instead\b|not like that|"
    r"undo\b|revert\b|that'?s not|why did you|i (told|asked|said) you|"
    r"that'?s wrong|not what i|you (shouldn'?t|were supposed)"
    r")"
)
CORRECTION_INLINE_RE = re.compile(r"(?i)\buse\b.+\binstead\b|\binstead of\b.+\buse\b")

# A standing instruction worth promoting to memory / CLAUDE.md.
DIRECTIVE_RE = re.compile(
    r"(?i)\b("
    r"remember\b|always\b|never\b|from now on|going forward|in future|"
    r"make sure (to|you)|please (always|never)|prefer\b|don'?t ever"
    r")\b"
)

# Permission denial recorded by the harness as a tool_result string.
DENIAL_RE = re.compile(
    r"(?i)doesn'?t want to proceed|tool use was rejected|user (rejected|denied|interrupted)"
)

NOISE_MARKERS = (
    "<command-message>",
    "<command-name>",
    "<system-reminder>",
    "Base directory for this skill",
    "Caveat: The messages below",
    "<local-command-stdout>",
)

MAX_EXCERPT = 600

# When --max-signals truncates a session, keep the highest-value tags first
# rather than whatever happened to come early in the transcript.
TAG_PRIORITY = {
    "CORRECTION": 0,
    "DIRECTIVE": 1,
    "FRICTION:denied": 2,
    "FRICTION:error": 3,
    "FRICTION:repeat": 4,
    "PROMPT": 5,
}


def parse_args():
    today = dt.date.today().isoformat()
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="frm", default=today)
    p.add_argument("--to", dest="to", default=today)
    p.add_argument("--repo", default=None)
    p.add_argument("--max-sessions", type=int, default=60)
    p.add_argument("--max-signals", type=int, default=40)
    return p.parse_args()


def encode_repo(repo_path):
    """Reproduce Claude Code's project-dir encoding: every non-alphanumeric
    char becomes '-' (so /Users/me/app.x -> -Users-me-app-x). Matches the
    harness exactly — replacing only '/' silently misses dotted paths."""
    return re.sub(r"[^a-zA-Z0-9]", "-", repo_path.rstrip("/"))


def daterange_bounds(frm, to):
    try:
        start = dt.datetime.strptime(frm, "%Y-%m-%d")
        end = dt.datetime.strptime(to, "%Y-%m-%d")
    except ValueError as e:
        sys.exit(f"invalid date: {e}")
    start = start.replace(hour=0, minute=0, second=0)
    end = end.replace(hour=23, minute=59, second=59)
    return start.astimezone(), end.astimezone()


def parse_ts(s):
    if not s:
        return None
    try:
        # stored as ...Z (UTC); compare in local tz
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def is_noise(text):
    return any(m in text for m in NOISE_MARKERS)


def block_text(content):
    """Return (text, tool_uses, tool_results) from a message.content value."""
    if isinstance(content, str):
        return content, [], []
    texts, tool_uses, tool_results = [], [], []
    if isinstance(content, list):
        for b in content:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text" and b.get("text"):
                texts.append(b["text"])
            elif t == "tool_use":
                tool_uses.append(b)
            elif t == "tool_result":
                tool_results.append(b)
    return "\n".join(texts), tool_uses, tool_results


def tool_result_text(block):
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(
            b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def trunc(s, n=MAX_EXCERPT):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n] + "…"


def mine_session(path, start, end):
    """Return a dict describing one session, or None if nothing in range."""
    signals = []  # (tag, text)
    human_turns = 0
    bash_cmds = Counter()
    first_ts = last_ts = None
    cwd = branch = None
    session_id = path.stem

    try:
        f = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return None

    with f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = e.get("type")
            if etype not in ("user", "assistant"):
                continue
            ts = parse_ts(e.get("timestamp"))
            if ts is None or ts < start or ts > end:
                continue

            if cwd is None:
                cwd = e.get("cwd")
                branch = e.get("gitBranch")
            first_ts = first_ts or ts
            last_ts = ts

            msg = e.get("message") or {}
            text, tool_uses, tool_results = block_text(msg.get("content"))
            text = text.strip()

            if etype == "user":
                # Real typed human prompt (string content, not a tool_result echo).
                if isinstance(msg.get("content"), str) and text and not is_noise(text):
                    human_turns += 1
                    tag = "PROMPT"
                    # Only short turns carry standing corrections/directives; a long
                    # pasted brief (e.g. "Implement the following plan: …") is a task,
                    # not a preference, even if its body contains "never"/"no".
                    if len(text) <= 400:
                        if CORRECTION_RE.search(text) or CORRECTION_INLINE_RE.search(text):
                            tag = "CORRECTION"
                        elif DIRECTIVE_RE.search(text):
                            tag = "DIRECTIVE"
                    signals.append((tag, trunc(text)))
                # Denials / tool errors surfaced as tool_result blocks.
                for tr in tool_results:
                    rt = tool_result_text(tr)
                    denied = DENIAL_RE.search(rt)
                    if tr.get("is_error") or denied:
                        kind = "denied" if denied else "error"
                        signals.append((f"FRICTION:{kind}", trunc(rt, 240)))

            elif etype == "assistant":
                for tu in tool_uses:
                    if tu.get("name") == "Bash":
                        cmd = (tu.get("input") or {}).get("command", "")
                        if cmd:
                            bash_cmds[cmd.strip()] += 1

    if first_ts is None:
        return None

    for cmd, n in bash_cmds.items():
        if n >= 3:
            signals.append(("FRICTION:repeat", f"{n}× `{trunc(cmd, 120)}`"))

    return {
        "session_id": session_id,
        "cwd": cwd or "(unknown)",
        "branch": branch or "?",
        "first_ts": first_ts,
        "last_ts": last_ts,
        "human_turns": human_turns,
        "signals": signals,
    }


def collect_dirs(repo):
    if repo:
        d = PROJECTS_DIR / encode_repo(repo)
        return [d] if d.is_dir() else []
    if not PROJECTS_DIR.is_dir():
        return []
    return [d for d in PROJECTS_DIR.iterdir() if d.is_dir()]


def main():
    args = parse_args()
    start, end = daterange_bounds(args.frm, args.to)

    sessions = []
    for d in collect_dirs(args.repo):
        for jf in d.glob("*.jsonl"):
            try:
                if dt.datetime.fromtimestamp(jf.stat().st_mtime).astimezone() < start:
                    # mtime is the last write; if it predates the window, skip cheaply.
                    continue
            except OSError:
                pass
            s = mine_session(jf, start, end)
            if s and s["signals"]:
                sessions.append(s)

    sessions.sort(key=lambda s: s["first_ts"])

    print(f"# Retrospect digest — {args.frm} to {args.to}")
    print(f"# {len(sessions)} session(s) with signals"
          + (f" in {args.repo}" if args.repo else " across all projects"))
    if not sessions:
        print("\n(no sessions with learning signals in this window)")
        return

    truncated_sessions = max(0, len(sessions) - args.max_sessions)
    for s in sessions[: args.max_sessions]:
        span = f"{s['first_ts']:%Y-%m-%d %H:%M}–{s['last_ts']:%H:%M}"
        print(f"\n## {s['cwd']}")
        print(f"### session {s['session_id'][:8]} | {span} | "
              f"branch {s['branch']} | {s['human_turns']} human turns")
        # stable sort: high-value tags survive truncation, order kept within a tier
        ranked = sorted(s["signals"], key=lambda sig: TAG_PRIORITY.get(sig[0], 9))
        shown = ranked[: args.max_signals]
        for tag, text in shown:
            print(f"[{tag}] {text}")
        extra = len(s["signals"]) - len(shown)
        if extra > 0:
            print(f"… (+{extra} more signals truncated)")

    if truncated_sessions:
        print(f"\n# NOTE: {truncated_sessions} additional session(s) truncated "
              f"(raise --max-sessions to include)")


if __name__ == "__main__":
    main()
