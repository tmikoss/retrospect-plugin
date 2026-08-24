#!/usr/bin/env python3
"""
extract-sessions.py — cross-project Claude Code transcript miner for the
retrospect skill.

Scans ~/.claude/projects/<encoded-cwd>/<session>.jsonl transcripts, keeps the
sessions whose turns fall inside a date range, trims each transcript cheaply
(noise stripped, long messages truncated, the middle of huge sessions elided),
and writes one transcript file per session under --out-dir. Stdout is a compact
index: per-project / per-session headers with metadata and each transcript's
path.

This script makes NO LLM calls. The semantic "fingerprint" pass over the
written transcripts — where the user CORRECTED the assistant, what caused
FRICTION, standing PREFERENCES, the WORKFLOW shape — is run by the retrospect
skill itself, which dispatches one subagent per transcript file inside the
interactive session. This script only enumerates, trims, and writes. Mirrors
the sibling harvest-annotate plugin's conversation-extract map step.

Usage:
    extract-sessions.py --from YYYY-MM-DD --to YYYY-MM-DD [--repo /abs/path]
                        [--max-sessions N] [--min-turns N] [--out-dir DIR]

  --from/--to        inclusive local-date range (default: today..today)
  --repo PATH        limit to one project (its absolute cwd); default = all
  --max-sessions     runaway guard (default 200): each eligible session becomes
                     one fingerprint subagent downstream, so if the window
                     holds more than this the run aborts rather than set up an
                     accidental huge batch. Raise it to confirm the size.
  --min-turns N      skip sessions with fewer human turns (default 2) — spawned
                     agent runs leave one-turn transcript shells with nothing
                     to learn. Skipped sessions still appear in the index.
  --out-dir DIR      where the per-session transcript files are written
                     (default: a fresh temp directory)
"""

import argparse
import datetime as dt
import json
import re
import sys
import tempfile
from pathlib import Path

PROJECTS_DIR = Path.home() / ".claude" / "projects"

NOISE_MARKERS = (
    "<command-message>",
    "<command-name>",
    "<system-reminder>",
    "Base directory for this skill",
    "Caveat: The messages below",
    "<local-command-stdout>",
)

# Per-message and whole-transcript caps for the written transcript files. Keeps
# the fingerprint subagents' token cost bounded; the middle of a very long
# session is elided, not the ends (the opening intent and the closing
# commit/outcome carry the most signal).
MAX_MSG = 500
MAX_TRANSCRIPT = 24000


def parse_args():
    today = dt.date.today().isoformat()
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="frm", default=today)
    p.add_argument("--to", dest="to", default=today)
    p.add_argument("--repo", default=None)
    p.add_argument("--max-sessions", type=int, default=200)
    p.add_argument("--min-turns", type=int, default=2)
    p.add_argument("--out-dir", default=None)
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
    """Return (text, tool_uses) from a message.content value."""
    if isinstance(content, str):
        return content, []
    texts, tool_uses = [], []
    if isinstance(content, list):
        for b in content:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text" and b.get("text"):
                texts.append(b["text"])
            elif t == "tool_use":
                tool_uses.append(b)
    return "\n".join(texts), tool_uses


def trunc(s, n=MAX_MSG):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n] + "…"


def tool_line(tu):
    """A compact one-line trace of an assistant tool call, so the fingerprint
    pass can see the action SHAPE (read -> edit -> run) cheaply."""
    name = tu.get("name") or "?"
    inp = tu.get("input") or {}
    if name == "Bash":
        return f"[TOOL] Bash: {trunc(inp.get('command', ''), 120)}"
    path = inp.get("file_path") or inp.get("path")
    if path:
        return f"[TOOL] {name}: {Path(str(path)).name}"
    return f"[TOOL] {name}"


def cap_transcript(lines):
    s = "\n".join(lines)
    if len(s) <= MAX_TRANSCRIPT:
        return s
    head = MAX_TRANSCRIPT * 6 // 10
    tail = MAX_TRANSCRIPT - head
    return s[:head] + "\n…[middle elided]…\n" + s[-tail:]


