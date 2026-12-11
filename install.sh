#!/bin/bash
# Wire ~/.agents into every installed coding-agent harness. Safe to re-run.
#   ./install.sh                  install or repair
#   ./install.sh --doctor         report only, change nothing
#   ./install.sh --profile <dir>  add a profile (a private repo with repo overlays, skills, research, rules)
#   ./install.sh --yes            install missing requirements without asking
set -euo pipefail

KIT="$HOME/.agents"
DOCTOR=0; NEW_PROFILE=""; YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --doctor) DOCTOR=1 ;;
    --yes) YES=1 ;;
    --profile) NEW_PROFILE="$(cd "$2" && pwd)"; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
BACKUP="$KIT/backups/$(date +%Y%m%d-%H%M%S)"
ok()   { printf '  ok    %s\n' "$*"; }
fix()  { printf '  fix   %s\n' "$*"; }
warn() { printf '  warn  %s\n' "$*"; }
info() { printf '  info  %s\n' "$*"; }

backup() { [ -e "$1" ] && [ ! -L "$1" ] && { mkdir -p "$BACKUP"; cp -R "$1" "$BACKUP/"; } || true; }

# link <target> <link path>: make <link path> a symlink to <target>, backing up a real file first.
link() {
  local target=$1 path=$2
  if [ "$(readlink "$path" 2>/dev/null)" = "$target" ]; then ok "$path"; return; fi
  if [ $DOCTOR = 1 ]; then warn "$path should link to $target"; return; fi
  mkdir -p "$(dirname "$path")"
  # A folder keeps its full path under the backups: two harnesses can hold one with the same name.
  if [ -d "$path" ] && [ ! -L "$path" ]; then mkdir -p "$BACKUP$(dirname "$path")"; mv "$path" "$BACKUP$path"; else backup "$path"; rm -f "$path"; fi
  ln -s "$target" "$path"; fix "$path -> $target"
}

# hooks <settings.json> <event> <matcher> <script> <timeout>: one entry per script, other hooks untouched.
KIT_HOOKS=""  # file, event and command of each hook() call, for retire_hooks
hook() {
  local file=$1 event=$2 matcher=$3 script=$4 timeout=$5
  local cmd="python3 \$HOME/.agents/hooks/$script"
  KIT_HOOKS+="$file"$'\t'"$event"$'\t'"$cmd"$'\n'
  if jq -e --arg ev "$event" --arg c "$cmd" '.hooks[$ev] // [] | map(.hooks[]?.command) | index($c)' "$file" >/dev/null 2>&1; then
    ok "$(basename "$file") $event → $script"; return
  fi
  if [ $DOCTOR = 1 ]; then warn "$(basename "$file") is missing $event → $script"; return; fi
  backup "$file"
  local tmp; tmp=$(mktemp)
  jq --arg ev "$event" --arg m "$matcher" --arg c "$cmd" --argjson to "$timeout" \
    '.hooks[$ev] = ((.hooks[$ev] // []) + [{matcher: $m, hooks: [{type: "command", command: $c, timeout: $to}]}])' \
    "$file" > "$tmp" && mv "$tmp" "$file"
  fix "$(basename "$file") $event → $script"
}

# retire_hooks <settings.json>: remove the kit hooks, in the exact form hook() writes, that no hook() call made for this
# file registers under their event any more; a group or an event goes only when that empties it, other hooks untouched.
# Call it after the file's last hook(): a hook registered later would be removed and added back on every run.
# RETIRED holds what it removed.
RETIRED=""
retire_hooks() {
  local file=$1 kept retired
  RETIRED=""
  [ -e "$file" ] || return 0  # the doctor, before the file exists
  kept=$(printf '%s' "$KIT_HOOKS" | jq -Rs --arg f "$file" 'split("\n") | map(split("\t") | select(.[0] == $f) | .[1:])')
  local gone='def gone($ev): ((.command | strings) // "") as $c | ($c | test("\\Apython3 \\$HOME/\\.agents/hooks/[^/\\s]+\\z")) and ([$ev, $c] | IN($kept[]) | not);'
  retired=$(jq -r --argjson kept "$kept" "$gone"' .hooks // {} | to_entries[] | .key as $ev | .value[]?.hooks[]? | select(gone($ev))
    | "\($ev) → \(.command | sub(".*/"; ""))"' "$file") \
    || { warn "couldn't read the hooks in $file, so kit hooks it no longer registers weren't looked for"; return 0; }
  [ -n "$retired" ] || return 0
  if [ $DOCTOR = 1 ]; then
    while IFS= read -r entry; do warn "$(basename "$file") $entry: the kit no longer registers it; install.sh removes it"; done <<<"$retired"
    return
  fi
  backup "$file"
  local tmp; tmp=$(mktemp)
  if ! jq --argjson kept "$kept" "$gone"' .hooks |= with_entries(.key as $ev | if any(.value[]?.hooks[]?; gone($ev)) then
      .value |= map(if any(.hooks[]?; gone($ev)) then (.hooks |= map(select(gone($ev) | not))) | select(.hooks | length > 0) else . end)
      | select(.value | length > 0) else . end)' "$file" > "$tmp"; then
    rm -f "$tmp"; warn "couldn't remove the kit hooks it no longer registers from $file; it is left as it was"; return 0
  fi
  mv "$tmp" "$file"
  RETIRED=$retired
  while IFS= read -r entry; do fix "$(basename "$file") $entry removed: the kit no longer registers it"; done <<<"$retired"
}

