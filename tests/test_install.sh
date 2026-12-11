#!/bin/bash
# A real install of the current kit into an empty HOME, as on a new machine, then --doctor on it.
# Scheduled jobs are skipped: launchd labels are per user and would replace the real ones.
. "$(dirname "$0")/kit_home.sh"
set -uo pipefail
home=$(mktemp -d "${TMPDIR:-/tmp}/agents-install-XXXXXX")
trap 'rm -rf "$home"' EXIT
# site/dist is left out because run.sh's site build deletes and rewrites it while this copies.
rsync -a --exclude node_modules --exclude /logs --exclude /backups --exclude /research --exclude /profiles \
  --exclude /approvals --exclude /monitors/state --exclude /site/dist "$HOME/.agents/" "$home/.agents/"
# Dependencies are linked, not reinstalled: the test is about install.sh, not npm.
for dir in "$HOME"/.agents/tools/*/ "$HOME"/.agents/site/; do
  rel=${dir#"$HOME"/.agents/}
  [ -d "$dir/node_modules" ] && ln -s "$dir/node_modules" "$home/.agents/${rel}node_modules"
done
# The machine lacks gh, semgrep, gitleaks, agent-browser and ffmpeg, and a fake brew "installs" them as stubs: install.sh must
# install missing required and recommended programs, and only report optional ones.
# Real programs are reached through scripts, not symlinks: a test writing a fake over one must replace the script,
# never the real binary (a symlink once let a fake claude overwrite the installed Claude Code).
bin="$home/bin"; mkdir -p "$bin"; real_programs=()
for program in python3 git jq node npm claude codex; do
  path=$(command -v "$program") || continue
  real_programs+=("$path"); printf '#!/bin/sh\nexec "%s" "$@"\n' "$path" > "$bin/$program"; chmod +x "$bin/$program"
done
real_before=$(for path in "${real_programs[@]}"; do stat -Lf '%N %m %z' "$path"; done)
# A formula with a fake in $home/fakes/formulas installs that fake.
formulas="$home/fakes/formulas"; mkdir -p "$formulas"
printf '#!/bin/bash\n[ "$1" = install ] || exit 1\nrm -f "%s/${!#}"\nif [ -f "%s/${!#}" ]; then cp "%s/${!#}" "%s/${!#}"; else printf "#!/bin/sh\\n" > "%s/${!#}"; fi\nchmod +x "%s/${!#}"\n' \
  "$bin" "$formulas" "$formulas" "$bin" "$bin" "$bin" > "$bin/brew"
chmod +x "$bin/brew"
# A program whose first launch outlasts the doctor's 10 s, as a newly installed one can on macOS; later ones answer at once.
printf '#!/bin/sh\n[ -e "%s/coldstart.launched" ] || { touch "%s/coldstart.launched"; sleep 11; }\necho "coldstart 2.3.4"\n' \
  "$home" "$home" > "$formulas/coldstart"
# Only a time-out warns: a --version that fails at once is no sign of a slow first launch.
printf '#!/bin/sh\nexit 2\n' > "$formulas/noversion"
# A semgrep that waits on its online update check unless told to skip it, past the first-launch bound.
printf '#!/bin/sh\n[ "$SEMGREP_ENABLE_VERSION_CHECK" = 0 ] || sleep 600\necho 1.176.0\n' > "$formulas/semgrep"
real_path=$PATH q="'"
export PATH="$bin:/usr/bin:/bin:/usr/sbin:/sbin"
# The harnesses report looks for apps here, so this machine's own apps don't show in the test's runs.
export AGENTS_APPLICATIONS_DIR="$home/fakes/apps"
# A profile needs docker, which the core lists as optional: the stricter tier wins, so it gets installed.
mkdir -p "$home/.agents/profiles/work"
printf '%s\n' "required docker brew:docker the profile's containerized verify" "required coldstart brew:coldstart a test" \
  "required noversion brew:noversion a test" > "$home/.agents/profiles/work/deps.txt"
fail=0
# Nobody can answer a prompt here: without --yes nothing is installed, and the warning says how to.
first=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" </dev/null 2>&1)
if [ ! -e "$bin/gh" ] && echo "$first" | grep -q "warn  gh is missing (required).*or with --yes"; then
  echo "ok   without a terminal or --yes, install.sh installs nothing and says how to"
else echo "FAIL install.sh without --yes: $(echo "$first" | grep -E "gh( |$)")"; fail=1; fi
if out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --yes 2>&1); then
  echo "ok   install.sh completes on an empty HOME"
else
  echo "FAIL install.sh on an empty HOME:"; echo "$out" | tail -5; fail=1
fi
if echo "$out" | grep -qiE "unbound|error|No such file"; then
  echo "FAIL install.sh printed errors:"; echo "$out" | grep -iE "unbound|error|No such file"; fail=1
fi
for program in gh semgrep gitleaks docker agent-browser ffmpeg; do
  if echo "$out" | grep -qF "fix   $program installed (brew install $program)"; then echo "ok   install.sh installs a missing $program"
  else echo "FAIL install.sh did not install the missing $program"; fail=1; fi
done
if echo "$out" | grep -qF "fix   agent-browser's Chrome installed (agent-browser install)"; then
  echo "ok   install.sh downloads the Chrome a newly installed agent-browser drives"
else echo "FAIL install.sh installed agent-browser without its Chrome: $(echo "$out" | grep "agent-browser")"; fail=1; fi
if echo "$out" | grep -q "  info  playwright-cli not installed" && [ ! -e "$bin/playwright-cli" ]; then
  echo "ok   install.sh reports a missing optional program without installing it"
else echo "FAIL optional playwright-cli: $(echo "$out" | grep playwright-cli)"; fail=1; fi
# Impeccable's engine isn't on PATH: the doctor finds it in the launcher's version cache, and never downloads it.
engine="$home/.impeccable/bin/$(cat "$home/.agents/skills/impeccable/scripts/VERSION" 2>/dev/null)"
# An `impeccable` on PATH can be a launcher that downloads the engine when run: the doctor must not run it.
mkdir -p "$home/fakes/launcher"
printf '#!/bin/sh\ntouch "%s/downloaded"\n' "$home" > "$home/fakes/launcher/impeccable"; chmod +x "$home/fakes/launcher/impeccable"
before=$(PATH="$home/fakes/launcher:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
mkdir -p "$engine" && printf '#!/bin/sh\n' > "$engine/impeccable" && chmod +x "$engine/impeccable"
after=$(PATH="$home/fakes/launcher:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
if echo "$before" | grep -q "  info  impeccable not installed" && echo "$after" | grep -qxE "  ok    impeccable( [0-9.]+)?" \
  && [ "$(ls "$home/.impeccable/bin")" = "$(basename "$engine")" ] && [ ! -e "$home/downloaded" ]; then
  echo "ok   --doctor reports Impeccable's engine from its cache, without fetching it"
else echo "FAIL Impeccable engine: before: $(echo "$before" | grep impeccable) after: $(echo "$after" | grep impeccable)"; fail=1; fi
# $before is the first doctor after the install: the program's first launch must already be behind it.
if echo "$out" | grep -qF "fix   coldstart installed (brew install coldstart)" && ! echo "$out" | grep -q "warn  coldstart" \
  && echo "$before" | grep -qx "  ok    coldstart 2.3.4"; then
  echo "ok   install.sh launches a program it installs, so the doctor right after reports it within its 10 s"
else echo "FAIL coldstart: install: $(echo "$out" | grep coldstart) doctor: $(echo "$before" | grep coldstart)"; fail=1; fi
if echo "$out" | grep -qF "fix   noversion installed (brew install noversion)" && echo "$out" | grep -qF "fix   semgrep installed" \
  && ! echo "$out" | grep -qE "warn  (noversion|semgrep)"; then
  echo "ok   the first launch warns on a time-out only, and skips semgrep's online update check"
else echo "FAIL first launch: $(echo "$out" | grep -E "noversion|semgrep" | tr '\n' ' ')"; fail=1; fi
# Without a personal-repos.txt every repository counts as shared: the doctor says so until a profile lists one.
without=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
echo "github.com/someone" > "$home/.agents/profiles/work/personal-repos.txt"
with=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
rm "$home/.agents/profiles/work/personal-repos.txt"
if echo "$without" | grep -q "  info  no profile has personal-repos.txt" && echo "$with" | grep -q "  ok    personal repositories listed" \
  && ! echo "$with" | grep -q "no profile has personal-repos.txt"; then
  echo "ok   --doctor says when no profile lists personal repositories"
else echo "FAIL personal-repos.txt: without: $(echo "$without" | grep personal) with: $(echo "$with" | grep personal)"; fail=1; fi
# No role names codex by default, so Codex's hooks waiting for trust in Codex itself don't warn either.
warnings=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1 | grep "  warn ")
if [ -z "$warnings" ]; then echo "ok   --doctor is clean after installing"
else echo "FAIL --doctor after installing:"; echo "$warnings"; fail=1; fi
# A key the baseline gained after an install: --check exits 1, which set -e once turned into a silent stop.
cp "$home/.claude/settings.json" "$home/settings.saved"
python3 -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d.pop("cleanupPeriodDays"); json.dump(d,open(p,"w"))' "$home/.claude/settings.json"
missing=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
if grep -q "  warn  settings.json missing cleanupPeriodDays" <<<"$missing" && grep -q "status line" <<<"$missing"; then
  echo "ok   --doctor reports a missing baseline key and carries on"
else echo "FAIL --doctor on a missing baseline key: $(tail -3 <<<"$missing")"; fail=1; fi
mv "$home/settings.saved" "$home/.claude/settings.json"
if [ "$(echo "$out" | grep -c "  fix   docker installed")" = 1 ] && ! echo "$out" | grep -q "info  docker"; then
  echo "ok   a program in two lists is checked once, at the stricter tier"
else echo "FAIL docker in core and profile: $(echo "$out" | grep docker)"; fail=1; fi
# A program older than its declared minimum is reported, never passed as ok.
printf '#!/bin/sh\necho "oldtool version 1.9.3"\n' > "$bin/oldtool"; chmod +x "$bin/oldtool"
# From here on $bin stays as it is: a block that needs a fake puts it in its own folder, on the PATH of its own
# commands only, so no fake outlives its block (one once ran from the real ~/.agents during a later install).
bin_state() { for program in "$bin"/*; do echo "$program $(cksum < "$program")"; done; }
bin_before=$(bin_state)
fakes() { mkdir -p "$home/fakes/$1"; printf '#!/bin/sh\nexit 0\n' > "$home/fakes/$1/osascript"; chmod +x "$home/fakes/$1/osascript"; }
echo "required oldtool>=1.10 brew:oldtool a test" >> "$home/.agents/profiles/work/deps.txt"
doctor=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
if grep -qx "agents-kit $(cat "$home/.agents/VERSION")" <<<"$doctor"; then echo "ok   --doctor names the kit's version"
else echo "FAIL --doctor does not print agents-kit <VERSION>"; fail=1; fi
if echo "$doctor" | grep -q "  warn  oldtool 1.9.3 is older than 1.10"; then
  echo "ok   --doctor reports a program older than its minimum"
else echo "FAIL --doctor did not flag oldtool 1.9.3 < 1.10"; fail=1; fi
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; return 1; fi; }
# Codex runs only as a role, main or support, so the doctor checks it only while a role in some scope names codex.
# role <dir> <main|support> <harness|default> <scope>: set as /flow does, from a checkout in dir or outside one.
role() { local dir=$1; shift
  (cd "$dir" && HOME="$home" python3 "$home/.agents/hooks/phase_switches.py" set role "$@" >/dev/null) || { echo "FAIL role $*"; fail=1; }; }
codex_lines() { grep -i codex <<<"$1" | head -4 | tr '\n' ' '; }
made_codex_dir=0; [ -d "$home/.codex" ] || { mkdir "$home/.codex"; made_codex_dir=1; }
mkdir -p "$home/fakes/failing-codex" "$home/fakes/working-codex" "$home/fakes/no-codex" "$home/fakes/dangling-codex"
printf '#!/bin/sh\necho "codex: cannot load its runtime" >&2\nexit 1\n' > "$home/fakes/failing-codex/codex"; chmod +x "$home/fakes/failing-codex/codex"
printf '#!/bin/sh\necho "codex-cli 9.9.9"\n' > "$home/fakes/working-codex/codex"; chmod +x "$home/fakes/working-codex/codex"
# Every program but codex; the dangling one adds codex as a link to a path that no longer exists.
for program in "$bin"/*; do
  [ "${program##*/}" = codex ] || { ln -s "$program" "$home/fakes/no-codex/"; ln -s "$program" "$home/fakes/dangling-codex/"; }
done
ln -s /Applications/Gone.app/codex "$home/fakes/dangling-codex/codex"
no_codex="$home/fakes/no-codex:/usr/bin:/bin:/usr/sbin:/sbin"
not_checked="  info  codex is neither the main nor the support role in any scope: not checked"
# The plain install registers the kit's Codex hooks first, so the doctor after it has hooks Codex doesn't trust yet.
# Each plain install starts from a ~/.codex holding only a hook the kit retired and hooks switched off, so its files
# are wired by that run, and what Codex would make of them isn't reported.
codex_leftovers() { rm -rf "$home/.codex"; mkdir "$home/.codex"; printf '[features]\nhooks = false\n' > "$home/.codex/config.toml"
  printf '%s\n' '{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"python3 $HOME/.agents/hooks/retired.py"}]}]}}' \
    > "$home/.codex/hooks.json"; }
