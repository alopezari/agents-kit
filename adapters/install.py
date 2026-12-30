#!/usr/bin/env python3
"""What install.sh and uninstall.sh run: links, hooks, settings, third-party skills and the programs the kit uses.

Changes only what is the kit's: links into ~/.agents, hooks whose command runs a script of ~/.agents/hooks, and
Antigravity's `agents-kit` hooks. A file it edits or replaces is copied to ~/.agents-backups first.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
KIT = os.path.join(HOME, ".agents")
BACKUP = os.path.join(HOME, ".agents-backups", time.strftime("%Y%m%d-%H%M%S"))
STATUS_LINE = f"{KIT}/adapters/claude/statusline.sh"
KIT_HOOK = re.compile(r"python3 \$HOME/\.agents/hooks/[^/\s]+")

EDITS = {"claude": "Edit|Write|MultiEdit|NotebookEdit", "codex": "apply_patch|Edit|Write"}
SHELLS = {"claude": "Bash", "codex": "Bash|shell|exec_command|local_shell"}


def hooks_for(harness):
    """(event, matcher, script, timeout in seconds)"""
    return [("PreToolUse", SHELLS[harness], "guard_bash.py", 10),
            ("PreToolUse", "mcp__.*", "guard_mcp.py", 10),
            ("PreToolUse", EDITS[harness], "guard_files.py", 10),
            ("UserPromptSubmit", "", "prompt_approvals.py", 10),
            ("PostToolUse", EDITS[harness], "post_edit.py", 30),
            ("PostToolUse", "mcp__.*", "guard_mcp.py", 10),
            ("Stop", "", "stop_checks.py", 660),
            ("SessionStart", "", "prune_daily.py", 10)]


def antigravity_hooks():
    handler = {"type": "command", "command": "python3 $HOME/.agents/adapters/antigravity/hook.py", "timeout": 40}
    edits = "write_file|edit_file|call_mcp_tool"
    return {"SessionStart": [handler], "PreInvocation": [handler],
            "PreToolUse": [{"matcher": f"run_command|manage_task|run_workflow|{edits}", "hooks": [handler]}],
            "PostToolUse": [{"matcher": edits, "hooks": [handler]}],
            "Stop": [{**handler, "timeout": 680}]}


# program, Homebrew formula (None: installed some other way), what needs it
PROGRAMS = [("git", "git", "everything"), ("gh", "gh", "pull requests"), ("jq", "jq", "the status line"),
            ("gitleaks", "gitleaks", "the secrets check at the end of a turn"),
            ("agent-browser", "agent-browser", "checks in a browser"), ("ffmpeg", "ffmpeg", "videos of browser checks"),
            ("vhs", "vhs", "videos of command-line checks"),
            ("agy", None, "second opinions from Antigravity (https://antigravity.google)")]

# Left by older versions of the kit.
OLD_LINKS = [".codex/deep.config.toml", ".codex/light.config.toml", ".pi/agent/AGENTS.md", ".pi/agent/extensions/agents-kit.ts"]
OLD_JOBS = ["agents-health", "agents-review-mining", "agents-trends"]

doctor = "--doctor" in sys.argv


def say(label, text):
    print(f"  {label:<5} {text.replace(HOME + '/', '~/')}")


def ok(text):
    say("ok", text)


def fixed(text):
    say("fix", text)


def warn(text):
    say("warn", text)


def run(*command, **options):
    """The finished process, or None when it can't start or takes over a minute."""
    try:
        return subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL, **{"timeout": 60, **options})
    except (OSError, subprocess.TimeoutExpired):
        return None


def back_up(path, move=False):
    """Keep `path` as it was before this run's first change to it."""
    copy = BACKUP + path
    if os.path.lexists(copy):
        return
    os.makedirs(os.path.dirname(copy), exist_ok=True)
    shutil.move(path, copy) if move else shutil.copy2(path, copy)


def is_kit_link(path):
    return os.path.islink(path) and os.readlink(path).startswith(KIT + "/")


