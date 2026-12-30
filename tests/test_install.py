#!/usr/bin/env python3
"""install.sh and uninstall.sh against a throwaway HOME, with stubs for every program they could call."""
import kit_home  # first: sets HOME
import json
import os
import re
import shutil
import subprocess

ORCA = {"type": "command", "command": "/opt/orca/orca-hook"}
OLD_KIT = {"type": "command", "command": "python3 $HOME/.agents/hooks/session_brief.py", "timeout": 10}
KIT_FILES = ("adapters", "bin", "hooks", "skills", "repos", "instructions.md", "install.sh", "uninstall.sh")
# launchctl answers `list` with a failure for a job that isn't loaded.
STUB = ('#!/bin/sh\n[ "$(basename "$0") $1" != "launchctl print" ] || exit 1\necho "$(basename "$0") $*" >> "$HOME/calls"\n'
        '[ "$(basename "$0") $1" != "launchctl list" ] || [ -e "$HOME/still-loaded" ]\n')


def sh(cwd, *command):
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def new_home(base, *programs):
    """A HOME with a copy of the kit, one pinned third-party skill, and stubs for `programs` on its PATH."""
    home, kit = os.path.join(base, "home"), os.path.join(base, "home", ".agents")
    for name in KIT_FILES:
        source = os.path.join(kit_home.CHECKOUT, name)
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(kit, name), ignore=lambda folder, names: [
                n for n in names if n == "__pycache__" or folder.endswith("/skills") and not n.startswith("kit-")])
        else:
            shutil.copy2(source, kit)
    theirs = os.path.join(base, "theirs")
    write(os.path.join(theirs, "skill", "SKILL.md"), "their skill\n")
    sh(theirs, "git", "init", "-q")
    sh(theirs, "git", "config", "uploadpack.allowAnySHA1InWant", "true")
    sh(theirs, "git", "add", "-A")
    sh(theirs, "git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "theirs")
    write(os.path.join(kit, "skills.external"), f"# name source\ntheirs {theirs}@{sh(theirs, 'git', 'rev-parse', 'HEAD')}#skill What it does.\n")
    for program in programs:
        write(os.path.join(home, "bin", program), STUB)
        os.chmod(os.path.join(home, "bin", program), 0o755)
    os.symlink(shutil.which("python3"), os.path.join(home, "bin", "python3")) if programs else None
    return home


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text if isinstance(text, str) else json.dumps(text))


def read(*path):
    with open(os.path.join(*path), encoding="utf-8") as fh:
        return fh.read()


def install(home, *args, script="install.sh"):
    done = subprocess.run([os.path.join(home, ".agents", script), *args], cwd=home, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env={**os.environ, "HOME": home, "USER": "me", "PATH": f"{home}/bin:/usr/bin:/bin"})
    assert "Traceback" not in done.stderr, done.stderr
    return done


def kit_hooks(settings):
    return sorted((event, hook["command"].rpartition("/")[2]) for event, groups in settings.get("hooks", {}).items()
                  for group in groups for hook in group["hooks"] if "/.agents/hooks/" in hook["command"])


def files(home):
    """Every file and link under HOME with what it holds, except what the test itself logs."""
    found = {}
    for folder, dirs, names in os.walk(home):
        for name in [*names, *(d for d in dirs if os.path.islink(os.path.join(folder, d)))]:
            path = os.path.join(folder, name)
            if "/.git/" not in path and path != f"{home}/calls":
                found[path] = os.readlink(path) if os.path.islink(path) else os.stat(path).st_mtime_ns
    return found