# settings_file <path> <initial json>: create a harness settings file on a machine that has none yet.
settings_file() {
  [ -f "$1" ] && return
  if [ $DOCTOR = 1 ]; then warn "$1 does not exist yet"; return; fi
  mkdir -p "$(dirname "$1")"; echo "$2" > "$1"; fix "$1 created"
}

# usable_json <settings file> <the steps that need it>: whether the kit's steps can read it (an object, its hooks lists
# of entries per event, its statusLine an object). A file they can't is named and left as it is; a missing one is usable.
usable_json() {
  [ -e "$1" ] || return 0
  local why
  why=$(jq -r 'if type != "object" then "it is not a JSON object"
    elif (.hooks | . != null and (type != "object" or any(.[]; type != "array" or any(.[]; type != "object"
      or (.hooks | . != null and (type != "array" or any(.[]; type != "object"))))))) then "its hooks are not lists of entries per event"
    elif (.statusLine | . != null and type != "object") then "its statusLine is not an object"
    else "usable" end' "$1" 2>&1) || why="it is not valid JSON ($(tail -1 <<<"$why"))"
  [ "$why" = usable ] && return 0
  [ -n "$why" ] || why="it is empty"  # jq reads an empty file as no value at all
  warn "$1 can't be read as the kit expects: $why, so $2 were skipped; fix it and run install.sh again"
  return 1
}

# baseline <settings file> <kit baseline>: add the kit's recommended settings where a key is missing.
baseline() {
  local check=""; [ $DOCTOR = 1 ] && check=--check
  local out status=0 err; err=$(mktemp)
  out=$(python3 "$KIT/adapters/apply_baseline.py" "$1" "$2" $check 2>"$err") || status=$?
  # --check exits 1 when it lists missing keys; any other failure leaves the file as it was and the run going.
  if [ $status != 0 ] && { [ -z "$check" ] || [ -z "$out" ]; }; then
    warn "couldn't apply the kit's baseline settings to $1: $(tail -1 "$err")"; rm -f "$err"; return
  fi
  rm -f "$err"
  if [ -z "$out" ]; then ok "$(basename "$1") has the kit's baseline settings"; return; fi
  [ $DOCTOR = 1 ] || backup "$1"
  while read -r line; do if [ $DOCTOR = 1 ]; then warn "$(basename "$1") $line"; else fix "$(basename "$1") $line"; fi; done <<<"$out"
}

# A program's first launch after an install can take far longer: macOS checks the new binary, semgrep loads its runtime.
FIRST_LAUNCH_TIMEOUT=60
# bounded <program> [args...]: run it on no input for at most VERSION_TIMEOUT seconds, then exit 124. It waits for the
# program, not for its output to close: a child left holding the output would keep a reader waiting after the program
# itself exits. Then the whole process group goes. macOS has no timeout.
VERSION_TIMEOUT=10
bounded() {
  python3 - "$VERSION_TIMEOUT" "$@" <<'PY'
import os, signal, subprocess, sys
try:
    run = subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           start_new_session=True)
except OSError as error:
    print(f"{sys.argv[2]}: {error.strerror}", file=sys.stderr)
    sys.exit(127)
try:
    run.wait(timeout=float(sys.argv[1]))
    timed_out = False
except subprocess.TimeoutExpired:
    timed_out = True
try:
    os.killpg(run.pid, signal.SIGKILL)
except ProcessLookupError:  # nothing left behind
    pass
out, err = run.communicate()
if timed_out:
    sys.exit(124)
sys.stdout.buffer.write(out)
sys.stderr.buffer.write(err)
sys.exit(run.returncode if run.returncode >= 0 else 128 - run.returncode)
PY
}

