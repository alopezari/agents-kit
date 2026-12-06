#!/bin/bash
# Weekly framework health check. Deterministic, no model calls.
# Writes research/health/<date>.md and notifies only when something needs attention.
#   ~/.agents/monitors/health.sh [--quiet] [--scheduled]   --scheduled: launchd's run, skipped when this week's already started
set -uo pipefail
quiet=0 scheduled=0
for arg; do
  case $arg in
    --quiet) quiet=1 ;;
    --scheduled) scheduled=1 ;;
    *) echo "usage: health.sh [--quiet] [--scheduled]" >&2; exit 2 ;;
  esac
done
K="$HOME/.agents"
if [ $scheduled = 1 ]; then
  python3 "$K/monitors/due-run.py" agents-health; due=$?
  [ $due = 1 ] && exit 0
  [ $due = 0 ] || exit $due
fi
python3 "$K/monitors/due-run.py" agents-health --started || exit 2
STATE="$K/monitors/state"
REPORT="$K/research/health/$(date +%F).md"
mkdir -p "$STATE" "$(dirname "$REPORT")"
problems=()
notes=()

days_since() { echo $(( ( $(date +%s) - $(stat -f %m "$1") ) / 86400 )); }

# 1. Regression suite (hooks, semgrep rules, triage, install doctor).
suite=$("$K/tests/run.sh" 2>&1); suite_rc=$?
failing_tests=$(grep '^FAIL ' <<<"$suite")
if [ $suite_rc != 0 ]; then
  failed=${failing_tests:-exited $suite_rc without naming a failing test; its last line: $(tail -1 <<<"$suite")}
  failed=$({ head -5 <<<"$failed"; grep '^  warn ' <<<"$suite" | head -5; } | tr '\n' ';')
  problems+=("Regression suite failed: $failed")
fi
# The report keeps a failing block's lines but its ok ones, so a traceback before a FAIL and the detail after it
# survive: the block's first 40, then only its FAIL lines.
suite_report() {
  if [ $suite_rc != 0 ] && [ -z "$failing_tests" ]; then tail -20 <<<"$suite"; return; fi
  awk '
    function flush(  i) {
      if (failed) { if (header != "") print header; for (i = 1; i <= n; i++) if (i <= 40 || detail[i] ~ /^FAIL /) print detail[i] }
      else for (i = 1; i <= m; i++) print summary[i]
      header = ""; n = m = failed = 0
    }
    /^== / { flush(); header = $0; summary[++m] = $0; next }
    /^FAIL / { failed = 1 }
    /^(ok|FAIL|ALL|FAILURES|[0-9]+\/)/ { summary[++m] = $0 }
    !/^ok / && $0 != "" { detail[++n] = $0 }
    END { flush() }
  ' <<<"$suite"
}

# 2. Harness and tool versions: a new version can change the hook contract or add a native feature.
programs=$(cat "$K/deps.txt" "$K"/profiles/*/deps.txt 2>/dev/null | grep -Ev '^[[:space:]]*(#|$)' | awk '{ p = $2; sub(/>=.*/, "", p) } p != "chrome" { print p }')
current=$(for c in claude codex $programs; do
  printf '%s %s\n' "$c" "$($c --version 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)?[^ ]*' | head -1)"; done | sort -u)
if [ -f "$STATE/versions.txt" ]; then
  changed=$(diff <(sort "$STATE/versions.txt") <(sort <<<"$current") | grep '^>' | cut -c3-)
  [ -n "$changed" ] && notes+=("Versions changed since last week: $(tr '\n' ';' <<<"$changed")the suite above ran against them.")
fi
echo "$current" > "$STATE/versions.txt"
# Missing required or recommended programs already fail the suite's doctor section above.