def installs_for_the_agents_that_are_there_and_a_second_run_changes_nothing(base):
    home = new_home(base, "claude", "jq")
    write(f"{home}/.claude/CLAUDE.md", "my own\n")
    write(f"{home}/.claude/settings.json", {"model": "mine", "hooks": {"Stop": [{"hooks": [ORCA]}, {"matcher": "", "hooks": [OLD_KIT]}]}})
    done = install(home)
    assert done.returncode == 0, done
    settings = json.loads(read(home, ".claude", "settings.json"))
    assert settings["model"] == "mine" and {"hooks": [ORCA]} in settings["hooks"]["Stop"], settings
    scripts = kit_hooks(settings)
    assert ("PreToolUse", "guard_bash.py") in scripts and ("Stop", "stop_checks.py") in scripts, scripts
    assert "session_brief.py" not in str(settings), "a hook an older version registered is gone"
    assert all(os.path.exists(f"{home}/.agents/hooks/{script}") for _, script in scripts), scripts
    assert settings["statusLine"]["command"] == f"{home}/.agents/adapters/claude/statusline.sh", settings["statusLine"]
    assert os.readlink(f"{home}/.claude/CLAUDE.md") == f"{home}/.agents/instructions.md"
    assert os.path.exists(f"{home}/.claude/skills/kit-loop/SKILL.md") and read(home, ".claude/skills/theirs/SKILL.md") == "their skill\n"
    (backup,) = os.listdir(f"{home}/.agents-backups")
    assert read(f"{home}/.agents-backups/{backup}{home}/.claude/CLAUDE.md") == "my own\n"
    assert "session_brief.py" in read(f"{home}/.agents-backups/{backup}{home}/.claude/settings.json")
    assert not os.path.exists(f"{home}/.codex"), "Codex isn't there"
    assert "gh is missing" in done.stdout and "ok    jq" in done.stdout, done.stdout

    before = files(home)
    again = install(home)
    assert files(home) == before and "  fix" not in again.stdout, again.stdout


def codex_gets_the_same_guards(base):
    home = new_home(base, "codex")
    done = install(home)
    settings = json.loads(read(home, ".codex", "hooks.json"))
    assert ("PreToolUse", "guard_bash.py") in kit_hooks(settings), settings
    assert os.readlink(f"{home}/.codex/AGENTS.md") == f"{home}/.agents/instructions.md"
    assert os.path.exists(f"{home}/.codex/skills/kit-review/SKILL.md")
    assert "skips the kit's hooks until you approve them" in done.stdout, done.stdout
    events = {re.sub(r"(?<=[a-z])(?=[A-Z])", "_", event).lower(): groups for event, groups in settings["hooks"].items()}
    write(f"{home}/.codex/config.toml", "".join(f'[hooks.state."{home}/.codex/hooks.json:{event}:{i}:0"]\n'
                                                for event, groups in events.items() for i in range(len(groups))))
    assert "until you approve them" not in install(home).stdout, "every hook is approved"
    settings["hooks"]["Stop"].insert(0, {"hooks": [OLD_KIT]})
    write(f"{home}/.codex/hooks.json", settings)
    assert "until you approve them" in install(home).stdout, "an approval is by position, and a hook before it went"
    write(f"{home}/.codex/config.toml", "hooks = false\n")
    assert "hooks are turned off" in install(home).stdout


def antigravity_gets_the_same_guards_through_its_adapter(base):
    home = new_home(base, "agy")
    path = f"{home}/.gemini/config/hooks.json"
    write(path, {"theirs": {"Stop": [ORCA]}, "agents-kit": {"PreToolUse": []}})
    install(home)
    settings = json.loads(read(path))
    assert settings["theirs"] == {"Stop": [ORCA]}, settings
    ours = settings["agents-kit"]
    assert set(ours) == {"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"}, ours
    (group,), (after,) = ours["PreToolUse"], ours["PostToolUse"]
    writes = ["write_file", "edit_file", "call_mcp_tool"]
    for name in ["run_command", "manage_task", "run_workflow", *writes]:
        assert re.fullmatch(group["matcher"], name), f"{name} would run with no guard"
        assert bool(re.fullmatch(after["matcher"], name)) is (name in writes), name
    (handler,) = group["hooks"]
    limits = dict(re.findall(r"(?m)^(GUARD_SECONDS|STOP_SECONDS) = (\d+)", read(f"{home}/.agents/adapters/antigravity/hook.py")))
    assert handler["timeout"] > int(limits["GUARD_SECONDS"]) and ours["Stop"][0]["timeout"] > int(limits["STOP_SECONDS"]), \
        "Antigravity lets a call through when it gives up on the hook first"
    done = subprocess.run(["sh", "-c", handler["command"]], capture_output=True, text=True, env={**os.environ, "HOME": home}, input=json.dumps(
        {"hookEventName": "PreToolUse", "conversationId": "c", "cwd": base, "toolCall": {"name": "run_command", "args": {"CommandLine": "sudo ls"}}}))
    assert '"deny"' in done.stdout, done
    assert os.readlink(f"{home}/.gemini/config/AGENTS.md") == f"{home}/.agents/instructions.md"
    assert os.path.exists(f"{home}/.gemini/config/skills/kit-review/SKILL.md")
    assert not os.path.exists(f"{home}/.claude") and not os.path.exists(f"{home}/.codex")
    before = files(home)
    assert "  fix" not in install(home).stdout and files(home) == before
    os.symlink("/elsewhere/mine", f"{home}/.gemini/config/skills/mine")
    install(home, script="uninstall.sh")
    assert json.loads(read(path)) == {"theirs": {"Stop": [ORCA]}}
    assert os.listdir(f"{home}/.gemini/config/skills") == ["mine"] and not os.path.lexists(f"{home}/.gemini/config/AGENTS.md")