skills() {  # link every kit skill into a harness skills dir, and drop its links to kit folders that hold none
  local dir=$1 s path target
  for s in "$KIT"/skills/*/; do
    s=${s%/}
    [ -f "$s/SKILL.md" ] && link "$s" "$dir/$(basename "$s")"
  done
  for path in "$dir"/*; do
    [ -L "$path" ] || continue
    target=$(readlink "$path")
    [ "$target" = "$KIT/skills/$(basename "$path")" ] || continue  # the shape link() makes; any other is the user's
    [ -f "$target/SKILL.md" ] && continue
    if [ $DOCTOR = 1 ]; then warn "$path links to $target, which holds no skill"
    else rm "$path"; fix "removed $path, which linked to $target (no skill there now)"; fi
  done
}

version=$(cat "$KIT/VERSION")
echo "agents-kit $version"
echo "Profiles"
# A profile is layered in by symlinks into the kit's git-ignored slots, so every path the hooks,
# skills and instructions.md use stays the same with or without it.
if [ -n "$NEW_PROFILE" ]; then
  current=$(readlink "$KIT/profiles/$(basename "$NEW_PROFILE")" 2>/dev/null || true)
  [ -n "$current" ] && [ "$current" != "$NEW_PROFILE" ] \
    && warn "profile $(basename "$NEW_PROFILE") was $current; $NEW_PROFILE replaces it (profiles are named by their directory)"
  link "$NEW_PROFILE" "$KIT/profiles/$(basename "$NEW_PROFILE")"
fi
# Two profiles with the same name for a skill, overlay or doc: the first, alphabetically, keeps it. Linking both
# would re-point the link on every run.
claimed=""
link_profile_entry() {  # <profile name> <entry> <kit path>
  local owner
  owner=$(lookup="$3" awk -F'\t' '$1 == ENVIRON["lookup"] { print $2; exit }' <<<"$claimed")
  if [ -n "$owner" ]; then warn "${3#"$KIT"/} is in profiles $owner and $1; using $owner's"; return; fi
  claimed+="$3	$1"$'\n'
  link "$2" "$3"
}
for profile in "$KIT"/profiles/*/; do
  [ -d "$profile" ] || continue
  profile=${profile%/}; name=$(basename "$profile")
  for entry in "$profile"/repos/*/ "$profile"/skills/*/; do
    [ -d "$entry" ] || continue
    entry=${entry%/}; slot=$(basename "$(dirname "$entry")")
    target="$KIT/$slot/$(basename "$entry")"
    if [ "$slot" = skills ] && [ -d "$target" ] && [ ! -L "$target" ] && [ ! -f "$target/SKILL.md" ]; then
      warn "skills/$(basename "$entry") in profile $name is blocked by $target, a leftover folder without SKILL.md; remove it"; continue
    fi
    if [ -e "$target" ] && [ ! -L "$target" ]; then warn "$slot/$(basename "$entry") in profile $name has the name of the kit's own; skipped"; continue; fi
    link_profile_entry "$name" "$entry" "$target"
  done
  for doc in "$profile"/research/*; do [ -e "$doc" ] && link_profile_entry "$name" "$doc" "$KIT/research/$(basename "$doc")"; done
done
[ -d "$KIT/profiles" ] || ok "no profiles (add one with --profile <dir>)"
# Until a profile names the user's own owners, design_files.py asks before Impeccable's files in every repository.
if compgen -G "$KIT/profiles/*/personal-repos.txt" >/dev/null; then ok "personal repositories listed (personal-repos.txt)"
else info "no profile has personal-repos.txt: every repository with a remote counts as shared, and Impeccable's PRODUCT.md, DESIGN.md and .impeccable/ wait for your say-so in all of them"; fi
# A profile's rules that don't load make guard_mcp.py block every MCP call but the browser's.
load_error=$(AGENTS_PROFILES_DIR="$KIT/profiles" python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import guard_mcp; print(guard_mcp.LOAD_ERROR or "")' "$KIT/hooks") || load_error="guard_mcp.py didn't import"
if [ -n "$load_error" ]; then warn "MCP write rules didn't load, so the MCP guard blocks every MCP call but the browser's: $load_error"; fi
# guard_mcp.py merges every profile's direct MCP servers into one table, so a later profile replaces earlier rules.
python3 - "$KIT" <<'PY' | while read -r line; do warn "$line"; done
import glob, json, os, sys
kit = sys.argv[1]
os.environ["AGENTS_PROFILES_DIR"] = os.devnull
sys.path.insert(0, os.path.join(kit, "hooks"))
import guard_mcp
owner = {server: "the kit" for server in guard_mcp.DIRECT_WRITE}
for path in sorted(glob.glob(os.path.join(kit, "profiles", "*", "mcp-writes.json"))):
    profile = os.path.basename(os.path.dirname(path))
    for server in json.load(open(path)).get("direct", {}):
        if server in owner:
            print(f"MCP server {server} has write rules in {owner[server]} and profile {profile}; {profile}'s replace them")
        owner[server] = f"profile {profile}"
PY

echo "External skills"
# Third-party skills are fetched from their source instead of being copied into the kit. A pinned one,
# <url>@<commit>#<folder>, is checked out in vendor/ at exactly that commit and only its folder is linked in.
pinned_skill() {  # <name> <url> <commit> <folder>
  local name=$1 url=$2 pin=$3 folder=$4 checkout="$KIT/vendor/$1" at="" kept="not installed"
  # Without its own .git, git -C would find the kit's repository and report the kit's HEAD.
  [ -e "$checkout/.git" ] && at=$(git -C "$checkout" rev-parse -q --verify HEAD) && kept="keeping ${at:0:12}"
  if [ $DOCTOR = 1 ]; then
    if [ -z "$at" ]; then warn "$name is missing (from $url)"; return; fi
    local changes; changes=$(git -C "$checkout" status --porcelain)
    [ "$at" = "$pin" ] || warn "$name is at ${at:0:12}, pinned to ${pin:0:12}"
    [ -z "$changes" ] || warn "$name has local changes in vendor/$name"
    [ "$at" != "$pin" ] || [ -n "$changes" ] || ok "$name at ${pin:0:12}"
  elif [ "$at" = "$pin" ]; then ok "$name at ${pin:0:12}"
  else
    # Nothing replaces the current checkout or link until the new commit is known to hold the skill.
    [ -e "$checkout/.git" ] || git init -q "$checkout"
    git -C "$checkout" config remote.origin.url "$url"
    if ! git -C "$checkout" fetch -q --depth 1 origin "$pin" 2>/dev/null; then
      warn "$name: cannot fetch ${pin:0:12} from $url; $kept"; return
    elif [ "$(git -C "$checkout" cat-file -t "$pin:$folder/SKILL.md" 2>/dev/null)" != blob ]; then
      warn "$name: $folder has no SKILL.md at ${pin:0:12}; $kept"; return
    elif ! git -C "$checkout" checkout -q --detach "$pin"; then
      warn "$name: cannot check out ${pin:0:12} in vendor/$name (local changes?); $kept"; return
    fi
    fix "$name checked out at ${pin:0:12} from $url"
  fi
  if [ ! -f "$checkout/$folder/SKILL.md" ]; then warn "$name: $folder has no SKILL.md at ${at:0:12}; not linked"; return; fi
  link "$checkout/$folder" "$KIT/skills/$name"
}
while read -r name source _; do
  case "$name" in ''|'#'*) continue ;; esac
  url=${source%@*} pin=${source##*@} folder=${pin#*#} pin=${pin%%#*}
  # A copied or moved kit keeps links to the old vendor/ path: those are still the kit's, not a profile's.
  if [ -L "$KIT/skills/$name" ] && [[ "$(readlink "$KIT/skills/$name")" != */vendor/"$name"/* ]]; then
    warn "$name is an external skill and a profile's; using the profile's"
  elif [[ "$source" == *@*#* ]]; then pinned_skill "$name" "$url" "$pin" "$folder"
  elif [ -d "$KIT/skills/$name" ]; then ok "$name"
  elif [ $DOCTOR = 1 ]; then warn "$name is missing (from $source)"
  else git clone -q --depth 1 "$source" "$KIT/skills/$name" && fix "$name cloned from $source"; fi
done < "$KIT/skills.external"
for s in "$KIT"/skills/*/; do  # skills() links only folders that hold a SKILL.md
  s=${s%/}; [ -f "$s/SKILL.md" ] && continue
  if [ -L "$s" ]; then warn "skills/$(basename "$s"), from a profile, has no SKILL.md: not linked"
  else warn "$s has no SKILL.md, left from a renamed or removed skill: not linked; remove the folder"; fi
done

echo "Kit repository"
# The pre-commit hook regenerates docs/framework.md, so the reference never lags the code.
if [ ! -e "$KIT/.git" ]; then warn "$KIT is not a git repository; the docs hook needs one"
elif [ "$(git -C "$KIT" config core.hooksPath)" = ".githooks" ]; then ok "git hooks (.githooks)"
elif [ $DOCTOR = 1 ]; then warn "git hooks not enabled (git -C $KIT config core.hooksPath .githooks)"
else git -C "$KIT" config core.hooksPath .githooks && fix "git hooks (.githooks)"; fi

echo "Requirements"
# deps.txt lists every program the kit runs, and profiles add theirs. Missing required and recommended
# programs are installed through Homebrew once the person running this agrees (or passed --yes); optional
# ones serve a single feature, so they are only reported.
installed() {
  case "$1" in
    chrome) [ -d "/Applications/Google Chrome.app" ] ;;
    # The skill's launcher fetches this engine on first use: only its cache counts, since an `impeccable` on PATH
    # may be a launcher that downloads when asked for --version.
    impeccable) [ -x "$HOME/.impeccable/bin/$(cat "$KIT/skills/impeccable/scripts/VERSION" 2>/dev/null)/impeccable" ] ;;
    *) command -v "$1" >/dev/null ;;
  esac
}
install_hint() { case "$1" in brew:*) echo "brew install ${1#brew:}" ;; npm:*) echo "npm install -g ${1#npm:}" ;; pipx:*) echo "pipx install ${1#pipx:}" ;; *) echo "$1" ;; esac; }
missing=()
older_than() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" != "$2" ]; }
while read -r tier spec how purpose; do
  program=${spec%%>=*}; minimum=${spec#"$program"}; minimum=${minimum#>=}
  if installed "$program"; then
    version="" said="" answered=0  # chrome is an app; an impeccable on PATH may be a launcher that downloads, and its cache is pinned
    # semgrep --version also asks semgrep.dev for a newer release: a network wait the time-out would count.
    [ "$program" = impeccable ] || said=$(SEMGREP_ENABLE_VERSION_CHECK=0 bounded "$program" --version 2>/dev/null) || answered=$?
    if [ $answered = 124 ]; then
      msg="$program didn't answer \`$program --version\` within ${VERSION_TIMEOUT}s, so its version is unknown"
      if [ "$tier" = optional ]; then info "$msg"; else warn "$msg"; fi
      continue
    fi
    version=$(grep -oE '[0-9]+(\.[0-9]+)+' <<<"$said" | head -1) || true
    if [ -z "$minimum" ] || [ -z "$version" ] || ! older_than "$version" "$minimum"; then ok "$program${version:+ $version}"; continue; fi
    msg="$program $version is older than $minimum, needed for $purpose: $(install_hint "$how")"
    if [ "$tier" = optional ]; then info "$msg"; else warn "$msg"; fi
    continue
  fi
  if [ "$tier" = optional ]; then info "$program not installed, needed for $purpose: $(install_hint "$how")"; continue; fi
  if [ $DOCTOR = 0 ] && [ "${how%%:*}" = brew ] && command -v brew >/dev/null; then
    missing+=("$program ${how#brew:} $tier $purpose"); continue
  fi
  warn "$program is missing ($tier), needed for $purpose: $(install_hint "$how")"
done < <(cat "$KIT/deps.txt" "$KIT"/profiles/*/deps.txt 2>/dev/null | grep -Ev '^[[:space:]]*(#|$)' | awk '
  # One line per program, in first-seen order, with the strictest tier any list gives it.
  { rank = $1 == "required" ? 3 : $1 == "recommended" ? 2 : 1; p = $2; sub(/>=.*/, "", p) }
  !(p in best) { order[++n] = p }
  rank > best[p] { best[p] = rank; line[p] = $0 }
  END { for (i = 1; i <= n; i++) print line[order[i]] }')
