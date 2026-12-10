#!/bin/bash
# Regression suite for the kit. Exit 0 only when everything passes.
#   ~/.agents/tests/run.sh                        every section
#   ~/.agents/tests/run.sh hooks install          only those sections
#   ~/.agents/tests/run.sh --skip hooks install   all but those (CI's rest job skips the sections with a job of their
#                                                 own, so a new section lands there)
#   ~/.agents/tests/run.sh --only a,b phase       only the tests named a or b in those sections; a name none of them ran
#                                                 fails the run. Files whose checks aren't named functions (test_docs,
#                                                 test_triage, the .sh tests...) run whole
# The doctor and the mod's tests run first, each alone; then the sections run concurrently, as many as the machine's cores
# allow (a pooled section counts its pool). Each prints as one block, in this order, once it and every section above it have
# finished; none prints before the last section has started.
cd "$(dirname "$0")" || exit 2
export PYTHONDONTWRITEBYTECODE=1  # the tests import hooks and tools: no __pycache__ left in the checkout
unset AGENTS_SUITE_ONLY  # the tests --only names (kit_home.selected); a run without --only runs every test
unset AGENTS_QUALITY_LOG AGENTS_REVIEW_CASES  # a skill eval's run would send the tests' rows to its own files
# The tests reach the kit through ~/.agents. Run from another checkout, re-run under a HOME holding only .agents,
# linked to it, as the verify overlay does. Its tests see no install outside .agents, so the doctor is skipped.
if [ "$(cd .. && pwd -P)" != "$(cd "$HOME/.agents" 2>/dev/null && pwd -P)" ]; then
  kit_home=$(mktemp -d "${TMPDIR:-/tmp}/kit-suite-home-XXXXXX") || exit 2
  ln -s "$(cd .. && pwd -P)" "$kit_home/.agents" || { rmdir "$kit_home"; exit 2; }  # else the re-run would loop
  # exec, so a signal reaches the suite's own handlers; it removes this HOME on exit.
  # npm's cache stays the user's: node_deps installs a worktree's dependencies from it.
  npm_config_cache=${npm_config_cache:-$(npm config get cache 2>/dev/null)} \
    HOME="$kit_home" AGENTS_SUITE_OWN_HOME="$kit_home" exec bash "$PWD/run.sh" "$@"
fi
remove_own_home() {  # the link first: rm never reaches the checkout
  [ -n "${AGENTS_SUITE_OWN_HOME:-}" ] && rm -f "$AGENTS_SUITE_OWN_HOME/.agents" && rm -rf "$AGENTS_SUITE_OWN_HOME"
  return 0
}
trap remove_own_home EXIT
# A hook run by a test must log into the test's own place (its HOME, or AGENTS_LOG_DIR), never into the real log the
# monthly job reads. A line counts as this run's when it carries the run's id (hooklog adds AGENTS_SUITE_RUN) or its cwd
# is under the run's own temp root; sessions logging from elsewhere in the temp dir while the suite runs have neither.
hook_log="$HOME/.agents/logs/hooks.jsonl"
from_tests() { python3 - "$hook_log" "$run_root" "$AGENTS_SUITE_RUN" <<'PY'
import json, os, sys
log, root, run = sys.argv[1:]
root = os.path.realpath(root)
lines = open(log, errors="replace").read().splitlines() if os.path.exists(log) else []
count = 0
for line in lines:
    try:
        entry = json.loads(line)
        cwd = os.path.realpath(str(entry.get("cwd") or ""))
    except (ValueError, AttributeError):
        continue  # a line cut by a crash, or still being appended
    count += entry.get("suite_run") == run or os.path.commonpath([cwd, root]) == root
print(count)
PY
}
# Nor may a test write the kit's approvals/: run from ~/.agents, it is the user's live store of approvals.
approvals="$HOME/.agents/approvals"
# `state` prints every entry under it, `compare` what changed since the state on stdin; either exits 1 when it can't read it.
approvals_py='
import os, sys
def state(root):
    if not os.path.lexists(root):
        return {}
    if not os.path.isdir(root):
        sys.exit(f"{root} is not a directory")
    def fail(error):
        raise error
    lines = {}
    for top, dirs, files in os.walk(root, onerror=fail):
        dirs.sort()
        lines[os.path.normpath(os.path.join("approvals", os.path.relpath(top, root))) + "/"] = None
        for name in files + [name for name in dirs if os.path.islink(os.path.join(top, name))]:
            info = os.lstat(os.path.join(top, name))
            path = os.path.join("approvals", os.path.relpath(os.path.join(top, name), root))
            lines[path] = f"{info.st_size}\t{info.st_mtime_ns}"
    return lines