def the_doctor_says_what_is_missing_and_changes_nothing(base):
    home = new_home(base, "claude", "launchctl")
    write(f"{home}/.claude/settings.json", {"enabledPlugins": {"kit@agents-kit": True}})
    write(f"{home}/Library/LaunchAgents/com.me.agents-health.plist", f"<string>{home}/.agents/monitors/health.sh</string>")
    before = files(home)
    done = install(home, "--doctor")
    assert done.returncode == 0 and files(home) == before and not os.path.exists(f"{home}/calls"), done
    for said in ("added Stop → stop_checks.py", "theirs is missing", "old Claude Code plugin is still installed", "com.me.agents-health is still there",
                 "CLAUDE.md should link to"):
        assert said in done.stdout, (said, done.stdout)


def an_upgrade_takes_away_what_an_older_version_left(base):
    home = new_home(base, "claude", "launchctl")
    sh(f"{home}/.agents", "git", "init", "-q")
    sh(f"{home}/.agents", "git", "config", "core.hooksPath", ".githooks")
    write(f"{home}/.claude/settings.json", {"enabledPlugins": {"kit@agents-kit": True}})
    # The older version named its jobs after `id -un`, which $USER needn't match.
    write(f"{home}/Library/LaunchAgents/com.login.agents-health.plist", f"<string>{home}/.agents/monitors/health.sh</string>")
    write(f"{home}/Library/LaunchAgents/com.acme.agents-trends.plist", "<string>/opt/acme/run</string>")
    write(f"{home}/.agents/profiles/work/personal-repos.txt", "github.com/me\n")
    os.makedirs(f"{home}/.claude/skills")
    os.symlink(f"{home}/.agents/skills/kit-ship", f"{home}/.claude/skills/kit-ship")
    os.symlink("/elsewhere/mine", f"{home}/.claude/skills/mine")
    write(f"{home}/.agents/skills/old-one/notes.txt", "an untracked file keeps the folder of a skill git removed\n")
    os.symlink(f"{home}/.agents/skills/old-one", f"{home}/.claude/skills/old-one")
    write(f"{home}/still-loaded", "")
    done = install(home)
    assert "couldn't stop the old scheduled job" in done.stdout and len(os.listdir(f"{home}/Library/LaunchAgents")) == 2, done.stdout
    assert not os.path.lexists(f"{home}/.claude/skills/old-one"), done.stdout
    os.remove(f"{home}/still-loaded")
    done = install(home)
    calls = read(home, "calls")
    assert "claude plugin marketplace remove agents-kit" in calls and f"launchctl bootout gui/{os.getuid()}/com.login.agents-health" in calls, calls
    assert os.listdir(f"{home}/Library/LaunchAgents") == ["com.acme.agents-trends.plist"], done.stdout
    assert read(home, ".agents/local/personal-repos.txt") == "github.com/me\n"
    assert not os.path.lexists(f"{home}/.claude/skills/kit-ship") and os.path.lexists(f"{home}/.claude/skills/mine"), done.stdout
    assert "hooksPath" not in read(home, ".agents/.git/config"), done.stdout

    write(f"{home}/.agents/profiles/home/mcp-writes.json", "{}")
    write(f"{home}/.agents/profiles/work/mcp-writes.json", "{}")
    done = install(home)
    assert "profiles/home/mcp-writes.json and" in done.stdout and not os.path.exists(f"{home}/.agents/local/mcp-writes.json"), \
        f"which of two files to keep is the user's to say: {done.stdout}"