if [ ${#missing[@]} -gt 0 ]; then
  answer=n; asked=""
  if [ $YES = 1 ]; then answer=y
  elif [ -t 0 ]; then
    read -r -p "  Install with Homebrew: $(for m in "${missing[@]}"; do printf '%s ' "${m%% *}"; done)[Y/n] " answer
    answer=${answer:-y}
  else asked=" (run install.sh in a terminal to be asked, or with --yes)"; fi
  for entry in "${missing[@]}"; do
    read -r program formula tier purpose <<<"$entry"
    if [[ $answer == [Yy]* ]] && brew install --quiet "$formula" </dev/null >/dev/null 2>&1 && installed "$program"; then
      fix "$program installed (brew install $formula)"
      # A subshell: in POSIX mode (sh install.sh) a VERSION_TIMEOUT= prefix on a function call outlives the call.
      answered=0
      (VERSION_TIMEOUT=$FIRST_LAUNCH_TIMEOUT; SEMGREP_ENABLE_VERSION_CHECK=0 bounded "$program" --version >/dev/null 2>&1) || answered=$?
      if [ $answered = 124 ]; then warn "$program didn't answer \`$program --version\` within ${FIRST_LAUNCH_TIMEOUT}s of its first launch"; fi
      # agent-browser drives a Chrome for Testing it downloads itself; without one, every browser check fails.
      if [ "$program" = agent-browser ]; then
        if agent-browser install </dev/null >/dev/null 2>&1; then fix "agent-browser's Chrome installed (agent-browser install)"
        else warn "agent-browser has no browser yet: run agent-browser install"; fi
      fi
    else warn "$program is missing ($tier), needed for $purpose: brew install $formula$asked"; fi
  done
fi
for dir in tools/a11y tools/mermaid site; do
  if [ -d "$KIT/$dir/node_modules" ]; then ok "$dir dependencies"
  elif [ $DOCTOR = 1 ]; then warn "$dir dependencies missing (npm install in $dir)"
  elif (cd "$KIT/$dir" && npm install --no-audit --no-fund >/dev/null 2>&1); then fix "$dir dependencies installed"
  else warn "npm install failed in $dir"; fi
done

# gh ignores git's per-host proxies (http.<url>.proxy); bin/gh applies them, so it must come first in PATH.
# /usr/local/bin precedes Homebrew in every shell the harnesses start. It is root's, so the link needs sudo:
# asked for only when a person runs this in a terminal; an agent's run can't answer a password prompt.
if git config --global --get-regexp '^http\..+\.proxy$' >/dev/null 2>&1; then
  wrapper_cmd="sudo ln -sf $KIT/bin/gh /usr/local/bin/gh"
  if [ "$(readlink -f "$(command -v gh)")" = "$(readlink -f "$KIT/bin/gh")" ]; then ok "gh applies git's per-host proxies (bin/gh)"
  elif [ $DOCTOR = 1 ] || [ ! -t 0 ]; then warn "gh ignores git's per-host proxy, so gh hangs on that host. Run: $wrapper_cmd"
  else
    echo "  gh ignores git's per-host proxy; linking bin/gh ahead of it needs your password:"
    $wrapper_cmd && fix "gh applies git's per-host proxies (/usr/local/bin/gh -> bin/gh)" || warn "not linked; run: $wrapper_cmd"
  fi
fi

# kit_plugin: register ~/.agents as the agents-kit marketplace and install its kit plugin, the Claude Code mod.
# It loads in place from mods/kit, so a pull reaches it at the next session start or /reload-plugins.
# deps.txt's minimum for claude is the first version that runs mods.
KIT_PLUGIN_MIN_CLAUDE=$(awk '$2 ~ /^claude>=/ { sub(/^claude>=/, "", $2); print $2 }' "$KIT/deps.txt")
kit_plugin() {
  local version market plugin
  if ! command -v claude >/dev/null; then info "kit plugin: claude is not installed, so the /flow mod is not wired"; return; fi
  local said answered=0; said=$(bounded claude --version 2>/dev/null) || answered=$?
  if [ $answered = 124 ]; then warn "kit plugin: claude didn't answer \`claude --version\` within ${VERSION_TIMEOUT}s"; return; fi
  version=$(grep -oE '[0-9]+(\.[0-9]+)+' <<<"$said" | head -1) || true
  if [ -z "$version" ]; then warn "kit plugin: couldn't read the version of claude (claude --version)"; return; fi
  if older_than "$version" $KIT_PLUGIN_MIN_CLAUDE; then
    warn "kit plugin: Claude Code $version is older than $KIT_PLUGIN_MIN_CLAUDE, the first to run mods: update it"; return
  fi
  if ! market=$(claude plugin marketplace list --json 2>/dev/null | jq -er '[.[] | select(.name == "agents-kit") | .path // .source] | first // ""'); then
    warn "kit plugin: claude plugin marketplace list --json failed"; return
  fi
  if [ -z "$market" ]; then
    if [ $DOCTOR = 1 ]; then warn "kit plugin: the agents-kit marketplace ($KIT) is not registered"; return; fi
    claude plugin marketplace add "$KIT" >/dev/null 2>&1 || { warn "kit plugin: claude plugin marketplace add $KIT failed"; return; }
    fix "marketplace agents-kit -> $KIT"
  elif [ "$(cd "$market" 2>/dev/null && pwd -P)" != "$(cd "$KIT" && pwd -P)" ]; then
    warn "kit plugin: a marketplace named agents-kit already points at $market, not $KIT; left alone"; return
  else ok "marketplace agents-kit -> $KIT"; fi
  if ! plugin=$(claude plugin list --json 2>/dev/null | jq -er '[.[] | select(.id == "kit@agents-kit" and .scope == "user") | .enabled | tostring] | first // ""'); then
    warn "kit plugin: claude plugin list --json failed"; return
  fi
  # Installing enables the plugin, so a false the user set before any install is honoured here.
  [ -z "$plugin" ] && [ "$(jq -r '.enabledPlugins["kit@agents-kit"]' "$HOME/.claude/settings.json" 2>/dev/null)" = false ] && plugin=false
  case $plugin in
    true) ok "kit plugin (the /flow mod)" ;;
    false) info "kit plugin is disabled, as you left it; claude plugin enable kit@agents-kit turns it on" ;;
    *)
      if [ $DOCTOR = 1 ]; then warn "kit plugin (the /flow mod) is not installed"
      elif claude plugin install kit@agents-kit >/dev/null 2>&1; then fix "kit plugin installed (the /flow mod)"
      else warn "kit plugin: claude plugin install kit@agents-kit failed"; fi ;;
  esac
}