for mode in "" --doctor; do
  for codex in "a failing codex|$home/fakes/failing-codex:$PATH" "a working codex|$home/fakes/working-codex:$PATH" "no codex on PATH|$no_codex"; do
    [ -n "$mode" ] || codex_leftovers
    out=$(PATH="${codex#*|}" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" $mode </dev/null 2>&1)
    check "install.sh ${mode:-(plain)} with no role naming codex, a ~/.codex and ${codex%%|*}: one info line, no Codex warning, its files still wired" \
      '! grep -qE "codex does not run|codex hook not trusted|warn  codex trusts hooks|hooks are disabled|codex hooks feature|codex runs" <<<"$out" \
       && [ "$(grep -cxF "$not_checked" <<<"$out")" = 1 ] && { [ -n "$mode" ] || grep -q "  info  codex trusts hooks by position: before a role uses Codex" <<<"$out"; } \
       && [ "$(readlink "$home/.codex/AGENTS.md")" = "$home/.agents/instructions.md" ] && jq -e .hooks.Stop "$home/.codex/hooks.json" >/dev/null' \
      || echo "     $(codex_lines "$out")"
  done
done
sed -i.bak '/^hooks = false$/d' "$home/.codex/config.toml" && rm "$home/.codex/config.toml.bak"
mv "$home/.codex" "$home/codex.saved"
out=$(PATH="$no_codex" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor with neither ~/.codex nor codex, and no role naming it, prints nothing about Codex" '! grep -qi codex <<<"$out"' \
  || echo "     $(codex_lines "$out")"
# A role naming codex, with neither installed, is named; with the binary alone, the binary is checked.
role "$home" support codex global
out=$(PATH="$no_codex" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor with support codex (global) and neither ~/.codex nor codex warns Codex isn't installed, naming the role" \
  'grep -q "  warn  codex isn.t installed.*support (global)" <<<"$out" && ! grep -qF "$home/.codex/" <<<"$out"' || echo "     $(codex_lines "$out")"
out=$(PATH="$home/fakes/working-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor with support codex (global), a codex binary and no ~/.codex checks the binary" \
  'grep -qx "  ok    codex runs (codex-cli 9.9.9)" <<<"$out" && ! grep -q "codex isn.t installed" <<<"$out"' || echo "     $(codex_lines "$out")"
rm -rf "$home/.codex"; mv "$home/codex.saved" "$home/.codex"
# A Codex that no longer runs is reported, whether it fails or its link dangles (the ChatGPT app once moved it), naming
# the role that needs it and no other.
for which in support main; do
  other=$([ $which = support ] && echo main || echo support)
  role "$home" $other default global; role "$home" $which codex global
  doctor=$(PATH="$home/fakes/failing-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
  check "--doctor with $which codex (global) reports a codex that fails to run, and hooks Codex doesn't trust yet, naming $which (global)" \
    'grep -q "  warn  codex does not run (codex: cannot load its runtime).*$which (global)" <<<"$doctor" \
     && grep -q "  warn  codex hook not trusted yet .*$which (global)" <<<"$doctor" && ! grep -q "$other (" <<<"$doctor" \
     && ! grep -qF "$not_checked" <<<"$doctor"' || echo "     $(codex_lines "$doctor")"
done
doctor=$(PATH="$home/fakes/dangling-codex:/usr/bin:/bin:/usr/sbin:/sbin" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor names a dangling codex link" \
  'grep -q "  warn  codex does not run .*$home/fakes/dangling-codex/codex links to /Applications/Gone.app/codex, which no longer exists.*main (global)" <<<"$doctor"' \
  || echo "     $(codex_lines "$doctor")"
# A codex that runs, with every hook trusted as Codex records it in config.toml, gives no Codex warning.
cp "$home/.codex/config.toml" "$home/config.saved"
jq -r '.hooks | to_entries[] | .key as $e | .value | to_entries[] | .key as $i | .value.hooks | to_entries[] | "\($e) \($i) \(.key)"' \
  "$home/.codex/hooks.json" | while read -r ev i j; do
  printf '[hooks.state."%s:%s:%s:%s"]\n' "$home/.codex/hooks.json" "$(sed -E 's/([a-z])([A-Z])/\1_\2/g' <<<"$ev" | tr '[:upper:]' '[:lower:]')" "$i" "$j"
done >> "$home/.codex/config.toml"
doctor=$(PATH="$home/fakes/working-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor with main codex (global), a codex that runs and its hooks trusted gives no Codex warning" \
  'grep -qx "  ok    codex runs (codex-cli 9.9.9)" <<<"$doctor" && ! grep -qi "  warn .*codex" <<<"$doctor"' || echo "     $(codex_lines "$doctor")"
mv "$home/config.saved" "$home/.codex/config.toml"
role "$home" main default global
# A role in a repo or a branch counts from anywhere: install.sh usually runs from ~, outside the repo.
shop="$home/work/shop"; mkdir -p "$shop"; git -C "$shop" init -q -b feat/x
role "$shop" support codex repo
doctor=$(cd "$home" && PATH="$home/fakes/failing-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor run outside the repo names support codex (repo shop)" \
  'grep -q "  warn  codex does not run .*support (repo shop)" <<<"$doctor"' || echo "     $(codex_lines "$doctor")"
role "$shop" support default repo; role "$shop" main codex branch
doctor=$(cd "$home" && PATH="$home/fakes/failing-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor run outside the repo names main codex (branch feat/x in shop)" \
  'grep -q "  warn  codex does not run .*main (branch feat/x in shop)" <<<"$doctor" && ! grep -q "repo shop" <<<"$doctor"' || echo "     $(codex_lines "$doctor")"
role "$shop" main default branch
# Roles that can't be read may name codex: the doctor names the file and checks Codex without naming a role.
roles_file="$home/.agents/approvals/phases/roles/global.json"; mkdir -p "${roles_file%/*}"; echo "{not json" > "$roles_file"
doctor=$(PATH="$home/fakes/failing-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor with an unreadable roles file names it and checks Codex as if a role may need it" \
  'grep -q "  warn  .*roles.*$roles_file" <<<"$doctor" && grep -q "  warn  codex does not run .*roles couldn.t be read" <<<"$doctor" \
   && grep -q "  warn  codex hook not trusted yet .*roles couldn.t be read" <<<"$doctor" && ! grep -qE "(main|support) \(" <<<"$doctor"' \
  || echo "     $(codex_lines "$doctor")"
shop_roles="$home/.agents/approvals/phases/roles/branch/broken-0123abcd"
mkdir -p "$shop_roles"; echo "{not json" > "$shop_roles/old.json"; rm -f "$roles_file"; role "$home" support codex global
doctor=$(PATH="$home/fakes/failing-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor with support codex (global) and another roles file unreadable names both" \
  'grep -q "  warn  codex does not run .*support (global), and the roles couldn.t be read to tell whether codex is used elsewhere" <<<"$doctor"' \
  || echo "     $(codex_lines "$doctor")"
role "$home" support default global; rm -r "$shop_roles"
mkdir -p "$home/fakes/roles-reader-fails"
printf '#!/bin/sh\ncase "$*" in *roles_naming*) exit 3;; esac\nexec %s "$@"\n' "$(command -v python3)" > "$home/fakes/roles-reader-fails/python3"
chmod +x "$home/fakes/roles-reader-fails/python3"
doctor=$(PATH="$home/fakes/roles-reader-fails:$home/fakes/failing-codex:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "--doctor whose roles reader fails says so and checks Codex as if a role may need it" \
  'grep -q "  warn  Couldn.t read the roles: python3 exited 3" <<<"$doctor" && grep -q "  warn  codex does not run .*roles couldn.t be read" <<<"$doctor" \
   && ! grep -q "codex is used as" <<<"$doctor"' || echo "     $(codex_lines "$doctor")"
[ $made_codex_dir = 1 ] && rm -r "$home/.codex"

# A backtick left bare in a double-quoted message runs the command it meant to name.
# A message's first line only: a continuation line of a long message isn't checked.
bare_backticks() { grep -nE '(^|[;&|[:space:]])(warn|echo|printf|say|ok|fix|info)[[:space:]].*"' "$1" | grep -E '(^|[^\\])`'; }
printf '%s\n' 'if true; then info "run `x`"; fi' > "$home/bare-backticks.sh"
check "the backticks check catches a bare one after then, in an info message" 'bare_backticks "$home/bare-backticks.sh" >/dev/null'
rm -f "$home/bare-backticks.sh"
check "install.sh's messages escape the backticks around a command they name" '! bare_backticks "$home/.agents/install.sh"'
# A settings file the kit can't read as it expects is named, left byte for byte, and only the steps that need it skip.
made_claude_dir=0; [ -d "$home/.claude" ] || { mkdir "$home/.claude"; made_claude_dir=1; }
made_codex_dir=0; [ -d "$home/.codex" ] || { mkdir "$home/.codex"; made_codex_dir=1; }
settings_files=("$home/.claude/settings.json" "$home/.codex/hooks.json" "$home/.codex/config.toml")
for f in "${settings_files[@]}"; do [ -e "$f" ] && mv "$f" "$f.saved"; done
sums() { for f in "${settings_files[@]}"; do cksum < "$f"; done; }
# Pairs of a settings.json and a hooks.json: not JSON, then shapes jq reads but the kit's steps can't use.
for pair in '{"permissions": {|{"hooks": {' '{"statusLine": "custom"}|{"hooks": {"Stop": "custom"}}' \
            '{"statusLine": false}|{"hooks": {"Stop": [{"hooks": ["custom"]}]}}' '{"hooks": false}|{"hooks": false}' ' |'; do
  claude_settings=${pair%%|*}
  printf '%s' "$claude_settings" > "$home/.claude/settings.json"
  printf '%s\n' "${pair#*|}" > "$home/.codex/hooks.json"
  printf 'model = "\xff\xfe"\n' > "$home/.codex/config.toml"  # not UTF-8: the baseline helper can't apply to it
  before=$(sums)
  for mode in --doctor --yes; do
    out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" $mode 2>&1); status=$?
    check "install.sh $mode on settings.json $claude_settings, hooks.json ${pair#*|} and a config.toml it can't read: named, untouched, every section runs" \
      '[ $status = 0 ] && [ "$(sums)" = "$before" ] \
       && grep -q "  warn  $home/.claude/settings.json can.t be read as the kit expects" <<<"$out" \
       && grep -q "  warn  $home/.codex/hooks.json can.t be read as the kit expects" <<<"$out" \
       && grep -q "  warn  couldn.t apply the kit.s baseline settings to $home/.codex/config.toml" <<<"$out" \
       && grep -qx "Codex" <<<"$out" && grep -qx "Scheduled jobs" <<<"$out" && grep -qx "Done." <<<"$out" \
       && grep -qF "$home/.codex/AGENTS.md" <<<"$out" && ! grep -q "Traceback" <<<"$out"'
    [ $status = 0 ] && [ "$(sums)" = "$before" ] && grep -qx "Done." <<<"$out" \
      || echo "     exit $status, files $([ "$(sums)" = "$before" ] && echo kept || echo changed), ended: $(tail -1 <<<"$out")"
  done
done
for f in "${settings_files[@]}"; do rm -f "$f"; [ -e "$f.saved" ] && mv "$f.saved" "$f"; done
[ $made_codex_dir = 1 ] && rm -r "$home/.codex"
[ $made_claude_dir = 1 ] && rm -r "$home/.claude"

# A program whose --version never answers costs 10 s, not the run; one that answers and leaves a child holding its
# output is read when it exits.
mkdir -p "$home/fakes/hung"
printf '#!/bin/sh\nsleep 600\n' > "$home/fakes/hung/hungdep"
printf '#!/bin/sh\necho "fastdep 3.4.5"\n' > "$home/fakes/hung/fastdep"
printf '#!/bin/sh\n[ "$1" = --version ] || exit 1\nsleep 600 &\necho "2.9.0 (Claude Code)"\n' > "$home/fakes/hung/claude"
printf '#!/bin/sh\nsleep 600\n' > "$home/fakes/hung/codex"
# A semgrep that waits on its online update check unless told to skip it, as the real one asks the network.
printf '#!/bin/sh\n[ "$SEMGREP_ENABLE_VERSION_CHECK" = 0 ] || sleep 600\necho 1.176.0\n' > "$home/fakes/hung/semgrep"
chmod +x "$home/fakes/hung/"*
made_codex_dir=0; [ -d "$home/.codex" ] || { mkdir "$home/.codex"; made_codex_dir=1; }
cp "$home/.agents/profiles/work/deps.txt" "$home/deps.saved"
printf '%s\n' "required hungdep brew:hungdep a test" "required fastdep>=3.0 brew:fastdep a test" >> "$home/.agents/profiles/work/deps.txt"
role "$home" support codex global  # codex is run only while a role names it
hung_calls=2  # hungdep, codex
# capped <output file> <seconds> <command...>: a hard cap past the bound, so a run that hangs fails here instead of
# hanging the suite.
capped() {
python3 -c 'import os, signal, subprocess, sys
p = subprocess.Popen(sys.argv[3:], stdout=open(sys.argv[1], "w"), stderr=subprocess.STDOUT, start_new_session=True)
try:
    code = p.wait(timeout=float(sys.argv[2]))
except subprocess.TimeoutExpired:
    code = 124
try:
    os.killpg(p.pid, signal.SIGKILL)  # and whatever it left behind
except ProcessLookupError:
    pass
sys.exit(code)' "$@"
}
for mode in --yes --doctor; do  # --yes first: on a machine without Codex the .codex made above has no hooks for the doctor
started=$SECONDS
capped "$home/hung.out" $((hung_calls * 10 + 60)) \
  env PATH="$home/fakes/hung:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" $mode; status=$?
elapsed=$((SECONDS - started)); out=$(cat "$home/hung.out")
check "install.sh $mode: a --version that never answers gives up after 10 s each ($elapsed s for $hung_calls), says so and the run goes on" \
  '[ $status = 0 ] && [ $elapsed -lt $((hung_calls * 10 + 20)) ] \
   && grep -q "  warn  hungdep didn.t answer .hungdep --version. within 10s" <<<"$out" \
   && grep -q "  ok    claude 2.9.0" <<<"$out" && ! grep -q "claude didn.t answer" <<<"$out" \
   && grep -q "  warn  codex didn.t answer .codex --version. within 10s.*support (global)" <<<"$out" \
   && grep -q "  ok    fastdep 3.4.5" <<<"$out" && grep -q "  ok    semgrep 1.176.0" <<<"$out" && grep -qx "Done." <<<"$out"'
[ $status = 0 ] || echo "     exit $status: $(tail -3 <<<"$out" | tr '\n' ' ')"
done
mv "$home/deps.saved" "$home/.agents/profiles/work/deps.txt"
rm -r "$home/fakes/hung" "$home/hung.out"
role "$home" support default global
[ $made_codex_dir = 1 ] && rm -r "$home/.codex"
# A program brew installs whose first --version never answers costs the install its 60 s first-launch bound, not the run.
neverup="$home/fakes/neverup"; mkdir -p "$neverup"
printf '#!/bin/bash\n[ "$1" = install ] || exit 1\nprintf "#!/bin/sh\\nsleep 600\\n" > "%s/${!#}"; chmod +x "%s/${!#}"\n' \
  "$neverup" "$neverup" > "$neverup/brew"
chmod +x "$neverup/brew"
cp "$home/.agents/profiles/work/deps.txt" "$home/deps.saved"
echo "required neverup brew:neverup a test" >> "$home/.agents/profiles/work/deps.txt"
started=$SECONDS
capped "$home/neverup.out" 120 env PATH="$neverup:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --yes; status=$?
elapsed=$((SECONDS - started)); out=$(cat "$home/neverup.out")
check "install.sh --yes: a program it installs that never answers its first --version is given up on after 60 s ($elapsed s), named, and the run goes on" \
  '[ $status = 0 ] && [ $elapsed -ge 60 ] && [ $elapsed -lt 80 ] \
   && grep -qF "  fix   neverup installed (brew install neverup)" <<<"$out" \
   && grep -q "  warn  neverup didn.t answer .neverup --version. within 60s" <<<"$out" && grep -qx "Done." <<<"$out"'
[ $status = 0 ] || echo "     exit $status: $(tail -3 <<<"$out" | tr '\n' ' ')"
mv "$home/deps.saved" "$home/.agents/profiles/work/deps.txt"
rm -r "$neverup" "$home/neverup.out"

# Xirp and Orca start Claude Code and Codex sessions with hooks of their own, and Xirp's wrapper can hold the status
# line slot: install.sh leaves them all in place, and the doctor reports them.
made_claude_dir=0; [ -d "$home/.claude" ] || { mkdir "$home/.claude"; made_claude_dir=1; }
made_codex_dir=0; [ -d "$home/.codex" ] || { mkdir "$home/.codex"; made_codex_dir=1; }
S="$home/.claude/settings.json" H="$home/.codex/hooks.json"
HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --yes >/dev/null 2>&1
for f in "$S" "$H"; do cp "$f" "$f.saved"; done
apps="$AGENTS_APPLICATIONS_DIR"; mkdir -p "$apps"
kit_line="$home/.agents/adapters/claude/statusline.sh"
xirp_hook() { printf '"%s/Library/Application Support/Xirp/xirp-external/hook-scripts/%s.sh"' "$home" "$1"; }
orca_claude='if [ -x "${HOME-}/.orca/agent-hooks/claude-hook.sh" ]; then "${HOME-}/.orca/agent-hooks/claude-hook.sh"; fi'
orca_codex=': orca-agent-hook-form=1; "${ORCA_AGENT_HOOK_ROOT-}/agent-hooks/codex-hook.sh"'
add_hook() { jq --arg e "$2" --arg c "$3" '.hooks[$e] += [{matcher: "", hooks: [{type: "command", command: $c}]}]' "$1" > "$1.tmp" && mv "$1.tmp" "$1"; }
xirp_hooks() { for e in PermissionRequest PreToolUse SessionStart Stop; do add_hook "$S" $e "$(xirp_hook $e)"; add_hook "$H" $e "$(xirp_hook $e)"; done; }
orca_hooks() { for e in PermissionRequest Stop UserPromptSubmit; do add_hook "$S" $e "$orca_claude"; add_hook "$H" $e "$orca_codex"; done; }
wrapper="$home/.claude/xirp-statusline-wrapper.sh"
printf '#!/bin/bash\n# xirp-original-command: %s\nexport CHIRP_STATUSLINE_NESTED=1\nexec "%s"\n' "$kit_line" "$kit_line" > "$wrapper"
chmod +x "$wrapper"
slot() { jq --arg c "$1" 'if $c == "" then del(.statusLine) else .statusLine = {type: "command", command: $c} end' "$S" > "$S.tmp" && mv "$S.tmp" "$S"; }
theirs() { jq -c '[.statusLine, (.hooks // {} | to_entries[] | .key as $e | .value[] | .hooks[]
  | select(.command | test("xirp-external|agent-hooks")) | [$e, .command])]' "$1"; }
fresh() { for f in "$S" "$H"; do cp "$f.saved" "$f"; done; rm -rf "$apps"/*.app; }
doctor() {
  full=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
  report=$(sed -n '/^Harnesses$/,/^[^ ]/{/^  /p;}' <<<"$full")
}
report_is() {
  local title=$1 expected; shift; expected=$(printf '%s\n' "$@")
  if [ "$report" = "$expected" ]; then echo "ok   $title"
  else echo "FAIL $title"; diff <(echo "$expected") <(echo "$report") | sed 's/^/     /'; fail=1; fi
}
xirp_hooks; orca_hooks; slot "$wrapper"
before_claude=$(theirs "$S") before_codex=$(theirs "$H")
HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --yes >/dev/null 2>&1
check "re-running install.sh leaves Xirp's status line wrapper and every Xirp and Orca hook in place" \
  '[ "$(theirs "$S")" = "$before_claude" ] && [ "$(theirs "$H")" = "$before_codex" ] \
   && [ "$(jq length <<<"$before_claude")" = 8 ] && [ "$(jq length <<<"$before_codex")" = 8 ] \
   && [ "$(jq -r ".[0].command" <<<"$before_claude")" = "$wrapper" ]'
xirp_events="PermissionRequest, PreToolUse, SessionStart, Stop" orca_events="PermissionRequest, Stop, UserPromptSubmit"
xirp_where="~/.claude/settings.json ($xirp_events) and ~/.codex/hooks.json ($xirp_events)"
orca_where="~/.claude/settings.json ($orca_events) and ~/.codex/hooks.json ($orca_events)"
fresh; doctor
check "with neither Xirp nor Orca installed or configured, the doctor prints nothing about them" \
  '[ -z "$report" ] && ! grep -qiE "xirp|orca|harness" <<<"$full"'
fresh; mkdir "$apps/Xirp.app"; xirp_hooks; slot "$wrapper"; doctor
report_is "the doctor reports Xirp alone, and its wrapper running the status line" \
  "  info  Xirp: app installed; hooks in $xirp_where" \
  "  info  Orca: app not installed; no hooks" \
  "  info  status line: run by a wrapper that runs the kit's, $wrapper"
fresh; mkdir "$apps/Orca.app"; orca_hooks; slot "$home/other-statusline.sh"; doctor
report_is "the doctor reports Orca alone, and a status line that isn't the kit's" \
  "  info  Xirp: app not installed; no hooks" \
  "  info  Orca: app installed; hooks in $orca_where" \
  "  info  status line: run by something else, $home/other-statusline.sh"
fresh; mkdir "$apps/Xirp.app" "$apps/Orca.app"; xirp_hooks; orca_hooks; slot ""; doctor
report_is "with both, the doctor notes that Xirp's PermissionRequest hook can hold up Orca's permission prompt" \
  "  info  Xirp: app installed; hooks in $xirp_where" \
  "  info  Orca: app installed; hooks in $orca_where" \
  "  info  status line: none" \
  "  info  Xirp's PermissionRequest hook also runs in Orca's sessions: a permission prompt there can wait up to 30 s for Xirp"
fresh; xirp_hooks; orca_hooks; doctor
report_is "the doctor warns about Xirp and Orca hooks left without their app, beside the kit's status line" \
  "  warn  Xirp isn't installed, yet its hooks are in $xirp_where: remove them if Xirp is gone for good" \
  "  warn  Orca isn't installed, yet its hooks are in $orca_where: remove them if Orca is gone for good" \
  "  info  status line: run by the kit"
fresh; mkdir "$apps/Orca.app"; add_hook "$S" Stop "$(xirp_hook Stop)"; add_hook "$H" Stop "$orca_codex"; doctor
report_is "without Xirp's PermissionRequest hook there is no note, and each hook is reported in its own file" \
  "  warn  Xirp isn't installed, yet its hooks are in ~/.claude/settings.json (Stop): remove them if Xirp is gone for good" \
  "  info  Orca: app installed; hooks in ~/.codex/hooks.json (Stop)" \
  "  info  status line: run by the kit"
fresh; mkdir -p "$home/Applications/Orca.app"; add_hook "$H" PermissionRequest "$(xirp_hook PermissionRequest)"; doctor
report_is "Orca in ~/Applications counts as installed, and Xirp's PermissionRequest hook in Codex's file alone brings the note" \
  "  warn  Xirp isn't installed, yet its hooks are in ~/.codex/hooks.json (PermissionRequest): remove them if Xirp is gone for good" \
  "  info  Orca: app installed; no hooks" \
  "  info  status line: run by the kit" \
  "  info  Xirp's PermissionRequest hook also runs in Orca's sessions: a permission prompt there can wait up to 30 s for Xirp"
rm -r "$home/Applications"
fresh; mkdir "$apps/Orca.app"; echo '{"permissions": {' > "$S"; doctor
report_is "a settings file that can't be read is named, not taken for hooks left behind" \
  "  info  Xirp: app not installed; no hooks; ~/.claude/settings.json can't be read" \
  "  info  Orca: app installed; no hooks; ~/.claude/settings.json can't be read" \
  "  info  status line: ~/.claude/settings.json can't be read"
# A kit hook the kit no longer registers, in its exact form, goes; a user's hook beside it and other forms stay.
kit_cmd() { printf 'python3 $HOME/.agents/hooks/%s' "$1"; }
shared_group() {  # shared_group <file> <event> <command>...: one group holding every command given
  jq --arg e "$2" '.hooks[$e] += [{matcher: "", hooks: ($ARGS.positional | map({type: "command", command: .}))}]' \
    "$1" --args "${@:3}" > "$1.tmp" && mv "$1.tmp" "$1"
}
leftovers() {  # leftovers <file> <with retired: 1|0>: the same additions, with or without the entries to retire
  local f=$1 retired=$2
  if [ "$retired" = 1 ]; then shared_group "$f" Stop "$home/my-stop.sh" "$(kit_cmd old_stop.py)"; else shared_group "$f" Stop "$home/my-stop.sh"; fi
  [ "$retired" = 1 ] && { add_hook "$f" Notification "$(kit_cmd old_notify.py)"; add_hook "$f" SessionStart "$(kit_cmd retired.py)"
    add_hook "$f" PostToolUse "$(kit_cmd guard_bash.py)"; }
  add_hook "$f" Stop "$(kit_cmd old_stop.py) --verbose"
  add_hook "$f" Stop "python3 $home/.agents/hooks/old_stop.py"
  add_hook "$f" Stop 'python3 ~/.agents/hooks/old_stop.py'
  add_hook "$f" Stop "$(kit_cmd old_stop.py)"$'\n'"true"
  jq '.hooks.Stop += [{matcher: "", hooks: [{type: "command", command: 42}]}]' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
}
fresh
for f in "$S" "$H"; do leftovers "$f" 0; jq -S . "$f" > "$f.expected"; cp "$f.saved" "$f"; leftovers "$f" 1; done
before=$(cksum < "$S")$(cksum < "$H")
full=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --doctor 2>&1)
check "the doctor warns about each kit hook the kit no longer registers, in both files, and changes nothing" \
  'grep -q old_notify.py "$S" && grep -q old_notify.py "$H" && [ "$(cksum < "$S")$(cksum < "$H")" = "$before" ] && [ "$(grep -c "no longer registers" <<<"$full")" = 8 ] \
   && grep -q "warn  settings.json Notification → old_notify.py" <<<"$full" && grep -q "warn  hooks.json PostToolUse → guard_bash.py" <<<"$full"'
backups() { find "$home/.agents/backups" -type f -exec cksum {} + 2>/dev/null | sort; }
backed_up=$(backups)
role "$home" support codex global  # Codex's trust is reported only while a role uses it
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --yes 2>&1)
check "install.sh removes the kit hooks it no longer registers, and only them: a group or event goes only when that empties it" \
  '[ "$(jq -S . "$S")" = "$(cat "$S.expected")" ] && [ "$(jq -S . "$H")" = "$(cat "$H.expected")" ] \
   && [ "$(grep -c "no longer registers" <<<"$out")" = 8 ]'
check "removing one from hooks.json says Codex will skip the hooks after it until they are approved again" \
  'grep -q "warn  codex trusts hooks by position" <<<"$out"'
check "install.sh backs up each file before removing a retired kit hook from it" \
  '[ "$(backups)" != "$backed_up" ] && [ -n "$(find "$home/.agents/backups" -name settings.json -exec grep -l old_notify.py {} +)" ] \
   && [ -n "$(find "$home/.agents/backups" -name hooks.json -exec grep -l old_notify.py {} +)" ]'
backed_up=$(backups)
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$home/.agents/install.sh" --yes 2>&1)
check "a re-run with nothing to retire removes nothing and backs nothing up" \
  'grep -q my-stop.sh "$S" && [ "$(jq -S . "$S")" = "$(cat "$S.expected")" ] && [ "$(backups)" = "$backed_up" ] && ! grep -q "no longer registers\|codex trusts hooks by position" <<<"$out"'
role "$home" support default global
rm -f "$S.expected" "$H.expected"
for f in "$S" "$H"; do mv "$f.saved" "$f"; done
rm -rf "$apps" "$wrapper"
[ $made_codex_dir = 1 ] && rm -r "$home/.codex"
[ $made_claude_dir = 1 ] && rm -r "$home/.claude"

# The sample profile, installed as a user would: each extension point must do what its README says.
semgrep_dir=$(dirname "$(PATH="$real_path" command -v semgrep 2>/dev/null || echo /nonexistent/semgrep)")
kit="$home/.agents"; sample="$kit/examples/sample-profile"
mkdir -p "$home/.claude"  # Claude Code is wired by its directory when it isn't installed (CI)
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes --profile "$sample" 2>&1)
check "sample profile: repo overlay, skill and research linked into the kit and the harness" \
  '[ -L "$kit/repos/example-plugin" ] && [ -L "$kit/skills/release-notes" ] && [ -L "$kit/research/example-study.md" ] \
   && [ "$(readlink "$home/.claude/skills/release-notes")" = "$kit/skills/release-notes" ]'
check "sample profile: its optional program is reported, not installed" 'echo "$out" | grep -q "info  composer not installed"'
mcp() {  # mcp <tool> <input json>: the MCP guard's decision; it prints nothing to allow
  local decision; decision=$(printf '{"tool_name":"%s","tool_input":%s,"session_id":"t"}' "$1" "$2" \
    | HOME="$home" python3 "$kit/hooks/guard_mcp.py" | jq -r '.hookSpecificOutput.permissionDecision')
  echo "${decision:-allow}"
}
decisions="$(mcp mcp__tracker__create_issue '{}') $(mcp mcp__tracker__get_issue '{}')"
decisions+=" $(mcp mcp__hub__execute '{"service":"wiki","action":"edit-page"}') $(mcp mcp__hub__execute '{"service":"wiki","action":"read-page"}')"
check "sample profile: the guard blocks tracker and wiki writes, not reads" '[ "$decisions" = "deny allow deny allow" ]'
# A second profile reusing the sample's names, and one of the kit's own: the first profile keeps each name, the
# kit's own is never replaced, and nothing flips between runs.
other="$home/zz-other"
mkdir -p "$other/skills/release-notes" "$other/skills/kit-spec" "$other/repos/example-plugin" "$other/research"
echo "# other" > "$other/research/example-study.md"
echo '{"direct": {"tracker": "^x", "linear": "^y"}}' > "$other/mcp-writes.json"
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes --profile "$other" 2>&1); status=$?
again=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes 2>&1)
check "two profiles with the same names: warned, the first keeps them, the kit's own stays" \
  '[ $status = 0 ] && grep -q "warn  skills/release-notes is in profiles sample-profile and zz-other; using sample-profile.s" <<<"$out" \
   && grep -q "warn  repos/example-plugin is in profiles sample-profile and zz-other" <<<"$out" \
   && grep -q "warn  research/example-study.md is in profiles sample-profile and zz-other" <<<"$out" \
   && grep -q "warn  skills/kit-spec in profile zz-other has the name of the kit.s own; skipped" <<<"$out" \
   && [ "$(readlink "$kit/skills/release-notes")" = "$kit/profiles/sample-profile/skills/release-notes" ] \
   && [ "$(readlink "$kit/research/example-study.md")" = "$kit/profiles/sample-profile/research/example-study.md" ] \
   && [ -d "$kit/skills/kit-spec" ] && [ ! -L "$kit/skills/kit-spec" ] && ! grep -q "  fix " <<<"$again"'
check "and a direct MCP server in two places is warned about" \
  'grep -q "warn  MCP server tracker has write rules in profile sample-profile and profile zz-other" <<<"$out" \
   && grep -q "warn  MCP server linear has write rules in the kit and profile zz-other" <<<"$out"'
rm "$kit/profiles/zz-other"
# A kit skill renamed by a pull leaves the harness links to its old folder, and the folder itself when git-ignored
# files stay in it: the links go, the folder is named but kept, and a profile skill it blocks is told why.
made_codex_dir=0; [ -d "$home/.codex" ] || { mkdir -p "$home/.codex/skills"; made_codex_dir=1; }
mkdir -p "$kit/skills/spec/__pycache__" "$home/mine" "$home/zz-left/skills/spec" "$home/zz-left/skills/notes-only"
echo "---" > "$home/zz-left/skills/spec/SKILL.md"
ln -s "$kit/skills/spec" "$home/.claude/skills/spec"
ln -s "$kit/skills/self-review" "$home/.claude/skills/self-review"
ln -s "$kit/skills/self-review" "$home/.codex/skills/self-review"
# The user's own links stay, also under a retired name or into the kit but not at a skill folder.
ln -s "$home/mine" "$home/.claude/skills/mine"
ln -s "$home/mine" "$home/.claude/skills/ship"
ln -s "$kit/skills/" "$home/.claude/skills/whole"
ln -s "$kit/skills/kit-review/lenses.md" "$home/.claude/skills/lenses"
ln -s "$kit/skills/../profiles" "$home/.claude/skills/dotdot"
ln -s "$kit/skills/spec" "$home/.claude/skills/old-spec"
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --doctor 2>&1)
check "doctor: a harness link to a kit folder without a skill is reported, not removed" \
  'grep -q "warn  $home/.claude/skills/self-review links to $kit/skills/self-review, which holds no skill" <<<"$out" \
   && grep -q "warn  $home/.claude/skills/spec links to $kit/skills/spec, which holds no skill" <<<"$out" \
   && [ -L "$home/.claude/skills/spec" ] && [ -L "$home/.claude/skills/self-review" ]'
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes --profile "$home/zz-left" 2>&1); install_status=$?
check "install: those links go in both harnesses, the leftover folder is named once and kept, the user's own links and live kit links stay" \
  '[ $install_status = 0 ] && [ ! -L "$home/.claude/skills/spec" ] && [ ! -L "$home/.claude/skills/self-review" ] \
   && [ ! -L "$home/.codex/skills/self-review" ] && [ "$(readlink "$home/.codex/skills/kit-spec")" = "$kit/skills/kit-spec" ] \
   && [ -L "$home/.claude/skills/mine" ] && [ -L "$home/.claude/skills/ship" ] && [ -L "$home/.claude/skills/whole" ] \
   && [ -L "$home/.claude/skills/lenses" ] && [ -L "$home/.claude/skills/dotdot" ] && [ -L "$home/.claude/skills/old-spec" ] \
   && [ "$(readlink "$home/.claude/skills/kit-spec")" = "$kit/skills/kit-spec" ] && [ -d "$kit/skills/spec/__pycache__" ] \
   && [ "$(grep -c "warn  $kit/skills/spec has no SKILL.md, left from a renamed or removed skill: not linked; remove the folder" <<<"$out")" = 1 ] \
   && grep -q "warn  skills/spec in profile zz-left is blocked by $kit/skills/spec, a leftover folder without SKILL.md; remove it" <<<"$out"'
check "install: a profile skill without SKILL.md is not linked, and not called a folder to remove" \
  '[ -L "$kit/skills/notes-only" ] && [ ! -e "$home/.claude/skills/notes-only" ] \
   && grep -q "warn  skills/notes-only, from a profile, has no SKILL.md: not linked" <<<"$out" \
   && ! grep -q "notes-only.*remove the folder" <<<"$out"'
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes --profile "$home/zz-left" 2>&1)
check "install again: a leftover folder is never linked, so there is no link to remove" '! grep -q "removed $home" <<<"$out"'
docs_out=$("$kit/bin/docs" --check 2>&1)
check "docs: the reference leaves out a leftover folder and a profile skill without SKILL.md" \
  '[ "$docs_out" = "docs/framework.md is current" ]'
rm -r "$kit/skills/spec" "$kit/skills/notes-only" "$kit/profiles/zz-left" "$home/zz-left"
rm "$home/.claude/skills/"{mine,ship,whole,lenses,dotdot,old-spec}
[ $made_codex_dir = 1 ] && rm -r "$home/.codex"
mkdir -p "$home/elsewhere/sample-profile"
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --doctor --profile "$home/elsewhere/sample-profile" 2>&1)
check "a new profile with an installed one's directory name is warned about" \
  'grep -q "warn  profile sample-profile was /.*/examples/sample-profile; /.*/elsewhere/sample-profile replaces it" <<<"$out"'
check "sample profile: its private terms are enforced" \
  '[ "$(HOME="$home" python3 -c "import sys; sys.path.insert(0, \"$kit/hooks\"); import private_terms; print(private_terms.found(\"see INTERNAL-42\"))")" = "[${q}INTERNAL-42${q}]" ]'
check "sample profile: the monthly review mining runs with its list of only comments" \
  'HOME="$home" FETCH_ONLY=1 "$kit/review-mining/run.sh" >/dev/null 2>&1'
# The monthly job hands other people's review comments to a model: it must run it without network or code
# execution, writing only its run folder, where it leaves the proposal run.sh publishes. A fake claude records the flags.
fakes flags
printf '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s/claude-args"\necho proposal > proposal.md\n' "$home" > "$home/fakes/flags/claude"
chmod +x "$home/fakes/flags/claude"
HOME="$home" PATH="$home/fakes/flags:$PATH" "$kit/review-mining/run.sh" >/dev/null 2>&1; mining_status=$?
flags=$(cat "$home/claude-args" 2>/dev/null)
month=$(date +%Y-%m); proposal_file="$kit/research/proposals/$month.md"
run_dir="$kit/review-mining/runs/$month"
resolved_run=$(cd "$run_dir" && pwd -P)
allowed=$(sed -n '/^--allowedTools$/,$p' <<<"$flags" | tail -n +2 | tr '\n' ' ')  # the last flag: every rule passed
added_dir=$(grep -A1 -x -- --add-dir <<<"$flags" | tail -1)
tools=$(grep -A1 -x -- --tools <<<"$flags" | tail -1)
check "review mining runs the model without network, a shell or writes outside its run directory, and publishes its proposal" \
  '[ $mining_status = 0 ] && grep -qx -- --restricted <<<"$flags" && grep -qx dontAsk <<<"$flags" \
   && [ "$tools" = "Read,Grep,Glob,Write,Edit,Agent" ] && ! grep -q "^Bash" <<<"$flags" \
   && [ "$allowed" = "Edit(/$resolved_run/**) " ] && [ "$(cd "$added_dir" && pwd -P)" = "$(cd "$kit" && pwd -P)" ] \
   && grep -q "^5\. Write $resolved_run/proposal.md " <<<"$flags" \
   && [ "$(head -1 "$proposal_file")" = proposal ]'
# Installed from a clone kept elsewhere, ~/.agents is a link, and Claude Code matches its rules against the resolved path.
old_since=2000-01-01T00:00:00Z
linked="$home/linked-home"; mkdir -p "$linked"; ln -s "$kit" "$linked/.agents"
fakes resolved
printf '#!/bin/sh\nfor arg; do [ "$arg" = "Edit(/$(pwd -P)/**)" ] && { echo "linked proposal" > proposal.md; exit 0; }; done\necho "Permission to use Write has been denied"\n' \
  > "$home/fakes/resolved/claude"; chmod +x "$home/fakes/resolved/claude"
echo "$old_since" > "$kit/review-mining/last-success"
HOME="$linked" PATH="$home/fakes/resolved:$PATH" "$linked/.agents/review-mining/run.sh" >/dev/null 2>&1; linked_status=$?
check "with ~/.agents a link to the kit, review mining saves the proposal of a model that may write only at resolved paths" \
  '[ $linked_status = 0 ] && [ "$(head -1 "$proposal_file")" = "linked proposal" ] \
   && [ "$(cat "$kit/review-mining/last-success")" != "$old_since" ]'
# A failed run moves nothing: last-success and this month's saved proposal stay, and its last line on stderr says why,
# without the model's reply, which can quote other people's comments.
mining_fails() {  # <fake> <what fails> <the fake claude's body> <the last line expected on stderr>
  local expected=$4 saved status
  fakes "$1"; printf '#!/bin/sh\necho "the model reply"\necho "the model reply on stderr" >&2\n%s\n' "$3" > "$home/fakes/$1/claude"
  chmod +x "$home/fakes/$1/claude"
  echo "$old_since" > "$kit/review-mining/last-success"
  saved=$(cksum < "$proposal_file")
  HOME="$home" PATH="$home/fakes/$1:$PATH" "$kit/review-mining/run.sh" >/dev/null 2>"$home/mining.err"; status=$?
  check "review mining fails when $2, moving nothing and saying why last on stderr" \
    '[ $status = 1 ] && [ "$(cat "$kit/review-mining/last-success")" = "$old_since" ] \
     && [ -s "$proposal_file" ] && [ "$(cksum < "$proposal_file")" = "$saved" ] \
     && [ "$(tail -1 "$home/mining.err")" = "$expected" ] && ! grep -q "model reply" "$home/mining.err" \
     && grep -q "model reply on stderr" "$run_dir/claude.log"'
}
log_hint="see $resolved_run/claude.log"
no_proposal="with no proposal in $resolved_run/proposal.md"
mining_fails silent "the model writes nothing" 'exit 0' "review mining failed: claude exited 0 $no_proposal; $log_hint"
mining_fails empty "the model writes an empty proposal" ': > proposal.md' "review mining failed: claude exited 0 $no_proposal; $log_hint"
mining_fails crash "the model exits 3 without writing" 'exit 3' "review mining failed: claude exited 3 $no_proposal; $log_hint"
mining_fails late-crash "the model writes and then exits 3" 'echo partial > proposal.md; exit 3' "review mining failed: claude exited 3; $log_hint"
check "and the proposal of a model that failed stays in its run directory to read" '[ "$(cat "$run_dir/proposal.md")" = partial ]'
echo "an earlier run's proposal" > "$run_dir/proposal.md"
mining_fails stale "only an earlier run left a proposal" 'exit 0' "review mining failed: claude exited 0 $no_proposal; $log_hint"
chmod a-w "$kit/research/proposals"
mining_fails read-only "the proposals directory can't be written" 'echo fresh > proposal.md' \
  "review mining failed: couldn't publish $resolved_run/proposal.md to $proposal_file"
chmod u+w "$kit/research/proposals"; echo "left by an interrupted run" > "$proposal_file.new"; chmod a-w "$kit/research/proposals"
mining_fails leftover "an interrupted run's copy can't be renamed or removed" 'echo fresh > proposal.md' \
  "review mining failed: couldn't publish $resolved_run/proposal.md to $proposal_file"
chmod u+w "$kit/research/proposals"; rm -f "$proposal_file.new"
fakes obstructed; rm -f "$run_dir/rule-checks.md"  # as in a month's first run
printf '#!/bin/sh\nmkdir -p rule-checks.md/x\necho "obstructed proposal" > proposal.md\n' > "$home/fakes/obstructed/claude"
chmod +x "$home/fakes/obstructed/claude"
HOME="$home" PATH="$home/fakes/obstructed:$PATH" "$kit/review-mining/run.sh" >/dev/null 2>&1; obstructed_status=$?
check "review mining publishes its rule checks whatever the model left where it writes them" \
  '[ $obstructed_status = 0 ] && [ "$(head -1 "$proposal_file")" = "obstructed proposal" ] \
   && grep -q "^## Semgrep rules checked by run.sh" "$proposal_file"'
# The rules the model drafts are checked by run.sh with real semgrep: one of each result.
if [ -x "$semgrep_dir/semgrep" ]; then
  fixture="$home/rules-fixture"; mkdir -p "$fixture"
  rule() { printf 'rules:\n  - id: %s\n    languages: [php]\n    severity: WARNING\n    message: x\n    pattern: %s\n' "$1" "$2" > "$fixture/$1.yml"; }
  rule demo 'eval(...);'; printf '<?php eval($x);\n' > "$fixture/demo.bad.php"; printf '<?php echo $x;\n' > "$fixture/demo.good.php"
  rule noisy 'echo $X;'; printf '<?php echo 1;\n' > "$fixture/noisy.bad.php"; printf '<?php echo 2;\n' > "$fixture/noisy.good.php"
  rule missed 'eval(...);'; printf '<?php echo 1;\n' > "$fixture/missed.bad.php"; printf '<?php echo 2;\n' > "$fixture/missed.good.php"
  rule lonely 'eval(...);'
  rule unscanned 'eval(...);'; printf '<?php eval($x);\n' > "$fixture/unscanned.bad.php"; printf 'eval($x);\n' > "$fixture/unscanned.good.txt"
  printf 'rules: [\n' > "$fixture/broken.yml"; printf '<?php eval($x);\n' > "$fixture/broken.bad.php"; printf '<?php echo 1;\n' > "$fixture/broken.good.php"
  mkdir -p "$run_dir/rules"; : > "$run_dir/rules/stale.yml"  # left by an earlier run this month
  fakes rules
  printf '#!/bin/sh\ncp -R "%s" "%s/rules"\necho "second proposal" > proposal.md\n' \
    "$fixture" "$run_dir" > "$home/fakes/rules/claude"; chmod +x "$home/fakes/rules/claude"
  HOME="$home" PATH="$home/fakes/rules:$semgrep_dir:$PATH" "$kit/review-mining/run.sh" >/dev/null 2>&1; rules_status=$?
  proposal=$(cat "$proposal_file")
  check "review mining checks each drafted rule against its examples and adds the results to the proposal it publishes" \
    '[ $rules_status = 0 ] && [ "$(head -1 <<<"$proposal")" = "second proposal" ] && grep -q "^- demo: PASS" <<<"$proposal" && grep -q "^- noisy: FAIL (flags its good example 1 times)" <<<"$proposal" \
     && grep -q "^- missed: FAIL (misses its bad example)" <<<"$proposal" && grep -q "^- lonely: NO EXAMPLE" <<<"$proposal" \
     && grep -q "^- broken: ERROR" <<<"$proposal" && grep -q "^- unscanned: ERROR (semgrep skipped unscanned.good.txt" <<<"$proposal" \
     && ! grep -q stale <<<"$proposal"'
else echo "skip review mining rule checks: semgrep is not installed"; fi
plugin="$home/Projects/example-plugin"; mkdir -p "$plugin"
git -C "$plugin" init -q -b main && git -C "$plugin" commit -q --allow-empty -m init && git -C "$plugin" switch -q -c change
line=$(printf '{"workspace":{"current_dir":"%s"}}' "$plugin" | HOME="$home" "$kit/adapters/claude/statusline.sh" 2>/dev/null)
check "sample profile: its status line segment names the overlay" 'echo "$line" | grep -q "overlay example-plugin"'
printf '{"session_id":"sample-turn","cwd":"%s"}' "$plugin" | HOME="$home" AGENTS_TEST=1 env -u AGENTS_AFTER_TURN -u AGENTS_PROFILES_DIR python3 "$kit/hooks/stop_checks.py" >/dev/null 2>&1
for _ in $(seq 50); do [ -s "$home/.agents/logs/example-plugin-turns.jsonl" ] && break; sleep 0.1; done
check "sample profile: its after-turn runs after a turn in the overlay's repository" \
  'grep -q "\"session\":\"sample-turn\",\"repo\":\"example-plugin\"" "$home/.agents/logs/example-plugin-turns.jsonl"'
if [ -x "$semgrep_dir/semgrep" ]; then
  printf '<?php\nerror_log( "x" );\n' > "$plugin/plugin.php"
  red=$(cd "$plugin" && HOME="$home" PATH="$semgrep_dir:$PATH" "$kit/repos/example-plugin/verify" 2>&1); red_status=$?
  printf '<?php\nExample_Plugin\\Logger::info( "x" );\n' > "$plugin/plugin.php"
  (cd "$plugin" && HOME="$home" PATH="$semgrep_dir:$PATH" "$kit/repos/example-plugin/verify" >/dev/null 2>&1); green_status=$?
  check "sample profile: its verify fails on the project rule and passes without it" \
    '[ $red_status = 1 ] && echo "$red" | grep -q "logger-not-error-log" && [ $green_status = 0 ]'
else echo "skip sample profile verify: semgrep not installed"; fi

# A pinned external skill, `<url>@<commit>#<folder>`: only that folder of that commit is linked in, a new pin moves
# the checkout, --doctor reports a stale one without touching it, and a broken entry never leaves a bad link.
upstream="$home/upstream-skills"
mkdir -p "$upstream/skills/chosen" "$upstream/skills/other"
printf -- '---\nname: chosen\ndescription: v1\n---\n' > "$upstream/skills/chosen/SKILL.md"
printf -- '---\nname: other\ndescription: x\n---\n' > "$upstream/skills/other/SKILL.md"
git -C "$upstream" init -q && git -C "$upstream" config uploadpack.allowAnySHA1InWant true
commit() { git -C "$upstream" add -A && git -C "$upstream" -c user.name=t -c user.email=t@t commit -qm "$1" && git -C "$upstream" rev-parse HEAD; }
v1=$(commit v1)
sed -i '' 's/v1/v2/' "$upstream/skills/chosen/SKILL.md"; v2=$(commit v2)
git -C "$upstream" mv skills/chosen skills/renamed; v3=$(commit "v3 renames the folder")
unknown=0123456789abcdef0123456789abcdef01234567
external_before=$(cat "$kit/skills.external")
pin() { printf '%s\n' "$external_before" "$@" > "$kit/skills.external"; }
run_install() { HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" "$@" 2>&1; }
# A copy installed by hand in each harness before the kit managed it: plain folders where the links go.
hand_installed=0
for harness in .claude .codex; do
  [ -d "$home/$harness" ] || continue
  mkdir -p "$home/$harness/skills/chosen" && echo "hand-installed" > "$home/$harness/skills/chosen/SKILL.md"; hand_installed=$((hand_installed + 1))
done
pin "chosen file://$upstream@$v1#skills/chosen A pinned fixture skill."
out=$(run_install); status=$?
check "a pinned external skill links only its folder, at its commit, into every harness" \
  '[ $status = 0 ] && [ "$(readlink "$kit/skills/chosen")" = "$kit/vendor/chosen/skills/chosen" ] \
   && [ "$(git -C "$kit/vendor/chosen" rev-parse HEAD)" = "$v1" ] && [ ! -e "$kit/skills/other" ] \
   && [ "$(readlink "$home/.claude/skills/chosen")" = "$kit/skills/chosen" ] && [ ! -e "$home/.claude/skills/other" ] \
   && { [ ! -d "$home/.codex" ] || [ "$(readlink "$home/.codex/skills/chosen")" = "$kit/skills/chosen" ]; } \
   && grep -q "description: v1" "$home/.claude/skills/chosen/SKILL.md"'
check "replacing the folders installed by hand, each kept in the backups" \
  '[ "$(cat "$kit"/backups/*"$home"/.*/skills/chosen/SKILL.md | grep -cx hand-installed)" = "$hand_installed" ]'
again=$(run_install)
check "and a second install changes nothing" '! grep -q "  fix " <<<"$again" && grep -q "  ok    chosen at ${v1:0:12}" <<<"$again"'
pin "chosen file://$upstream@$v2#skills/chosen A pinned fixture skill."
doctor=$(run_install --doctor)
check "--doctor warns about a checkout behind its pin and leaves it as it is" \
  'grep -q "  warn  chosen is at ${v1:0:12}, pinned to ${v2:0:12}" <<<"$doctor" && [ "$(git -C "$kit/vendor/chosen" rev-parse HEAD)" = "$v1" ] \
   && [ -z "$(git -C "$kit/vendor/chosen" status --porcelain)" ] && [ "$(readlink "$kit/skills/chosen")" = "$kit/vendor/chosen/skills/chosen" ]'
out=$(run_install)
check "install moves the checkout to the new pin" \
  '[ "$(git -C "$kit/vendor/chosen" rev-parse HEAD)" = "$v2" ] && grep -q "description: v2" "$home/.claude/skills/chosen/SKILL.md"'
echo "edited in place" >> "$kit/vendor/chosen/skills/chosen/SKILL.md"
doctor=$(run_install --doctor)
pin "chosen file://$upstream@$v1#skills/chosen A pinned fixture skill."
doctor+=$(run_install --doctor)
check "--doctor warns about local changes in a pinned checkout, also when it is behind its pin" \
  '[ "$(grep -c "  warn  chosen has local changes in vendor/chosen" <<<"$doctor")" = 2 ] && grep -q "  warn  chosen is at ${v2:0:12}, pinned to ${v1:0:12}" <<<"$doctor"'
git -C "$kit/vendor/chosen" checkout -q -- .
pin "chosen file://$upstream@$v3#skills/chosen A pinned fixture skill."
out=$(run_install)
check "a new pin without the folder keeps the previous checkout and a working link" \
  'grep -q "  warn  chosen: skills/chosen has no SKILL.md at ${v3:0:12}; keeping ${v2:0:12}" <<<"$out" \
   && [ "$(git -C "$kit/vendor/chosen" rev-parse HEAD)" = "$v2" ] && grep -q "description: v2" "$home/.claude/skills/chosen/SKILL.md"'
pin "chosen file://$upstream@$unknown#skills/other A pinned fixture skill."
out=$(run_install); status=$?
check "a pin that can't be fetched keeps the previous checkout and link, even with a new folder, and warns" \
  '[ $status = 0 ] && grep -q "  warn  chosen: cannot fetch ${unknown:0:12} from file://$upstream; keeping ${v2:0:12}" <<<"$out" \
   && [ "$(git -C "$kit/vendor/chosen" rev-parse HEAD)" = "$v2" ] && [ "$(readlink "$kit/skills/chosen")" = "$kit/vendor/chosen/skills/chosen" ]'
# A kit copied or moved to another path keeps absolute links into the old vendor/: they are relinked, not a profile's.
ln -sfn "/elsewhere/.agents/vendor/chosen/skills/chosen" "$kit/skills/chosen"
pin "chosen file://$upstream@$v2#skills/chosen A pinned fixture skill."
out=$(run_install)
check "a link into another kit's vendor/ is relinked to this one" \
  '[ "$(readlink "$kit/skills/chosen")" = "$kit/vendor/chosen/skills/chosen" ] && ! grep -q "chosen is an external skill and a profile" <<<"$out"'
pin "wrongpath file://$upstream@$v1#skills/missing Points at a folder without a skill." \
  "unreachable file://$home/no-such-repo@$v1#skills/chosen Its source is gone."
out=$(run_install)
check "a folder without a SKILL.md, or a source that can't be fetched, is reported and never linked" \
  'grep -q "  warn  wrongpath: skills/missing has no SKILL.md at ${v1:0:12}; not installed" <<<"$out" \
   && grep -q "  warn  unreachable: cannot fetch ${v1:0:12} from file://$home/no-such-repo; not installed" <<<"$out" \
   && [ ! -L "$kit/skills/wrongpath" ] && [ ! -L "$home/.claude/skills/wrongpath" ] \
   && [ ! -L "$kit/skills/unreachable" ] && [ ! -L "$home/.claude/skills/unreachable" ]'
pin "absent file://$upstream@$v1#skills/chosen Not installed yet." "unreachable file://$home/no-such-repo@$v1#skills/chosen Its source is gone."
doctor=$(run_install --doctor)
check "--doctor reports a pinned skill not installed yet, or whose first fetch failed, and installs nothing" \
  'grep -q "  warn  absent is missing (from file://$upstream)" <<<"$doctor" && grep -q "  warn  unreachable is missing (from file://$home/no-such-repo)" <<<"$doctor" \
   && [ ! -e "$kit/vendor/absent" ] && [ ! -L "$kit/skills/absent" ]'
pin "release-notes file://$upstream@$v1#skills/chosen Same name as the sample profile's skill."
profile_link=$(readlink "$kit/skills/release-notes")
out=$(run_install)$(run_install --doctor)
check "a profile's skill keeps its name over a pinned external one, on install and --doctor" \
  '[ "$(grep -c "warn  release-notes is an external skill and a profile.s; using the profile.s" <<<"$out")" = 2 ] \
   && [ "$(readlink "$kit/skills/release-notes")" = "$profile_link" ] && [ ! -e "$kit/vendor/release-notes" ]'
# The kit plugin, through the real claude: this HOME's kit is the agents-kit marketplace, and its plugin is installed.
kit_plugin_state() { HOME="$home" claude plugin list --json 2>/dev/null | jq -r '[.[] | select(.id == "kit@agents-kit" and .scope == "user") | .enabled | tostring] | first // "absent"'; }
market_path() { HOME="$home" claude plugin marketplace list --json 2>/dev/null | jq -r '[.[] | select(.name == "agents-kit") | .path] | first // ""'; }
same_dir() { [ -n "$1" ] && [ "$(cd "$1" 2>/dev/null && pwd -P)" = "$(cd "$2" && pwd -P)" ]; }
if ! command -v claude >/dev/null; then echo "FAIL claude is not installed: the kit plugin can't be tested"; fail=1
else
  check "install.sh registers the kit as the agents-kit marketplace and installs its plugin, without needing --yes" \
    'grep -q "fix   kit plugin installed" <<<"$first" && [ "$(kit_plugin_state)" = true ] && same_dir "$(market_path)" "$kit"'
  again=$(run_install --yes)
  check "and a second install finds both in place" \
    'grep -q "ok    kit plugin (the /flow mod)" <<<"$again" && ! grep -qE "fix   (kit plugin|marketplace agents-kit)" <<<"$again"'
  S="$home/.claude/settings.json"
  jq '.enabledPlugins["other@elsewhere"] = false | .myOwnKey = 1' "$S" > "$S.tmp" && mv "$S.tmp" "$S"
  HOME="$home" claude plugin disable kit@agents-kit >/dev/null 2>&1
  again=$(run_install --yes)
  check "a kit plugin the user disabled stays off, and says how to turn it on" \
    'grep -q "info  kit plugin is disabled" <<<"$again" && [ "$(kit_plugin_state)" = false ]'
  check "and the user's other plugins and settings stay" \
    'jq -e ".enabledPlugins[\"other@elsewhere\"] == false and .myOwnKey == 1" "$S" >/dev/null'
  HOME="$home" claude plugin enable kit@agents-kit >/dev/null 2>&1
  # Another marketplace named agents-kit is the user's: warned about, never replaced.
  mkdir -p "$home/other-market/.claude-plugin"
  echo '{"name": "agents-kit", "owner": {"name": "someone"}, "plugins": []}' > "$home/other-market/.claude-plugin/marketplace.json"
  HOME="$home" claude plugin marketplace remove agents-kit >/dev/null 2>&1
  HOME="$home" claude plugin marketplace add "$home/other-market" >/dev/null 2>&1
  again=$(run_install --yes)
  check "a marketplace named agents-kit that points elsewhere is warned about and left alone" \
    'grep -q "warn  kit plugin: a marketplace named agents-kit already points at" <<<"$again" && same_dir "$(market_path)" "$home/other-market"'
  HOME="$home" claude plugin marketplace remove agents-kit >/dev/null 2>&1
  run_install --yes >/dev/null
  check "and once it is gone, install.sh registers the kit again" '[ "$(kit_plugin_state)" = true ] && same_dir "$(market_path)" "$kit"'
  # Removing the marketplace uninstalls the plugin and drops its settings entry: a false set before any install.
  HOME="$home" claude plugin marketplace remove agents-kit >/dev/null 2>&1
  jq '.enabledPlugins["kit@agents-kit"] = false' "$S" > "$S.tmp" && mv "$S.tmp" "$S"
  again=$(run_install --yes)
  check "a kit plugin turned off in the settings before it was ever installed is not installed"     'grep -q "info  kit plugin is disabled" <<<"$again" && [ "$(kit_plugin_state)" = absent ] && jq -e ".enabledPlugins[\"kit@agents-kit\"] == false" "$S" >/dev/null'
  jq 'del(.enabledPlugins["kit@agents-kit"])' "$S" > "$S.tmp" && mv "$S.tmp" "$S"
  HOME="$home" claude plugin marketplace remove agents-kit >/dev/null 2>&1
  settings_before=$(cat "$S")
  doctor=$(run_install --doctor)
  check "--doctor warns about a marketplace not registered, and registers nothing" \
    'grep -q "warn  kit plugin: the agents-kit marketplace ($kit) is not registered" <<<"$doctor" && [ -z "$(market_path)" ] && [ "$(cat "$S")" = "$settings_before" ]'
  HOME="$home" claude plugin marketplace add "$kit" >/dev/null 2>&1
  doctor=$(run_install --doctor)
  check "--doctor warns about a plugin not installed, and installs nothing" \
    'grep -q "warn  kit plugin (the /flow mod) is not installed" <<<"$doctor" && [ "$(kit_plugin_state)" = absent ]'
  run_install --yes >/dev/null
  # Fakes that answer the plugin commands as given, and log what they're asked to change.
  fake_claude() {  # fake_claude <name> <answer to plugin list --json> <exit of plugin install> [<exit of marketplace list>]
    mkdir -p "$home/fakes/$1"
    printf '#!/bin/sh\ncase "$*" in\n  --version) echo "2.1.288 (Claude Code)" ;;\n  "plugin marketplace list --json") [ "%s" = 0 ] || exit 1; printf %%s %s ;;\n  "plugin list --json") printf %%s %s ;;\n  "plugin install kit@agents-kit") echo install >> "%s"; exit %s ;;\n  *) echo "$*" >> "%s" ;;\nesac\n' \
      "${4:-0}" "'[{\"name\": \"agents-kit\", \"path\": \"$kit\"}]'" "'$2'" "$home/fakes/$1.log" "$3" "$home/fakes/$1.log" > "$home/fakes/$1/claude"
    chmod +x "$home/fakes/$1/claude"
  }
  fake_claude project-only '[{"id": "kit@agents-kit", "scope": "project", "enabled": true}]' 0
  again=$(PATH="$home/fakes/project-only:$PATH" run_install --yes)
  check "a kit plugin installed only for a project is installed for the user too" \
    'grep -q "fix   kit plugin installed" <<<"$again" && [ "$(cat "$home/fakes/project-only.log")" = install ]'
  fake_claude install-fails '[]' 1
  again=$(PATH="$home/fakes/install-fails:$PATH" run_install --yes)
  check "a failed claude plugin install is a warning that names the command" \
    'grep -q "warn  kit plugin: claude plugin install kit@agents-kit failed" <<<"$again"'
  fake_claude list-fails '[]' 0 1
  again=$(PATH="$home/fakes/list-fails:$PATH" run_install --yes)
  check "and so is a failed claude plugin marketplace list, changing nothing" \
    'grep -q "warn  kit plugin: claude plugin marketplace list --json failed" <<<"$again" && [ ! -e "$home/fakes/list-fails.log" ]'
  # A Claude Code too old for mods, and none at all, through fakes on their own PATH.
  mkdir -p "$home/fakes/old-claude" "$home/fakes/no-claude"
  printf '#!/bin/sh\n[ "$1" = --version ] && { echo "2.1.200 (Claude Code)"; exit 0; }\nexec "%s" "$@"\n' "$(command -v claude)" > "$home/fakes/old-claude/claude"
  chmod +x "$home/fakes/old-claude/claude"
  doctor=$(PATH="$home/fakes/old-claude:$PATH" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --doctor 2>&1)
  check "--doctor warns that a Claude Code older than 2.1.287 can't run the kit plugin" \
    'grep -q "warn  kit plugin: Claude Code 2.1.200 is older than 2.1.287" <<<"$doctor"'
  for program in "$bin"/*; do [ "${program##*/}" = claude ] || ln -sf "$program" "$home/fakes/no-claude/"; done
  doctor=$(PATH="$home/fakes/no-claude:/usr/bin:/bin:/usr/sbin:/sbin" HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --doctor 2>&1)
  check "without claude, the kit plugin is an info line, not a warning" \
    'grep -q "info  kit plugin: claude is not installed" <<<"$doctor" && ! grep -q "warn  kit plugin" <<<"$doctor"'
fi
# The kit no longer supports Pi: the links an older install made into the kit go, the rest of ~/.pi stays.
pi_links() {
  mkdir -p "$home/.pi/agent/extensions"
  ln -sfn "$kit/AGENTS.md" "$home/.pi/agent/AGENTS.md"
  ln -sfn "$kit/adapters/pi/agents-kit.ts" "$home/.pi/agent/extensions/agents-kit.ts"
}
pi_links; ln -sfn "$home/elsewhere.ts" "$home/.pi/agent/extensions/mine.ts"; echo '{"theme":"dark"}' > "$home/.pi/agent/settings.json"
doctor=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --doctor 2>&1)
check "--doctor warns about the links an older install made for Pi, and leaves them" \
  'grep -q "warn  $home/.pi/agent/AGENTS.md is left from the kit.s Pi support" <<<"$doctor" \
   && grep -q "warn  $home/.pi/agent/extensions/agents-kit.ts is left" <<<"$doctor" && [ -L "$home/.pi/agent/extensions/agents-kit.ts" ] && [ -L "$home/.pi/agent/AGENTS.md" ]'
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes 2>&1)
check "install.sh removes the kit's Pi links and keeps the rest of ~/.pi" \
  '[ ! -L "$home/.pi/agent/AGENTS.md" ] && [ ! -L "$home/.pi/agent/extensions/agents-kit.ts" ] && [ -L "$home/.pi/agent/extensions/mine.ts" ] \
   && [ "$(cat "$home/.pi/agent/settings.json")" = "{\"theme\":\"dark\"}" ] && grep -q "fix   removed $home/.pi/agent/AGENTS.md" <<<"$out"'
check "and a second run says nothing about Pi" '! HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes 2>&1 | grep -q "\.pi/"'
echo "my own Pi instructions" > "$home/.pi/agent/AGENTS.md"; ln -sfn "$kit/../elsewhere.ts" "$home/.pi/agent/extensions/agents-kit.ts"
HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes >/dev/null 2>&1
check "a file, or a link out of the kit through .., at those paths is the user's, and stays" \
  '[ "$(cat "$home/.pi/agent/AGENTS.md")" = "my own Pi instructions" ] && [ "$(readlink "$home/.pi/agent/extensions/agents-kit.ts")" = "$kit/../elsewhere.ts" ]'
rm "$home/.pi/agent/AGENTS.md"; pi_links; chmod 555 "$home/.pi/agent/extensions"
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes 2>&1)
chmod 755 "$home/.pi/agent/extensions"
check "a link it can't remove is a warning naming it, and the run goes on" \
  'grep -q "warn  couldn.t remove $home/.pi/agent/extensions/agents-kit.ts" <<<"$out" && [ ! -L "$home/.pi/agent/AGENTS.md" ] && grep -qx "Done." <<<"$out"'
# The global instructions are instructions.md: a root AGENTS.md or CLAUDE.md would load them twice in the kit's repository.
instruction_links=("$home/.claude/CLAUDE.md" "$home/.codex/AGENTS.md")
mkdir -p "$home/.claude" "$home/.codex"
instructions_linked() {
  local path; for path in "${instruction_links[@]}"; do
    [ "$(readlink "$path")" = "$kit/instructions.md" ] && grep -qx "# Global instructions" "$path" || return 1
  done
}
rm -f "${instruction_links[@]}"
HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes >/dev/null 2>&1
check "install links both harnesses' instructions to instructions.md, and the kit's root has no AGENTS.md or CLAUDE.md" \
  'instructions_linked && [ ! -e "$kit/AGENTS.md" ] && [ ! -L "$kit/AGENTS.md" ] && [ ! -e "$kit/CLAUDE.md" ] && [ ! -L "$kit/CLAUDE.md" ]'
# An older kit linked both to the root AGENTS.md, which a pull without an install leaves missing.
for path in "${instruction_links[@]}"; do ln -sfn "$kit/AGENTS.md" "$path"; done
doctor=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --doctor 2>&1)
check "--doctor warns about each link to the old AGENTS.md, and leaves both" \
  'grep -qF "warn  $home/.claude/CLAUDE.md should link to $kit/instructions.md" <<<"$doctor" \
   && grep -qF "warn  $home/.codex/AGENTS.md should link to $kit/instructions.md" <<<"$doctor" \
   && [ "$(readlink "$home/.claude/CLAUDE.md")" = "$kit/AGENTS.md" ] && [ "$(readlink "$home/.codex/AGENTS.md")" = "$kit/AGENTS.md" ]'
out=$(HOME="$home" AGENTS_SKIP_LAUNCHD=1 "$kit/install.sh" --yes 2>&1)
check "install replaces both links to the old AGENTS.md with links to instructions.md" \
  'instructions_linked && grep -qF "fix   $home/.claude/CLAUDE.md -> $kit/instructions.md" <<<"$out" \
   && grep -qF "fix   $home/.codex/AGENTS.md -> $kit/instructions.md" <<<"$out"'
# Back to the kit's own list: the uninstall checks below count links into the kit.
echo "$external_before" > "$kit/skills.external"
rm -f "$kit/skills/chosen" "$home/.claude/skills/chosen" "$home/.codex/skills/chosen"

# uninstall.sh on the same HOME, with a fake launchctl so the real jobs (labels are per user) stay untouched.
# `list` reports a job loaded only when its label is in $home/stuck, standing in for a bootout that failed.
mkdir -p "$home/fakes/launchd"
printf '#!/bin/sh\necho "$@" >> "%s/launchctl.log"\n[ "$1" = list ] && { grep -qx "$2" "%s/stuck" 2>/dev/null; exit; }\nexit 0\n' \
  "$home" "$home" > "$home/fakes/launchd/launchctl"
chmod +x "$home/fakes/launchd/launchctl"
export PATH="$home/fakes/launchd:$PATH"  # the rest of the test is this block
if [ "$(command -v launchctl)" != "$home/fakes/launchd/launchctl" ]; then echo "FAIL the fake launchctl isn't first in PATH"; exit 1; fi
unset AGENTS_SKIP_LAUNCHD  # CI sets it; the fake launchctl above is what keeps the real jobs safe here
mkdir -p "$home/.claude" "$home/.codex"  # wired by their directories when the harnesses aren't installed (CI)
# A profile's jobs load like the kit's; a name the kit or an earlier profile already uses is skipped.
clash="$home/zz-jobs"; mkdir -p "$clash/launchd"
for name in agents-health sample-weekly; do
  printf '<plist><string>__PROFILE__/x.sh</string><string>__LABEL__</string></plist>\n' > "$clash/launchd/$name.plist"
done
odd="$home/client#1"; mkdir -p "$odd/launchd"
printf '<plist><string>__PROFILE__/x.sh</string></plist>\n' > "$odd/launchd/odd-weekly.plist"
HOME="$home" "$kit/install.sh" --yes --profile "$odd" >/dev/null 2>&1
records='.hooks.PostToolUse | any(.matcher == "mcp__.*" and (.hooks[0].command | endswith("/hooks/guard_mcp.py")))'
check "the MCP guard records approved objects after MCP calls, in Claude Code and Codex" \
  'jq -e "$records" "$home/.claude/settings.json" >/dev/null && jq -e "$records" "$home/.codex/hooks.json" >/dev/null'
daily_prune='[.hooks.SessionStart[]?.hooks[]? | select(.command == "python3 $HOME/.agents/hooks/prune_daily.py")] | length == 1'
check "the daily worktree prune starts at session start, once in Claude Code and once in Codex after many installs" \
  'jq -e "$daily_prune" "$home/.claude/settings.json" >/dev/null && jq -e "$daily_prune" "$home/.codex/hooks.json" >/dev/null'
out=$(HOME="$home" "$kit/install.sh" --yes --profile "$clash" 2>&1); status=$?
job="$home/Library/LaunchAgents/com.$(id -un).sample-weekly.plist"
printf '<plist><string>__PROFILE__/x.sh</string></plist>\n' > "$clash/launchd/weekly brief.plist"
printf '<plist><string>__LABEL__</string><string>__PROFILE__/x.sh</string></plist>\n' > "$clash/launchd/plain-weekly.plist"
check "a profile path or job name a plist can't hold is skipped with a warning, and the install goes on" \
  '[ $status = 0 ] && grep -q "warn  launchd/odd-weekly.plist in profile client#1 skipped" <<<"$out" \
   && [ ! -e "$home/Library/LaunchAgents/com.$(id -un).odd-weekly.plist" ]'
out=$(HOME="$home" "$kit/install.sh" --yes 2>&1)
check "and one whose file name has a space" \
  'grep -q "warn  launchd/weekly brief.plist in profile zz-jobs skipped" <<<"$out" && [ ! -e "$home/Library/LaunchAgents/com.$(id -un).weekly brief.plist" ]'
echo "com.$(id -un).plain-weekly" > "$home/stuck"  # the fake launchctl reports it loaded
doctor=$(HOME="$home" "$kit/install.sh" --doctor 2>&1)
check "the doctor accepts a loaded profile job that runs no node" 'grep -q "ok    com.$(id -un).plain-weekly$" <<<"$doctor"'
rm "$home/stuck" "$home/Library/LaunchAgents/com.$(id -un).plain-weekly.plist" "$clash/launchd/plain-weekly.plist" "$clash/launchd/weekly brief.plist"
rm "$kit/profiles/client#1"
check "a profile's job is rendered with every placeholder filled and loaded" \
  '[ -f "$job" ] && ! grep -q "__[A-Z]*__" "$job" && grep -qF "$kit/profiles/sample-profile/weekly.sh" "$job" \
   && grep -qF "bootstrap gui/$(id -u) $job" "$home/launchctl.log"'
check "one named like the kit's own or an earlier profile's is warned about and skipped" \
  'grep -q "warn  launchd/agents-health.plist in profile zz-jobs has the name of the kit.s own; skipped" <<<"$out" \
   && grep -q "warn  launchd/sample-weekly.plist is in profiles sample-profile and zz-jobs; using sample-profile.s" <<<"$out" \
   && ! grep -qF "profiles/zz-jobs" "$home/Library/LaunchAgents"/*.plist'
rm "$kit/profiles/zz-jobs" "$job"
doctor=$(HOME="$home" "$kit/install.sh" --doctor 2>&1)
check "the doctor reports a profile job that isn't installed" \
  'grep -q "warn  com.$(id -un).sample-weekly is not installed or out of date" <<<"$doctor"'
wired=$(HOME="$home" "$kit/install.sh" --yes 2>&1)
# Jobs name the node they run, taken from the shell's PATH: a shell on another nvm version mustn't make the doctor warn
# while that node is still installed. Every job counts as loaded here, so only the plists decide.
node_dir() { mkdir -p "$home/fakes/$1" && printf '#!/bin/sh\n' > "$home/fakes/$1/node" && chmod +x "$home/fakes/$1/node"; }
node_dir node-a; node_dir node-b
ls "$home/Library/LaunchAgents" | sed 's/\.plist$//' > "$home/stuck"
jobs=$(wc -l < "$home/stuck" | tr -d " ")
warned() { grep -c "not installed or out of date" <<<"$doctor"; }
plists() { cksum "$home"/Library/LaunchAgents/*.plist; }
PATH="$home/fakes/node-a:$PATH" HOME="$home" "$kit/install.sh" --yes >/dev/null 2>&1
before=$(plists); : > "$home/launchctl.log"
doctor=$(PATH="$home/fakes/node-b:$PATH" HOME="$home" "$kit/install.sh" --doctor 2>&1)
check "--doctor accepts jobs that run another node still installed, and names it" \
  '[ "$(warned)" = 0 ] && [ "$(grep -c "  ok    com\..*(node from $home/fakes/node-a)" <<<"$doctor")" = "$jobs" ]'
check "--doctor changes neither the plists nor what launchd loaded" \
  '[ "$(plists)" = "$before" ] && ! grep -qE "^(bootstrap|bootout)" "$home/launchctl.log"'
grep -vx "$(head -1 "$home/stuck")" "$home/stuck" > "$home/stuck.new"; mv "$home/stuck" "$home/stuck.all"; mv "$home/stuck.new" "$home/stuck"
doctor=$(PATH="$home/fakes/node-b:$PATH" HOME="$home" "$kit/install.sh" --doctor 2>&1)
check "--doctor warns about a job on another node that isn't loaded" \
  '[ "$(warned)" = 1 ] && grep -q "$(head -1 "$home/stuck.all") is not installed" <<<"$doctor"'
mv "$home/stuck.all" "$home/stuck"
: > "$home/launchctl.log"
PATH="$home/fakes/node-b:$PATH" HOME="$home" "$kit/install.sh" --yes >/dev/null 2>&1
check "install.sh renders the jobs again for the node on PATH, and reloads them" \
  '[ "$(grep -l "fakes/node-b:" "$home"/Library/LaunchAgents/*.plist | wc -l | tr -d " ")" = "$jobs" ] \
   && ! grep -q "fakes/node-a:" "$home"/Library/LaunchAgents/*.plist && [ "$(grep -c "^bootstrap" "$home/launchctl.log")" = "$jobs" ]'
rm "$home/fakes/node-b/node"
doctor=$(PATH="$home/fakes/node-a:$PATH" HOME="$home" "$kit/install.sh" --doctor 2>&1)
check "--doctor warns once the node the jobs run is gone" '[ "$(warned)" = "$jobs" ]'
node_dir node-b
first_job=$(ls "$home"/Library/LaunchAgents/*.plist | head -1)
sed -i '' 's#monitors/state#monitors/elsewhere#' "$first_job"
second_job=$(ls "$home"/Library/LaunchAgents/*.plist | sed -n 2p)
sed -i '' 's#:/opt/homebrew/bin:#:/opt/elsewhere/bin:#' "$second_job"
third_job=$(ls "$home"/Library/LaunchAgents/*.plist | sed -n 3p); rm "$third_job"
doctor=$(PATH="$home/fakes/node-a:$PATH" HOME="$home" "$kit/install.sh" --doctor 2>&1)
check "--doctor warns about a job that differs in more than node, even beside it in PATH, or is missing" \
  '[ "$(warned)" = 3 ] && grep -qx "Done." <<<"$doctor"'
HOME="$home" "$kit/install.sh" --yes >/dev/null 2>&1  # back to the jobs the rest of the test expects
rm "$home/stuck"
# The kit's jobs also start at login (RunAtLoad), where a run missed while the Mac was off happens. Each asks due-run.py
# first, so a login, a reload or the calendar never starts one whose latest due run already started.
job_plist() { echo "$home/Library/LaunchAgents/com.$(id -un).$1.plist"; }
job_args() { plutil -extract ProgramArguments json -o - "$(job_plist "$1")" | jq -r '.[]'; }
runs_at_load() { [ "$(plutil -extract RunAtLoad raw -o - "$(job_plist "$1")" 2>/dev/null)" = true ]; }
check "the kit's jobs start at load and pass --scheduled, health still --quiet" \
  'runs_at_load agents-health && runs_at_load agents-review-mining && runs_at_load agents-trends \
   && [ "$(job_args agents-health | tr "\n" " ")" = "/bin/bash $kit/monitors/health.sh --quiet --scheduled " ] \
   && [ "$(job_args agents-review-mining | tr "\n" " ")" = "/bin/bash $kit/review-mining/run.sh --scheduled " ] \
   && [ "$(job_args agents-trends | tr "\n" " ")" = "/bin/bash $kit/monitors/trends.sh --scheduled " ]'
run_job() {  # <job>: its command as its plist has launchd run it, with the job's fakes first in PATH
  local args=() arg
  while IFS= read -r arg; do args+=("$arg"); done < <(job_args "$1")
  HOME="$home" PATH="$home/fakes/$1:$PATH" "${args[@]}"
}
catches_up() {  # <job> <its script> <the file a run writes> <what the fake claude does>
  local job=$1 script=$2 output=$3 stamp="$kit/monitors/state/$1.started" missed=2000-01-01T00:00:00+00:00
  local calls="$home/$1.calls" first second manual manual_wrote=0 manual_recorded=0 after_manual
  fakes "$job"; printf '#!/bin/sh\necho call >> "%s"\n%s\n' "$calls" "$4" > "$home/fakes/$job/claude"; chmod +x "$home/fakes/$job/claude"
  echo "$missed" > "$stamp"; rm -f "$output"
  run_job "$job" >/dev/null 2>&1; first=$?
  check "$job, scheduled after a run missed while the Mac was off, runs and records its start" \
    '[ $first = 0 ] && [ -s "$output" ] && [ "$(wc -l < "$calls" | tr -d " ")" = 1 ] && [ "$(cat "$stamp")" != "$missed" ]'
  rm -f "$output"; run_job "$job" >/dev/null 2>&1; second=$?
  check "$job, scheduled again right after, skips: no output, no model call" \
    '[ $second = 0 ] && [ ! -e "$output" ] && [ "$(wc -l < "$calls" | tr -d " ")" = 1 ]'
  echo "$missed" > "$stamp"  # a run due, so the scheduled run after it skips only if the run by hand recorded its start
  HOME="$home" PATH="$home/fakes/$job:$PATH" "$script" >/dev/null 2>&1; manual=$?
  [ -s "$output" ] && manual_wrote=1
  [ "$(cat "$stamp")" != "$missed" ] && manual_recorded=1
  rm -f "$output"; run_job "$job" >/dev/null 2>&1; after_manual=$?
  check "$job, run by hand, runs and records its start, and the scheduled run after it skips" \
    '[ $manual = 0 ] && [ $manual_wrote = 1 ] && [ $manual_recorded = 1 ] && [ $after_manual = 0 ] && [ ! -e "$output" ] \
     && [ "$(wc -l < "$calls" | tr -d " ")" = 2 ]'
  local unreadable
  echo "last month" > "$stamp"; run_job "$job" >/dev/null 2>"$home/$job.err"; unreadable=$?
  check "$job, scheduled with a stamp the check can't read, stops before it works and says why" \
    '[ $unreadable -ge 2 ] && [ ! -e "$output" ] && [ "$(wc -l < "$calls" | tr -d " ")" = 2 ] \
     && [ "$(cat "$stamp")" = "last month" ] && grep -q "$stamp holds" "$home/$job.err"'
  local failed again
  printf '#!/bin/sh\necho call >> "%s"\nexit 1\n' "$calls" > "$home/fakes/$job/claude"
  echo "$missed" > "$stamp"; run_job "$job" >/dev/null 2>&1; failed=$?
  run_job "$job" >/dev/null 2>&1; again=$?
  check "$job, scheduled when due and failing, counts as the period's run: the next scheduled run makes no model call" \
    '[ "$(cat "$stamp")" != "$missed" ] && [ $again = 0 ] && [ "$(wc -l < "$calls" | tr -d " ")" = 3 ]'
}
catches_up agents-review-mining "$kit/review-mining/run.sh" "$proposal_file" 'echo "scheduled proposal" > proposal.md'
echo 2000-01-01T00:00:00+00:00 > "$kit/monitors/state/agents-review-mining.started"
check "a fetch-only review mining run doesn't count as the month's" \
  'HOME="$home" PATH="$home/fakes/agents-review-mining:$PATH" FETCH_ONLY=1 "$kit/review-mining/run.sh" >/dev/null 2>&1 \
   && [ "$(cat "$kit/monitors/state/agents-review-mining.started")" = 2000-01-01T00:00:00+00:00 ]'
catches_up agents-trends "$kit/monitors/trends.sh" "$kit/research/opportunities/$month.md" 'echo "# Opportunities scheduled"'
echo 2000-01-01T00:00:00+00:00 > "$kit/monitors/state/agents-trends.started"
echo 2000-01-01T00:00:00+00:00 > "$kit/monitors/state/agents-health.started"
rm "$(job_plist agents-trends)"
HOME="$home" "$kit/install.sh" --yes >/dev/null 2>&1
check "install.sh drops the recorded start of a job it installs afresh, and keeps the one of a job already installed" \
  '[ -e "$(job_plist agents-trends)" ] && [ ! -e "$kit/monitors/state/agents-trends.started" ] \
   && [ "$(cat "$kit/monitors/state/agents-health.started")" = 2000-01-01T00:00:00+00:00 ]'
S="$home/.claude/settings.json"
jq '.hooks.Stop += [{matcher: "", hooks: [{type: "command", command: "my-own-hook"}]}] | .hooks.Notification = [{matcher: "x", hooks: []}]' \
  "$S" > "$S.tmp" && mv "$S.tmp" "$S"
mkdir -p "$home/.claude/skills/mine" "$home/elsewhere"
ln -s "$home/elsewhere" "$home/.claude/skills/linked-elsewhere"
ln -s "$kit/../elsewhere" "$home/.claude/skills/through-the-kit"
kit_links() { find "$home" -path "$kit" -prune -o -type l -lname "$kit/*" ! -lname "*/../*" -print | wc -l | tr -d ' '; }
jobs=$(ls "$home/Library/LaunchAgents" 2>/dev/null | wc -l | tr -d ' ')
before=$(kit_links)
if [ "$before" -gt 0 ] && [ "$jobs" -gt 0 ]; then echo "ok   a full install to remove: $before links, $jobs scheduled jobs"
else echo "FAIL the install to remove has $before links and $jobs jobs:"; echo "$wired" | tail -5; fail=1; fi
out=$(HOME="$home" "$kit/uninstall.sh" </dev/null 2>&1)
if [ "$(kit_links)" = "$before" ] && echo "$out" | grep -q "Nothing removed: run uninstall.sh in a terminal"; then
  echo "ok   without a terminal or --yes, uninstall.sh lists what it would remove and changes nothing"
else echo "FAIL uninstall.sh without --yes:"; echo "$out" | tail -3; fail=1; fi
check "and names the kit plugin and its marketplace among them, still in place" \
  'grep -q "kit plugin and the agents-kit marketplace ($kit)" <<<"$out" && same_dir "$(market_path)" "$kit" && [ "$(kit_plugin_state)" = true ]'
# script(1) gives it a terminal, so it asks; answering no must change nothing. Input stays open a while:
# script kills the command when its input ends, which would pass this test whatever the answer did.
out=$( (printf 'n\n'; sleep 10) | HOME="$home" script -q /dev/null "$kit/uninstall.sh" 2>&1)
if [ "$(kit_links)" = "$before" ] && echo "$out" | grep -q "Remove these .* items? \[y/N\]"; then
  echo "ok   in a terminal, uninstall.sh asks, and answering no changes nothing"
else echo "FAIL uninstall.sh answered no:"; echo "$out" | tail -3; fail=1; fi
: > "$home/launchctl.log"
agents=$(ls "$home/Library/LaunchAgents")
mine=$(echo "$agents" | sed -n 1p); stuck=$(echo "$agents" | sed -n 2p)
echo '<plist><string>/usr/bin/true</string></plist>' > "$home/Library/LaunchAgents/$mine"  # the user's own job now
basename "$stuck" .plist > "$home/stuck"
pi_links  # a machine that never ran install.sh again after Pi support went
out=$(HOME="$home" "$kit/uninstall.sh" --yes 2>&1)
check "uninstall.sh --yes removes every link into the kit, Pi's from an older install too" '[ "$(kit_links)" = 0 ] && [ ! -L "$home/.pi/agent/AGENTS.md" ]'
check "the instructions links to instructions.md among them" \
  '! [ -L "$home/.claude/CLAUDE.md" ] && ! [ -L "$home/.codex/AGENTS.md" ] && grep -qF "$home/.claude/CLAUDE.md (link to instructions.md)" <<<"$out" \
   && grep -qF "$home/.codex/AGENTS.md (link to instructions.md)" <<<"$out"'
check "and the kit plugin with its marketplace" '[ -z "$(market_path)" ] && [ "$(kit_plugin_state)" = absent ]'
check "and the kit's hooks and status line from Claude Code and Codex" \
  '! grep -qF "/.agents/" "$S" "$home/.codex/hooks.json"'
check "keeping the user's own hook, skill and settings" \
  'jq -e ".hooks.Stop[0].hooks[0].command == \"my-own-hook\" and .hooks.Notification[0].matcher == \"x\" and .effortLevel == \"medium\"" "$S" >/dev/null && [ -d "$home/.claude/skills/mine" ] && [ -L "$home/.claude/skills/linked-elsewhere" ] \
  && [ -L "$home/.claude/skills/through-the-kit" ]'
check "unloading and removing the kit's scheduled jobs, keeping one still loaded and the user's own" \
  '[ "$jobs" -gt 2 ] && [ "$(ls "$home/Library/LaunchAgents" | sort | tr "\n" " ")" = "$(printf "%s\n" "$mine" "$stuck" | sort | tr "\n" " ")" ] \
   && [ "$(grep -c "^bootout" "$home/launchctl.log")" = $((jobs - 1)) ] && echo "$out" | grep -q "is still loaded"'
backups=$(ls -d "$home"/.agents-uninstall-backups/*/ | head -1)
check "with the settings files, as they were before, backed up outside the kit" \
  'grep -qF "/.agents/hooks/" "${backups}claude-settings.json" && grep -qF "/.agents/hooks/" "${backups}codex-hooks.json"'
check "and printing no errors" '! echo "$out" | grep -qiE "unbound|error|No such file"'
: > "$home/stuck"
check "a second run removes the job that was still loaded, then finds nothing" \
  'HOME="$home" "$kit/uninstall.sh" --yes >/dev/null 2>&1 && HOME="$home" "$kit/uninstall.sh" --yes 2>&1 | grep -q "Nothing of the kit is wired in"'
for path in "${instruction_links[@]}"; do ln -sfn "$kit/AGENTS.md" "$path"; done
out=$(HOME="$home" "$kit/uninstall.sh" --yes 2>&1)
check "uninstall.sh removes instructions links an older kit made to its AGENTS.md, now missing" \
  '! [ -L "$home/.claude/CLAUDE.md" ] && ! [ -L "$home/.codex/AGENTS.md" ] && grep -qF "$home/.claude/CLAUDE.md (link to AGENTS.md)" <<<"$out" \
   && grep -qF "$home/.codex/AGENTS.md (link to AGENTS.md)" <<<"$out"'
HOME="$home" claude plugin marketplace add "$home/other-market" >/dev/null 2>&1
out=$(HOME="$home" "$kit/uninstall.sh" --yes 2>&1)
check "a marketplace named agents-kit that isn't the kit is left to its owner" \
  'same_dir "$(market_path)" "$home/other-market" && ! grep -q "kit plugin and the agents-kit marketplace" <<<"$out"'
HOME="$home" claude plugin marketplace remove agents-kit >/dev/null 2>&1
HOME="$home" "$kit/install.sh" --yes >/dev/null 2>&1
check "install.sh wires it all back in" '[ "$(kit_links)" = "$before" ] && [ "$(kit_plugin_state)" = true ]'
check "no block changed the shared bin folder" '[ "$(bin_state)" = "$bin_before" ]'
check "the real programs the test ran are untouched" \
  '[ "$(for path in "${real_programs[@]}"; do stat -Lf "%N %m %z" "$path"; done)" = "$real_before" ]'
exit $fail