# 3. PHPUnit baselines: a stale baseline hides new failures or blocks on fixed ones.
for b in "$K"/repos/*/phpunit-baseline.txt; do
  [ -e "$b" ] || continue
  age=$(days_since "$b")
  [ "$age" -gt 45 ] && notes+=("$(basename "$(dirname "$b")") PHPUnit baseline is $age days old; refresh with its verify --refresh-baseline.")
done

# 4. Scheduled jobs actually ran.
last=$(cat "$K/review-mining/last-success" 2>/dev/null)
if [ -n "$last" ]; then
  age=$(( ( $(date +%s) - $(date -j -u -f %Y-%m-%dT%H:%M:%SZ "$last" +%s) ) / 86400 ))
  [ "$age" -gt 40 ] && problems+=("Monthly review mining last succeeded $age days ago.")
elif [ "$(date +%d)" -gt 7 ] && [ -d "$K/review-mining/runs/$(date +%Y-%m)" ]; then
  problems+=("Monthly review mining ran this month but never produced a proposal.")
fi
seen=" "
for tpl in "$K"/launchd/*.plist "$K"/profiles/*/launchd/*.plist; do
  [ -e "$tpl" ] || continue
  case "${tpl#"$K"/}" in *[[:space:]\&\#\\\<\>]*) continue ;; esac  # install.sh skips these
  label="com.$(id -un).$(basename "$tpl" .plist)"
  case "$seen" in *" $label "*) continue ;; esac  # two profiles naming a job alike installed one of them
  seen+="$label "
  launchctl list "$label" >/dev/null 2>&1 || problems+=("launchd job $label is not loaded; run ~/.agents/install.sh.")
done
for link in "$HOME/.claude/CLAUDE.md" "$HOME/.codex/AGENTS.md"; do
  [ -L "$link" ] && [ ! -e "$link" ] \
    && problems+=("$link links to $(readlink "$link"), which is missing: sessions load no global instructions; run ~/.agents/install.sh.")
done
[ -s "$K/monitors/state/review-mining.err.log" ] && [ "$(days_since "$K/monitors/state/review-mining.err.log")" -lt 8 ] \
  && notes+=("review-mining wrote to its error log this week: $(tail -1 "$K/monitors/state/review-mining.err.log")")

# 5. Leftovers that should never persist.
[ -e "$K/approvals/linear" ] && [ "$(days_since "$K/approvals/linear")" -ge 1 ] && notes+=("A Linear approval file is older than a day; it is expired but can be removed.")
stale_overrides=$(python3 "$K/hooks/stop_checks.py" leftover-overrides)
[ -n "$stale_overrides" ] && problems+=("Marked temporary docker overrides left behind: $(tr '\n' ' ' <<<"$stale_overrides")")
old_tmp=$(find "${TMPDIR:-/tmp}/agent-hooks" -type f -mtime +14 2>/dev/null | wc -l | tr -d ' ')
[ "$old_tmp" -gt 0 ] && find "${TMPDIR:-/tmp}/agent-hooks" -type f -mtime +14 -delete 2>/dev/null && notes+=("Removed $old_tmp hook session files older than 14 days.")

# 5b. Cost settings drift: fast modes bill 2-2.5x for the same work.
[ "$(jq -r '.fastMode // false' "$HOME/.claude/settings.json")" = true ] && problems+=("Claude Code fastMode is on in ~/.claude/settings.json.")
grep -qE '^service_tier *= *"(fast|priority)"' "$HOME/.codex/config.toml" && problems+=("Codex service_tier is set to a fast tier.")
grep -qE '^fast_mode *= *false' "$HOME/.codex/config.toml" || problems+=("Codex [features] fast_mode is not false.")
grep -qE '^model_reasoning_effort *= *"ultra"' "$HOME/.codex/config.toml" && notes+=("Codex default effort is ultra, which spawns subagents on every task.")

# 6. Log growth.
for f in "$K"/logs/*.jsonl; do
  [ -e "$f" ] || continue
  kb=$(( $(stat -f %z "$f") / 1024 ))
  [ "$kb" -gt 20480 ] && notes+=("$(basename "$f") is ${kb} KB; consider rotating it.")
done

# 7. Hook activity this week (context for the monthly analysis, never a problem by itself).
since=$(date -u -v-7d +%Y-%m-%dT%H:%M:%S)
activity=$(jq -r --arg s "$since" 'select(.ts >= $s) | "\(.hook) \(.decision)"' "$K/logs/hooks.jsonl" 2>/dev/null | sort | uniq -c | sort -rn)

{
  echo "# Framework health $(date +%F)"
  echo
  echo "## Needs attention"
  [ ${#problems[@]} = 0 ] && echo "Nothing." || printf -- '- %s\n' "${problems[@]}"
  echo
  echo "## Notes"
  [ ${#notes[@]} = 0 ] && echo "Nothing." || printf -- '- %s\n' "${notes[@]}"
  echo
  echo "## Hook activity, last 7 days"
  echo '```'; echo "${activity:-none}"; echo '```'
  echo
  echo "## Regression suite"
  echo '```'; suite_report; echo '```'
} > "$REPORT"

if [ ${#problems[@]} -gt 0 ]; then
  osascript -e "display notification \"${#problems[@]} problem(s); see ~/.agents/research/health/$(date +%F).md\" with title \"Agent kit health\"" 2>/dev/null || true
  exit 1
fi
[ $quiet = 1 ] || echo "Healthy. Report: $REPORT"