# status_line_runner <settings.json>: who runs its status line: kit, kit-wrapper, other or none. Tools that add their
# own line may point statusLine at a wrapper script that runs ours; that keeps our line, so it counts as the kit's.
status_line_runner() {
  local line="$KIT/adapters/claude/statusline.sh" current
  [ -f "$1" ] || { echo none; return; }
  current=$(jq -r '.statusLine.command // ""' "$1" 2>/dev/null) || { echo unreadable; return; }
  if [ -z "$current" ]; then echo none
  elif [ "$current" = "$line" ]; then echo kit
  elif grep -qF "$line" "$current" 2>/dev/null; then echo kit-wrapper
  else echo other; fi
}

if command -v claude >/dev/null || [ -d "$HOME/.claude" ]; then
  echo "Claude Code"
  link "$KIT/instructions.md" "$HOME/.claude/CLAUDE.md"
  skills "$HOME/.claude/skills"
  S="$HOME/.claude/settings.json"; settings_file "$S" '{}'
  if usable_json "$S" "the baseline settings, the kit's hooks, the status line and the kit plugin"; then
    baseline "$S" "$KIT/adapters/claude/settings.baseline.json"
    hook "$S" PreToolUse  "Bash" guard_bash.py 10
    hook "$S" PreToolUse  "mcp__.*" guard_mcp.py 10
    hook "$S" PreToolUse  "Edit|Write|MultiEdit|NotebookEdit" guard_files.py 10
    hook "$S" UserPromptSubmit "" prompt_approvals.py 10
    hook "$S" PostToolUse "Edit|Write|MultiEdit|NotebookEdit" post_edit.py 30
    hook "$S" PostToolUse "mcp__.*" guard_mcp.py 10
    hook "$S" Stop        "" stop_checks.py 660
    hook "$S" SessionStart "" prune_daily.py 10
    retire_hooks "$S"
    line="$KIT/adapters/claude/statusline.sh"
    if [[ $(status_line_runner "$S") = kit* ]]; then ok "status line"
    elif [ $DOCTOR = 1 ]; then warn "status line neither is nor wraps $line"
    else backup "$S"; tmp=$(mktemp); jq --arg c "$line" '.statusLine = {type: "command", command: $c}' "$S" > "$tmp" && mv "$tmp" "$S"; fix "status line"; fi
    kit_plugin
  fi
