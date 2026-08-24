#!/usr/bin/env bash
# Scoped-conventions dispatcher (template).
#
# Lives at ~/.claude/conventions/dispatch.sh, run by a PostToolUse hook (matcher
# Read|Edit|Write). On every Read/Edit/Write it maps the touched file to its
# conventions doc(s) via the case block below and emits them as additionalContext,
# once per session per doc.
#
# Add a convention: drop the doc in ~/.claude/conventions/ and add one `case`
# arm to the map below, modeled on the commented-out samples.
input=$(cat)
f=$(printf '%s' "$input" | jq -r '.tool_input.file_path // .tool_response.filePath // empty')
[ -z "$f" ] && exit 0

# --- pattern -> doc map (one case block per doc, so a file may match several) ---
# Uncomment / adapt, or add your own arms:
#   case "$f" in *.ts|*.tsx)                                    docs="$docs ts-conventions.md";; esac
#   case "$f" in Gemfile|*/Gemfile|Gemfile.lock|*/Gemfile.lock) docs="$docs gemfile-conventions.md";; esac
docs=""

[ -z "$docs" ] && exit 0

sid=$(printf '%s' "$input" | jq -r '.session_id // "x"')
out=""
for d in $docs; do
  m="/tmp/claude-conv-$sid-$d"          # once-per-session, per doc
  [ -f "$m" ] && continue
  touch "$m"
  body=$(cat "$HOME/.claude/conventions/$d" 2>/dev/null) || continue
  out="$out$body"$'\n\n'
done
[ -z "$out" ] && exit 0

printf '%s' "$out" | jq -Rs '{hookSpecificOutput:{hookEventName:"PostToolUse",additionalContext:.}}'