mode, root = sys.argv[1:3]
if mode == "state":
    for path, value in sorted(state(root).items()):
        print(path if value is None else f"{path}\t{value}")
else:
    before = dict((line.split("\t", 1) + [None])[:2] for line in sys.stdin.read().splitlines() if line)
    after = state(root)
    for path in sorted(set(before) | set(after)):
        if before.get(path, 0) != after.get(path, 0):
            print("  " + ("created" if path not in before else "removed" if path not in after else "changed"), path)
'
approvals_state() { python3 -c "$approvals_py" state "$approvals"; }
approvals_changes() { printf '%s\n' "$approvals_before" | python3 -c "$approvals_py" compare "$approvals"; }
approvals_before=$(approvals_state) && approvals_read=1 || approvals_read=0

# Each section is a function section_<name> (dashes as underscores) that returns non-zero on any failure.
sections=("hooks|hooks" "generic-verify|generic verify" "gh-wrapper|gh proxy wrapper" "baselines|harness baselines"
  "semgrep|semgrep rules" "phase|flow phase" "support-run|support role reviewer" "quality-log|quality log input" "test-types|test type summary"
  "pr-comments|pull request comments not handled yet" "free-branch|free a branch from its worktree" "prune-merged|remove merged worktrees and branches"
  "pr-validation|pull request validation section" "decision-report|decision page" "evidence-video|CLI check videos" "approve|approvals from a dialog" "spec|spec lint and second reading" "build-ab|build-model A/B"
  "verify-changed|verify on changed lines" "structure-facts|structure facts for review" "deps|dependencies" "outcomes|outcomes and escapes" "cut-effect|skill cut effect" "review-eval|review evals" "skill-eval|skill evals" "mutants|mutant runner"
  "sessions|sessions and phases" "triage|triage" "ci-wait|CI wait" "health|weekly health report" "due-run|scheduled jobs catch up" "mods|Claude Code mod"
  "docs|framework reference" "site|site build" "version|version" "install|install on a new machine"
  "doctor|install doctor" "kit-home|every test refuses another checkout" "run-sh|tests/run.sh --only")
names=("${sections[@]%%|*}")
pooled_sections="hooks decision-report phase"  # their tests run in a pool of up to 8 workers