fi

# Codex runs only as a role, main or support (bin/support-run), so it is checked only while a role names it. Any scope
# counts: install.sh usually runs outside the repo a role is set for.
roles_read=$(python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import phase_switches
found, unreadable = phase_switches.roles_naming("codex")
if found: print("use:codex is used as " + ", ".join(f"{role} ({scope})" for role, scope in found))
for why in unreadable: print("unreadable:" + why)' "$KIT/hooks" 2>&1) \
  || roles_read="unreadable:Couldn't read the roles: python3 exited $?${roles_read:+ ($(tail -1 <<<"$roles_read"))}"
roles_unread=$(sed -n 's/^unreadable://p' <<<"$roles_read")
codex_use=$(sed -n 's/^use://p' <<<"$roles_read")
if [ -n "$roles_unread" ]; then
  codex_use="${codex_use:+$codex_use, and }the roles couldn't be read to tell whether codex is used${codex_use:+ elsewhere}"
fi
if command -v codex >/dev/null || [ -d "$HOME/.codex" ] || [ -n "$codex_use" ]; then
  echo "Codex"
  while IFS= read -r line; do [ -z "$line" ] || warn "$line, so Codex is checked as if a role used it"; done <<<"$roles_unread"
fi
if ! command -v codex >/dev/null && [ ! -d "$HOME/.codex" ]; then
  [ -z "$codex_use" ] || warn "codex isn't installed (no codex on PATH and no ~/.codex): $codex_use (\`phase roles\`). Install Codex or change the role."
else
  if [ -z "$codex_use" ]; then info "codex is neither the main nor the support role in any scope: not checked"
  else
    answered=0; codex_out=$(bounded codex --version 2>&1) || answered=$?
    if [ $answered = 0 ]; then ok "codex runs ($codex_out)"
    elif [ $answered = 124 ]; then
      warn "codex didn't answer \`codex --version\` within ${VERSION_TIMEOUT}s: $codex_use (\`phase roles\`). Reinstall Codex or relink it."
    else
      if ! command -v codex >/dev/null; then
        codex_out="not found on PATH"
        IFS=: read -ra path_dirs <<<"$PATH"
        for dir in "${path_dirs[@]}"; do
          [ -L "$dir/codex" ] && [ ! -e "$dir/codex" ] && { codex_out+="; $dir/codex links to $(readlink "$dir/codex"), which no longer exists"; break; }
        done
      fi
      warn "codex does not run ($(head -1 <<<"$codex_out")): $codex_use (\`phase roles\`). Reinstall Codex or relink it."
    fi
  fi
  link "$KIT/instructions.md" "$HOME/.codex/AGENTS.md"
  skills "$HOME/.codex/skills"
  H="$HOME/.codex/hooks.json"; settings_file "$H" '{"hooks":{}}'
  baseline "$HOME/.codex/config.toml" "$KIT/adapters/codex/config.baseline.toml"
  if usable_json "$H" "the kit's hooks and the check that Codex trusts them"; then
    hook "$H" PreToolUse  "Bash|shell|exec_command|local_shell" guard_bash.py 10
    hook "$H" PreToolUse  "mcp__.*" guard_mcp.py 10
    hook "$H" PreToolUse  "apply_patch|Edit|Write" guard_files.py 10
    hook "$H" UserPromptSubmit "" prompt_approvals.py 10
    hook "$H" PostToolUse "apply_patch|Edit|Write" post_edit.py 30
    hook "$H" PostToolUse "mcp__.*" guard_mcp.py 10
    hook "$H" Stop        "" stop_checks.py 660
    hook "$H" SessionStart "" prune_daily.py 10
    retire_hooks "$H"
    # Trust is keyed by each hook's position, which a removal shifts, and the check below only sees that a key exists.
    # Said even with no codex role: only this run knows the positions shifted, and the trust check can't see it later.
    if [ -n "$RETIRED" ]; then
      [ -n "$codex_use" ] && warn "codex trusts hooks by position, so the ones after those removed are skipped until you open Codex and approve them again: $codex_use" \
        || info "codex trusts hooks by position: before a role uses Codex, open it and approve its hooks again, as the ones after those removed are skipped"
    fi
    # Codex silently skips hooks the user hasn't trusted; trust lives in config.toml [hooks.state].
    [ -z "$codex_use" ] || jq -r '.hooks // {} | to_entries[] | .key as $e | .value | to_entries[] | .key as $i | .value.hooks // [] | to_entries[]
      | "\($e)\t\($i)\t\(.key)\t\(.value.command)"' "$H" 2>/dev/null | while IFS=$'\t' read -r ev i j cmd; do
      snake=$(sed -E 's/([a-z])([A-Z])/\1_\2/g' <<<"$ev" | tr '[:upper:]' '[:lower:]')
      grep -qF "hooks.json:$snake:$i:$j\"]" "$HOME/.codex/config.toml" 2>/dev/null \
        || warn "codex hook not trusted yet (skipped silently): $ev → ${cmd##*/}. Open Codex and approve it: $codex_use."
    done
  fi
  if [ -n "$codex_use" ]; then
    grep -q '^hooks = false' "$HOME/.codex/config.toml" 2>/dev/null \
      && warn "hooks are disabled in ~/.codex/config.toml ([features] hooks = false): $codex_use" || ok "codex hooks feature enabled"
  fi
  for profile in deep light; do link "$KIT/adapters/codex/$profile.config.toml" "$HOME/.codex/$profile.config.toml"; done
  # A symlinked codex binary looks for its code-mode host next to the symlink, not the real binary.
  real=$(readlink "$(command -v codex)" 2>/dev/null || true)
  if [ -n "$real" ] && [ -x "$(dirname "$real")/codex-code-mode-host" ]; then
    link "$(dirname "$real")/codex-code-mode-host" "$(dirname "$(command -v codex)")/codex-code-mode-host"
  fi
fi

# Xirp and Orca start Claude Code and Codex sessions with hooks of their own, and Xirp's wrapper may hold the status
# line slot. Read from files only: neither app's daemon is asked. Silent when neither app nor its hooks are there.
APPLICATIONS=${AGENTS_APPLICATIONS_DIR:-/Applications}
# hooks_in <settings file> <part of a hook command>: the events with a hook running it, sorted; "unreadable" when jq
# can't read the file, whose own section already named it.
hooks_in() {
  [ -f "$1" ] || return 0
  jq -r --arg part "$2" '[.hooks // {} | to_entries[] | select(any(.value[]?.hooks[]?; .command // "" | contains($part)))
    | .key] | sort | join(", ")' "$1" 2>/dev/null || echo unreadable
}
app_installed() { [ -d "$APPLICATIONS/$1.app" ] || [ -d "$HOME/Applications/$1.app" ]; }
# harness <app> <hooks found, as "<file> <events>" lines>: one line on the app and where its hooks are. A file that
# can't be read is named as such: it says nothing about whether the app's hooks are there.
harness() {
  local app=$1 where="" unread="" file events
  while read -r file events; do
    case $events in
      "") ;;
      unreadable) unread+="${unread:+ and }$file" ;;
      *) where+="${where:+ and }$file ($events)" ;;
    esac
  done <<<"$2"
  [ -n "$unread" ] && unread="; $unread can't be read"
  if app_installed "$app"; then info "$app: app installed; ${where:+hooks in }${where:-no hooks}$unread"
  elif [ -n "$where" ]; then warn "$app isn't installed, yet its hooks are in $where: remove them if $app is gone for good$unread"
  else info "$app: app not installed; no hooks$unread"; fi
}
xirp_claude=$(hooks_in "$HOME/.claude/settings.json" xirp-external/hook-scripts/)
xirp_codex=$(hooks_in "$HOME/.codex/hooks.json" xirp-external/hook-scripts/)
orca_claude=$(hooks_in "$HOME/.claude/settings.json" agent-hooks/claude-hook.sh)
orca_codex=$(hooks_in "$HOME/.codex/hooks.json" agent-hooks/codex-hook.sh)
found() { [ -n "$1" ] && [ "$1" != unreadable ]; }
if app_installed Xirp || app_installed Orca \
   || found "$xirp_claude" || found "$xirp_codex" || found "$orca_claude" || found "$orca_codex"; then
  echo "Harnesses"
  harness Xirp "~/.claude/settings.json $xirp_claude