def settings_it_cannot_read_are_left_alone(base):
    home = new_home(base, "claude")
    for broken in ('{"hooks": {', '{"hooks": []}', "[]", '{"hooks": {"Stop": [{"hooks": ["text"]}]}}',
                   '{"hooks": {"Stop": [{"hooks": [{"command": 5}]}]}}', '{"statusLine": "text"}', '{"enabledPlugins": ["x"]}'):
        write(f"{home}/.claude/settings.json", broken)
        for script in ("install.sh", "uninstall.sh"):
            done = install(home, script=script)
            assert done.returncode == 0 and "can't be read" in done.stdout, (broken, script, done)
            assert read(home, ".claude", "settings.json") == broken, (broken, script)


def uninstall_takes_away_only_what_is_the_kits(base):
    home = new_home(base, "claude", "codex", "launchctl")
    write(f"{home}/.claude/settings.json", {"model": "mine", "hooks": {"Stop": [{"hooks": [ORCA]}]}})
    install(home)
    os.symlink("/elsewhere/mine", f"{home}/.claude/skills/mine")
    write(f"{home}/.agents/profiles/work/mcp-writes.json", "{}")
    job = f"{home}/Library/LaunchAgents/com.agents-kit.review-requests.plist"
    write(job, "")
    before = files(home)
    done = install(home, "--doctor", script="uninstall.sh")
    assert done.returncode == 0 and files(home) == before, "asked only to look"
    assert install(home, "--dry-run", script="uninstall.sh").returncode == 1 and files(home) == before
    done = install(home, script="uninstall.sh")
    assert done.returncode == 0, done
    settings = json.loads(read(home, ".claude", "settings.json"))
    assert settings["model"] == "mine" and settings["hooks"] == {"Stop": [{"hooks": [ORCA]}]} and "statusLine" not in settings, settings
    assert os.listdir(f"{home}/.claude/skills") == ["mine"] and not os.path.lexists(f"{home}/.claude/CLAUDE.md")
    assert kit_hooks(json.loads(read(home, ".codex", "hooks.json"))) == [] and not os.path.lexists(f"{home}/.codex/AGENTS.md")
    assert os.path.exists(f"{home}/.agents/hooks/guard_bash.py"), "the kit itself stays"
    assert not os.path.exists(job), "nobody is left to review"
    assert not os.path.exists(f"{home}/.agents/local/mcp-writes.json"), "nothing is set up while uninstalling"


def homebrew_installs_only_when_asked_to(base):
    home = new_home(base, "claude", "brew")
    install(home)
    assert not os.path.exists(f"{home}/calls"), "nobody was there to answer"
    install(home, "--yes")
    calls = read(home, "calls")
    assert "brew install --quiet gitleaks" in calls and "brew install --quiet agy" not in calls, calls


def it_says_how_the_review_requests_are_doing(base):
    home = new_home(base, "claude", "launchctl")
    assert "ok    Off. `~/.agents/bin/review-requests on` starts it." in install(home, "--doctor").stdout
    write(f"{home}/Library/LaunchAgents/com.agents-kit.review-requests.plist", "")
    assert "its scheduled job isn't loaded" in install(home).stdout, "launchctl doesn't know it"


def an_unknown_option_changes_nothing(base):
    home = new_home(base, "claude")
    before = files(home)
    done = install(home, "--dry-run")
    assert done.returncode == 1 and "--dry-run" in done.stderr and files(home) == before, done


kit_home.run([installs_for_the_agents_that_are_there_and_a_second_run_changes_nothing, codex_gets_the_same_guards,
              antigravity_gets_the_same_guards_through_its_adapter,
              the_doctor_says_what_is_missing_and_changes_nothing, an_upgrade_takes_away_what_an_older_version_left,
              settings_it_cannot_read_are_left_alone, uninstall_takes_away_only_what_is_the_kits,
              homebrew_installs_only_when_asked_to, it_says_how_the_review_requests_are_doing, an_unknown_option_changes_nothing], "install")