section_hooks() { local f=0; python3 test_hooks.py || f=1; python3 test_private_terms.py || f=1; python3 test_process_group.py || f=1; return $f; }
section_generic_verify() { python3 test_verify_auto.py; }
section_gh_wrapper() { bash test_gh_wrapper.sh; }
section_baselines() { python3 test_baseline.py; }
section_semgrep() {
  local got
  got=$(cd fixtures && semgrep --config ~/.agents/repos/_shared/wordpress.semgrep.yml --metrics=off --disable-version-check \
    --json wordpress-rules.php update-option.php 2>/dev/null | jq -r '.results[] | "\(.path):\(.start.line) \(.check_id|split(".")|last)"' | sort)
  if [ "$got" = "$(sort fixtures/semgrep-expected.txt)" ]; then echo "ok   rules match fixtures"
  else echo "FAIL rules differ from fixtures:"; diff <(sort fixtures/semgrep-expected.txt) <(echo "$got"); return 1; fi
}
section_phase() { python3 test_phase.py; }
section_support_run() { python3 test_support_run.py; }
section_quality_log() { python3 test_quality_log.py; }
section_test_types() { python3 test_test_types.py; }
section_pr_comments() { python3 test_pr_comments.py; }
section_free_branch() { python3 test_free_branch.py; }
section_prune_merged() { python3 test_prune_merged.py; }
section_pr_validation() { python3 test_pr_validation.py; }
section_decision_report() { python3 test_decision_report.py; }
section_evidence_video() { python3 test_evidence_video.py; }
section_approve() { python3 test_approve.py; }
section_spec() { python3 test_spec.py; }
section_build_ab() { python3 test_build_ab.py; }
section_verify_changed() { python3 test_verify_changed.py; }
section_structure_facts() { python3 test_structure_facts.py; }
section_deps() { python3 test_deps.py; }
section_outcomes() { python3 test_outcomes.py; }
section_cut_effect() { python3 test_cut_effect.py; }
section_review_eval() { python3 test_review_eval.py; }
section_skill_eval() { python3 test_skill_eval.py; }
section_mutants() { python3 test_mutants.py; }
section_sessions() { python3 test_extract_sessions.py; }
section_triage() {
  local f=0
  if ~/.agents/bin/triage --json --range HEAD~1..HEAD 2>/dev/null | jq -e '.tier and .lenses.correctness' >/dev/null; then
    echo "ok   triage produces a tier and lenses"
  else echo "FAIL triage"; f=1; fi
  python3 test_triage.py || f=1
  return $f
}
section_ci_wait() { python3 test_ci_wait.py; }
section_health() { python3 test_health.py; }
section_due_run() { python3 test_due_run.py; }
section_mods() {
  local f=0 kit=~/.agents
  command -v claude >/dev/null || { echo "FAIL claude is not installed: the mod can't be validated or tested"; return 1; }
  local validated; validated=$(cd "$kit/mods/kit" && claude plugin validate --strict . 2>&1) && echo "ok   claude plugin validate --strict" \
    || { echo "FAIL claude plugin validate --strict:"; echo "$validated" | tail -8; f=1; }
  (cd "$kit/mods/kit" && claude plugin test) || f=1
  # claude-code/testing reads timeoutMs and ignores timeout, so such a test keeps the 5 s default and fails on a slow runner.
  local ignored; ignored=$(grep -rnE "\{ *timeout *:" "$kit/mods" --include='*.test.ts' --include='*.test.tsx' --exclude-dir=node_modules)
  if [ -z "$ignored" ]; then echo "ok   every mod test's time limit uses timeoutMs"
  else echo "FAIL claude plugin test ignores timeout (it reads timeoutMs), so these keep 5 s:"; echo "$ignored"; f=1; fi
  # The flow must work without the mod: nothing it runs on may depend on it. Only bin/docs (which documents it)
  # and bin/changelog (which sets its version) name it.
  local users dir dirs=()
  for dir in hooks skills bin repos/_shared adapters monitors launchd tools review-mining; do dirs+=("$kit/$dir"); done
  users=$(grep -rlE "kit@agents-kit|mods/kit|features\.js|hooks/register\.js" "${dirs[@]}" --exclude-dir=node_modules 2>/dev/null \
    | grep -vxE "$kit/bin/(docs|changelog)")
  if [ -z "$users" ]; then echo "ok   no hook, skill or tool depends on the mod"
  else echo "FAIL these depend on the mod, so the flow would break without it:"; echo "$users"; f=1; fi
  return $f
}
# A worktree has no node_modules until someone installs them: install them from the lockfile, mostly from npm's cache.
node_deps() {
  [ -d ~/.agents/"$1"/node_modules ] && return 0
  if (cd ~/.agents/"$1" && npm ci --prefer-offline --no-audit --no-fund >/dev/null 2>&1); then
    echo "ok   installed $1 dependencies (npm ci)"
  else echo "FAIL npm ci failed in $(cd ~/.agents && pwd -P)/$1"; return 1; fi
}
section_docs() {
  local f=0
  python3 test_skill_names.py || f=1
  python3 test_docs.py || f=1
  python3 test_session_replies.py || f=1
  node_deps tools/mermaid || return 1
  ~/.agents/bin/docs --check || f=1
  node ~/.agents/tools/mermaid/check.mjs ~/.agents/docs/framework.md || f=1
  return $f
}
section_site() {
  local f=0
  node_deps site || return 1
  if node ~/.agents/site/build.mjs >/dev/null; then echo "ok   landing and docs build from the current sources"
  else f=1; fi
  python3 test_site_palette.py || f=1
  return $f
}
section_version() {
  local f=0 version
  version=$(cat ~/.agents/VERSION)
  if [[ $version =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] \
    && grep -qxE "## \[${version//./\\.}\] - [0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])" ~/.agents/CHANGELOG.md; then
    echo "ok   VERSION $version has its CHANGELOG entry"
  else echo "FAIL VERSION ($version) needs a '## [$version] - <date>' heading in CHANGELOG.md"; f=1; fi
  plugin_version=$(jq -r .version ~/.agents/mods/kit/.claude-plugin/plugin.json)
  if [ "$plugin_version" = "$version" ]; then echo "ok   the kit's Claude Code plugin is at VERSION $version"
  else echo "FAIL mods/kit/.claude-plugin/plugin.json has version $plugin_version, VERSION has $version (bin/changelog release sets both)"; f=1; fi
  bash test_changelog_check.sh || f=1
  return $f
}
section_install() { bash test_install.sh; }
section_run_sh() { python3 test_run_sh.py; }
section_kit_home() {
  local missing
  missing=$(grep -L -E '^import kit_home\b|^\. "\$\(dirname "\$0"\)/kit_home\.sh"' test_*.py test_*.sh)
  if [ -z "$missing" ]; then echo "ok   every test loads kit_home first"
  else echo "FAIL these tests don't load kit_home, so run from a worktree they'd test ~/.agents:"; echo "$missing"; return 1; fi
}
section_doctor() {
  local doctor doctor_status warnings
  if [ -n "${AGENTS_SUITE_OWN_HOME:-}" ]; then
    echo "skipped: the doctor checks an installed HOME, and this run made its own; run it from ~/.agents"; return 0
  fi
  doctor=$(~/.agents/install.sh --doctor 2>&1); doctor_status=$?
  warnings=$(grep "  warn " <<<"$doctor")
  if [ $doctor_status = 0 ] && [ -z "$warnings" ]; then echo "ok   no warnings"; return 0; fi
  [ -n "$warnings" ] && echo "$warnings"
  [ $doctor_status = 0 ] || echo "FAIL install.sh --doctor exited $doctor_status: $(tail -3 <<<"$doctor")"
  return 1
}

skip=0 only='' asked=()
[ "${1-}" = --skip ] && { skip=1; shift; [ $# -gt 0 ] || { echo "--skip needs section names"; exit 2; }; }
if [ "${1-}" = --only ]; then
  [ $skip = 0 ] || { echo "--only doesn't combine with --skip"; exit 2; }
  only=${2-}
  [[ $only =~ ^[A-Za-z_][A-Za-z0-9_]*(,[A-Za-z_][A-Za-z0-9_]*)*$ ]] || { echo "--only needs test names, comma-separated: --only <test>[,<test>...] <section>..."; exit 2; }
  shift 2
  [ $# -gt 0 ] || { echo "--only needs the sections to look in: --only $only <section>..."; exit 2; }
fi
for arg in "$@"; do
  if [[ ( $arg = --only && $skip = 1 ) || ( $arg = --skip && -n $only ) ]]; then echo "--only doesn't combine with --skip"; exit 2; fi
done
for arg in "$@"; do
  known=0
  for name in "${names[@]}"; do [ "$arg" = "$name" ] && known=1; done
  [ $known = 1 ] || { echo "unknown section: $arg (sections: ${names[*]}; --skip or --only goes first)"; exit 2; }
  asked+=("$arg")
done
picked=()
for i in "${!names[@]}"; do
  named=0
  for arg in "${asked[@]-}"; do [ "$arg" = "${names[$i]}" ] && named=1; done
  if [ ${#asked[@]} = 0 ] || [ $named != $skip ]; then picked+=("$i"); fi
done
[ ${#picked[@]} -gt 0 ] || { echo "no section left to run"; exit 2; }

run_root=$(mktemp -d "${TMPDIR:-/tmp}/kit-suite-XXXXXX") || exit 2
trap 'rm -rf "$run_root"; remove_own_home' EXIT
out="$run_root/out" && mkdir "$out" "$run_root/tmp" || exit 2
export TMPDIR="$run_root/tmp" AGENTS_SUITE_RUN="${run_root##*/}"
[ -n "$only" ] && export AGENTS_SUITE_ONLY="$only"
# A script's background jobs ignore SIGINT, so a signal here ends each section's process tree. No set -m: a group per
# section would outlive a harness that kills this shell's process group on timeout. Each process is stopped before its
# children are listed: test_hooks' pool would otherwise start the next test as each one dies, and orphan it.
end_tree() {
  local child
  kill -STOP "$1" 2>/dev/null
  for child in $(pgrep -P "$1"); do end_tree "$child"; done
  kill -TERM "$1" 2>/dev/null; kill -CONT "$1" 2>/dev/null
}
interrupted() { for pid in $(jobs -pr); do end_tree "$pid"; done; wait; exit "$1"; }  # running ones only: a finished one's pid may be reused
trap 'interrupted 129' HUP
trap 'interrupted 130' INT
trap 'interrupted 143' TERM
# The doctor and the mod's tests run first, each on its own: the doctor bounds each tool's --version, and with every
# other section running a working semgrep took 13-27 s to answer on a CI runner, against 1.5 s alone; the mod's tests
# have a 5 s limit each, and tests that take 17 ms alone took over 5.5 s there.
pids=() alone=()
for n in "${!picked[@]}"; do
  i=${picked[$n]}
  case ${names[$i]} in doctor|mods) "section_${names[$i]}" >"$out/$i" 2>&1; alone[$n]=$? ;; esac
done
# The rest go through the list in order, each starting once the workers running leave room for it under the core count:
# a later section that fits starts ahead of an earlier one that doesn't.
cores=$(getconf _NPROCESSORS_ONLN 2>/dev/null)
[[ $cores =~ ^[1-9][0-9]*$ ]] || cores=1
pending=() workers=()
for n in "${!picked[@]}"; do
  i=${picked[$n]}
  [ -n "${alone[$n]:-}" ] && continue
  pending+=("$n")
  case " $pooled_sections " in *" ${names[$i]} "*) workers[$n]=$(( cores < 8 ? cores : 8 )) ;; *) workers[$n]=1 ;; esac
done
while [ ${#pending[@]} -gt 0 ]; do
  running=" $(jobs -pr | tr '\n' ' ')" used=0
  for n in "${!pids[@]}"; do
    case $running in *" ${pids[$n]} "*) used=$((used + workers[n])) ;; esac
  done
  waiting=()
  for n in "${pending[@]}"; do
    i=${picked[$n]}
    if [ $((used + workers[n])) -le "$cores" ]; then
      ( "section_${names[$i]//-/_}" >"$out/$i" 2>&1; echo $? >"$out/$i.status" ) &
      pids[$n]=$!
      used=$((used + workers[n]))
    else
      waiting+=("$n")
    fi
  done
  pending=("${waiting[@]}")
  [ ${#pending[@]} -gt 0 ] && sleep 0.2
done
fail=0
for n in "${!picked[@]}"; do
  i=${picked[$n]}
  if [ -n "${alone[$n]:-}" ]; then status=${alone[$n]}
  else
    # The file decides, not `wait`: bash 3.2 has answered 127 for a section that ended long before this line, and a pass
    # read as a failure. `wait` still holds the block back until the section ends, and answers for one killed before the file.
    wait "${pids[$n]}" 2>/dev/null; status=$?
    [ -f "$out/$i.status" ] && status=$(<"$out/$i.status")
  fi
  [ "$status" = 0 ] || fail=1
  printf '\n== %s\n' "${sections[$i]#*|}"
  cat "$out/$i"
  if [ "$status" != 0 ] && ! grep -q '^FAIL ' "$out/$i"; then
    [ -z "$(tail -c1 "$out/$i")" ] || echo  # the section stopped mid-line, and a FAIL counts only at a line's start
    echo "FAIL ${names[$i]} exited $status without naming a failing test"
  fi
done

if [ -n "$only" ]; then
  printf '\n== %s\n' "tests named by --only"
  missing=0 ran=()
  for i in "${picked[@]}"; do ran+=("$out/$i"); done
  IFS=, read -ra wanted <<<"$only"
  for name in "${wanted[@]}"; do
    # structure-facts reports a test it can't run as "skip <name>: <why>": it ran, so it was found.
    awk -v n="$name" '$0 == "ok   " n || $0 == "FAIL " n || index($0, "skip " n ": ") == 1 { found = 1 } END { exit !found }' \
      "${ran[@]}" || { echo "FAIL no test named $name in ${asked[*]}"; missing=1; fail=1; }
  done
  [ $missing = 1 ] || echo "ok   every test named ran or was skipped"
fi

printf '\n== %s\n' "real hook log untouched"
if ! logged=$(from_tests); then
  echo "FAIL couldn't read $hook_log"; fail=1
elif [ "$logged" -gt 0 ]; then
  echo "FAIL $logged lines from tests landed in $hook_log: give the test its own HOME or AGENTS_LOG_DIR"; fail=1
else echo "ok   no test logged into $hook_log"; fi

printf '\n== %s\n' "the kit's approvals untouched"
if [ "$approvals_read" = 0 ]; then
  echo "FAIL couldn't read $approvals before the run"; fail=1
elif printf '%s\n' "$approvals_before" | grep -q "$(printf '\t')" && [ -z "${AGENTS_SUITE_OWN_HOME:-}" ]; then
  echo "skipped: $approvals held approvals before the run and live sessions write there; a run from a worktree checks it"
elif ! changes=$(approvals_changes); then
  echo "FAIL couldn't compare $approvals with its state before the run"; fail=1
elif [ -n "$changes" ]; then
  echo "FAIL tests wrote the kit's approvals in $approvals: give the test its own HOME"; echo "$changes"; fail=1
else echo "ok   no test wrote $approvals"; fi

echo
[ $fail = 0 ] && echo "ALL PASSED" || echo "FAILURES ABOVE"
exit $fail