~/.codex/hooks.json $xirp_codex"
  harness Orca "~/.claude/settings.json $orca_claude
~/.codex/hooks.json $orca_codex"
  runner_command=$(jq -r '.statusLine.command // ""' "$HOME/.claude/settings.json" 2>/dev/null) || true
  case $(status_line_runner "$HOME/.claude/settings.json") in
    kit) info "status line: run by the kit" ;;
    kit-wrapper) info "status line: run by a wrapper that runs the kit's, $runner_command" ;;
    other) info "status line: run by something else, $runner_command" ;;
    none) info "status line: none" ;;
    unreadable) info "status line: ~/.claude/settings.json can't be read" ;;
  esac
  if app_installed Orca && [[ ", $xirp_claude, $xirp_codex," = *", PermissionRequest,"* ]]; then
    info "Xirp's PermissionRequest hook also runs in Orca's sessions: a permission prompt there can wait up to 30 s for Xirp"
  fi
fi

# The kit no longer supports Pi. Links an older install made go, or Pi would load an extension that is gone.
for path in "$HOME/.pi/agent/AGENTS.md" "$HOME/.pi/agent/extensions/agents-kit.ts"; do
  case "$(readlink "$path" 2>/dev/null)" in
    */../*) ;;  # leaves the kit: the user's
    "$KIT"/*)
      if [ $DOCTOR = 1 ]; then warn "$path is left from the kit's Pi support: install.sh removes it"
      elif rm "$path" 2>/dev/null; then fix "removed $path (the kit no longer supports Pi)"
      else warn "couldn't remove $path, a link to the kit left from its Pi support"; fi ;;
  esac
done

echo "Scheduled jobs"
# launchd needs real files with absolute paths, so the kit keeps templates and renders them here.
nodebin=$(dirname "$(command -v node 2>/dev/null || echo /usr/local/bin/node)")
# Job labels are per user, not per HOME: a test install must not replace the real jobs.
[ -n "${AGENTS_SKIP_LAUNCHD:-}" ] && ok "skipped (AGENTS_SKIP_LAUNCHD is set)"
render() {
  sed -e "s#__HOME__#$HOME#g" -e "s#__NODEBIN__#$1#g" -e "s#__LABEL__#$label#g" -e "s#__PROFILE__#$profile_dir#g" "$tpl"
}
# A profile's launchd/*.plist load the same way, with __PROFILE__ for its directory. As with skills, a job name
# stays with the kit, then with the first profile alphabetically.
templates=("$KIT"/launchd/*.plist); profile_dirs=(); job_owners=""
for tpl in "${templates[@]}"; do profile_dirs+=(""); done
for profile in "$KIT"/profiles/*/; do
  [ -n "${AGENTS_SKIP_LAUNCHD:-}" ] && break
  for tpl in "$profile"launchd/*.plist; do
    [ -e "$tpl" ] || continue
    job=$(basename "$tpl"); name=$(basename "$profile")
    case "${tpl#"$KIT"/}" in *[[:space:]\&\#\\\<\>]*) warn "launchd/$job in profile $name skipped: its path has a space or a character a plist can't hold as is"; continue ;; esac
    owner=$(lookup="$job" awk -F'\t' '$1 == ENVIRON["lookup"] { print $2; exit }' <<<"$job_owners")
    if [ -e "$KIT/launchd/$job" ]; then warn "launchd/$job in profile $name has the name of the kit's own; skipped"; continue; fi
    if [ -n "$owner" ]; then warn "launchd/$job is in profiles $owner and $name; using $owner's"; continue; fi
    job_owners+="$job	$name"$'\n'
    templates+=("$tpl"); profile_dirs+=("${profile%/}")
  done
done
for i in "${!templates[@]}"; do
  [ -n "${AGENTS_SKIP_LAUNCHD:-}" ] && break
  tpl=${templates[$i]} profile_dir=${profile_dirs[$i]}
  label="com.$(id -un).$(basename "$tpl" .plist)"; dest="$HOME/Library/LaunchAgents/$label.plist"
  if [ $DOCTOR = 1 ]; then
    # A job is fine while the node it names is installed, even when the shell runs another nvm version.
    node_line=$(render __NODEBIN__ | grep -F -m1 __NODEBIN__ || true)
    if [ -z "$node_line" ]; then  # a profile job that runs no node
      if [ "$(render "$nodebin")" = "$(cat "$dest" 2>/dev/null)" ] && launchctl list "$label" >/dev/null 2>&1; then ok "$label"
      else warn "$label is not installed or out of date"; fi
      continue
    fi
    before_node=${node_line%%__NODEBIN__*} after_node=${node_line#*__NODEBIN__}
    job_node=$(grep -F -- "$before_node" "$dest" 2>/dev/null | head -1 || true); job_node=${job_node#"$before_node"}; job_node=${job_node%"$after_node"}
    if [ -n "$job_node" ] && [ -x "$job_node/node" ] && [ "$(render "$job_node")" = "$(cat "$dest")" ] \
      && launchctl list "$label" >/dev/null 2>&1; then ok "$label (node from $job_node)"; continue; fi
    warn "$label is not installed or out of date"; continue
  fi
  rendered=$(render "$nodebin")
  if [ "$rendered" = "$(cat "$dest" 2>/dev/null)" ] && launchctl list "$label" >/dev/null 2>&1; then ok "$label"; continue; fi
  # A job installed afresh (or again after an uninstall) counts from its install time, not from a start recorded before.
  [ -e "$dest" ] || rm -f "$KIT/monitors/state/$(basename "$tpl" .plist).started"
  mkdir -p "$KIT/monitors/state" "$(dirname "$dest")"; backup "$dest"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  echo "$rendered" > "$dest"
  launchctl bootstrap "gui/$(id -u)" "$dest" && fix "$label loaded"
done

[ -d "$BACKUP" ] && echo "Backups of replaced files: $BACKUP"
echo "Done."
