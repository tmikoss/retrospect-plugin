#!/usr/bin/env bash
# Scoped-conventions dispatcher (template).
#
# Lives at ~/.claude/conventions/dispatch.sh, run by a PostToolUse hook (matcher
# Read|Edit|Write). On every Read/Edit/Write it maps the touched file to its
# conventions doc(s) via the case block below and emits them as additionalContext.
# Each doc injects at most once per TTL window per session, so long sessions get
# the conventions again after the context drifts.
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
TTL=900                                 # a doc re-injects after this many seconds

for d in $docs; do
  m="/tmp/claude-conv-$sid-$d"          # per session, per doc
  if [ -f "$m" ]; then
    mtime=$(stat -f %m "$m" 2>/dev/null || echo 0)
    [ $(( $(date +%s) - mtime )) -lt "$TTL" ] && continue
  fi
  touch "$m"
  body=$(cat "$HOME/.claude/conventions/$d" 2>/dev/null) || continue
  out="$out$body"$'\n\n'
done
[ -z "$out" ] && exit 0

printf '%s' "$out" | jq -Rs '{hookSpecificOutput:{hookEventName:"PostToolUse",additionalContext:.}}'