def link(target, path):
    if os.path.islink(path) and os.readlink(path) == target:
        return ok(path)
    if doctor:
        return warn(f"{path} should link to {target}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.islink(path):
        os.remove(path)
    elif os.path.lexists(path):
        back_up(path, move=True)
    os.symlink(target, path)
    fixed(f"{path} -> {target}")


def unlink(path, why):
    if not is_kit_link(path):
        return
    if doctor:
        return warn(f"{path}: {why}")
    os.remove(path)
    fixed(f"removed {path}: {why}")


def link_skills(folder):
    for skill in sorted(glob.glob(f"{KIT}/skills/*/SKILL.md")):
        skill = os.path.dirname(skill)
        link(skill, os.path.join(folder, os.path.basename(skill)))
    for path in glob.glob(f"{folder}/*"):  # glob lists a broken link too
        if not os.path.isfile(f"{path}/SKILL.md"):  # a removed skill's folder stays when it holds an untracked file
            unlink(path, "that skill is gone")


# --- settings files ---------------------------------------------------------------------------

def read_settings(path):
    """The settings, {} for a missing file, None (said) when the kit can't work with what's there."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            settings = json.load(fh)
        for groups in settings.get("hooks", {}).values():
            for group in groups:
                for hook in group.get("hooks", []):
                    (hook.get("command") or "").strip
        (settings.get("enabledPlugins") or {}).keys
        ((settings.get("statusLine") or {}).get("command") or "").strip
        return settings
    except (OSError, ValueError, AttributeError, TypeError) as error:
        warn(f"{path} can't be read ({error}), so its hooks and settings were left alone: fix it and run this again")
        return None


def save_settings(path, settings, changes):
    """Write the settings when something changed, and say what."""
    if not changes:
        return ok(f"{path}: hooks and settings")
    if doctor:
        return [warn(f"{path}: {change}") for change in changes]
    if os.path.exists(path):
        back_up(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fresh = f"{os.path.realpath(path)}.new"  # written whole, then moved: a crash never leaves half a settings file
    with open(fresh, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    if os.path.exists(path):
        shutil.copymode(path, fresh)
    os.replace(fresh, os.path.realpath(path))
    for change in changes:
        fixed(f"{path}: {change}")


def set_hooks(settings, wanted):
    """Register the wanted kit hooks and drop any other of the kit's, in place. Everyone else's hooks stay where they are."""
    changes, present = [], set()
    commands = {(event, f"python3 $HOME/.agents/hooks/{script}"): (matcher, timeout) for event, matcher, script, timeout in wanted}
    hooks = settings.setdefault("hooks", {})
    for event, groups in list(hooks.items()):
        for group in groups:
            kept = []
            for hook in group.get("hooks", []):
                key = (event, hook.get("command") or "")
                if KIT_HOOK.fullmatch(key[1]) and (key not in commands or key in present):
                    changes.append(f"removed {event} → {key[1].rpartition('/')[2]}")
                    continue
                present.add(key)
                kept.append(hook)
            if group.get("hooks"):
                group["hooks"] = kept
        hooks[event] = [group for group in groups if group.get("hooks") != []]
        if not hooks[event]:
            del hooks[event]
    for (event, command), (matcher, timeout) in commands.items():
        if (event, command) not in present:
            hooks.setdefault(event, []).append(
                {"matcher": matcher, "hooks": [{"type": "command", "command": command, "timeout": timeout}]})
            changes.append(f"added {event} → {command.rpartition('/')[2]}")
    if not hooks:
        del settings["hooks"]
    return changes


def runs_status_line(command):
    """Whether the status line is the kit's, or a script of another tool that runs the kit's."""
    if STATUS_LINE in command:
        return True
    try:
        with open(command, encoding="utf-8", errors="replace") as fh:
            return STATUS_LINE in fh.read()
    except (OSError, ValueError):
        return False


# --- each agent -------------------------------------------------------------------------------

def claude():
    print("Claude Code")
    folder = f"{HOME}/.claude"
    link(f"{KIT}/instructions.md", f"{folder}/CLAUDE.md")
    link_skills(f"{folder}/skills")
    path = f"{folder}/settings.json"
    settings = read_settings(path)
    if settings is None:
        return
    changes = set_hooks(settings, hooks_for("claude"))
    with open(f"{KIT}/adapters/claude/settings.baseline.json", encoding="utf-8") as fh:
        for key, value in json.load(fh).items():
            if key not in settings:  # one the user set, to whatever value, stays
                settings[key] = value
                changes.append(f"{key} = {json.dumps(value)}")
    if not runs_status_line((settings.get("statusLine") or {}).get("command") or ""):
        settings["statusLine"] = {"type": "command", "command": STATUS_LINE}
        changes.append("status line")
    save_settings(path, settings, changes)


def codex():
    print("Codex")
    folder = f"{HOME}/.codex"
    link(f"{KIT}/instructions.md", f"{folder}/AGENTS.md")
    link_skills(f"{folder}/skills")
    path = f"{folder}/hooks.json"
    settings = read_settings(path)
    if settings is None:
        return
    changes = set_hooks(settings, hooks_for("codex"))
    save_settings(path, settings, changes)
    if not shutil.which("codex"):
        return
    # Codex skips the hooks nobody approved without a word. It keys the approval by the hook's position, which moves
    # when a hook before it goes.
    try:
        with open(f"{folder}/config.toml", encoding="utf-8") as fh:
            config = fh.read()
    except OSError:
        config = ""
    if re.search(r"^hooks\s*=\s*false", config, re.M):
        warn(f"hooks are turned off in {folder}/config.toml, so no guard runs in Codex")
    for event, groups in settings.get("hooks", {}).items():
        event = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", event).lower()
        if changes or any(KIT_HOOK.fullmatch(hook.get("command") or "") and f'hooks.json:{event}:{i}:{j}"]' not in config
               for i, group in enumerate(groups) for j, hook in enumerate(group.get("hooks", []))):
            return warn("Codex skips the kit's hooks until you approve them: open Codex and do it")


def antigravity():
    print("Antigravity")
    folder = f"{HOME}/.gemini/config"
    link(f"{KIT}/instructions.md", f"{folder}/AGENTS.md")
    link_skills(f"{folder}/skills")
    path = f"{folder}/hooks.json"
    settings = read_settings(path)
    if settings is None:
        return
    changes = [] if settings.get("agents-kit") == antigravity_hooks() else ["the kit's hooks"]
    settings["agents-kit"] = antigravity_hooks()
    save_settings(path, settings, changes)


# program, the folder it leaves in HOME, what sets it up
HARNESSES = [("claude", ".claude", claude), ("codex", ".codex", codex), ("agy", ".gemini/config", antigravity)]


# --- everything else --------------------------------------------------------------------------

def external_skill(name, source):
    """A skill kept in its own repository: a plain git URL, or <url>@<commit>#<folder> for one pinned to a commit."""
    pinned = re.fullmatch(r"(.+)@([0-9a-f]{40})#(.+)", source)
    folder = f"{KIT}/skills/{name}"
    if not pinned:
        if os.path.isdir(folder):
            return ok(name)
        if doctor:
            return warn(f"{name} is missing (from {source})")
        done = run("git", "clone", "-q", "--depth", "1", source, folder, timeout=300)
        return fixed(f"{name} cloned from {source}") if done and done.returncode == 0 else warn(f"couldn't clone {source}")
    url, commit, inside = pinned.groups()
    checkout = f"{KIT}/vendor/{name}"

    def git(*args):
        done = run("git", "-C", checkout, *args, timeout=300)
        return done.stdout.strip() if done and done.returncode == 0 else None

    at = git("rev-parse", "HEAD") if os.path.exists(f"{checkout}/.git") else None  # else git would answer for the kit
    if at == commit:
        ok(f"{name} at {commit[:12]}")
    elif doctor:
        return warn(f"{name} is {f'at {at[:12]}' if at else 'missing'}, pinned to {commit[:12]}")
    else:
        os.makedirs(checkout, exist_ok=True)
        if git("init", "-q") is None or git("fetch", "-q", "--depth", "1", url, commit) is None \
                or git("cat-file", "-e", f"{commit}:{inside}/SKILL.md") is None or git("checkout", "-q", "--detach", commit) is None:
            return warn(f"couldn't get {name} at {commit[:12]} from {url}, so it was left as it was")
        fixed(f"{name} checked out at {commit[:12]}")
    link(f"{checkout}/{inside}", folder)


def external_skills():
    print("Third-party skills")
    with open(f"{KIT}/skills.external", encoding="utf-8") as fh:
        for line in fh:
            if line.strip() and not line.startswith("#"):
                external_skill(*line.split()[:2])


def programs():
    print("Programs")
    missing = []
    for program, formula, purpose in PROGRAMS:
        if shutil.which(program):
            ok(program)
        else:
            warn(f"{program} is missing, needed for {purpose}")
            missing += [(program, formula)] if formula else []
    if doctor or not missing or not shutil.which("brew"):
        return
    if "--yes" not in sys.argv:
        if not sys.stdin.isatty():
            return
        if input(f"  Install {', '.join(program for program, _ in missing)} with Homebrew? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            return
    for program, formula in missing:
        done = run("brew", "install", "--quiet", formula, timeout=1800)
        if not done or done.returncode:
            warn(f"couldn't install {program}: run `brew install {formula}`")
            continue
        fixed(f"{program} installed")
        if program == "agent-browser":  # it drives a Chrome of its own
            done = run("agent-browser", "install", timeout=1800)
            if not done or done.returncode:
                warn("agent-browser has no browser yet: run `agent-browser install`")


def review_requests():
    """Reviewing what others ask the user to review is the user's to turn on: only say how it's doing."""
    print("Review requests")
    done = run(f"{KIT}/bin/review-requests", "status")
    first, *reviews = (done.stdout if done else "").splitlines() or ["`~/.agents/bin/review-requests status` said nothing"]
    (ok if done and done.returncode == 0 else warn)(first)
    for line in reviews:
        print(f"      {line}")


def older_versions():
    """Take away what an older version of the kit set up and this one doesn't have."""
    for path in OLD_LINKS:
        unlink(f"{HOME}/{path}", "the kit no longer has it")
    git_hooks = run("git", "-C", KIT, "config", "core.hooksPath")
    if git_hooks and git_hooks.stdout.strip() == ".githooks":
        if doctor:
            warn("the kit's repository points at git hooks it no longer has")
        else:
            run("git", "-C", KIT, "config", "--unset", "core.hooksPath")
            fixed("the kit's repository no longer points at its old git hooks")
    settings = read_settings(f"{HOME}/.claude/settings.json") or {}
    if "kit@agents-kit" in (settings.get("enabledPlugins") or {}):
        if doctor:
            warn("the kit's old Claude Code plugin is still installed")
        else:
            done = run("claude", "plugin", "marketplace", "remove", "agents-kit")
            if done and done.returncode == 0:
                fixed("removed the kit's old Claude Code plugin")
            else:
                warn("couldn't remove the kit's old plugin: run `claude plugin marketplace remove agents-kit`")
    for path in sorted(path for job in OLD_JOBS for path in glob.glob(f"{HOME}/Library/LaunchAgents/com.*.{job}.plist")):
        label = os.path.basename(path).removesuffix(".plist")
        if f"{KIT}/" not in open(path, errors="replace").read():  # another program's job, or one the user replaced
            continue
        if doctor:
            warn(f"the old scheduled job {label} is still there")
        else:
            run("launchctl", "bootout", f"gui/{os.getuid()}/{label}")  # fails when it isn't loaded
            loaded = run("launchctl", "list", label)
            if not loaded or loaded.returncode == 0:
                warn(f"couldn't stop the old scheduled job {label}: run `launchctl bootout gui/$(id -u)/{label}`, then this again")
                continue
            back_up(path, move=True)
            fixed(f"removed the old scheduled job {label}")


def profile_files():
    """The files an older version kept in a profile, in the folder the hooks read now."""
    for name in ("personal-repos.txt", "mcp-writes.json"):
        old, new = sorted(glob.glob(f"{KIT}/profiles/*/{name}")), f"{KIT}/local/{name}"
        if not old or os.path.exists(new):
            continue
        if doctor or len(old) > 1:
            warn(f"{' and '.join(old)} now {'go' if len(old) > 1 else 'goes'} in {new}: the hooks read only that one")
        else:
            os.makedirs(os.path.dirname(new), exist_ok=True)
            shutil.copyfile(old[0], new)
            fixed(f"{old[0]} copied to {new}")


def uninstall():
    older_versions()
    if not doctor and os.path.exists(f"{HOME}/Library/LaunchAgents/com.agents-kit.review-requests.plist"):
        done = run(f"{KIT}/bin/review-requests", "off")
        if not done or done.returncode:
            warn(f"couldn't stop the review requests: {done.stderr.strip() if done else 'no answer'}")
    for path in [f"{HOME}/.claude/CLAUDE.md", f"{HOME}/.codex/AGENTS.md", f"{HOME}/.gemini/config/AGENTS.md",
                 *(path for _, folder, _ in HARNESSES for path in glob.glob(f"{HOME}/{folder}/skills/*"))]:
        unlink(path, "the kit's")
    for path in (f"{HOME}/.claude/settings.json", f"{HOME}/.codex/hooks.json"):
        settings = read_settings(path)
        if not settings:
            continue
        changes = set_hooks(settings, [])
        if (settings.get("statusLine") or {}).get("command") == STATUS_LINE:
            del settings["statusLine"]
            changes.append("removed the status line")
        save_settings(path, settings, changes)
    path = f"{HOME}/.gemini/config/hooks.json"
    settings = read_settings(path)
    if settings and "agents-kit" in settings:
        del settings["agents-kit"]
        save_settings(path, settings, ["removed the kit's hooks"])
    if not doctor:
        print("The kit is still in ~/.agents. Programs installed with Homebrew and the settings it filled in stay too.")


def main():
    if "--uninstall" in sys.argv:
        uninstall()
    else:
        older_versions()
        profile_files()
        external_skills()
        for program, folder, wire in HARNESSES:
            if shutil.which(program) or os.path.isdir(f"{HOME}/{folder}"):
                wire()
        programs()
        review_requests()
    if os.path.isdir(BACKUP):
        print(f"What was replaced is in {BACKUP}")
    return 0


if __name__ == "__main__":
    unknown = set(sys.argv[1:]) - {"--doctor", "--yes", "--uninstall"}
    if unknown:
        sys.exit(f"unknown option: {', '.join(sorted(unknown))}")
    sys.exit(main())