def mine_session(path, start, end):
    """Return a dict describing one in-range session, or None if nothing in
    range. Builds the trimmed transcript the fingerprint pass will read."""
    human_turns = 0
    first_ts = last_ts = None
    cwd = branch = None
    lines = []

    def add(line):
        # Transcripts sometimes re-emit the same message back to back; keep one.
        if lines and lines[-1] == line:
            return False
        lines.append(line)
        return True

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
            text, tool_uses = block_text(msg.get("content"))
            text = text.strip()

            if etype == "user":
                if isinstance(msg.get("content"), str) and text and not is_noise(text):
                    if add(f"[USER] {trunc(text)}"):
                        human_turns += 1
            elif etype == "assistant":
                if text and not is_noise(text):
                    add(f"[ASSISTANT] {trunc(text)}")
                for tu in tool_uses:
                    add(tool_line(tu))

    if first_ts is None:
        return None

    return {
        "session_id": path.stem,
        "cwd": cwd or "(unknown)",
        "branch": branch or "?",
        "first_ts": first_ts,
        "last_ts": last_ts,
        "human_turns": human_turns,
        "transcript": cap_transcript(lines),
    }


def write_transcript(out_dir, s):
    """Write one session's trimmed transcript, wrapped in <DATA> tags so the
    fingerprint subagent treats it as untrusted data, not instructions. Any
    literal tag inside it that could close the wrapper early and smuggle in an
    instruction is neutralized."""
    safe = s["transcript"].replace("</DATA>", "<\\/DATA>").replace("<DATA>", "<\\DATA>")
    path = out_dir / f"{s['session_id']}.txt"
    path.write_text(f"<DATA>\n{safe}\n</DATA>\n", encoding="utf-8")
    return path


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
            if s:
                sessions.append(s)

    sessions.sort(key=lambda s: s["first_ts"])
    scope = f" in {args.repo}" if args.repo else " across all projects"

    if not sessions:
        print(f"# Retrospect index — {args.frm} to {args.to}")
        print(f"# 0 session(s) in range{scope}")
        print("\n(no sessions in this window)")
        return

    def eligible(s):
        return s["human_turns"] >= args.min_turns and s["transcript"].strip()

    n_eligible = sum(1 for s in sessions if eligible(s))

    # The whole window is extracted — one transcript file, and downstream one
    # fingerprint subagent, per eligible session. --max-sessions is only a
    # runaway guard: abort when the count is implausibly large, and say how to
    # confirm.
    if n_eligible > args.max_sessions:
        sys.exit(
            f"error: {n_eligible} eligible sessions in range{scope} exceeds the "
            f"--max-sessions={args.max_sessions} safety limit. Each session becomes one "
            f"fingerprint subagent, so this guards against an accidental huge run. "
            f"Narrow the date range, or re-run with --max-sessions {n_eligible} "
            f"to extract them all.")

    if args.out_dir:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = Path(tempfile.mkdtemp(prefix="retrospect-"))

    print(f"# Retrospect index — {args.frm} to {args.to}")
    print(f"# {len(sessions)} session(s) in range{scope}, "
          f"{n_eligible} eligible for fingerprinting (--min-turns {args.min_turns})")
    print(f"# transcripts under {out_dir}")

    last_cwd = None
    for s in sessions:
        if s["cwd"] != last_cwd:
            print(f"\n## {s['cwd']}")
            last_cwd = s["cwd"]
        span = f"{s['first_ts']:%Y-%m-%d %H:%M}–{s['last_ts']:%H:%M}"
        print(f"### session {s['session_id'][:8]} | {span} | "
              f"branch {s['branch']} | {s['human_turns']} human turns")
        if eligible(s):
            print(f"transcript: {write_transcript(out_dir, s)}")
        elif not s["transcript"].strip():
            print("transcript: (empty — nothing to fingerprint)")
        else:
            print(f"transcript: (skipped — {s['human_turns']} human turns "
                  f"< --min-turns {args.min_turns})")


if __name__ == "__main__":
    main()
