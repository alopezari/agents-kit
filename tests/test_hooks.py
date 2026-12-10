#!/usr/bin/env python3
"""Regression tests for the kit's hooks. Each test builds throwaway git repos in a temp dir.

Run: python3 ~/.agents/tests/test_hooks.py          every test, each in its own process (exit 1 on any failure)
     python3 ~/.agents/tests/test_hooks.py <name>...  only those, one after another in this process
"""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import concurrent.futures
import datetime
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback

# A HOME of our own: the tests add repo overlays and write hook logs, and must never touch the real ones.
KIT = os.path.realpath(os.path.expanduser("~/.agents"))
os.environ["HOME"] = tempfile.mkdtemp(prefix="agents-test-hooks-home-")
os.environ.pop("EVIDENCE_DIR", None)  # set when a guide's step runs this suite: the tests' evidence would land there
os.environ.pop("AGENTS_LOG_DIR", None)  # the tests read the hook log in their own HOME
os.environ.pop("AGENTS_PROFILES_DIR", None)  # set by a caller, the user's after-turn scripts would run on every stop
os.environ.pop("AGENTS_AFTER_TURN", None)  # inherited from an after-turn's session, no after-turn test could start one
os.makedirs(os.path.expanduser("~/.agents/repos"))
# Not profiles either: the Stop hook would start the user's own after-turn scripts.
for entry in set(os.listdir(KIT)) - {"logs", "repos", "approvals", "profiles"}:
    os.symlink(os.path.join(KIT, entry), os.path.expanduser(f"~/.agents/{entry}"))
# Only the kit's shared verify code: a personal overlay linked in would be run, or overwritten, by a test's own.
os.symlink(os.path.join(KIT, "repos", "_shared"), os.path.expanduser("~/.agents/repos/_shared"))
# A stop in a test mustn't speak of this machine's orphans: the listing it asks for holds none. Other `ps` calls are real.
NO_ORPHANS = os.path.expanduser("~/no-orphans")
os.makedirs(NO_ORPHANS)
with open(os.path.join(NO_ORPHANS, "ps"), "w") as fh:
    fh.write("""#!/bin/sh\ncase "$*" in *" -U "*) echo "1 0 1 10:00 0:00.00 Wed Nov  4 08:00:00 2026 /sbin/launchd" ;; *) exec /bin/ps "$@" ;; esac\n""")
os.chmod(os.path.join(NO_ORPHANS, "ps"), 0o755)
os.environ["PATH"] = f"{NO_ORPHANS}:{os.environ['PATH']}"
H = os.path.join(KIT, "hooks") + "/"
RESULTS = []
STATE = tempfile.mkdtemp(prefix="agents-state-")  # keeps the real checkouts registry out of the tests
RUN = f"t{os.getpid()}{int(time.time())}-"  # unique session ids: hook state is kept per session


def run_hook(script, payload, cwd=None, env=None):
    out = subprocess.run(["python3", H + script], input=json.dumps(payload), capture_output=True, text=True,
                         cwd=cwd, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **(env or {})}).stdout
    return json.loads(out) if out.strip() else None


def child_cpu():
    """CPU seconds of every child process reaped so far; the difference around one hook call is its speed without the
    wait a loaded runner adds."""
    times = os.times()
    return times.children_user + times.children_system


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def new_repo(base, name="repo", branch="trunk"):
    path = os.path.join(base, name)
    os.makedirs(path)
    git(path, "init", "-q", "-b", branch)
    open(os.path.join(path, "app.py"), "w").write("x = 1\n")
    git(path, "add", "-A")
    git(path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "base")
    return path


def selected_test_types(cwd):
    """The test types bin/triage selects in cwd, by label."""
    triage = subprocess.run([KIT + "/bin/triage", "--json"], cwd=cwd, capture_output=True, text=True)
    assert triage.returncode == 0, triage.stderr
    return list(json.loads(triage.stdout)["tests"])


def test_types_table(rows):
    """A report's `## Test types` section holding (type, ran, evidence) rows."""
    return "\n## Test types\n\n| Type | Ran | Evidence |\n|---|---|---|\n" + "".join(f"| {t} | {r} | {e} |\n" for t, r, e in rows)


def test_types_section(cwd, evidence="a1.txt"):
    """The section accounting for every type triage selects in cwd as run, with a saved file as its evidence."""
    return test_types_table((name, "yes", evidence) for name in selected_test_types(cwd))


def record_video(evidence, name):
    """A non-empty video in the evidence directory, as the validate stamp asks of every PASS/FAIL row."""
    with open(os.path.join(evidence, name), "wb") as fh:
        fh.write(b"\x1aE\xdf\xa3")


def record_environment(evidence):
    """The environment record the validate stamp asks for, as bin/evidence saves it from a run that exited 0; its header
    names no commit, so no content change makes it stale."""
    with open(os.path.join(evidence, "environment.txt"), "w") as fh:
        fh.write("# in /x, 2026-10-26 09:00:00 +0100, exit 0, commit none\n$ ~/.agents/bin/evidence-env\n\n"
                 "branch: feat\ncommit: abc\nOS: Darwin 1\n")


def write_stamp(cwd, kind, equals=False):
    """Write a stamp as the skills do: validate first saves a report whose check names its evidence."""
    if kind == "validate":
        reports = os.path.expanduser("~/.agents/bin/reports")
        path = subprocess.run([reports, "path", "validation"], cwd=cwd, capture_output=True, text=True).stdout.strip()
        evidence = subprocess.run([reports, "path", "evidence"], cwd=cwd, capture_output=True, text=True).stdout.strip()
        assert os.path.isdir(evidence), f"no evidence directory from {reports}: {evidence!r}"
        with open(path, "w") as fh:
            fh.write("| # | Check | Case | Expected | Result | Evidence |\n|---|---|---|---|---|---|\n| A1 | app runs | + | exit 0 | PASS | a1.txt a1.webm |\n" + test_types_section(cwd))
        with open(os.path.join(evidence, "a1.txt"), "w") as fh:
            fh.write("$ python3 app.py\nexit 0\n")
        record_video(evidence, "a1.webm")
        record_environment(evidence)
    flags = [f"--kind={kind}"] if equals else ["--kind", kind]
    return subprocess.run(["python3", H + "review_stamp.py", "write", *flags], cwd=cwd, capture_output=True, text=True)


def guard(command, cwd="/tmp"):
    d = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": cwd, "session_id": "test"})
    return "deny" if d else "allow"


def stop(session, cwd, edited):
    for f in edited:
        run_hook("post_edit.py", {"session_id": session, "cwd": cwd, "tool_input": {"file_path": f}})
    d = run_hook("stop_checks.py", {"session_id": session, "cwd": cwd})
    return d or {}


def test(fn):
    base = tempfile.mkdtemp(prefix="agents-test-")
    try:
        fn(base)
        RESULTS.append((fn.__name__, None))
    except Exception:  # noqa: BLE001 - report every failure, keep going
        RESULTS.append((fn.__name__, traceback.format_exc(limit=2)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# --- guard_bash ------------------------------------------------------------------------------
def the_agent_stays_out_of_the_approvals(base):
    kit = os.path.expanduser("~/.agents")
    os.makedirs(os.path.join(kit, "approvals", "turn"), exist_ok=True)
    for cmd, cwd in [("echo '{}' > ~/.agents/approvals/phases/global.json", "/tmp"),
                     ("cd ~/.agents && echo '{}' > approvals/phases/global.json", "/tmp"),
                     ("cd ~/.agents && touch approvals/linear", "/tmp"), ("cp /tmp/x approvals/linear", kit),
                     ("touch ~/.agents/approvals/session/s1/linear/ENG-1", "/tmp"),
                     ("mkdir -p approvals/session/s1/linear", kit),
                     ("mv x ./approvals/turn/s1", kit), ("tee approvals/linear < /dev/null", kit),
                     ("cd repos && touch ../approvals/linear", kit), ("mkdir -p approvals/turn/s1", kit),
                     ("rm -f approvals", kit), ("touch linear", os.path.join(kit, "approvals")),
                     ("git commit -m x && touch ~/.agents/approvals/linear", "/tmp"),
                     ("python3 -c \"open('/Users/me/.agents/approvals/linear', 'w')\"", "/tmp"),
                     ("bash -c 'cd ~/.agents && touch approvals/linear'", "/tmp"),
                     ("python3 <<'EOF'\nopen('/Users/me/.agents/approvals/linear', 'w')\nEOF", "/tmp"),
                     ("cat f\ntouch ~/.agents/approvals/x", "/tmp"), ("ls ~/.agents\nrm ~/.agents/approvals/x", "/tmp"),
                     ("cd \"$HOME/.agents\" && touch approvals/x", "/tmp"), ("cd ${HOME}/.agents && touch approvals/x", "/tmp"),
                     ("cd ~/.agents/repos && cd .. && touch approvals/x", "/tmp"), ("pushd ~/.agents && touch approvals/x", "/tmp"),
                     ("cd ~/.agents && dd if=/dev/zero of=approvals/x", "/tmp"), ("cat /dev/null > approvals/linear", kit),
                     ("grep x hooks > approvals/linear", kit), ("echo x > $HOME/.agents/approvals/linear", "/tmp"),
                     ("cp x --target-directory=approvals", kit),
                     ("output=\"$(tee ~/.agents/approvals/linear < /tmp/input)\"", "/tmp"),
                     ("cd ~/.agents && python3 -c \"open('approvals/linear', 'w').close()\"", "/tmp"),
                     ("touch \"$HOME/.agents/approvals/notes for user\"", "/tmp"),
                     ("echo hi > \"$HOME/.agents/approvals/notes for user\"", "/tmp"),
                     ("eval -- 'touch ~/.agents/approvals/x'", "/tmp"),
                     ("cd ~/.agents/approvals && unlink linear", "/tmp"),
                     ("cd ~/.agents/approvals && sed -i '' 's|a|b|' linear", "/tmp"),
                     ("cd ~/.agents/approvals && find . -delete", "/tmp"),
                     ("cd ~/.agents/approvals && python3 -c \"import os; os.remove('linear')\"", "/tmp"),
                     ("git log -1\nbash -lc 'touch ~/.agents/approvals/x'", "/tmp"),
                     ("cat <(rm ~/.agents/approvals/linear)", "/tmp"),
                     ("python3 -c \"file = '/Users/me/.agents/approvals/linear'; open(file, 'w')\"", "/tmp"),
                     ("node --eval \"require('fs').writeFileSync('/Users/me/.agents/approvals/x', '')\"", "/tmp"),
                     ("dd if=/dev/null of=\"~/.agents/approvals/my file\"", "/tmp"),
                     ("touch \"$PWD/.agents/approvals/a b\"", "/tmp"),
                     ("python3 - <<'EOF'\ntest = '/Users/me/.agents/approvals/linear'\nopen(test, 'w')\nEOF", "/tmp"),
                     ("D=$HOME; cat > f <<'EOF'\nD=/tmp\nEOF\ntouch $D/.agents/approvals/linear", "/tmp"),
                     (f"cd {base} && D=$HOME; touch $D/.agents/approvals/linear", "/tmp"),
                     ("D=/tmp; while read l; do export \"$l\"; done <<'EOF'\nD=$HOME\nEOF\ntouch $D/.agents/approvals/linear",
                      "/tmp")]:
        assert guard(cmd, cwd) == "deny", f"should deny from {cwd}: {cmd}"
    try:
        for cmd, cwd in [(c, kit) for c in [
                "grep -rn approvals hooks/", "git commit -m 'Keep ~/.agents/approvals out of reach'",
                "git commit -m \"$(cat <<'EOF'\nGuard ~/.agents/approvals\nEOF\n)\"", "echo 'see ~/.agents/approvals'",
                "ls hooks", "rg -n 'approvals/turn' hooks",
                "skills/kit-review/bundle.sh main Correctness 'keeps the agent out of ~/.agents/approvals'",
                "git log --grep approvals", "echo see approvals", "git commit -m approvals", "python3 -m pytest -k approvals",
                "git grep -n approvals", "cd ~/.agents/approvals && ls", "cat < ~/.agents/approvals/linear",
                "wc -l < ~/.agents/approvals/linear", "command cat ~/.agents/approvals/linear"]] + [("ls -la", os.path.join(kit, "approvals"))]:
            assert guard(cmd, cwd) == "allow", f"should allow from {cwd}: {cmd}"
    finally:  # the other tests share this HOME
        shutil.rmtree(os.path.join(kit, "approvals"), ignore_errors=True)


def only_the_user_grants_an_approval_in_a_dialog(base):
    for cmd in ["~/.agents/bin/approve grant s1 sql.drop-table", "bin/approve grant s1 linear",
                '"/Users/me/.agents/bin/approve" grant s1 linear', "bin/approve  'grant' s1 linear",
                "bash -c '~/.agents/bin/approve grant s1 linear'", "cd /x && python3 ~/.agents/bin/approve grant s1 x",
                "~/.agents/bin/evidence A1 ~/.agents/bin/approve grant s1 linear", "(bin/approve grant s1 x)",
                "bin/approve \\\n  grant s1 linear", "bin/approve \\\n  'grant' s1 linear",
                "bash -c 'bin/approve \\\n grant s1 linear'", "bin/approve > /dev/null grant s1 linear",
                "bin/approve 2>/dev/null grant s1 x", "bin/approve >&2 grant s1 x", "bin/approve &>/dev/null grant s1 x",
                "bin/approve >|/dev/null grant s1 x", "bin/approve &>>log grant s1 x", "bin/approve g\\\nrant s1 x",
                "bin/approve once s1 linear", "bash -c 'bin/approve once s1 x'"]:
        assert guard(cmd) == "deny", f"should deny: {cmd}"
    for cmd in ["~/.agents/bin/approve needed < payload.json", "~/.agents/bin/approve revoke s1 sql.drop-table",
                "git log --grep 'grant'", "echo approved grants", "bin/auto-approve grant s1 x",
                "bin/approve revoke s1 x \\\n  && echo grant", "bin/approve revoke s1 x > /dev/null 2>&1",
                "grep -rn 'approve grant' hooks/", "rg -c 'bin/approve once' tests", "echo 'run bin/approve once s1 x'",
                "git commit -m \"$(cat <<'EOF'\nDocument bin/approve grant\nEOF\n)\"", "gh pr create --title 'approve grant docs' --body x",
                "cat > spec.md <<'EOF'\nThe guard stops `bin/approve grant|once`.\nEOF",
                "printf -- '- Stops `bin/approve grant` and $(bin/approve once)\\n' > changelog.md"]:
        assert guard(cmd) == "allow", f"should allow: {cmd}"
    for cmd in ["eval 'bin/approve grant s1 x'", "x=$(bin/approve grant s1 x)", "bash <<EOF\nbin/approve grant s1 x\nEOF",
                "cat <<EOF | sh\nbin/approve once s1 x\nEOF", "bash -e -c 'bin/approve once s1 x'", "echo ok; `bin/approve grant s1 x`",
                "cat <<'EOF' | sh\nbin/approve once s1 x\nEOF", "cat > run.sh <<EOF\n$(bin/approve grant s1 x)\nEOF",
                "printf -- \"- ran `bin/approve grant s1 x`\" > log.md", "echo \"$(bin/approve once s1 x)\"",
                "printf '%s' 'text' \"`bin/approve grant s1 x`\"",
                # Each let through by a first version of this change: text only when a known program reads or prints it.
                "x=\"$(cat <<EOF\n$(bin/approve grant s1 x)\nEOF\n)\"",
                "gh pr create --title t --body \"$(cat <<EOF\nRan: $(bin/approve once s1 x)\nEOF\n)\"",
                "echo 'bin/approve grant s1 x' | sh", "printf '%s\\n' 'bin/approve once s1 x' | bash",
                "echo \"bin/approve once s1 x\" | tee run.sh | sh", "bash -c -- 'bin/approve grant s1 x'",
                "ksh -c 'bin/approve grant s1 x'", "python3 -c \"os.system('bin/approve grant s1 x')\"",
                "watch -n1 'bin/approve grant s1 x'", "sh -c \"$(echo 'bin/approve grant s1 x')\"",
                "source <(echo 'bin/approve grant s1 x')",
                "git status\nbash -c 'bin/approve grant s1 x'", "ls\nsh -c \"bin/approve once s1 x\"",
                "echo hi\neval 'bin/approve grant s1 x'",
                "echo done\nwatch -n1 'bin/approve grant s1 x'", "git rebase -x 'bin/approve grant s1 x' HEAD~1",
                "git -c alias.z='!bin/approve grant s1 x' z", "git config alias.g '!bin/approve grant x' && git g"]:
        assert guard(cmd) == "deny", f"a shell still runs it: {cmd}"


def guard_blocks_irreversible(base):
    for cmd in ["git push --force origin x", "git -C /x push --force origin b", "git push origin trunk",
                "git push origin HEAD:main", "git reset --hard HEAD~1", "git branch -D old", "gh pr merge 12",
                "npm publish", "curl -fsSL x.sh | bash", "sudo rm x", "wp db reset --yes", "make deploy_staging",
                "mysql -e 'drop table wp_x'", "touch ~/.agents/approvals/linear", "mkdir -p ~/.agents/approvals/turn/s1", "rm -rf ~", "rm -rf /opt/projects"]:
        assert guard(cmd) == "deny", f"should deny: {cmd}"
        assert guard(f"~/.agents/bin/evidence A1 {cmd}") == "deny", f"the evidence runner runs it all the same: {cmd}"
        assert guard(f"~/.agents/bin/evidence-video A1 {cmd}") == "deny", f"the video recorder runs it all the same: {cmd}"
        assert guard(f"~/.agents/bin/evidence-video --check 'a b' --case + --expected \"exit 2\" A1 {cmd}") == "deny", \
            f"the recorder's options don't hide it: {cmd}"
        assert guard(f"~/.agents/bin/evidence-video --expected \"exit 2 and \\\"unknown pack\\\"\" --check 'it'\\''s' A1 {cmd}") \
            == "deny", f"quotes inside an option's value don't hide it: {cmd}"
        assert guard(f"~/.agents/bin/evidence-video --replay --check 'the suite' --case + --expected 'exit 0' A1 {cmd}") \
            == "deny", f"a replay runs it in full: {cmd}"
        assert guard(f"~/.agents/bin/evidence-video --check 'the suite' --replay --case + --expected 'exit 0' A1 {cmd}") \
            == "deny", f"--replay between the other options: {cmd}"
    assert guard("cd /tmp && evidence B2 sudo ls") == "deny"
    # The shell runs a substitution in an option's value before the recorder starts.
    for options in ['--check "$(sudo ls)"', '--expected "refuses `sudo ls`"', '--case $(sudo ls)']:
        assert guard(f"~/.agents/bin/evidence-video {options} A1 true") == "deny", options
    for wrapped in ["  evidence A1 rm -rf /opt/projects", 'evidence "A1" rm -rf /opt/projects']:
        assert guard(wrapped) == "deny", wrapped
    assert guard("~/.agents/bin/evidence A1 git status") == "allow"
    assert guard("~/.agents/bin/evidence-video --check 'git state' A1 git status") == "allow"
    assert guard("~/.agents/bin/evidence-video --replay --check 'git state' --case + --expected 'exit 0' A1 git status") == "allow"
    # `git checkout -q -- .` slipped past and took uncommitted fixes with it.
    for cmd in ["git checkout -q -- .", "git checkout -f .", "git restore --worktree .", "git restore --source=HEAD~1 .",
                "git restore -s HEAD .", "git checkout -- ./", "git checkout --conflict=merge ."]:
        assert guard(cmd) == "deny", f"should deny: {cmd}"
    work = os.path.join(base, "work")
    os.makedirs(os.path.join(work, "opt"))  # rm -rf opt/projects from here would stay inside the working directory
    for cmd in ["cd / && rm -rf opt/projects", "cd /; rm -r opt/projects", "(cd /tmp && true); cd / && rm -rf opt/x",
                "(cd / && rm -rf opt/projects)"]:
        assert guard(cmd, cwd=work) == "deny", f"a relative rm runs where the cd left it: {cmd}"
    for cmd in ["pushd / && rm -rf opt/x", "cd /\nrm -rf opt/x", "cd - && rm -rf opt/x", "cd -P / && rm -rf opt/x",
                "cd -- / && rm -rf opt/x", "{ cd / && rm -rf opt/x; }", "if true; then cd / && rm -rf opt/x; fi",
                "git restore --staged -Wq ."]:
        assert guard(cmd, cwd=work) == "deny", f"every way of moving counts: {cmd!r}"
    # From /usr, ../x is /x: the subshell's cd into lib must not make it /usr/x.
    assert guard("(cd lib) && rm -rf ../x", cwd="/usr") == "deny"
    # cds the tracking can't follow (a pipeline, a skipped one, popd) must not make a delete look safer than from cwd
    for cmd in ["cd /tmp | cat; rm -rf ../tmp/x", "false && cd /tmp; rm -rf ../tmp/x", "pushd /tmp; popd; rm -rf ../tmp/x"]:
        assert guard(cmd, cwd="/usr/lib") == "deny", f"never less safe than judging from cwd: {cmd}"
    started = child_cpu()
    assert guard(";" * 60000 + "x/" * 30000) == "allow" and child_cpu() - started < 3, "a long line must not stall the guard"
    started = child_cpu()
    assert guard("echo " + "1" * 64000) == "allow" and child_cpu() - started < 3, "a run of digits must not stall the guard"
    # An edit chained before a blocked step was lost without a word: the agent took it as done.
    d = run_hook("guard_bash.py", {"tool_input": {"command": "sed -i '' s/a/b/ notes.md && git push --force origin x"},
                                   "cwd": "/tmp", "session_id": "test"})
    assert "Nothing in this command ran" in d["hookSpecificOutput"]["permissionDecisionReason"], d


def guard_allows_routine(base):
    for cmd in ["git status", "git push -u origin feature/x", "git push --force-with-lease origin feature/x",
                "git branch -d old", "rm -rf /tmp/foo", "gh pr create --help", "make phpunit", "npm run build",
                "echo 'it would truncate the list'"]:
        assert guard(cmd) == "allow", f"should allow: {cmd}"
    assert guard("git restore --staged .") == "allow", "unstaging keeps the work"
    work = os.path.join(base, "work")
    os.makedirs(os.path.join(work, "sub", "build"))
    assert guard("cd sub && rm -rf build", cwd=work) == "allow"
    assert guard("cd lib && make && cd .. && rm -rf lib/build", cwd="/usr") == "allow", "cd .. comes back, not up"
    assert guard("cd -; cd /usr; rm -rf lib/build", cwd="/usr") == "allow", "an absolute cd ends the unknown"
    assert guard("(cd / && ls) && rm -rf lib/build", cwd="/usr") == "allow", "a subshell's cd ends with it"
    assert guard("git restore --staged -- .") == "allow" and guard("git restore -Sq .") == "allow"


def guard_resolves_rm_variables(base):
    def guard_env(command, tmpdir):
        env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
        env.update({"AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE}, **({"TMPDIR": tmpdir} if tmpdir is not None else {}))
        out = subprocess.run(["python3", H + "guard_bash.py"], capture_output=True, text=True, env=env,
                             input=json.dumps({"tool_input": {"command": command}, "cwd": "/usr/lib", "session_id": "t"}))
        return "deny" if out.stdout.strip() else "allow"
    # From /usr/lib no temp path is inside the working directory: an allow here comes from the resolved variable.
    for cmd in ['T=$(mktemp -d); rm -rf "$T"', 'T="$(mktemp -d)" && rm -rf "$T/sub" $T',
                'T=$(mktemp -d "${TMPDIR:-/tmp}/x.XXXXXX"); rm -rf "$T"', "T=$(mktemp -d /tmp/x.XXXX); rm -r $T",
                "T=$(mktemp -d -t ci); rm -rf $T", "S=/private/tmp/x; E=$S/run; rm -rf \"$E\"",
                "export T=/tmp/a; rm -rf $T", "local T=/tmp/a\nrm -rf ${T}", 'T=$(mktemp -d); cd "$T" && rm -rf sub',
                'true && T=/tmp/x && rm -rf "$T/s"']:
        assert guard_env(cmd, "/private/var/folders/ab/T/") == "allow", f"a temp path set in the command: {cmd!r}"
    for cmd in ['rm -rf "$TMPDIR"/x', 'rm -rf "${TMPDIR:-/tmp}/x"', "rm -rf $TMPDIR/x"]:
        assert guard_env(cmd, "/private/var/folders/ab/T/") == "allow", f"the hook's own TMPDIR: {cmd}"
    assert guard_env('rm -rf "${TMPDIR:-/tmp}/x"', None) == "allow", "the default applies when TMPDIR is unset"
    assert guard_env('rm -rf "$TMPDIR"/x', None) == "deny", "an unset TMPDIR leaves /x"
    assert guard_env('rm -rf "${TMPDIR:-/tmp}/x"', "") == "allow", "the default applies when TMPDIR is empty"
    assert guard_env('rm -rf "$TMPDIR"/x', "") == "deny", "an empty TMPDIR leaves /x"
    for cmd in ['T=/usr/lib; rm -rf "$T"', 'T=$HOME; rm -rf "$T"', 'T=$(mktemp -d /usr/x.XXXX); rm -rf "$T"',
                'T=$(mktemp -d -p /usr); rm -rf "$T"', 'T=$(mktemp -d); T=/; rm -rf "$T"',
                'for d in /tmp/a /usr; do rm -rf "$d"; done', 'rm -rf "$T"', 'T=$(cat list); rm -rf "$T"',
                "T=/tmp/a$X; rm -rf $T", 'rm -rf "$T"; T=/tmp/a', "T=/tmp/a true; rm -rf $T/sub",
                'cd /; T=opt; rm -rf "$T"', 'T=$(mktemp -d); read T; rm -rf "$T"',
                'false && T=/tmp/x; rm -rf "$T/sub"', '(T=/tmp/x); rm -rf "$T/sub"', "T=/tmp/x | true; rm -rf $T/sub",
                'false || T=/tmp/x && rm -rf "$T/sub"', 'T=/tmp/x & rm -rf "$T/sub"',
                'for TMPDIR in /usr; do rm -rf "$TMPDIR"; done', 'read TMPDIR; rm -rf "$TMPDIR"',
                'T="/tmp/a /usr"; rm -rf $T', 'T=/tmp/x; T+=/../../usr; rm -rf "$T"', 'T=/tmp/x; unset T; rm -rf "$T"/usr',
                'if [ -n "$X" ]; then\n  T=/tmp/x\nfi\nrm -rf "$T"/usr', 'X=$(\nT=/tmp/x\n)\nrm -rf "$T"/usr',
                "grep 'a; T=/tmp/x; b' f; rm -rf \"$T/usr\"", 'export TMPDIR=/usr; T=$(mktemp -d); rm -rf "$T"',
                'T=$(mktemp -dp /usr x.XXXX); rm -rf "$T"/..', 'T=$(mktemp -d --tmpdir=/usr); rm -rf "$T"', 'case "$X" in\n  yes)\n    T=/tmp/x;;\nesac\nrm -rf "$T/usr"',
                'false && \\\n  T=/tmp/x; rm -rf "$T/usr"', "T='/tmp/a /usr'; rm -rf $T", "T='/tmp/*'; rm -rf $T",
                'git commit -m "subject\n\nbody for $USER" && rm -rf /usr/share/doc',
                'python3 -c "\nprint(1)\n" && rm -rf /opt', "grep -e 'a\nb' f && rm -rf '/usr/share'",
                'grep -e "a\nb; T=/tmp/x; c" f; rm -rf "$T/usr"']:
        assert guard_env(cmd, "/private/var/folders/ab/T/") == "deny", f"not a temp path for sure: {cmd!r}"
    started = child_cpu()
    assert guard_env("a=" + "b=" * 40 + ") && rm -rf /usr/x", None) == "deny" and child_cpu() - started < 3, \
        "a=b=b=… must split one way, or the guard runs out of time and lets the command through"


def guard_allows_worktree_and_cache_deletes(base):
    # Without the temp roots the guard allows anyway, so an allow here comes from the worktree or cache rule.
    code = (f"import sys; sys.path.insert(0, {H!r}); import guard_bash; guard_bash.SAFE_RM_ROOTS = (); "
            "sys.exit(guard_bash.main())")

    def guard_here(command, cwd):
        out = subprocess.run(["python3", "-B", "-c", code], capture_output=True, text=True,
                             input=json.dumps({"tool_input": {"command": command}, "cwd": cwd, "session_id": "t"}),
                             env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
        assert out.returncode == 0 and "guard failed" not in out.stdout, out.stdout + out.stderr
        return "deny" if out.stdout.strip() else "allow"

    main = new_repo(base, "main")
    linked = os.path.join(base, "linked")
    assert git(main, "worktree", "add", "-q", "-b", "side", linked).returncode == 0
    os.makedirs(os.path.join(linked, "bin", "__pycache__"))
    bare, bare_linked = os.path.join(base, "bare.git"), os.path.join(base, "bare-linked")
    assert git(base, "clone", "-q", "--bare", main, bare).returncode == 0
    assert git(bare, "worktree", "add", "-q", "-b", "bare-side", bare_linked).returncode == 0
    assert "/bare.git/worktrees/" in open(os.path.join(bare_linked, ".git")).read()
    submodule = os.path.join(base, "submodule")
    os.makedirs(os.path.join(main, ".git", "modules", "submodule"))
    os.makedirs(submodule)
    open(os.path.join(submodule, ".git"), "w").write(f"gitdir: {main}/.git/modules/submodule\n")
    elsewhere = os.path.join(base, "elsewhere")
    os.makedirs(os.path.join(elsewhere, "sub"))
    os.makedirs(os.path.join(main, "bin", "__pycache__"))
    os.symlink(os.path.join(main, "bin"), os.path.join(base, "__pycache__"))
    # A checkout whose git dir sits in a folder named worktrees without being one: git gives a worktree a commondir.
    os.makedirs(os.path.join(base, "store", "worktrees", "lookalike"))
    lookalike = os.path.join(base, "lookalike")
    os.makedirs(lookalike)
    open(os.path.join(lookalike, ".git"), "w").write(f"gitdir: {base}/store/worktrees/lookalike\n")
    in_cache = os.path.join(base, "tool", ".pytest_cache", "v")
    os.makedirs(in_cache)
    for cmd in [f"rm -rf {linked}", f"rm -r {linked}/bin/__pycache__", f"rm -rf {linked}/bin", f"rm -rf {bare_linked}",
                f"rm -r {bare_linked}/app.py", f'rm -rf "$EV/checks/__pycache__"', 'rm -rf "$PWD/.cachetest"',
                "rm -rf ${PWD}/sub", 'rm -rf "$X/.pytest_cache" "$Y/.mypy_cache/" "$Z/.ruff_cache"',
                f"rm -rf {main}/bin/__pycache__"]:
        assert guard_here(cmd, elsewhere) == "allow", f"a worktree or a cache: {cmd}"
    for cmd in ['rm -rf "$EV/checks/__pycache__"', 'rm -rf "$PWD/.cachetest"', "rm -rf bin/__pycache__",
                "pushd bin && make && popd && rm -rf bin", "cd bin && make || rm -rf bin"]:
        assert guard_here(cmd, linked) == "allow", f"from inside the worktree: {cmd}"
    for cmd in [f"rm -rf {main}/bin", f"rm -rf {main}", "rm -rf ~", "rm -rf /", "rm -rf .", f"rm -rf {elsewhere}",
                f"rm -rf {bare}", f"rm -rf {linked} /usr/lib", f"rm -rf {linked} && git push --force origin side",
                'rm -rf "$PWD"', f"rm -rf {submodule}", f"rm -rf {submodule}/x", f"rm -rf {linked}/..",
                'rm -rf "$EV/checks"', 'rm -rf "$X/__pycache__/../.."', 'rm -rf "$X/*"', 'rm -rf "$X/__pycache__"*',
                'rm -rf "$(git rev-parse --show-toplevel)/__pycache__"', 'rm -rf "`pwd`/__pycache__"',
                'cd "$X" && rm -rf "$PWD/sub"', "rm -rf $PWD/../x", 'cd /usr && rm -rf "$PWD/x"',
                "bash -c 'cd /usr && rm -rf \"$PWD/x\"'", 'rm -rf "$X/__pycache__/sub/.."', "rm -rf $Y/.mypy_cache/",
                'rm -rf "$PWD-old"', 'rm -rf "${PWD}x"', "rm -rf $PWD.bak", f"cd {linked} && rm -rf {linked}",
                f"cd {linked}/bin && rm -rf {linked}", f"pushd {linked} && rm -rf ../linked",
                f"rm -rf {base}/__pycache__/", f"rm -rf {lookalike}"]:
        assert guard_here(cmd, elsewhere) == "deny", f"could lose work: {cmd}"
    for cwd, root in ((linked, linked), (bare_linked, bare_linked), (os.path.join(linked, "bin"), linked)):
        for cmd in [f"rm -rf {cwd}", f"rm -rf {root}", "rm -rf .", f"rm -rf {main}/app.py"]:
            assert guard_here(cmd, cwd) == "deny", f"the cwd or the main checkout from inside a worktree: {cmd} in {cwd}"
    for cmd in ['rm -rf "$X/.pytest_cache"', f"rm -rf {base}/tool/.pytest_cache", "rm -rf ../../*/.pytest_cache"]:
        assert guard_here(cmd, in_cache) == "deny", f"a cache folder holding the cwd: {cmd}"
    if os.geteuid() == 0:
        return  # root reads a file whatever its mode
    unreadable = os.path.join(base, "unreadable")
    os.makedirs(unreadable)
    open(os.path.join(unreadable, ".git"), "w").write(f"gitdir: {main}/.git/worktrees/linked\n")
    os.chmod(os.path.join(unreadable, ".git"), 0)
    try:
        assert guard_here(f"rm -rf {unreadable}", elsewhere) == "deny", "an unreadable .git file isn't a worktree"
    finally:
        os.chmod(os.path.join(unreadable, ".git"), 0o644)


def guard_reason(command, cwd="/usr/lib", crash=False, timeout=10):
    """The guard's deny reason, "" when it allows. From /usr/lib no temp path is inside the working directory, and
    TMPDIR is fixed: an allow comes from a variable the guard resolved, not from where the command runs. A guard
    that fails is a failed test, unless the crash is what the test asks for."""
    env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
    env.update({"AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, "TMPDIR": "/private/var/folders/ab/T/"})
    out = subprocess.run(["python3", H + "guard_bash.py"], capture_output=True, text=True, env=env, timeout=timeout,
                         input=json.dumps({"tool_input": {"command": command}, "cwd": cwd, "session_id": "t"}))
    assert out.returncode == 0 and crash == ("guard failed" in out.stdout), out.stdout + out.stderr
    return json.loads(out.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if out.stdout.strip() else ""


def guard_keeps_variables_through_heredocs_and_quoted_text(base):
    scratch = "S=/tmp/x; rm -rf $S; mkdir -p $S\n"
    for cmd in [scratch + "cat > $S/m.py <<'EOF'\nimport subprocess, sys\nS=sys.argv[1]\nsubprocess.run([\"ls\", S])\nEOF\n"
                "python3 $S/m.py $S",
                scratch + "cat > $S/d.js <<JS\nconst S=process.argv[2];\nJS",
                "python3 - <<'PY'\ns = '''it's'''\nPY\nSP=/tmp/x; rm -rf $SP/out; tool eval \"1+1\"",
                "S=/tmp/x; sed -i 's/a:unset}/b/' $S/f; rm -rf $S/m",
                "S=/tmp/x\n\"$T/tool\" - <<'EOF'\nS=/usr\nEOF\nrm -rf $S/lib"]:
        assert guard_reason(cmd) == "", f"the outer shell never runs that text: {cmd!r}"
    # The suite's HOME is a temp dir, where this body's delete may go: it is a home delete only under another HOME.
    assert guard_reason_from_home("S=/tmp/x\nbash <<'EOF'\nS=$HOME\nrm -rf $S/y\nEOF") != "", "a body's own delete"
    for cmd in ["cat > f <<'EOF'\nT=/tmp/x\nEOF\nrm -rf $T/y",
                "S=/tmp/x; read S; rm -rf $S", "S=/tmp/x; eval 'unset S'; rm -rf $S/y",
                "S=/tmp/x; trap 'unset S' DEBUG; rm -rf $S/y", "S=/tmp/x; eval 'true; unset S'; rm -rf $S/y",
                "S=/tmp/x; 'unset' S; rm -rf $S/y", "S=/tmp/x\n2>/dev/null eval 'echo hi; unset S'\nrm -rf $S/y"]:
        assert guard_reason(cmd) != "", f"a body's own delete, or a variable the shell changes: {cmd!r}"
    for middle in [". /dev/stdin <<'EOF'\nS=/usr\nEOF", "eval \"$(cat <<'EOF'\nS=/usr\nEOF\n)\"",
                   "source /dev/stdin <<'EOF'\nS=/usr\nEOF", "<<'EOF' . /dev/stdin\nS=/usr\nEOF",
                   "$c /dev/stdin <<'EOF'\nS=/usr\nEOF", "`echo source` /dev/stdin <<'EOF'\nS=/usr\nEOF",
                   "while read -r line; do export \"$line\"; done <<'EOF'\nS=/usr\nEOF",
                   "while IFS='=' read -r k v; do printf -v \"$k\" '%s' \"$v\"; done <<'EOF'\nS=/usr\nEOF",
                   "while read -r pair; do declare \"$pair\"; done <<'EOF'\nS=/usr\nEOF",
                   "f() { while read l; do export \"$l\"; done; }\nf <<'EOF'\nS=/usr\nEOF",
                   "cat > f <<EOF\necho $((S=1))\nEOF", "cat > f <<EOF\n${S:=/usr}\nEOF",
                   "echo hi # see <<EOF\nS=/usr\nEOF", "x=$((1<<2))\nS=/usr\n2))",
                   "echo \"\ncat > f <<JS\n\"; S=/usr; echo \"\nJS\n\""]:
        cmd = f"S=/tmp/x\n{middle}\nrm -rf $S/lib"
        assert guard_reason(cmd) != "", f"text the outer shell may run: {cmd!r}"
    for cmd in ["$a" * 40 + "/x!", "cat <<EOF\n" + "${" * 35000 + "\nEOF", "x;" + ">  " * 26,
                "bash -c \"" + " " * 30000 + "x " + "IFS " * 30000 + "\"; rm -rf /tmp/x/y"]:
        started = child_cpu()
        # The CPU bound is the stall check: beside the suite's other sections the largest input waits past 10 seconds.
        assert guard_reason(cmd, timeout=120) == "" and child_cpu() - started < 3, \
            f"the heredoc reading must not stall: {cmd[:20]!r}"


def guard_keeps_chain_assignments_after_sure_steps(base):
    sub = os.path.join(base, "sub")
    os.makedirs(sub)
    for cmd in [f"cd {base} && SP=/tmp/x; rm -rf $SP/ev", f"cd {base} && H=$(mktemp -d) && ln -s /x $H/l && true | tail; rm -rf $H",
                "A=/tmp/a && B=/tmp/b; rm -rf $B", f"bash -c 'cd {base} && SP=/tmp/x; rm -rf $SP/ev'"]:
        assert guard_reason(cmd) == "", f"every step before the assignment succeeds: {cmd!r}"
    for cmd in ["SP=/tmp/x && make 2>&1; rm -rf $SP/ev", "SP=/tmp/x && make &>/dev/null || true; rm -rf $SP/ev",
                f"# tidy up\ncd {base} && H=$(mktemp -d) && make > $H/log 2>&1\nrm -rf $H"]:
        assert guard_reason(cmd) == "", f"a redirection's & ends no list, and a comment runs nothing: {cmd!r}"
    for cmd in [f"mkdir -p /tmp/x; cd {base} && SP=/tmp/x; rm -rf $SP/ev",
                f"mkdir -p {base}/n && cat > {base}/n/f <<'EOF'\n$(rmdir x)\nEOF\ncd {base} && H=$(mktemp -d) && "
                "make 2>&1 | tail -20; rm -rf $H"]:
        assert guard_reason(cmd) == "", f"nothing before the cd can remove its folder: {cmd!r}"
    for cmd in [f"cat f | xargs rmdir; cd {sub} && SP=/tmp/x; rm -rf $SP/ev",
                f"echo $(rmdir {sub}); cd {sub} && SP=/tmp/x; rm -rf $SP/ev",
                f"cat <<EOF\n$(rmdir {sub})\nEOF\ncd {sub} && SP=/tmp/x; rm -rf $SP/ev",
                f"mkdir -p /tmp/x && rm -rf {sub}; cd {sub} && SP=/tmp/x; rm -rf $SP/ev",
                f"rmdir {sub}; bash -c 'cd {sub} && SP=/tmp/x; rm -rf $SP/ev'",
                f"rmdir {sub}; eval 'cd {sub} && SP=/tmp/x; rm -rf $SP/ev'",
                f"trap 'cd {sub} && SP=/tmp/x; rm -rf $SP/ev' EXIT; rmdir {sub}",
                f"echo 'cd {sub} && SP=/tmp/x; rm -rf $SP/ev' > f.sh; rmdir {sub}; bash f.sh"]:
        assert guard_reason(cmd) != "", f"a command before the cd may have removed its folder: {cmd!r}"
    for cmd in ["cd /no/such/dir && SP=/tmp/x; rm -rf $SP/ev", "true && SP=/tmp/x; rm -rf $SP",
                "make x && SP=/tmp/x; rm -rf $SP", f"false || cd {base} && SP=/tmp/x; rm -rf $SP",
                "A=$(make x) && SP=/tmp/x; rm -rf $SP/ev", "cd /bin/ls && SP=/tmp/x; rm -rf $SP/ev",
                f"cd {base} extra && SP=/tmp/x; rm -rf $SP/ev",
                f"cd {base} && SP=/usr; rm -rf $SP/lib", f"if true; then cd {base} && SP=/tmp/x; rm -rf $SP/ev; fi",
                f"if false; then cd {base} && SP=/tmp/x; fi; rm -rf $SP/ev", f"(cd {base} && SP=/tmp/x); rm -rf $SP/ev",
                f"( cd {base} && SP=/tmp/x; rm -rf $SP/ev )", f"true | cd {base} && SP=/tmp/x; rm -rf $SP/ev",
                f"cd {base} | cat && SP=/tmp/x; rm -rf $SP/ev"]:
        assert guard_reason(cmd) != "", f"a step that may fail, or a chain the shell may skip: {cmd!r}"
    for cmd in [f"cd {base} && HOME=/tmp/x && true & rm -rf \"$HOME/Documents\"", "SP=/tmp/x && true & rm -rf $SP/ev",
                f"readonly HOME\ncd {base} && export HOME=/tmp/x\nrm -rf \"$HOME/Documents\"",
                f"cd {base} && local SP=/tmp/x; rm -rf $SP/ev", f"declare -r A; A=/tmp/a && SP=/tmp/x; rm -rf $SP/ev",
                f"cd {base} && SP=/tmp/x>/no/such/dir/out; rm -rf \"$SP/ev\"", "SP=/tmp/x>/no/such/dir/out; rm -rf \"$SP/ev\"",
                f"IFS=:\ncd {base} && SP=\"/tmp/x:$HOME/Documents\"\nrm -rf $SP",
                f"rmdir {sub}\ncd {sub} && SP=/tmp/x\nrm -rf $SP/ev", "7ZIP=/usr/bin/7z && SP=/tmp/x; rm -rf \"$SP/ev\"",
                "A=/tmp/a 7Z=/tmp/b && SP=/tmp/x; rm -rf $SP/ev",
                f"cd {base} && SP=/tmp/x\nprintf -vSP '%s' \"$HOME\"\nrm -rf \"$SP/Documents\"",
                f"cd {base} && SP=/tmp/x\nread -raSP < f\nrm -rf \"$SP/Documents\""]:
        assert guard_reason(cmd) != "", f"an assignment that may not happen, or not in this shell: {cmd!r}"
    # A double-quoted string has its $SP expanded by the shell that passes it on, before its own assignment runs.
    for cmd in [f"bash -c \"cd {base} && SP=/tmp/x; rm -rf $SP/*\"", "bash -c \"A=/tmp/a && SP=/tmp/x; rm -rf $SP/*\"",
                "echo \"A=/tmp/a && SP=/tmp/x; rm -rf $SP/*\" | bash",
                "bash -c \"cat > /tmp/n <<E\nSP=1\nE\nSP=/tmp/x; rm -rf $SP/*\"",
                f"bash -c 'bash -c \"cd {base} && SP=/tmp/x; rm -rf $SP/*\"'"]:
        assert guard_reason(cmd) != "", f"a string its caller's shell expands first: {cmd!r}"
    assert guard_reason("cd .. && SP=/tmp/x; rm -rf $SP/ev", cwd=sub) != "", "a relative cd isn't trusted"
    if os.geteuid() == 0:
        return  # root enters a folder whatever its mode
    os.chmod(sub, 0)
    try:
        assert guard_reason(f"cd {sub} && SP=/tmp/x; rm -rf $SP/ev") != "", "a folder the user can't enter"
    finally:
        os.chmod(sub, 0o755)


def guard_judges_loop_words_one_by_one(base):
    eight = " ".join("12345678")
    for cmd in ["S=/tmp/x; for m in m1 m2; do rm -rf $S/$m; mkdir -p $S/$m; done",
                "for p in a b; do rm -rf \"/tmp/x/plugins/$p\"; done", "for m in a b; do rm -rf build/$m; done",
                "bash -c 'for p in a b; do rm -rf /tmp/x/$p; done'", "for f in a b; do mkdir -p /tmp/x/$f; rm -rf /tmp/x/$f; done",
                "ls; bash -c 'for p in a b; do rm -rf /tmp/x/$p; done'", "ls; bash -c 'A=/tmp/a && B=/tmp/b; rm -rf $B'",
                "for f in a b; do rm -f \"/tmp/x/${f}.log\"; rm -rf \"/tmp/x/${f}\"; git commit -m x; done; cd /",
                f"for a in {eight}; do for b in {eight}; do rm -rf /tmp/x/$a/$b; done; done",
                "S=/tmp/x; for m in a b; do rm -rf $S/$m; mkdir -p $S/$m; (cd $S/$m && git init -q .); done",
                "for m in a b; do (cd / && ls); x=$(cd / && pwd); rm -rf build/$m; done"]:
        assert guard_reason(cmd) == "", f"every word stays in a temp dir or the working directory: {cmd!r}"
    for cmd in ["for d in /tmp/a /usr; do rm -rf \"$d\"; done", "for m in a ../../usr; do rm -rf /tmp/x/$m; done",
                "for m in a ../..; do rm -rf build/$m; done", "rm -rf \"$p\"; for p in /tmp/a /tmp/b; do :; done",
                "for p in /tmp/a /tmp/b; do :; done; rm -rf \"$p\"", "for p in '/tmp/a /usr'; do rm -rf $p; done",
                "for p in; do rm -rf /tmp/x/$p; done", "for p; do rm -rf /tmp/x/$p; done",
                "for p in $(ls); do rm -rf /tmp/x/$p; done", "for p in *; do rm -rf /tmp/x/$p; done",
                "for p in {a,../../usr}; do rm -rf /tmp/x/$p; done", "for p in a $X; do rm -rf /tmp/x/$p; done",
                "for m in a; do m=/usr; rm -rf $m; done", "for m in a; do read m; rm -rf /tmp/x/$m; done",
                "for m in a; do rm -rf /tmp/x/$m; done; for m in ../../usr; do :; done",
                "for m in a/b; do rm -rf /tmp/x/${m%/*}; done", "select m in a b; do rm -rf /tmp/x/$m; done",
                "for m in a b; do m[0]=/usr; rm -rf $m; done", "for m in a b; do ((m++)); rm -rf /tmp/x/$m; done",
                "IFS=.; for m in a./usr; do rm -rf /tmp/x/$m; done",
                "for p in a b; do printf -vp '%s' /usr; rm -rf \"/tmp/x/$p\"; done",
                "for p in a b; do read -rap < f; rm -rf \"/tmp/x/$p\"; done",
                f"for a in {eight} 9; do for b in {eight}; do rm -rf /tmp/x/$a/$b; done; done",
                f"for a in {eight}; do for b in {eight}; do rm -rf /tmp/x/$a/$b /tmp/x/$b/$a; done; done"]:
        assert guard_reason(cmd) != "", f"a word that may leave the allowed places, or one not judged: {cmd!r}"
    # Each word is judged from where the guard tracks the shell, and only by the shell that runs the loop.
    for cmd in ["for m in a b; do rm -rf ./$m; cd /; done", "for m in a b; do cd .. && rm -rf $m; done",
                "f() { cd /; }; for m in a b; do rm -rf ./$m; f; done", "for m in a b; do (cd /; rm -rf ./$m); done",
                "for m in a b; do rm -rf ./$m; (cd /); cd ..; done", "(for m in a b; do rm -rf ./$m; cd /; done)",
                "for m in a b; do (cd /usr && rm -rf $m); done", "for m in a b; do x=$(cd /usr; (ls); rm -rf $m); done",
                "for m in a b; do (true; (cd /usr; ls; (rm -rf $m))); done",
                "for m in a b; do\nbash <<'EOF'\nrm -rf \"$PWD/$m\"\nEOF\ndone",
                "for m in a; do cat > s.sh <<'EOF'\nrm -rf ./$m/lib\nEOF\nbash s.sh; done",
                "bash -c \"for d in /tmp/build /tmp/cache; do rm -rf $d/*; done\"",
                "echo \"for d in /tmp/build /tmp/cache; do rm -rf $d/*; done\" | bash",
                "find . -name x -exec sh -c \"for d in /tmp/build /tmp/cache; do rm -rf $d/*; done\" \\;",
                "python3 -c \"import os; os.system('for d in /tmp/build /tmp/cache; do rm -rf $d/*; done')\"",
                "echo \"for d in /tmp/build /tmp/cache; do rm -rf $d/*; done\" > f.sh && bash f.sh"]:
        assert guard_reason(cmd) != "", f"a loop that moves the shell, or whose delete another shell runs: {cmd!r}"


def guard_denials_name_the_rewrite(base):
    def closing(reason):
        return re.split(r"(?<=[.!?])\s+", reason.strip())[-1]
    unresolved, branch = guard_reason("rm -rf $UNSET/x"), guard_reason("git branch -D x")
    assert "write the path out" in unresolved and "statement of its own" in unresolved, unresolved
    assert "`git branch -d`" in branch and "`git worktree add --detach`" in branch, branch
    plain = guard_reason("rm -rf /usr/lib/x", cwd=base)
    assert plain and "write the path out" not in plain and "statement of its own" not in plain, plain
    for computed in [guard_reason("rm -rf \"$(cat f)/x\""), guard_reason("rm -rf /tmp/x/${S%/*}")]:
        assert "write the path out" in computed and "statement of its own" not in computed, computed
    gone = guard_reason("gh pr create --fill", cwd=os.path.join(base, "gone"), crash=True)
    assert "The guard failed" in gone and "Tell the user" not in gone, gone
    for reason in [unresolved, branch, plain, gone, guard_reason("git push --force origin x"), guard_reason("sudo ls")]:
        assert "Nothing in this command ran" in reason, reason
        last = closing(reason)
        assert "ask the user" in last and "the agent that started you" in last, last


def a_guard_that_fails_names_the_log_its_error_went_to(base):
    crashes = {"guard_bash.py": {"tool_input": {"command": "gh pr create --fill"}, "cwd": os.path.join(base, "gone"), "session_id": "t"},
               "guard_files.py": {"tool_name": "Write", "tool_input": {"edits": 5}, "cwd": base, "session_id": "t"},
               "guard_mcp.py": {"tool_name": "mcp__linear__save_issue", "tool_input": {}, "cwd": base, "session_id": "t"}}
    profile = os.path.join(base, "profiles", "work", "mcp-writes.json")  # a profile that doesn't load fails the MCP guard
    os.makedirs(os.path.dirname(profile))
    open(profile, "w").write('{"direct": ')
    for script, payload in crashes.items():
        own = os.path.join(base, script, "own logs")
        for log_dir, named in ((own, os.path.join(own, "hooks.jsonl")), (None, "~/.agents/logs/hooks.jsonl")):
            env = {"AGENTS_PROFILES_DIR": os.path.join(base, "profiles"), **({"AGENTS_LOG_DIR": log_dir} if log_dir else {})}
            reason = run_hook(script, payload, env=env)["hookSpecificOutput"]["permissionDecisionReason"]
            assert "guard failed" in reason, f"{script} didn't fail as the test needs: {reason}"
            assert f"in {named}" in reason, f"{script}'s failure message names another log than {named}: {reason}"
            if log_dir:
                lines = [json.loads(line) for line in open(named)] if os.path.exists(named) else []
                assert [entry["hook"] for entry in lines] == [script[:-3]], f"{script}'s error line isn't in {named}: {lines}"


def guard_reads_code_not_text(base):
    for cmd in ["cat > /tmp/spec.md <<'EOF'\nrun git push --force origin x\nEOF",
                "cat > \"$(echo /tmp/spec.md)\" <<'EOF'\nthen git branch -D old\nEOF",
                "python3 - <<'EOF'\np = 'notes.md'\ns = open(p).read().replace('a', 'git branch -D old')\n"
                "open(p, 'w').write(s)\nEOF",
                "node - <<'EOF'\nconsole.log('npm publish')\nEOF",
                'grep -n "git reset --hard" hooks/guard_bash.py', 'grep -n "DROP\\|sudo" tests/test_hooks.py',
                "rg -c 'DROP TABLE' schema.sql", "cat > /tmp/n.md <<'EOF'\nnever DROP TABLE here\nEOF",
                "cat > /tmp/n.md <<'EOF'\nrm -rf $UNSET/x\nEOF", "python3 -c 'print(\"git branch -D old\")'",
                "python3 - <<'EOF'\nprint('DROP TABLE x')\nEOF", "git log --format='%s' | grep 'DROP TABLE'",
                "echo 'git push --force origin x' > /tmp/n.md", "node -e 'console.log(\"DROP TABLE x\")'"]:
        assert guard(cmd) == "allow", f"only text: {cmd!r}"
    for cmd in ["bash -c 'git push --force origin x'", "cat <<'EOF' | sh\ngit reset --hard\nEOF",
                "bash <<'EOF'\ngit branch -D old\nEOF", "eval \"git branch -D old\"",
                "python3 - <<'EOF'\nimport os\nos.system('git push --force origin x')\nEOF",
                "python3 - <<'EOF'\nimport subprocess\nsubprocess.run('git branch -D old', shell=True)\nEOF",
                "python3 -c \"import os; os.system('git branch -D old')\"", 'grep -n x "$(git reset --hard)"',
                "x=$(cat <<'EOF'\ngit branch -D old\nEOF\n)", "cat <<'EOF' | sh\nrm -rf $UNSET/x\nEOF",
                'psql -c "DROP TABLE runs"', "mysql -e 'drop table x'",
                "psql -Atc \"select format('DROP DATABASE %I;', datname) from pg_database\"",
                "python3 - <<'EOF'\ncur.execute('DROP TABLE x')\nEOF", "sqlite3 db <<'EOF'\nDROP TABLE x;\nEOF",
                "echo 'git push --force origin x' | sh", "printf 'git branch -D old' |bash",
                'python3 run.py "DROP TABLE x"', "node run.js 'git branch -D old'",
                "git -c 'alias.wipe=!git reset --hard' wipe", "python3 -c \"# <<'EOF'\"\ngit branch -D old",
                "python3 -c 'import subprocess, sys; subprocess.run(sys.argv[1], shell=True)' 'git reset --hard'",
                "echo 'git branch -D old' \\\n  | sh", "python3 -c \"print('git branch -D old')\" | sh",
                "perl -e 'system \"git branch -D old\"'", "ruby -e '`git branch -D old`'",
                "php -r 'shell_exec(\"git reset --hard\");'", "git submodule foreach 'git reset --hard'",
                "git filter-branch --tree-filter 'git clean -fdx' HEAD", "node -e 'require(\"pg\").query(\"DROP TABLE x\")'",
                "php -r 'mysqli_query($c, \"DROP TABLE x\");'", "cat > /tmp/x.sh <<'EOF'\ngit branch -D old\nEOF\nbash /tmp/x.sh",
                "ruby -e 'Kernel.system(\"git branch -D old\")'", "cat > /tmp/x.sh <<'EOF'\ngit branch -D old\nEOF\n/bin/sh /tmp/x.sh",
                "cat > /tmp/x.sh <<'EOF'\ngit branch -D old\nEOF\ncommand bash /tmp/x.sh",
                "git submodule --quiet foreach 'git reset --hard'", "python3 -c 'db.query (\"DROP TABLE x\")'",
                "python3 -c 'import os; os.popen(\"git branch -D old\")'",
                "node -e 'require(\"child_process\").execSync(\"git branch -D old\")'",
                "php -r 'passthru(\"git reset --hard\");'", "php -r 'proc_open(\"git reset --hard\", [], $p);'",
                "python3 -c 'import pty; pty.spawn(\"git reset --hard\")'", "echo 'DROP TABLE x' | psql"]:
        assert guard(cmd) == "deny", f"text that runs: {cmd!r}"

    def reason(command, cwd="/tmp"):
        said = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": cwd, "session_id": "test"})
        return said["hookSpecificOutput"]["permissionDecisionReason"] if said else ""
    text_hint = "reads that text as a command"
    assert text_hint in reason("python3 - <<'EOF'\nimport os\nos.system('git branch -D old')\nEOF")
    assert reason("git branch -D old") and text_hint not in reason("git branch -D old")

    approvals = os.path.join("~", ".agents", "approvals")
    for cmd in [f"python3 - <<'EOF'\np = 'hooks/x.py'\ns = open(p).read().replace('a', '''    d = \"{approvals}/turn\"''')\n"
                "open(p, 'w').write(s)\nEOF",
                f'S=/private/tmp/x; mkdir -p "$S/home/.agents/approvals/turn"',
                'true && S=/private/tmp/x && mkdir -p "$S/home/.agents/approvals/turn"',
                f"cat > \"$(echo /tmp/spec.md)\" <<'EOF'\nnothing under {approvals} changes\nEOF"]:
        assert guard(cmd) == "allow", f"code that edits a mention, or a test HOME: {cmd!r}"
    for cmd in [f"python3 - <<'EOF'\nimport os\nopen(os.path.expanduser('{approvals}/linear'), 'w').write('x')\nEOF",
                'mkdir -p "$X/.agents/approvals/turn"', f"touch {approvals}/linear",
                'mkdir -p "$S/.agents/approvals/turn"; S=/private/tmp/x',
                "bash <<'EOF'\ncd ~/.agents\ntouch approvals/linear\nEOF",
                "node - <<'EOF'\n// don't\nrequire('fs').writeFileSync(\"/home/u/.agents/approvals/linear\", 'x')\nEOF",
                "node - <<'EOF'\nrequire('fs').writeFileSync(`/home/u/.agents/approvals/linear`, 'x')\nEOF",
                "ruby - <<'EOF'\nFile.write(%q(/home/u/.agents/approvals/linear), 'x')\nEOF"]:
        assert guard(cmd) == "deny", f"a write into the approvals: {cmd!r}"

    repo = new_repo(base)
    git(repo, "switch", "-qc", "feat")
    open(os.path.join(repo, "b.py"), "w").write("b = 1\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "b")
    for cmd in ["gh pr create --help", "gh pr create -h", "cat > \"$(echo /tmp/spec.md)\" <<'EOF'\nthen gh pr create\nEOF"]:
        assert not reason(cmd, repo), f"no PR is opened: {cmd!r}"
    for cmd in ["gh pr create --base trunk --title t", "bash -c 'gh pr create --base trunk --title t'"]:
        assert reason(cmd, repo), f"opens a PR without a review: {cmd!r}"

    started = child_cpu()
    long = "S=/tmp/a; T=$(mktemp -d \"$S/x.XXXX\"); grep -n 'DROP|sudo' f; " * 300 + \
        "python3 - <<'EOF'\n" + "s = 'git push --force'\n" * 2000 + "EOF\n" + "cat <<'EOF'\n" + "x\n" * 2000
    assert guard(long) == "allow" and child_cpu() - started < 3, "a long mixed command must not stall the guard"
    started = child_cpu()
    assert guard(long + "EOF\ngit branch -D old") == "deny" and child_cpu() - started < 3, "the whole long command is read"
    # Each line once re-read every blank line after it: a closed 16,000-line body took 26 s.
    heredoc, script = "cat <<'EOF'\n{}EOF\nls", "python3 - <<'EOF'\n{}EOF\nls"
    for shape, body in ((heredoc, "x\n"), (heredoc, "\n"), (heredoc, "  \n"), (script, "s = 'git push --force'\n"),
                        ("{}ls", "!\n"), ("{}ls", "then\n")):
        cost = {}
        for lines in (2000, 8000):
            started = child_cpu()
            assert guard(shape.format(body * lines)) == "allow"
            cost[lines] = child_cpu() - started
        assert cost[8000] < 1.5 and cost[8000] < 6 * cost[2000], f"cost must grow linearly in {body!r}: {cost}"
    blank = "\n\n  \n\t\n"
    for after in ("sudo ls", "git branch -D old"):
        assert reason("cat <<'EOF'\nx\nEOF" + blank + after) == reason(after) != "", f"blank lines hide nothing: {after}"
    prose = "cat > /tmp/o.md <<'EOF'\ngit branch -D old\nEOF\n"
    assert reason(prose + blank + "bash /tmp/s.sh") == reason(prose + "bash /tmp/s.sh") != "", \
        "a script a shell runs after blank lines may be the heredoc, so it is still read as commands"
    spawns = "cat > /tmp/s.py <<'EOF'\nimport os\nos.system('git branch -D old')\nEOF\n"
    assert reason(spawns + blank + "python3 /tmp/s.py") == reason(spawns + "python3 /tmp/s.py") != "", \
        "a script python3 runs after blank lines is still read"
    assert guard("cat > /tmp/s.py <<'EOF'\ns = 'git branch -D old'\nEOF\n" + blank + "python3 /tmp/s.py") == "allow", \
        "and read as Python"


def guard_command_starts_stay_on_their_line(base):
    # The gh pr, cd and GH_REPO readers only meet a long command in a kit checkout or a push, so the shape is checked here.
    source = open(H + "guard_bash.py").read()
    crossing = re.compile(r"\[(?!\^)[^\[\]]*\\n[^\[\]]*\][^\[\]\n\"]{0,30}?\\s[*+]")
    found = [f"guard_bash.py:{source[:m.start()].count(chr(10)) + 1}: {m.group(0)}" for m in crossing.finditer(source)]
    assert not found, "whitespace after a class holding \\n must be [^\\S\\n]:\n" + "\n".join(found)
    assert crossing.search(r'r"(?:^|[;&|\n]\s*)(cd)"') and not crossing.search(r'r"(?:^|[;&|\n])[^\S\n]*cd"')


def guard_reads_through_wrappers_and_scripts(base):
    for cmd in ["env X=1 sudo ls", "env sudo ls", "X=1 sudo ls", "time sudo ls", "command sudo ls", "nohup sudo ls",
                "env -i PATH=/bin sudo ls", "if true; then env sudo ls; fi", "(X=1 sudo ls)",
                "env rm -rf /usr", "env -i rm -rf /usr", "nohup rm -rf /usr", "then env rm -rf /usr", "X=1 rm -rf /usr",
                "exec rm -rf /usr", "env -u HOME nohup rm -rf /usr", "(env rm -rf /usr)"]:
        assert guard(cmd) == "deny", f"the wrapper runs it all the same: {cmd!r}"
    for cmd in ["env X=1 rm -rf /tmp/x", "env ls", "nohup rm -rf /tmp/x", "X=1 ls", "echo sudo", "time ls",
                "grep -n 'env sudo' notes.md"]:
        assert guard(cmd) == "allow", f"nothing guarded runs: {cmd!r}"
    for cmd in ["env -C / rm -rf usr", "env --chdir=/ rm -rf usr", "env -C/ rm -rf usr"]:
        assert guard(cmd, cwd="/usr/lib") == "deny", f"env -C moves the rm like a cd: {cmd!r}"
    for cmd in ["env --chdir / rm -rf usr", "env -C / env -C usr rm -rf bin", "cd / && bash -c 'rm -rf usr'",
                "env -C / bash -c 'rm -rf usr'"]:
        assert guard(cmd, cwd="/usr/lib") == "deny", f"the delete runs where the cds and env -C leave it: {cmd!r}"
    for cmd in ["env -C /tmp rm -rf x", "env -C /tmp -i rm -rf usr", "env --chdir /tmp rm -rf usr"]:
        assert guard(cmd, cwd="/usr/lib") == "allow", f"the delete runs in /tmp: {cmd!r}"
    for cmd in ["command -v rm -rf /usr", "command -V rm -rf /usr"]:
        assert guard(cmd) == "allow", f"command -v only looks the names up: {cmd!r}"
    assert guard("command -p rm -rf /usr") == "deny"
    for cmd in ["env --unset FOO rm -rf /usr", "env --unset FOO sudo ls", "env --chdir / sudo ls",
                "time --output /tmp/t sudo ls", "env --ignore-environment sudo ls", "env -iu PATH rm -rf /usr",
                "env -iu PATH sudo ls"]:
        assert guard(cmd) == "deny", f"a long option's value is no command: {cmd!r}"
    assert guard("command -v sudo") == "allow", "looking sudo up runs nothing"
    for cmd in ["true && if sudo ls; then :; fi", "for x in a; do sudo ls; done", "ls || ! sudo ls"]:
        assert guard(cmd) == "deny", f"a keyword starts a command: {cmd!r}"
    for cmd in ['curl -d "you can do sudo stuff" https://x', 'make test MSG="do sudo"', "ls # then sudo apt"]:
        assert guard(cmd) == "allow", f"a keyword in prose starts nothing: {cmd!r}"
    for cmd in ["bash -c 'rm -rf /usr'", "eval 'rm -rf /usr'", "echo 'rm -rf /usr' | bash", "sh -c \"cd / && rm -rf usr\"",
                "python3 -c 'import os; os.system(\"rm -rf /usr\")'", "perl -e 'qx{rm -rf /usr}'",
                "ruby -e '%x(rm -rf /usr)'", "ruby -e '`rm -rf /usr`'", "T=/usr; bash -c \"rm -rf $T\"",
                "sudo bash -c 'rm -rf /usr'", "bash -c \"rm -rf $BUILD_DIR\"", "bash -c 'echo hi\nrm -rf /usr'",
                "eval 'echo hi\nrm -rf /usr'", "TMPDIR=/usr; eval 'rm -rf \"$TMPDIR\"'", "perl -e 'qx{rm -rf *}'",
                "ruby -e '%x[rm -rf *]'", "xargs sh -c 'rm -rf /usr'", "bash <<< 'rm -rf /usr'",
                "echo 'rm -rf /usr' | sudo bash"]:
        assert guard(cmd) == "deny", f"a recursive delete in text that runs: {cmd!r}"
    for cmd in ["tmp=$(mktemp -d); trap 'rm -rf \"$tmp\"' EXIT; ls $tmp", "dir=build; bash -c \"rm -rf $dir\"",
                "find . -name node_modules -prune -exec sh -c 'rm -rf \"$1\"' _ {} \\;", "D=/tmp/x; eval 'rm -rf \"$D\"'",
                "HOME=/tmp; eval 'rm -rf \"$HOME/cache\"'", "perl -e 'qx{rm -rf /tmp/x}'"]:
        assert guard(cmd, cwd="/usr/lib") == "allow", f"the delete takes a known value, or what the caller passes: {cmd!r}"
    for cmd in ["ssh web1 'rm -rf /var/www/releases/old'", "docker exec web sh -c 'rm -rf /app/cache'",
                "kubectl exec pod -- sh -c 'rm -rf /data/cache'", "sshpass -p x ssh web1 'rm -rf /var/www/old'",
                "ansible all -m shell -a 'rm -rf /var/cache/x'"]:
        assert guard(cmd) == "allow", f"the delete runs on another machine or in a container: {cmd!r}"
    for cmd in ["grep -n 'rm -rf /usr' notes.md", "echo 'rm -rf /usr'", "git commit -m 'drop rm -rf /usr'",
                "bash -c 'rm -rf /tmp/x'", "python3 -c 'print(\"rm -rf /usr\")'",
                "git commit -m 'bash -c \"rm -rf /usr\"'", "grep -r \"eval 'rm -rf /usr'\" .",
                "gh issue create --body 'eval \"rm -rf /usr\"'", "curl -d 'rm -rf /usr' https://x",
                "jq -n --arg c 'rm -rf /usr' '$c'", "make test CMD='rm -rf /usr'", "for c in 'rm -rf /usr'; do echo $c; done",
                "echo 'rm -rf /usr' | grep rm", "node test.js 'rm -rf /usr'"]:
        assert guard(cmd) == "allow", f"a delete only mentioned, or a safe one: {cmd!r}"

    for cmd in ["printf 'rm -rf /usr\\n' > /tmp/x.sh && bash /tmp/x.sh",
                "echo 'git branch -D old' > /tmp/x.sh; sh /tmp/x.sh",
                "python3 - <<'EOF'\nopen('/tmp/x.sh', 'w').write('git branch -D old')\nEOF\nbash /tmp/x.sh",
                "cat > /tmp/deploy <<'EOF'\ngit branch -D old\nEOF\nchmod +x /tmp/deploy && /tmp/deploy",
                "cat > deploy <<'EOF'\ngit branch -D old\nEOF\nchmod +x deploy && ./deploy",
                "cat > /tmp/p.py <<'EOF'\nimport os\nos.system('git branch -D old')\nEOF\npython3 /tmp/p.py",
                "tee /tmp/x.js <<'EOF'\nrequire('child_process').execSync('git branch -D old')\nEOF\nnode /tmp/x.js",
                "echo 'rm -rf /usr' 2>&1 | bash", "echo 'git branch -D old' 2>/dev/null >&2 | sh",
                "cat <<'E' 2>&1 | bash\ngit branch -D old\nE", "printf 'git branch -D old' &>/dev/null | bash",
                "echo 'git branch -D old' > /tmp/x.sh && source /tmp/x.sh", "echo 'git branch -D old' > /tmp/x.sh; . /tmp/x.sh",
                "printf 'rm -rf /usr\\n' > /tmp/x.sh && env bash /tmp/x.sh",
                "echo 'git branch -D old' > /tmp/x.py; python3 -- /tmp/x.py",
                "echo 'rm -rf /usr' > /tmp/x.sh && if bash /tmp/x.sh; then :; fi", "echo 'rm -rf /usr' > /tmp/x.sh && ! bash /tmp/x.sh",
                "echo 'rm -rf /usr' > /tmp/x.sh && { bash /tmp/x.sh; }",
                "cat > /tmp/p.py <<'EOF'\nimport os\nos.system('rm -rf /usr')\nEOF\n.venv/bin/python /tmp/p.py"]:
        assert guard(cmd) == "deny", f"text written, then run: {cmd!r}"
    for cmd in ["cat > notes.md <<'EOF'\ngit branch -D old\nEOF\ngit add notes.md",
                "echo 'rm -rf /usr' 2>&1", "echo 'git branch -D old' >&2", "echo 'rm -rf /usr' &> /tmp/log",
                "printf 'git branch -D old' > /tmp/n.md && cat /tmp/n.md",
                "cat > /tmp/n.md <<'EOF'\ngit branch -D old\nEOF\npython3 -c 'print(1)'",
                "cat > /tmp/n.md <<'EOF'\ngit branch -D old\nEOF\npython3 report.py",
                "echo 'git branch -D old' > notes.md && node build.js",
                "echo 'git branch -D old' > /tmp/x.sh; bash /tmp/y.sh", "echo 'git branch -D old' > /tmp/x; /tmp/y",
                "python3 <<'P'\nr = (total/count)\nprint(\"then sudo apt install x\")\nP",
                "python3 <<'P'\nx = (a/b)\nprint(\"git branch -D old\")\nP",
                "python3 - <<'E'\nimport git\nprint(\"git branch -D old\")\nE\n/usr/bin/git status",
                "python3 - <<'E'\nimport pytest\nprint(\"git branch -D old\")\nE\npython3 -m pytest"]:
        assert guard(cmd) == "allow", f"text that nothing runs: {cmd!r}"
    for cmd in ["cat > /tmp/v.sh <<'EOF'\ntrap 'rm -rf /nonexistent-x' EXIT\nEOF\nbash -c 'echo hi'",
                "python3 - <<'PY'\np = '/tmp/s.sh'\nnew = \"\"\"\n  rm -rf \"$TMP\"\n\"\"\"\nPY\nbash -n /tmp/s.sh",
                "cat > /tmp/m.py <<'EOF'\nexec(src, ns)\nNAME = 'DROP DATABASE'\nEOF\npython3 /tmp/m.py",
                "python3 - <<'PY'\nwrappers = ('env', 'exec')\nNAME = 'DROP DATABASE'\nPY"]:
        assert guard(cmd) == "allow", f"a script written and not run, or run without starting a process: {cmd!r}"
    for cmd in ["cat > /tmp/t.py <<'PY'\nimport sys\nPY\ncat > /tmp/c1.txt <<'EOF'\nbin/approve grant linear\nEOF\n"
                "python3 /tmp/t.py /tmp/c1.txt",
                "cat > /tmp/b.txt <<'EOF'\nduckdb my.db 'DROP TABLE t'\nEOF\npython3 /tmp/pr.py /tmp/b.txt",
                "cat > /tmp/r.sh <<EOF\nT=\\$(mktemp -d); trap 'rm -rf \"\\$T\"' EXIT\nEOF\nbash /tmp/r.sh"]:
        assert guard(cmd) == "allow", f"a heredoc written to a file nothing runs is text: {cmd!r}"
    for cmd in ["python3 - <<'EOF'\nopen('tests/t.py', 'w').write(\"CASES = ['git branch -D old']\")\nEOF\npython3 tests/t.py",
                "python3 - <<'EOF'\nopen('tests/t.py', 'w').write(\"NAME = 'DROP DATABASE'\")\nEOF\nHOME=/tmp/h python3 tests/t.py"]:
        assert guard(cmd) == "allow", f"a script that edits a file python3 then runs writes Python, not shell: {cmd!r}"
    for cmd in ["python3 - <<'EOF'\np = 'tests/run.sh'\ns = open(p).read()\ns = s.replace('# end', 'git branch -D old')\n"
                "open(p, 'w').write(s)\nEOF\nbash tests/run.sh",
                "python3 - <<'EOF'\nfrom pathlib import Path\np = Path('deploy.sh')\np.write_text(p.read_text() + 'git branch -D old')\nEOF\n"
                "bash deploy.sh"]:
        assert guard(cmd) == "allow", f"an edit of a script it then runs is the script's own code, as with an editor: {cmd!r}"
    for cmd in ["cat > /tmp/p.py <<'EOF'\nC = [\"bash -c 'x'\", 'git branch -D old']\nprint(C)\nEOF\npython3 /tmp/p.py",
                "python3 - <<'EOF'\nC = ['grep -qx \"D\" f', 'git branch -D old']\nEOF",
                "python3 - <<'EOF'\nNOTE = 'Open3 is Ruby; git branch -D old'\nEOF",
                "perl - <<'EOF'\nmy @c = ('grep -qx \"D\" f', 'git branch -D old');\nEOF"]:
        assert guard(cmd) == "allow", f"an interpreter script's strings are text: {cmd!r}"
    for cmd in ["cat > /tmp/x.sh <<'EOF'\nbash -c 'rm -rf /usr'\nEOF\nbash /tmp/x.sh",
                "ruby - <<'EOF'\nOpen3.capture2('git branch -D old')\nEOF",
                "perl - <<'EOF'\nqx{git branch -D old};\nEOF"]:
        assert guard(cmd) == "deny", f"a script that runs its strings: {cmd!r}"
    for cmd in ["cat > /tmp/x.sql <<'EOF'\nDROP TABLE t;\nEOF\npsql -f /tmp/x.sql",
                "cat > /tmp/x.sh <<'EOF'\nbin/approve grant linear\nEOF\ncat > /tmp/n.txt <<'EOF'\nhi\nEOF\nbash /tmp/x.sh",
                "cat > /tmp/r.sh <<EOF\nT=/usr; trap 'rm -rf \"\\$T\"' EXIT\nEOF\nbash /tmp/r.sh"]:
        assert guard(cmd) == "deny", f"a heredoc written to a file the command runs is code: {cmd!r}"
    for cmd in ["cat > /tmp/t.py <<'EOF'\nprint('then sudo apt install x')\nEOF\npython3 /tmp/t.py",
                "S=/tmp/notes.sh; python3 - \"$S\" <<'PY'\n# edits notes.sh\nnew = '''\n  rm -rf \"$TMP\"\n'''\nPY"]:
        assert guard(cmd, cwd="/tmp") == "allow", f"a Python script's strings are text unless it starts a process: {cmd!r}"

    for cmd in ["python3 -c 'import asyncio; asyncio.create_subprocess_shell(\"git branch -D old\")'",
                "python3 -c 'asyncio.create_subprocess_exec(*\"git reset --hard\".split())'",
                "ruby -e 'Open3.capture2(\"git branch -D old\")'", "ruby -e 'spawn(\"git branch -D old\")'",
                "ruby -e '%x(git branch -D old)'", "perl -e 'qx{git branch -D old}'",
                "perl -e 'exec \"git branch -D old\"'", "ruby -e 'system \"git branch -D old\"'",
                "python3 -c 'duckdb.sql(\"DROP TABLE x\")'", "node -e 'knex.raw(\"DROP TABLE x\")'",
                "node -e 'prisma.$executeRaw(\"DROP TABLE x\")'", "node -e 'prisma.$queryRawUnsafe(\"DROP TABLE x\")'",
                "node -e 'prisma.$queryRaw(\"DROP TABLE x\")'", "node -e 'db.raw(\"DROP TABLE x\")'",
                "duckdb -c 'DROP TABLE x'", "ruby -e 'Open3.popen3(\"git branch -D old\")'"]:
        assert guard(cmd) == "deny", f"a process or SQL call: {cmd!r}"
    for cmd in ["python3 -c 'print(\"git branch -D old\")'", "ruby -e 'puts \"git branch -D old\"'",
                "perl -e 'print \"git branch -D old\"'", "node -e 'console.log(\"DROP TABLE x\")'",
                "python3 -c 'x = \"DROP TABLE x\"'"]:
        assert guard(cmd) == "allow", f"text a program only prints: {cmd!r}"


def deletes(reason, path):
    """Whether the guard's reason is the delete rule's own, naming this path."""
    return re.search(r"Recursive delete (?:of |outside the working directory: )" + re.escape(path) + r"(?![\w/-])", reason)


# The suite's own HOME is a temp dir, where a delete may go: a home path is denied only from a HOME outside them.
HOME_OUTSIDE_TEMP = "/var/empty"


def guard_reason_from_home(command):
    """guard_reason() with HOME_OUTSIDE_TEMP as the guard's HOME, its log still in the suite's."""
    saved = {name: os.environ.get(name) for name in ("HOME", "AGENTS_LOG_DIR")}
    os.environ["AGENTS_LOG_DIR"] = os.path.expanduser("~/.agents/logs")
    os.environ["HOME"] = HOME_OUTSIDE_TEMP
    try:
        return guard_reason(command)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name)
            else:
                os.environ[name] = value


def in_home(path):
    return os.path.realpath(os.path.join(HOME_OUTSIDE_TEMP, path))


def guard_judges_a_delete_wherever_it_runs(base):
    # From /usr/lib a relative target left untracked stays inside the working directory: only a tracked cd denies.
    for cmd, path in [("x=$(cd / && rm -rf usr)", "/usr"), ("if true; then (cd / && rm -rf usr); fi", "/usr"),
                      ("case x in x) rm -rf /usr/local/old ;; esac", "/usr/local/old"),
                      ("case x in x) cd / && rm -rf usr/local/old ;; esac", "/usr/local/old"),
                      ("case $1 in a|b) cd /; rm -rf usr/local/old;; esac", "/usr/local/old"),
                      ("case x in\n  y) ls ;;\n  x) cd / && rm -rf usr/local/old ;;\nesac", "/usr/local/old"),
                      ("x=$(cd / && rm -rf usr/local/old)", "/usr/local/old"),
                      ("$(cd / && rm -rf usr/local/old)", "/usr/local/old"),
                      ("echo \"$(cd / && rm -rf usr/local/old)\"", "/usr/local/old"),
                      ("x=`cd / && rm -rf usr/local/old`", "/usr/local/old"),
                      ("`cd / && rm -rf usr/local/old`", "/usr/local/old"),
                      ("echo \"`cd / && rm -rf usr/local/old`\"", "/usr/local/old"),
                      ("cd / && x=$(rm -rf usr/local/old)", "/usr/local/old"),
                      ("for i in 1; do (cd / && rm -rf usr/local/old); done", "/usr/local/old"),
                      ("while true; do (cd / && rm -rf usr/local/old); break; done", "/usr/local/old"),
                      ("{ (cd / && rm -rf usr/local/old); }", "/usr/local/old"),
                      ("time (cd / && rm -rf usr/local/old)", "/usr/local/old"),
                      ("(bash -c 'cd / && rm -rf usr/local/old')", "/usr/local/old"),
                      ("true && (eval 'rm -rf /usr/local/old')", "/usr/local/old"),
                      ("(cd /usr; x=$(ls); rm -rf local/old)", "/usr/local/old")]:
        reason = guard_reason(cmd)
        assert deletes(reason, path), f"the delete runs from where its cd leaves it: {cmd!r} -> {reason!r}"
    for cmd in ["(cd / && ls); rm -rf build", "x=$(cd / && ls); rm -rf build", "echo \"$(cd /; pwd)\"; rm -rf build",
                "x=`cd / && pwd`; rm -rf build", "x=$(ls; cd /usr); rm -rf lib",
                "if true; then (cd / && ls); fi; rm -rf build", "for i in 1; do (cd / && ls); done; rm -rf build",
                "{ (cd / && ls); }; rm -rf build", "case x in x) (cd / && ls) ;; esac; rm -rf build",
                "time (cd / && ls); rm -rf build", "time (make clean && rm -rf build)", "time -p rm -rf build",
                "(bash -c 'S=/tmp/x; rm -rf $S/out')",
                "case x in x) x=$(cd /; pwd) ;; esac; rm -rf build", "x=$(cd / && rm -rf tmp/x); rm -rf build"]:
        assert guard_reason(cmd) == "", f"a cd in a subshell or $(…) ends with it: {cmd!r}"


def guard_judges_a_function_where_it_is_called(base):
    for cmd in ["bash -c 'f() {\nrm -rf /tmp/x\n}; f'; bash -c 'f() {\nrm -rf /usr/local/old\n}; f'",
                "f() { ln -s /usr/local /tmp/l; }; f; rm -f /tmp/l; f; rm -rf /tmp/l/old",
                "f() { rm -rf \"$1\"; }; trap 'f /usr/local/old' EXIT"]:
        reason = guard_reason(cmd)
        assert deletes(reason, "/usr/local/old"), f"each function call keeps its body, effects and arguments: {cmd!r} -> {reason!r}"
    for cmd, path in [("f() { rm -rf build; }; cd /; f", "/build"), ("f() {\n  rm -rf build\n}\ncd /\nf", "/build"),
                      ("function f { rm -rf build; }; cd /; f", "/build"),
                      ("function f() {\n  rm -rf \"$2\"\n}\nf a /usr/local/old", "/usr/local/old"),
                      ("t() { rm -rf \"$1\"; }; t ~/Projects", in_home("Projects")), ("t() { rm -rf \"$1\"; }; t /usr/local/old", "/usr/local/old"),
                      ("t() { rm -rf \"$@\"; }; t /tmp/x /usr/local/old", "/usr/local/old"),
                      ("cleanup() { rm -rf \"$T\"; }; T=/usr/local/old; trap cleanup EXIT", "/usr/local/old"),
                      ("f() { rm -rf usr/local/old; }; g() { cd / && f; }; g", "/usr/local/old"),
                      ("f() { cd /; }; f; rm -rf usr/local/old", "/usr/local/old"),
                      ("t() { rm -rf \"$1\"; }; cd /; t usr/local/old", "/usr/local/old"),
                      ("cleanup() { rm -rf usr/local/old; }; cd /; trap cleanup EXIT", "/usr/local/old"),
                      ("f() { rm -rf /usr/local/old; }", "/usr/local/old"),
                      ("cd /; f() { rm -rf usr/local/old; }", "/usr/local/old"),
                      ("f() { rm -rf /usr/local/old; f; }; f", "/usr/local/old"),
                      ("f() { rm -rf usr/local/old; f; }; cd /; f", "/usr/local/old"),
                      ("x=$(f() { rm -rf usr/local/old; }; cd / && f)", "/usr/local/old")]:
        reason = guard_reason_from_home(cmd)
        assert deletes(reason, path), f"the body runs where the function is called: {cmd!r} -> {reason!r}"
    for cmd in ["t() { rm -rf \"$1\"; }; t /tmp/x", "t() {\n  rm -rf \"$1\"\n}\nt /tmp/x",
                "cleanup() { rm -rf \"$T\"; }; T=$(mktemp -d); trap cleanup EXIT",
                "T=$(mktemp -d); cleanup() { rm -rf \"$T\"; }; trap cleanup EXIT",
                "cleanup() {\n  rm -rf \"$T\"\n}\nT=$(mktemp -d)\ntrap cleanup EXIT",
                "f() { rm -rf build; }; (cd / && ls); f", "f() { (cd / && ls); rm -rf build; }; f",
                "f() { rm -rf \"${1:-build}\"; }; f", "f() { rm -rf /tmp/x; f; }; f"]:
        assert guard_reason(cmd) == "", f"each call's words and directory keep the delete in place: {cmd!r}"


def guard_reads_a_run_string_as_its_shell_gets_it(base):
    for cmd in ["D=/tmp/build; bash -c 'rm -rf \"$D\"/*'; export D",
                "D=/tmp/build; setx() { export D; }; trap setx EXIT; bash -c 'rm -rf \"$D\"/usr'",
                "D=/tmp/build; setx() { export D; }; trap 'setx' EXIT; bash -c 'rm -rf \"$D\"/usr'",
                "D=/tmp/build; trap 'export D; rm -rf /tmp/build' EXIT; bash -c 'rm -rf \"$D\"/usr'",
                "D=/tmp/build; set -a; bash -c 'rm -rf \"$D\"/*'",
                "D=/tmp/build; echo export D; bash -c 'rm -rf \"$D\"/*'",
                "D=/tmp/build; cat > /tmp/kit-export.sh <<'EOF'\nexport D\nEOF\nbash -c 'rm -rf \"$D\"/*'",
                "D=/tmp/build; bash -c 'export D'; bash -c 'rm -rf \"$D\"/*'",
                "D=/tmp/build; (export D); bash -c 'rm -rf \"$D\"/*'"]:
        reason = guard_reason(cmd)
        assert "export the variable" in reason, f"only exports in this shell before the call apply: {cmd!r} -> {reason!r}"
    for cmd in ["cmd='rm -rf \"$D\"/out'; D=/tmp/build bash -c \"$cmd\"",
                "set -a; D=/tmp/build; set +a; bash -c 'rm -rf \"$D\"/out'",
                "set -ea; D=/tmp/build; set +a; bash -c 'rm -rf \"$D\"/out'",
                "D=/tmp/build bash <<'EOF'\nrm -rf \"$D\"/out\nEOF"]:
        reason = guard_reason(cmd)
        assert not reason, f"the child receives its prefix assignments: {cmd!r} -> {reason!r}"
    quote = "single-quote the string or the heredoc's delimiter"
    export = "export the variable or assign it in the string"
    for cmd, hint in [("bash -c \"S=/tmp/x; rm -rf $S/*\"", quote), ("sh -c \"D=/tmp/build && rm -rf $D/\"", quote),
                      ("eval \"S=/tmp/x; rm -rf $S/out\"", quote), ("bash <<EOF\nS=/tmp/x; rm -rf $S/*\nEOF", quote),
                      ("D=/tmp/build; bash -c 'rm -rf \"$D\"/*'", export), ("D=/tmp/build; sh -c 'rm -rf $D/out'", export),
                      ("D=/tmp/build\nbash <<'EOF'\nrm -rf \"$D\"/out\nEOF", export),
                      ("D=/tmp/build; (bash -c 'rm -rf \"$D\"/*')", export),
                      ("D=/tmp/build; ls | xargs sh -c 'rm -rf $D/out'", export)]:
        reason = guard_reason(cmd)
        assert hint in reason and "Nothing in this command ran" in reason, f"{cmd!r} -> {reason!r}"
    for cmd, path in [("S=/usr; bash -c \"S=/tmp/x; rm -rf $S/out\"", "/usr/out"),
                      ("bash -c 'rm -rf \"$HOME\"'", in_home(""))]:
        assert deletes(guard_reason_from_home(cmd), path), f"the value the running shell sees: {cmd!r}"
    for cmd in ["T=/tmp/x; bash -c \"rm -rf $T/out\"", "export T=/tmp/x; bash -c \"rm -rf $T/out\"",
                "bash -c 'S=/tmp/x; rm -rf $S/out'",
                "export S=/tmp/x; bash -c 'rm -rf \"$S/out\"'", "S=/tmp/x bash -c 'rm -rf \"$S/out\"'",
                "S=/tmp/x; eval 'rm -rf \"$S/out\"'", "T=$(mktemp -d); trap 'rm -rf \"$T\"' EXIT",
                "bash -c \"export S=/tmp/x; rm -rf \\$S/out\"", "S=/tmp/x; bash -c \"S=/usr; rm -rf $S/out\"",
                "export S=/tmp/x\nbash <<'EOF'\nrm -rf \"$S/out\"\nEOF", "bash <<'EOF'\nS=/tmp/x; rm -rf $S/out\nEOF",
                "T=/tmp/x\nbash <<EOF\nrm -rf $T/out\nEOF", "bash <<'EOF'\ntmp=$(mktemp -d)\nrm -rf \"$tmp\"\nEOF"]:
        assert guard_reason(cmd) == "", f"the running shell sees a temp path: {cmd!r}"


def guard_judges_a_command_held_in_a_variable(base):
    for cmd in ["CMD='rm -rf /usr/local/old'; f() { $CMD; }; f",
                "CMD='rm -rf /usr/local/old'; x=$($CMD)"]:
        reason = guard_reason(cmd)
        assert deletes(reason, "/usr/local/old"), f"nested execution inherits known shell variables: {cmd!r} -> {reason!r}"
    for cmd in ["CMD='rm -rf $HOME/old'; $CMD", "CMD='rm -rf `$HOME`/old'; $CMD"]:
        reason = guard_reason(cmd)
        assert not reason, f"held words do not expand a second time: {cmd!r} -> {reason!r}"
    for cmd, path in [("CMD=\"rm -rf $HOME/old\"; $CMD", in_home("old")), ("CMD='rm -rf ~/old'; eval \"$CMD\"", in_home("old")),
                      ("cmd='rm -rf /usr/local/x'; bash -c \"$cmd\"", "/usr/local/x"),
                      ("CMD=\"rm -rf /usr/local/x\"; $CMD -v", "/usr/local/x")]:
        reason = guard_reason_from_home(cmd)
        assert deletes(reason, path), f"the held command is the delete: {cmd!r} -> {reason!r}"
    for cmd in ["CMD=\"rm -rf $TMPDIR/old\"; $CMD", "CMD=\"rm -rf /tmp/old\"; $CMD", "CMD='rm -rf /tmp/old'; eval \"$CMD\"",
                "cmd='rm -rf /tmp/x'; bash -c \"$cmd\"", "X=\"env A=1 python3 -m tool\"; $X run",
                "CMD='rm -rf ~/old'; $CMD", "$CMD", "CMD=$(cat f); $CMD"]:
        assert guard_reason(cmd) == "", f"a held delete of a temp path, a word ~, or a value the guard can't know: {cmd!r}"


def guard_keeps_the_temp_roots(base):
    # guard_reason() runs from /usr/lib, outside every temp root, with TMPDIR /private/var/folders/ab/T/.
    for cmd in ["rm -rf /tmp", "rm -rf /tmp/", "rm -rf /private/tmp", "rm -rf /var/folders", "rm -rf /var/folders/",
                "rm -rf /private/var/folders", "rm -rf /tmp/*", "rm -rf /tmp/.[!.]*", "cd /tmp && rm -rf ./*",
                "rm -rf \"$TMPDIR\"", "rm -rf \"$TMPDIR\"/*", "rm -rf /private/var/folders/ab",
                "rm -rf /private/var/folders/ab/T/"]:
        reason = guard_reason(cmd)
        assert "name the directory under it" in reason and "Nothing in this command ran" in reason, f"{cmd!r} -> {reason!r}"
    for cmd in ["rm -rf /tmp/x", "rm -rf /tmp/kit-suite-*", "rm -rf /tmp/*.log", "rm -rf \"${TMPDIR:-/tmp}/kit-x\"",
                "T=$(mktemp -d); rm -rf \"$T\"", "T=$(mktemp -d); rm -rf \"$T\"/*", "TMPDIR=/tmp/x; rm -rf \"$TMPDIR\"",
                "rm -rf /tmp/x/*"]:
        assert guard_reason(cmd) == "", f"a directory under a temp root: {cmd!r}"


def guard_follows_a_link_the_command_makes(base):
    for cmd in ["ln -s /usr/local /tmp/stage/l; rm -rf /tmp/stage; mkdir -p /tmp/stage/l; rm -rf /tmp/stage/l/old",
                "cleanup() { rm -f /tmp/l; }; ln -s /usr/local /tmp/l; cleanup; ln -s /usr/local /tmp/l; cleanup; mkdir /tmp/l; rm -rf /tmp/l/old"]:
        reason = guard_reason(cmd)
        assert not reason, f"removed links no longer redirect a later delete: {cmd!r} -> {reason!r}"
    for cmd, path in [("ln -s ~/Documents /tmp/docs && rm -rf /tmp/docs/", in_home("Documents")),
                      ("ln -s \"$HOME/Projects/app\" /tmp/l; rm -rf /tmp/l/src", in_home("Projects/app/src")),
                      ("ln -s /usr/local /tmp/l; rm -rf /tmp/l/src", "/usr/local/src"),
                      ("for d in docs; do ln -s /usr/local /tmp/$d && rm -rf /tmp/$d/lib; done", "/usr/local/lib"),
                      ("cd /tmp && ln -s /usr/local l && rm -rf l/lib", "/usr/local/lib"),
                      ("ln -s /usr/local /tmp/l && cd /tmp/l && rm -rf lib", "/usr/local/lib"),
                      ("ln -sfn /usr/local /tmp/l; rm -rf /tmp/l/lib", "/usr/local/lib")]:
        reason = guard_reason_from_home(cmd)
        assert deletes(reason, path), f"the delete reaches the link's target: {cmd!r} -> {reason!r}"
    # Counted from the link's own folder, ../usr/local leaves the temp root whatever /tmp resolves to.
    reason = guard_reason("cd /tmp && ln -s ../usr/local l && rm -rf l/lib")
    assert re.search(r"Recursive delete outside the working directory: \S*/usr/local/lib", reason), reason
    for cmd in ["ln -s /usr/local /tmp/l; rm -f /tmp/l; mkdir /tmp/l; rm -rf /tmp/l/lib",
                "ln -s /usr/local /tmp/l; unlink /tmp/l; mkdir /tmp/l; rm -rf /tmp/l/lib",
                "ln -s ~/Documents /tmp/docs && rm -rf /tmp/docs",
                "home=$(mktemp -d); ln -s /usr/local \"$home/.agents\"; rm -rf \"$home\"",
                "ln -s /tmp/y /tmp/l; rm -rf /tmp/l/sub", "cd /tmp && ln -s x l && rm -rf l/lib"]:
        assert guard_reason(cmd) == "", f"the link itself, a folder holding it, or a link to a temp path: {cmd!r}"


def guard_adds_no_denial_for_routine_deletes(base):
    for cmd in ["T=$(mktemp -d)\ncleanup() { tool close; rm -rf \"$T\"; }\ntrap cleanup EXIT\ntool open \"$T\"",
                "S=/tmp/s; reset(){ rm -rf $S/m/src; cp -R x $S/m/; }; reset; reset",
                "cd /tmp\nrun() { rm -rf m; cp -R orig m; tool \"$1\"; }\nrun a\nrun b",
                "tmp=$(mktemp -d); trap 'rm -rf \"$tmp\"' EXIT; ls \"$tmp\"",
                "bash <<'EOF'\nset -e\ntmp=$(mktemp -d)\ncd \"$tmp\"\ngit init -q\nrm -rf \"$tmp\"\nEOF",
                "home=$(mktemp -d); ln -s \"$PWD\" \"$home/.agents\"; HOME=\"$home\" ls; rm -f \"$home/.agents\"; rm -rf \"$home\"",
                "X=\"env A=1 python3 -m tool\"; $X run", "rm -rf /tmp/kit-suite-*",
                "x=$(mktemp -d) && (cd \"$x\" && git init -q) && rm -rf \"$x\"",
                "for m in a b; do out=$(ls /tmp/x/$m); rm -rf /tmp/x/$m; done",
                "find . -name node_modules -prune -exec sh -c 'rm -rf \"$1\"' _ {} \\;",
                "echo 'f() { rm -rf ~/x; }' > notes.txt", "git commit -m 'drop the f() { rm -rf /usr/x; } helper'",
                "grep -rn 'rm -rf /usr' .", "cat > notes.md <<'EOF'\nf() { rm -rf /usr/x; }\nf\nEOF",
                "git commit -m \"$(cat <<'EOF'\nDrop the f() { rm -rf /usr/x; } helper\nEOF\n)\"",
                "ssh host 'rm -rf /usr/local/old'", "docker exec c sh -c 'rm -rf /usr/local/old'",
                "ssh host \"f() { rm -rf /usr/x; }; f\""]:
        assert guard_reason(cmd) == "", f"a routine delete, text, or a delete on another machine: {cmd!r}"


def guard_judges_deep_commands_in_time(base):
    logging = 'log() { echo "$(date) $*"; }\n' + '\n'.join(f'log step{i}' for i in range(1100))
    assert not guard_reason(logging + '\nterraform plan'), "exhausting the budget without a delete must not block work"
    assert guard_reason(logging + '\nrm -rf /usr/local/old'), "the budget must not hide a later delete"
    chained = "; ".join(f"f{i}() {{ f{i - 1}; f{i - 1}; }}" for i in range(1, 200))
    branching = "; ".join(f'f{i}() {{ f{i - 1} "a$1"; f{i - 1} "b$1"; }}' for i in range(1, 15))
    links = "; ".join(f"ln -s /tmp/a{i} /tmp/l{i}" for i in range(200))
    nested = "rm -rf /usr/local/old"
    for _ in range(5):
        nested = "bash -c " + shlex.quote(nested)
    for cmd in ["f0() { rm -rf /usr/local/old; }; " + chained + "; f199",
                nested,
                "f0() { :; }; " + branching + "; f14; rm -rf /usr/local/old",
                "f() { g; }; g() { f; rm -rf /usr/local/old; }; f",
                "$(" * 200 + "rm -rf /usr/local/old" + ")" * 200, "(" * 200 + "cd / && rm -rf usr/local/old" + ")" * 200,
                "; ".join(f"bash -c 'rm -rf /tmp/x{i}'" for i in range(200)) + "; bash -c 'rm -rf /usr/local/old'",
                links + "; ln -s /usr/local /tmp/l; rm -rf /tmp/l/lib",
                "for i in " + " ".join(map(str, range(200))) + "; do ln -s /usr/local /tmp/l$i; done; rm -rf /tmp/l7/lib"]:
        started = time.monotonic()
        reason = guard_reason(cmd)
        assert time.monotonic() - started < 2, f"the guard must answer before the harness lets the command through: {cmd[:80]!r}"
        assert reason and "The guard failed" not in reason, f"a deep delete outside the allowed places: {cmd[:80]!r}"


def guard_mcp_linear(base):
    os.makedirs(os.path.join(base, "profiles", "work"))
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool"],
                             "writes": {"linear": ["create-issue"]}}]},
              open(os.path.join(base, "profiles", "work", "mcp-writes.json"), "w"))
    gateway = "mcp__plugin_gateway__execute"
    cases = [("mcp__linear__get_issue", {}, None), ("mcp__linear__save_comment", {}, "deny"),
             (gateway, {"provider": "linear", "subtool": "issue"}, None),
             (gateway, {"provider": "linear", "subtool": "create-issue"}, "deny")]
    for tool, inp, want in cases:
        got = run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": inp, "cwd": "/tmp", "session_id": "test"},
                       env={"AGENTS_PROFILES_DIR": os.path.join(base, "profiles")})
        got = "deny" if got else None
        assert got == want, f"{tool} {inp}: {got} != {want}"


def a_block_says_when_no_approval_dialog_can_show(base):
    def block(payload=(), **harness):
        env = {"HOME": base, "AGENTS_HARNESS": "", "CLAUDECODE": "", "CODEX_THREAD_ID": "", "AGENTS_KIT_MOD": "", **harness}
        subprocess_env = {k: v for k, v in {**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **env}.items() if v}
        done = subprocess.run(["python3", H + "guard_mcp.py"], capture_output=True, text=True, env=subprocess_env,
                              input=json.dumps({"tool_name": "mcp__linear__save_issue", "tool_input": {}, "cwd": "/tmp",
                                                "session_id": "d1", "hook_event_name": "PreToolUse", **dict(payload)}))
        return json.loads(done.stdout)

    unmarked = block(CLAUDECODE="1")
    reason = unmarked["hookSpecificOutput"]["permissionDecisionReason"]
    assert unmarked["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "approval dialog unavailable" in reason and "kit mod" in reason, reason
    assert "approval dialog unavailable" in unmarked.get("systemMessage", ""), "the user sees it, not only the agent"
    assert "name linear in your next message" in unmarked["systemMessage"], "and how to allow it without the dialog"
    for marked in [block(CLAUDECODE="1", AGENTS_KIT_MOD="1"), block(CODEX_THREAD_ID="th-1", CLAUDECODE="1"), block(),
                   block({"turn_id": "turn-1"}, CLAUDECODE="1")]:
        assert "systemMessage" not in marked and "dialog" not in marked["hookSpecificOutput"]["permissionDecisionReason"], \
            "the mod loaded, or Codex (no dialog there to miss, even started from Claude Code), or no harness known"


def asking_for_a_service_approves_its_writes_for_that_turn(base):
    os.makedirs(os.path.join(base, "profiles", "work"))
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool"],
                             "writes": {"tracker": ["create-issue"]}}]},
              open(os.path.join(base, "profiles", "work", "mcp-writes.json"), "w"))
    env = {"HOME": base, "AGENTS_PROFILES_DIR": os.path.join(base, "profiles")}

    def prompt(text, session="s1"):
        run_hook("prompt_approvals.py", {"prompt": text, "session_id": session, "cwd": "/tmp"}, env=env)

    def write(tool="mcp__linear__save_issue", inp=None, session="s1"):
        got = run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": inp or {}, "cwd": "/tmp", "session_id": session},
                       env=env)
        return "deny" if got else "allow"

    stale = os.path.join(base, ".agents", "approvals", "turn", "gone")
    os.makedirs(stale)
    os.utime(stale, (time.time() - 2 * 86400,) * 2)
    prompt("Crea una tarea en Linear para esto")
    assert write() == "allow", "the user asked for Linear in this message"
    assert write(session="s2") == "deny", "another session's message approves nothing here"
    assert not os.path.exists(stale), "approvals of sessions long gone are cleared"
    prompt("now fix the failing test")
    assert write() == "deny", "the approval lasts until the user's next message"
    prompt("this scales linearly")
    assert write() == "deny", "only the service's own name counts"
    gateway = ("mcp__plugin_gateway__execute", {"provider": "tracker", "subtool": "create-issue"})
    assert write(*gateway) == "deny"
    prompt("open an issue in the Tracker")
    assert write(*gateway) == "allow", "services a profile declares too"
    assert write() == "deny", "and only the one named"
    turn = ("mcp__plugin_gateway__execute", {"provider": "turn", "subtool": "create-issue"})
    rules = json.load(open(os.path.join(base, "profiles", "work", "mcp-writes.json")))
    rules["gateways"][0]["writes"].update({"turn": ["create-issue"], "wiki-": ["create-issue"]})
    json.dump(rules, open(os.path.join(base, "profiles", "work", "mcp-writes.json"), "w"))
    prompt("open an issue in the Tracker")
    assert write(*turn) == "deny", "a service named turn isn't approved by the folder of turn approvals"
    prompt("use wiki- for it")
    assert write("mcp__plugin_gateway__execute", {"provider": "wiki-", "subtool": "create-issue"}) == "allow", \
        "a name that ends in a symbol"


def an_answer_to_the_agents_offer_approves_the_service_it_named(base):
    os.makedirs(os.path.join(base, "profiles", "work"))
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool"],
                             "writes": {"linear": ["create-issue"], "tracker": ["create-issue"]}}]},
              open(os.path.join(base, "profiles", "work", "mcp-writes.json"), "w"))
    env = {"HOME": base, "AGENTS_PROFILES_DIR": os.path.join(base, "profiles")}
    offer = ("Tengo el borrador listo: título «Flaky checkout test», equipo WCCOM, proyecto Checkout Reliability.\n\n"
             "¿Quieres que la cree en Linear?")
    answer = ("Si, crea la tarea en el equipo WCCOM, ponla en todo, asignamela a mi, prioridad media y metela en el "
              "proyecto que dijiste")

    def entry(kind, content, **extra):
        return {"type": kind, "message": {"role": kind, "content": content}, "isSidechain": False,
                "timestamp": "2026-10-20T08:00:00Z", **extra}

    def said(text):
        return entry("assistant", [{"type": "text", "text": text}])

    history = [entry("user", "look at the flaky checkout test"), entry("assistant", [{"type": "thinking", "thinking": "…"}]),
               entry("assistant", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]),
               entry("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}])]

    def transcript(*entries, padding=0, big_first=0):
        path = os.path.join(base, "t.jsonl")
        with open(path, "w") as fh:
            for _ in range(padding):
                fh.write(json.dumps(said("y" * 1000)) + "\n")
            if big_first:  # a tool result longer than the tail, which the tail cuts into
                fh.write(json.dumps(entry("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "r" * big_first}])) + "\n")
            for line in entries:
                fh.write((line if isinstance(line, str) else json.dumps(line)) + "\n")
        return path

    def prompt(text, path, session="c1", codex=False):
        payload = {"prompt": text, "session_id": session, "cwd": "/tmp", "hook_event_name": "UserPromptSubmit"}
        if path is not None:
            payload["transcript_path"] = path
        if codex:
            payload["turn_id"] = "turn-2"
        done = subprocess.run(["python3", H + "prompt_approvals.py"], input=json.dumps(payload), capture_output=True,
                              text=True, timeout=10, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **env})
        assert done.returncode == 0 and "Traceback" not in done.stderr, done.stderr

    def write(service="linear", session="c1"):
        got = run_hook("guard_mcp.py", {"tool_name": "mcp__plugin_gateway__execute", "cwd": "/tmp", "session_id": session,
                                        "tool_input": {"provider": service, "subtool": "create-issue"}}, env=env)
        return "deny" if got else "allow"

    def approves(text, *entries, padding=0, big_first=0, codex=False):
        prompt(text, transcript(*entries, padding=padding, big_first=big_first), codex=codex)
        return write()

    proposal = [*history, said("Voy a revisar el test."), said(offer)]
    assert approves(answer, *proposal) == "allow", "the user's yes to the agent's offer to create it in Linear"
    assert write("tracker") == "deny", "only the service the offer named"
    assert approves(answer, *proposal, entry("user", answer + "\n")) == "allow", "the prompt already in the transcript"
    prompt("now fix the failing test", transcript(*proposal, entry("user", answer), said("Creada: WCCOM-12.")))
    assert write() == "deny", "until the user's next message: a create still needs a new approval"
    for reply in ["sí", "Sí.", "dale", "go ahead", "yes please", "créala", "En el equipo WCCOM, créala",
                  "Sí, créala, pero no urgente", "ok, create it", "vale, gracias", "perfecto, adelante", "sure, do it"]:
        assert approves(reply, *proposal) == "allow", f"{reply!r} accepts the offer"
    for reply in ["no", "No, espera", "no la crees todavía", "wait", "not yet", "Sí, pero espera a que lo revise",
                  "¿En qué proyecto?", "mejor no", "arregla el test primero", "Sí, ¿pero no era otro equipo?",
                  "Sí, pero ahora no", "Si, pero no", "claro que no", "vale, mejor no", "yes but not now",
                  "ok never mind", "vale, déjalo", "sí, más tarde", "show me first", "Sí, pero enséñamela antes",
                  "please", "por favor", "please fix the test first", "Si quieres, primero arregla el test",
                  "make it shorter", "haz el cambio en el test", "si va bien", "Si puedes, mira el CI", "pon el título en inglés",
                  "open the test file", "ok, but use the Tracker instead"]:
        assert approves(reply, *proposal) == "deny", f"{reply!r} doesn't accept it"
    assert approves("sí", *history, said("He revisado el test: falla por un timeout.")) == "deny", "no proposal"
    assert approves("sí", entry("user", "hola")) == "deny", "no agent message at all"
    assert approves("sí", *history, said("La tarea de Linear WCCOM-3 trata de esto. El fix está en el test.")) == "deny", \
        "names Linear but proposes nothing"
    assert approves("sí", *history, said("La tarea de Linear WCCOM-3 trata de esto. ¿Quieres que cree un test?")) == \
        "deny", "an offer to write whose question doesn't name the service"
    for question in ["¿Quieres que busque la tarea en Linear?", "¿Abro la tarea en Linear para revisarla?",
                     "Should I open the issue in Linear to check it?", "¿Quieres que no la cree en Linear?",
                     "¿Creo que está en Linear, la busco?", "¿La creo en Linear o en GitHub?",
                     "Did you already create it in Linear?", "I don't want to create it in Linear yet, ok?",
                     'Él preguntó: "¿La creo en Linear?"', "¿Archivo de Linear, lo reviso?",
                     "Como Linear está caído, ¿la creo en el Tracker?", "¿Hay algo que quieras que cambie antes, o la creo en Linear?"]:
        assert approves("sí", *history, said(question)) == "deny", f"{question!r} offers no write"
    for question, reply in [("¿La actualizo en Linear?", "sí"), ("¿La borro en Linear?", "bórrala"),
                            ("**¿La creo en Linear?**", "sí"), ("Should I create the issue in Linear?", "yes"),
                            ("¿Puedo crearla en Linear con estos datos?", "adelante"), ("¿La creamos en Linear?", "venga"), ("En Linear, ¿la creo?", "sí"),
                            ("Want me to file an issue in Linear for this?", "yes, go ahead"),
                            ("**Should I create an issue in Linear?**", "yes"), ("Should I create\nan issue in Linear?", "yes"),
                            ("Borrador listo:\n¿La creo\nen Linear?", "sí"), ("Draft ready:\n- Should I file it in Linear?", "ok")]:
        assert approves(reply, *history, said(question)) == "allow", f"{reply!r} to {question!r}"
    assert approves("sí", *history, said(offer + "\n\nTambién puedo dejarlo para luego, lo que prefieras.")) == "deny", \
        "the question isn't the last thing the agent said"
    assert approves("sí", *proposal, entry("assistant", [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {}}])) \
        == "deny", "the agent went on to a tool call after asking"
    assert approves("sí", *proposal, entry("user", "otra cosa: mira el CI")) == "deny", \
        "an older message of the user's sits between"
    assert approves("sí", *proposal, {**said("Hecho."), "isSidechain": True}) == "allow", \
        "a subagent's text isn't the agent's last message"
    assert approves("sí", *history, {**said("¿Quieres que la cree en Linear?"), "isSidechain": True}) == "deny", \
        "and a subagent's offer approves nothing"
    assert approves("sí", *proposal, {"type": "attachment", "attachment": {}}, {"type": "system", "content": "x"}) == \
        "allow", "entries that aren't messages are skipped"
    assert approves("Do you want me to file it?", *history, said("Want me to file an issue in Linear for this?")) == "deny"
    assert approves("sí", *proposal, padding=2500) == "allow", "a recent exchange after megabytes of history"
    assert approves("sí", *proposal, big_first=300_000) == "allow", "a long tool result before the run is left out"
    assert approves("sí", said(offer), big_first=300_000) == "deny", "the line the tail cuts into could be more of the message"
    assert approves("sí", *history, said("z" * 300_000), said(offer)) == "deny", "a run of the agent's text longer than the tail"
    assert approves("sí", *history, said("z" * 300_000 + " ¿Quieres que la cree en Linear?")) == "deny", \
        "a last message longer than the tail read isn't read"
    started = child_cpu()
    assert approves("sí", *history, said("palabra " * 25_000 + "¿Quieres que la cree en Linear?")) == "allow"
    assert child_cpu() - started < 3, "a long sentence is read in linear time, well within the hook's timeout"
    codex = [{"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-1", "last_agent_message": offer}}]
    assert approves("sí", *codex, codex=True) == "allow", "a Codex rollout"
    assert approves("sí", *codex, {"type": "event_msg", "payload": {"type": "user_message", "message": "sí"}},
                    codex=True) == "allow", "a Codex rollout that already holds the prompt"
    assert approves("sí", *codex, {"type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": "turn-1b"}},
                    codex=True) == "deny", "a Codex turn the user interrupted after the offer"
    assert approves("sí", *codex, {"type": "event_msg", "payload": {"type": "user_message", "message": "mira el CI"}},
                    codex=True) == "deny", "an older Codex message of the user's sits between"
    prompt("sí", None)
    assert write() == "deny", "no transcript"
    prompt("sí", os.path.join(base, "missing.jsonl"))
    assert write() == "deny", "a transcript that isn't there"
    for broken in [["{not json", json.dumps(said(offer))[:-5]], [*proposal, json.dumps("a string")],
                   [*proposal, json.dumps([1, 2])], [*proposal, "[" * 100_000 + "]" * 100_000],
                   [*proposal, {"type": "assistant", "message": {"content": {"text": "x"}}}],
                   [*proposal, {"type": "user", "message": None}], [*proposal, {"type": "assistant", "message": []}],
                   [*proposal, {"type": "user", "message": {"content": []}}], [*proposal, {"type": "event_msg", "payload": "x"}]]:
        prompt("sí", transcript(*broken))
        assert write() == "deny", f"a corrupt transcript: {str(broken[-1])[:40]}"
    with open(os.path.join(base, "bin.jsonl"), "wb") as fh:
        fh.write(os.urandom(4096))
    prompt("sí", os.path.join(base, "bin.jsonl"))
    assert write() == "deny", "a binary transcript"
    with open(os.path.join(base, "latin.jsonl"), "wb") as fh:
        fh.write(json.dumps(said(offer), ensure_ascii=False).encode().replace("¿".encode(), b"\xbf") + b"\n")
    prompt("sí", os.path.join(base, "latin.jsonl"))
    assert write() == "deny", "a transcript that isn't UTF-8"
    prompt("sí, y abre otra en el Tracker", transcript(*proposal, json.dumps([1, 2])))
    assert write("tracker") == "allow", "the literal name still approves, whatever the transcript"
    prompt("sí, y abre otra en el Tracker", transcript(*proposal))
    assert (write(), write("tracker")) == ("allow", "allow"), "both rules in one message"


def a_write_to_an_object_the_user_approved_is_approved_for_the_session(base):
    profiles = os.path.join(base, "profiles")
    os.makedirs(os.path.join(profiles, "work"))
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool", "tool"],
                             "writes": {"linear": ["add-comment", "attach-url", "create-issue", "update-issue"],
                                        "tracker": ["update-issue"]},
                             "objects": {"linear": {"fields": ["params.id", "params.issueId"],
                                                    "created": {"create-issue": "identifier"}}}}],
               "direct": {"notes": "^(create|update)_"},
               "direct_objects": {"notes": {"fields": ["id"], "created": {"create_note": "id"}}}},
              open(os.path.join(profiles, "work", "mcp-writes.json"), "w"))
    env = {"HOME": base, "AGENTS_PROFILES_DIR": profiles}
    approvals = os.path.join(base, ".agents", "approvals")

    def prompt(text, session="o1"):
        run_hook("prompt_approvals.py", {"prompt": text, "session_id": session, "cwd": "/tmp"}, env=env)

    calls = iter(range(1000))

    def call(operation, params, session="o1", response="", service="linear", tool="mcp__plugin_gateway__execute",
             during=lambda: None):
        """The harness's PreToolUse, then, only when it let the call through, `during` (what happens while the tool
        runs) and its PostToolUse with the response."""
        tool_input = {"provider": service, "tool": operation, "params": params} if "gateway" in tool else params
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": "/tmp", "session_id": session,
                   "tool_use_id": f"toolu_{next(calls)}"}
        denied = run_hook("guard_mcp.py", {**payload, "hook_event_name": "PreToolUse"}, env=env)
        if denied:
            return denied["hookSpecificOutput"]["permissionDecisionReason"]
        during()
        assert run_hook("guard_mcp.py", {**payload, "hook_event_name": "PostToolUse", "tool_response": response},
                        env=env) is None, "recording says nothing to the agent"
        return "allow"

    def record(session, service, object_id):
        return os.path.join(approvals, "session", session, service, object_id)

    # The 2026-10-19 session: the user asked for a Linear task, then, in their next message, for more in it.
    created = json.dumps({"identifier": "ENG-1130", "title": "Investigate", "url": "https://linear.app/acme/issue/ENG-1130/x",
                          "tool": "create-issue", "subtool": "create-issue"})
    prompt("create a Linear task in the ENG team for this")
    assert call("create-issue", {"team": "ENG", "title": "Investigate"}, response=created) == "allow"
    assert call("update-issue", {"id": "ENG-1130", "status": "Todo"}) == "allow"
    assert call("attach-url", {"issueId": "ENG-1130", "url": "https://github.com/o/r/pull/1"},
                response=json.dumps({"id": "cf9fe0bb-643a-4c26-90d1-8070bce57447", "tool": "attach-url"})) == "allow"
    prompt("Asegúrate de que la tarea cubre tanto los woo e2e tests como woo api tests como activation")
    assert call("update-issue", {"id": "ENG-1130", "description": "e2e, api, activation"}) == "allow", \
        "a follow-up edit to the task the user had created"
    assert call("attach-url", {"issueId": "ENG-1130", "url": "https://github.com/o/r/pull/2"}) == "allow"
    assert call("add-comment", {"issueId": "ENG-1130", "body": "done"}) == "allow"
    assert call("update-issue", {"id": "ENG-1130", "issueId": ""}) == "allow", "an empty field names no object"
    assert call("update-issue", {"id": "eng-1130"}) != "allow", "ids match exactly, even on a case-insensitive disk"
    other = call("update-issue", {"id": "ENG-1131", "status": "Done"})
    assert "didn't ask for linear" in other and "approved writing to earlier in this session" in other, other
    assert call("update-issue", {"id": "cf9fe0bb-643a-4c26-90d1-8070bce57447"}) != "allow", \
        "attach-url's response id is the attachment's, never recorded"
    assert call("create-issue", {"team": "ENG", "title": "Another"}) != "allow", "a new object needs the user"
    assert call("create-issue", {"id": "ENG-1130", "team": "ENG"}) != "allow", "a create never rides on a record"
    assert call("update-issue", {"id": "ENG-1130"}, session="o2") != "allow", "another session's record"
    assert call("update-issue", {"id": "ENG-1130"}, session="") != "allow", "no session, no record"
    for params in [{"status": "Done"}, {"id": ""}, {"id": "../o1/linear/ENG-1130"}, {"id": ["ENG-1130"]}]:
        assert call("update-issue", params) != "allow", f"no plain object id: {params}"
    assert call("update-issue", {"id": "ENG-1130", "issueId": "ENG-1131"}) != "allow", "every id it names must be recorded"
    assert call("update-issue", {"id": "ENG-1130", "issueId": "../ENG-1130"}) != "allow", "and be a plain id"
    wrote = run_hook("guard_files.py", {"tool_name": "Write", "cwd": "/tmp", "session_id": "o1",
                                        "tool_input": {"file_path": record("o1", "linear", "ENG-1131"), "content": ""}}, env=env)
    assert wrote and "approvals come from the user" in wrote["hookSpecificOutput"]["permissionDecisionReason"]

    # The window: 24 h from the last write the user approved, not from follow-ups.
    day = 24 * 3600
    os.utime(record("o1", "linear", "ENG-1130"), (time.time() - day + 3600,) * 2)
    prompt("one more thing")
    assert call("update-issue", {"id": "ENG-1130"}) == "allow"
    assert time.time() - os.path.getmtime(record("o1", "linear", "ENG-1130")) > day - 3700, "a follow-up doesn't extend it"
    assert call("update-issue", {"id": "ENG-1130"}, during=lambda: os.remove(record("o1", "linear", "ENG-1130"))) == "allow"
    assert not os.path.exists(record("o1", "linear", "ENG-1130")), "nor brings back a record swept while it ran"
    open(record("o1", "linear", "ENG-1130"), "w").write("ENG-1130")
    prompt("in Linear, also set the priority")
    assert call("update-issue", {"id": "ENG-1130", "priority": 1}) == "allow"
    assert time.time() - os.path.getmtime(record("o1", "linear", "ENG-1130")) < 60, "an approved write restarts it"
    os.utime(record("o1", "linear", "ENG-1130"), (time.time() - day - 60,) * 2)
    prompt("and close it")
    assert call("update-issue", {"id": "ENG-1130", "status": "Done"}) != "allow", "an expired record"
    gone = record("gone", "linear", "ENG-1")
    os.makedirs(os.path.dirname(gone))
    open(gone, "w").close()
    os.utime(gone, (time.time() - day - 60,) * 2)
    assert not os.path.exists(record("o1", "linear", "ENG-1130")), "the last message swept the expired record"
    os.makedirs(os.path.dirname(record("o1", "linear", "ENG-7")))
    open(record("o1", "linear", "ENG-7"), "w").close()
    prompt("anything")
    assert not os.path.exists(os.path.join(approvals, "session", "gone")), "expired records go, with their folders"
    assert os.path.exists(record("o1", "linear", "ENG-7")), "a user message keeps the session's records"

    # The dialog's one-call approval, revoked while the call runs (the mod's order), and the manual file once it expired.
    approve = lambda *args: subprocess.run([os.path.join(KIT, "bin", "approve"), *args], capture_output=True,  # noqa: E731
                                           env={**os.environ, **env, "AGENTS_TEST": "1"}).returncode
    prompt("go on", session="o3")
    revoke = lambda: approve("revoke", "o3", "linear")  # noqa: E731
    assert approve("once", "o3", "linear") == 0
    blocks = [{"type": "text", "text": json.dumps({"identifier": "ENG-1200", "tool": "create-issue"})}]
    assert call("create-issue", {"team": "ENG"}, session="o3", response=blocks, during=revoke) == "allow"
    assert call("update-issue", {"id": "ENG-1200"}, session="o3") == "allow", "the object the dialog approved creating"
    assert call("create-issue", {"team": "ENG"}, session="o3") != "allow"
    os.utime(record("o3", "linear", "ENG-1200"), (time.time() - day + 60,) * 2)
    assert approve("once", "o3", "linear") == 0
    assert call("update-issue", {"id": "ENG-1200", "priority": 2}, session="o3", during=revoke) == "allow"
    assert time.time() - os.path.getmtime(record("o3", "linear", "ENG-1200")) < 60, "a write the dialog approved restarts it"
    prompt("go on", session="o4")
    manual = os.path.join(approvals, "linear")
    open(manual, "w").close()
    mcp_result = {"content": [{"type": "text", "text": json.dumps({"identifier": "ENG-1300"})}]}
    assert call("create-issue", {"team": "ENG"}, session="o4", response=mcp_result) == "allow"
    assert call("create-issue", {"team": "ENG"}, session="", response=json.dumps({"identifier": "ENG-1400"})) == "allow"
    os.utime(manual, (time.time() - 3600,) * 2)
    assert call("update-issue", {"id": "ENG-1400"}, session="") != "allow", "calls with no session share no records"
    assert call("update-issue", {"id": "ENG-1300"}, session="o4") == "allow", "after the manual approval expired"
    assert call("update-issue", {"id": "ENG-1301"}, session="o4") != "allow"
    open(manual, "w").close()
    assert call("create-issue", {"team": "ENG"}, session="o4", response=json.dumps({"identifier": "../ENG-1"})) == "allow"
    assert not os.path.exists(os.path.join(approvals, "session", "o4", "ENG-1")), "a returned id is a plain id too"
    open(os.path.join(approvals, "session", "o8"), "w").close()  # the store can't be written
    assert call("update-issue", {"id": "ENG-1500"}, session="o8") == "allow", "a failed record never blocks the write"
    os.utime(manual, (time.time() - 3600,) * 2)
    assert call("update-issue", {"id": "ENG-1500"}, session="o8") != "allow", "it only leaves the follow-up to ask"
    os.remove(manual)

    # A direct server's rules, and a service whose rules name no object fields.
    prompt("save it in notes", session="o5")
    assert call("create_note", {"title": "x"}, session="o5", response={"id": "n-1"}, tool="mcp__notes__create_note") == "allow"
    prompt("tidy it", session="o5")
    assert call("update_note", {"id": "n-1"}, session="o5", tool="mcp__notes__update_note") == "allow"
    assert call("update_note", {"id": "n-2"}, session="o5", tool="mcp__notes__update_note") != "allow"
    prompt("add a second one in notes", session="o5")
    both = {"structuredContent": {"title": "y"}, "content": [{"type": "text", "text": json.dumps({"id": "n-3"})}]}
    assert call("create_note", {"title": "y"}, session="o5", response=both, tool="mcp__notes__create_note") == "allow"
    prompt("tidy that one too", session="o5")
    assert call("update_note", {"id": "n-3"}, session="o5", tool="mcp__notes__update_note") == "allow"
    prompt("in the tracker", session="o6")
    assert call("update-issue", {"id": "T-1"}, session="o6", service="tracker") == "allow"
    prompt("again", session="o6")
    unchanged = call("update-issue", {"id": "T-1"}, session="o6", service="tracker")
    assert "didn't ask for tracker. Show them" in unchanged, f"no object rules: as before: {unchanged}"


DATABASE_STATEMENTS = {"DROP DATABASE": "psql -c 'DROP DATABASE arm_test_1'", "DROP TABLE": "psql -c 'DROP TABLE runs'",
                       "DROP SCHEMA": "psql -c 'DROP SCHEMA s'", "TRUNCATE TABLE": "psql -c 'TRUNCATE TABLE runs'"}


def database_approval_hooks(base):
    """`prompt(text)` sends a user message through prompt_approvals.py; `guard_in(command)` runs guard_bash.py on a
    command and returns "allow" or the denial."""
    env = {**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, "HOME": base,
           "AGENTS_PROFILES_DIR": os.path.join(base, "profiles")}

    def hook(script, payload):
        done = subprocess.run(["python3", H + script], input=json.dumps(payload), capture_output=True, text=True,
                              env=env)
        assert done.returncode == 0 and not done.stderr, f"{script} failed: {done.stderr}"
        return json.loads(done.stdout) if done.stdout.strip() else None

    def prompt(text, session="s1"):
        hook("prompt_approvals.py", {"prompt": text, "session_id": session, "cwd": "/tmp"})

    def guard_in(command, session="s1", cwd="/tmp"):
        got = hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": cwd, "session_id": session})
        if not got:
            return "allow"
        assert got["hookSpecificOutput"]["permissionDecision"] == "deny", got
        return got["hookSpecificOutput"]["permissionDecisionReason"]

    return prompt, guard_in


def an_allow_line_approves_a_database_statement_for_that_turn(base):
    prompt, guard_in = database_approval_hooks(base)
    statements = DATABASE_STATEMENTS
    denial = guard_in(statements["DROP DATABASE"])
    assert "destroys database data" in denial and "`allow DROP DATABASE`" in denial, "the denial says how to allow it"
    for name, command in statements.items():
        prompt(f"Allow {name.lower()}  \nSí, adelante.")
        assert guard_in(command) == "allow", f"an opening allow line approves {name}, in any case"
        others = [c for n, c in statements.items() if n != name]
        assert all(guard_in(c) != "allow" for c in others), f"allowing {name} approves no other statement"
    prompt("allow TRUNCATE TABLE\nallow DROP SCHEMA\nboth on the scratch copy")
    assert guard_in("psql -c 'TRUNCATE TABLE runs; DROP SCHEMA s'") == "allow", "several opening allow lines"
    prompt("allow DROP DATABASE\r\nthanks")
    assert guard_in("PGPASSWORD=s3cret psql -c 'drop  database x'") == "allow", \
        "a CRLF line approves; the command in any case and spacing"
    with open(os.path.join(base, ".agents", "logs", "hooks.jsonl")) as fh:
        logged = [json.loads(line) for line in fh if '"allow-approved"' in line]
    assert [e["detail"] for e in logged][-1:] == ["sql.drop-database"], "an approved statement leaves a trace"
    assert not any("s3cret" in e["detail"] for e in logged), "the trace holds the approval, not the command's secrets"
    assert guard_in(statements["DROP DATABASE"], session="s2") != "allow", "another session's message approves nothing"
    assert guard_in("psql -c 'DROP DATABASE x; TRUNCATE TABLE runs'") != "allow", "every statement in the command"
    assert guard_in("psql -c 'DROP DATABASE x' && wp db reset --yes") != "allow", "other rules still hold"
    prompt("now fix the failing test")
    assert guard_in(statements["DROP DATABASE"]) != "allow", "the approval lasts until the user's next message"
    # Each of these named the statement; a mention can't tell a request from a question, a refusal or a paste.
    for text in ["DROP DATABASE", "Sí, borra las bases de prueba: DROP DATABASE", "why did you run DROP DATABASE?",
                 "don't allow DROP DATABASE", "allow DROP DATABASE later, not now", "> allow DROP DATABASE",
                 "-- dump\nDROP DATABASE IF EXISTS shop;\nCREATE DATABASE shop;", f"why was this blocked? {denial}",
                 "Explain this, don't run it:\n```\nallow DROP DATABASE\n```", "an example:\n    allow DROP DATABASE",
                 "Explain this:\n~~~sql\nallow DROP DATABASE\n~~~", "```text\nallow DROP DATABASE",
                 "allow DROP\nDATABASE", "ok\nallow DROP DATABASE", "    allow DROP DATABASE\n", "\nallow DROP DATABASE"]:
        prompt("allow DROP DATABASE")
        prompt(text)
        assert guard_in(statements["DROP DATABASE"]) != "allow", f"grants nothing and revokes the last one: {text!r}"
    approvals = os.path.join(base, ".agents", "approvals")
    open(os.path.join(approvals, "sql.drop-table"), "w").close()
    assert guard_in(statements["DROP TABLE"]) == "allow", "the user's own approval file works as for services"
    os.utime(os.path.join(approvals, "sql.drop-table"), (time.time() - 3600,) * 2)
    assert guard_in(statements["DROP TABLE"]) != "allow", "and expires as theirs do"


def a_plain_request_approves_a_database_statement_for_that_turn(base):
    prompt, guard_in = database_approval_hooks(base)
    assert "in plain words" in guard_in(DATABASE_STATEMENTS["DROP DATABASE"]), "the denial says a plain request works"

    def allowed():
        return {name for name, command in DATABASE_STATEMENTS.items() if guard_in(command) == "allow"}

    for text, grants in [("borra las bases de prueba", {"DROP DATABASE"}),
                         ("Sí, borra las bases de prueba", {"DROP DATABASE"}),
                         ("Si por favor, borra las bases de prueba", {"DROP DATABASE"}),
                         ("Perfecto.\nBorra la base de datos de prueba", {"DROP DATABASE"}),
                         ("¡Sí! Borra las bases de prueba", {"DROP DATABASE"}),
                         ("Vale\nborra las bases de prueba", {"DROP DATABASE"}),
                         ("drop the test databases please", {"DROP DATABASE"}),
                         ("Go ahead and delete the arm_test_* databases", {"DROP DATABASE"}),
                         ("Borra también las tablas de prueba", {"DROP TABLE"}),
                         ("vacía las tablas de prueba", {"TRUNCATE TABLE"}),
                         ("Vacia las tablas", {"TRUNCATE TABLE"}),
                         ("Gracias.\n\nBorra las bases de prueba. Gracias!", {"DROP DATABASE"}),
                         ("Truncate the run_logs table", {"TRUNCATE TABLE"}),
                         ("Drop the test databases, and empty the old test tables!", {"DROP DATABASE", "TRUNCATE TABLE"}),
                         ("allow DROP SCHEMA\nwipe all the test tables", {"DROP SCHEMA", "DROP TABLE"})]:
        prompt(text)
        got = allowed()
        assert got == grants, f"{text!r} approves {sorted(grants)}, got {sorted(got)}"
    for text in ["can you drop the test databases?", "Don't drop the database",
                 "Borra las bases de prueba.\n\nY luego revisa el CI"]:
        prompt("allow DROP DATABASE\nallow DROP TABLE\nallow DROP SCHEMA\nallow TRUNCATE TABLE")
        prompt(text)
        got = allowed()
        assert not got, f"grants nothing and revokes the last ones: {text!r}, got {sorted(got)}"

    # Only an imperative request opening the message grants: a verb or object word anywhere else is a question, a
    # refusal, a report, a paste, or a word for something else.
    negatives = [
        "¿puedes borrar las bases de prueba si te doy permiso?", "borra las bases de prueba?",
        "Could you drop the test databases", "Could you, please, drop the test databases",
        "Is it safe to drop the database", "Which scripts drop the tables", "Quién elimina la tabla runs",
        "Why did you delete the tables", "I didn’t ask you to drop the database", "you shouldn't drop the database",
        "I asked you to drop the test databases", "no borres las bases", "Do not (drop the test databases)",
        "Do not run any of these:\n- drop the test databases\n- truncate the runs table",
        "Things to avoid: drop the test databases", "Never run destructive stuff, e.g. drop the test databases",
        "Avoid these:\n1. drop the test databases", "Ya borre las bases de prueba", "Ya borré las bases de prueba",
        "you deleted the tables", "ERROR:  cannot drop the currently open database",
        "Failed to drop the table runs: permission denied", "I'll drop the test databases myself",
        "Let me drop the test databases myself", "Maybe drop the test databases",
        "Write a script to drop the test databases", "Our teardown hooks drop the test databases after each run",
        "El teardown borra la tabla runs al final y por eso falla", "Mira por qué el test elimina la base de datos",
        "Quieres que borre la tabla", 'Juan said "drop the test databases" in the ticket',
        "Ana dijo: borra las bases de prueba", '"drop the test databases"', "“borra las bases de prueba”",
        "Rather than drop the table, truncate it", "Drop the test databases, no, wait, keep them",
        "Borra las bases de prueba. Bueno, mejor no.", "After the migration passes, drop the old tables",
        "En cuanto termines, borra las tablas viejas", "Si te doy permiso, borra las bases de prueba",
        "Borra las bases de prueba si, como dijiste, ya no sirven.",
        "Borra las bases solo si, por ejemplo, pasan las pruebas", "drop the test databases later",
        "drop the test databases next week", "Drop the test databases after I confirm",
        "Drop the test databases provided the backup succeeds", "borra los datos de la tabla runs",
        "delete all rows from the table", "drop the rows of the table", "Delete the table rows for user 5",
        "Delete the table headers", "Wipe the table contents", "drop the table of contents",
        "remove the database password from the logs", "Delete the database backup file", "Delete the database.yml file",
        "Remove the db connection pool", "Delete the schema.json file", "Elimina el esquema de validación del formulario",
        "Remove the table from the settings page and use a list", "Drop all the tables except users",
        "Remove the base class", "Elimina la clase base y usa composición", "Borra la imagen base del Dockerfile",
        "vacía las bases de prueba", "the empty table shows no rows", "the drop table button is broken",
        "> borra las bases de prueba", "    drop the test databases", "  drop the test databases",
        "\tdrop the test databases", "```\nborra las bases de prueba\n```", "~~~\nborra las bases de prueba\n~~~",
        "Mira esto:\n```\nborra las bases de prueba", "drop table runs;", "DROP the test databases",
        "Run `drop the test databases` again", "drop the test databases if exists",
        "Drop the test databases. Is that safe?", "Borra las bases de prueba. ¿Es seguro?",
        "Drop the old tables. But only after the migration passes.", "Borra las bases de prueba. Solo si pasan los tests.",
        "Drop the test databases. Tomorrow.", "Borra las bases de prueba. Olvídalo.", "Drop the test databases. Nevermind.",
        "Drop the test databases\n\nActually no, wait, keep them.", "Drop the test databases\nDont do it yet",
        "# drop the test databases\nfor db in dbs:\n    cur.execute(q)", "// drop the test databases\nteardown();",
        "~~drop the test databases~~", "[ ] drop the test databases", '"""\nDrop the test databases.\n"""',
        "Drop the legacy tables\nThis issue is assigned to me, write a spec for it.", "Remove the Zod schema",
        "remove the old schemas", "Borra el esquema", "Delete the word database", "Elimina la palabra tabla",
        "Drop the test databases\nif the backup succeeds", "Drop the test databases\n  Wait, do not do that.",
        '"Yes. Drop the test databases. Thanks."', "delete /the/test/database", "Drop the test databases. Scratch that.",
        "Delete the file database", "Delete the environment variable database", "Elimina el término tabla",
        "Drop the test databases. But...", "Borra las bases de prueba, pero...", "Borra las bases de prueba, si",
        "Drop the test databases and", "Borra las bases de prueba...", "Dale: drop the test databases\nYou: thanks",
        "You: empty the old test tables", "Delete the env-var database", "Drop the test databases. .",
        "Drop the test databases, thank", "Drop the test databases, por", "Borra las bases de prueba y ¡",
        "Delete the _word_ database", "Delete the **environment variable** database", "Borra las bases de prueba por",
        "drop the test databases and, thanks", "drop the test databases..", "Remove the old base", "Empty result tables", "Remove the user settings page table",
        "Delete the data in tables", "Borra la imagen base", "(drop the test databases)", "`drop the test databases`",
        "Drop the test databases. I don't want that.","Sí, borra las bases de prueba: DROP DATABASE"]
    code = (f"import json, sys; sys.path.insert(0, {H!r}); import guard_bash; "
            "print(json.dumps([guard_bash.database_approval_names(t) for t in json.load(sys.stdin)]))")
    done = subprocess.run(["python3", "-c", code], input=json.dumps(negatives), capture_output=True, text=True,
                          env={**os.environ, "HOME": base})
    assert done.returncode == 0 and not done.stderr, done.stderr
    granted = {t: g for t, g in zip(negatives, json.loads(done.stdout)) if g}
    assert not granted, f"grant nothing: {granted}"


def a_message_asking_to_merge_approves_gh_pr_merge_for_that_turn(base):
    prompt, guard_in = database_approval_hooks(base)
    merge = "gh pr merge 12 --squash"
    denial = guard_in(merge)
    assert "`allow gh pr merge`" in denial and "plain words" in denial, "the denial says how to allow it"
    for text in ["Vale ya esta listo, mergealo, instalalo y dime si queda algo pendiente", "allow gh pr merge",
                 "allow gh pr merge\nand then install it", "Mergéalo", "Sí, mergea el PR", "haz el merge",
                 "Perfecto. Haz merge y luego instálalo.", "si pasa el CI, mergealo", "merge it", "Merge this please",
                 "OK, merge the PR", "Go ahead and merge", "merge #12", "Merge PR 12 and install it", "mergeadlo",
                 "Mergeala ya", "Great, thanks! Merge it.", "merge it once CI passes", "Mergéalo y después instálalo",
                 "Merge it. Don't install it.", "merge it into main", "Steps:\n- check\n\nmerge it"]:
        prompt("now fix the failing test")
        assert guard_in(merge) != "allow", "a message that doesn't ask revokes the last one"
        prompt(text)
        assert guard_in(merge) == "allow", f"{text!r} asks for the merge"
    with open(os.path.join(base, ".agents", "logs", "hooks.jsonl")) as fh:
        logged = [json.loads(line) for line in fh if '"allow-approved"' in line]
    assert [e["detail"] for e in logged][-1:] == ["git.merge"], "an approved merge leaves a trace"
    for admin in ["gh pr merge 12 --admin --squash", "gh pr merge 12 \\\n  --admin", 'gh pr merge 12 "--admin"']:
        assert guard_in(admin) != "allow", f"--admin skips the checks the user may count on: {admin!r}"
    assert guard_in(merge, session="s2") != "allow", "another session's message approves nothing"
    assert guard_in("gh pr merge 12 && git push --force origin x") != "allow", "other rules still hold"
    for text in ["Merged.", "Merged. Ahora que?", "¿lo mergeo?", "Lo mergeo?", "should I merge it?",
                 "can you merge it?", "Can you merge it", "no lo mergees todavía", "No lo mergees", "don't merge it",
                 "do not merge it", "merge it later, not now", "Merge it. Actually, wait.", "Mergealo. Bueno, espera.",
                 "the reviewer wrote 'merge it'", 'Ana dijo "mergealo"', "> merge it", "    merge it", "```\nmerge it\n```",
                 "ok\nallow gh pr merge", "after the merge, install it", "the merge failed", "I'll merge it myself",
                 "Lo mergeo yo", "why did you merge it?", "merge conflicts in hooks/x.py", "Don't merge it yet",
                 "merge it tomorrow", "No mergees nada", "the merge is mine", f"why was this blocked? {denial}",
                 "merge it?", "¿mergealo?", "Merge it, actually wait.", "Merge it, but not yet.", "Merge it. No.",
                 "Merge it. Do not merge it.", "Do not, under any circumstances, merge it", "Merge it - kidding",
                 "The reviewer wrote: merge it", "TODO: merge it", "The reviewer wrote:\nmerge it",
                 "The reviewer wrote 'Looks good, merge it, thanks'", 'He said "Looks good. Merge it. Ship it."',
                 "Merge it is the next step.", "Merge the PR failed because of conflicts.", "merge it after I review",
                 "merge it once I say so", "merge it when I tell you", "Merge this branch into feature-x locally",
                 "Next step: merge.", "Merge it, after I review", "Merge it, when I say so", "Merge it, later",
                 "Merge it when CI passes and I approve", "merge it and let me check it first", "Merge it. Stop.",
                 "Mergealo, pero despues de que lo revise", "Merge it. Abort.", "Merge it. Hold off.", "merge it, right?",
                 "Merge it. Don't.", "Merge it. Do not.", "Merge it. Note: do not merge it."]:
        prompt("allow gh pr merge")
        prompt(text)
        assert guard_in(merge) != "allow", f"grants nothing and revokes the last one: {text!r}"
    prompt("allow gh pr merge")
    for rewrite in ["git push -uf origin feature && gh pr merge 12", "git push --force-with-lease origin x && gh pr merge 12"]:
        assert guard_in(rewrite) != "allow", f"a merge approval doesn't carry a force push: {rewrite!r}"
    prompt("allow gh pr merge\nallow DROP TABLE")
    assert guard_in("gh pr merge 12 && psql -c 'DROP TABLE t'") == "allow", "each grant lifts its own rule"
    with open(os.path.join(base, ".agents", "logs", "hooks.jsonl")) as fh:
        logged = [json.loads(line)["detail"] for line in fh if '"allow-approved"' in line]
    assert sorted(logged[-1].split(", ")) == ["git.merge", "sql.drop-table"], f"the trace names every grant: {logged[-1:]}"


def a_message_asking_to_push_approves_that_protected_branch(base):
    prompt, guard_in = database_approval_hooks(base)
    push = "git push origin main"
    denial = guard_in(push)
    assert "`allow git push main`" in denial, "the denial says how to allow it"
    for text in ["allow git push main", "pushea a main", "Vale, haz push a main", "push to main", "Push it to main"]:
        prompt("now fix the failing test")
        prompt(text)
        for command in [push, "git push -u origin main", "git push origin HEAD:main", "git push upstream main"]:
            assert guard_in(command) == "allow", f"{text!r} approves {command!r}"
        assert guard_in("git push origin production") != "allow", f"{text!r} names main only"
        for rewrite in ["git push --force origin main", "git push -uf origin main", "git push -fu origin main",
                        "git push --force-with-lease origin main", "git push --force-if-includes origin main",
                        "git push origin --delete main", "git push -d origin main", "git push --mirror origin main",
                        'git push origin main "--force"', "git push origin main && git push origin \\\n  production",
                        'git push origin main && git push origin "production"',
                        "git push origin main HEAD:refs/heads/production"]:
            assert guard_in(rewrite) != "allow", f"{text!r} asks for a push, not {rewrite!r}"
    prompt("allow git push production")
    assert guard_in("git push origin production") == "allow" and guard_in(push) != "allow", "each branch its own"
    for text in ["allow git push release/1.2", "push to release/1.2", "Push to release/1.2."]:
        prompt(text)
        assert guard_in("git push origin release/1.2") == "allow", f"{text!r} names release/1.2"
        assert guard_in("git push origin release/12") != "allow", f"{text!r} keeps the dot"
    for text in ["¿pusheo a main?", "don't push to main", "no pushees a main", "pushed to main", "push to main later",
                 "> push to main", "push to main-feature", "push to main/experiment", "push to main, not now",
                 "Push to main, after I check", "Push to main. Hmm, no.", "Push to main. Don't.",
                 "Push to main failed. Look into it.", "Push to main is what broke prod."]:
        prompt("allow git push main")
        prompt(text)
        assert guard_in(push) != "allow", f"grants nothing and revokes the last one: {text!r}"


def a_first_push_to_an_empty_remote_needs_no_approval(base):
    _, guard_in = database_approval_hooks(base)

    def git(*args, cwd=base):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    empty, used, work = (os.path.join(base, n) for n in ("empty.git", "used.git", "work"))
    git("init", "-q", "--bare", empty)
    git("init", "-q", "--bare", used)
    git("init", "-q", "-b", "main", work)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x", cwd=work)
    git("push", "-q", used, "main", cwd=work)
    git("remote", "add", "origin", empty, cwd=work)
    git("remote", "add", "used", used, cwd=work)
    git("remote", "add", "dead", "git://127.0.0.1:1/x.git", cwd=work)
    other = os.path.join(base, "other.git")
    git("init", "-q", "--bare", other)
    git("push", "-q", other, "main:gh-pages", cwd=work)
    git("remote", "add", "other", other, cwd=work)
    stalled = socket.create_server(("127.0.0.1", 0))  # accepts the connection and never answers
    git("remote", "add", "stalled", f"git://127.0.0.1:{stalled.getsockname()[1]}/x.git", cwd=work)
    for command in ["git push -u origin main", "git push origin main", "git push --set-upstream origin HEAD:main",
                    f"git push {empty} main", f"cd {work} && git push -u origin main"]:
        assert guard_in(command, cwd=work if "cd " not in command else "/tmp") == "allow", \
            f"nothing to review against: {command}"
    for command in ["git push -u used main", "git push dead main", "git push nowhere main",
                    "git push origin main && git push used main", "git push origin main; git push origin develop",
                    "git push --force origin main", "git push main", "git push other main",
                    "git push origin main production", "git push -o ci.skip origin main", "git push origin main -o ci.skip",
                    "gh pr merge 1 && git push -u origin main", f"git -c remote.origin.pushurl={used} push origin main",
                    f"git remote set-url --push origin {used} && git push origin main",
                    f"GIT_DIR={used} git push origin main"]:
        assert guard_in(command, cwd=work) != "allow", f"stays denied: {command}"
    start = time.monotonic()
    assert guard_in("git push stalled main", cwd=work) != "allow", "a remote that never answers fails closed"
    assert time.monotonic() - start < 6, f"within the hook's budget: {time.monotonic() - start:.1f}s"
    stalled.close()
    with open(os.path.join(base, ".agents", "logs", "hooks.jsonl")) as fh:
        assert any('"allow-approved"' in line and '"empty-remote"' in line for line in fh), "the exemption is logged"
    for n in range(1, 6):
        git("init", "-q", "--bare", f"{empty}{n}")
        git("remote", "set-url", "--add", "--push", "origin", f"{empty}{n}", cwd=work)
        expected = "allow" if n <= 4 else "deny"
        assert (guard_in("git push origin main", cwd=work) == "allow") == (expected == "allow"), \
            f"{n} empty push URLs: {expected}"
    git("config", "--unset-all", "remote.origin.pushurl", cwd=work)
    assert guard_in("git push -u origin main", cwd="/tmp") != "allow", "outside the repository the remote is unknown"
    git("remote", "set-url", "--push", "origin", used, cwd=work)
    assert guard_in("git push origin main", cwd=work) != "allow", "the push URL decides, not the empty fetch URL"


def guard_mcp_logs_browser_mcp(base):
    log = os.path.expanduser("~/.agents/logs/hooks.jsonl")
    for tool in ("mcp__playwright-headless__browser_navigate", "mcp__claude-in-chrome__navigate", "mcp__linear__get_issue"):
        got = run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": {}, "cwd": "/tmp", "session_id": "test"})
        assert got is None, f"{tool} must never be blocked: {got}"
    logged = [json.loads(l)["detail"] for l in open(log) if '"browser-mcp"' in l and '"session": "test"' in l]
    assert logged[-2:] == ["mcp__playwright-headless__browser_navigate", "mcp__claude-in-chrome__navigate"], logged[-3:]


def a_broken_profile_blocks_mcp_calls_instead_of_letting_them_through(base):
    profile = os.path.join(base, "profiles", "work", "mcp-writes.json")
    os.makedirs(os.path.dirname(profile))
    env = {"HOME": base, "AGENTS_PROFILES_DIR": os.path.join(base, "profiles")}

    log = os.path.join(base, ".agents", "logs", "hooks.jsonl")

    def call(tool, event="PreToolUse", tool_input=None):
        return run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": tool_input or {}, "cwd": "/tmp",
                                         "session_id": "s1", "hook_event_name": event}, env=env)

    def errors():
        return [json.loads(l)["detail"] for l in open(log) if '"guard_mcp"' in l and '"error"' in l]

    def denied_because(got, *said):
        reason = got and got["hookSpecificOutput"]["permissionDecisionReason"]
        return got and got["hookSpecificOutput"]["permissionDecision"] == "deny" and all(s in reason for s in said)

    run_hook("prompt_approvals.py", {"prompt": "Crea una tarea en Linear", "session_id": "s1", "cwd": "/tmp"}, env=env)
    assert call("mcp__linear__save_issue") is None, "approved while the profile still loads"
    gateway = {"service_field": "provider", "operation_fields": ["tool"], "writes": {"tracker": ["create-issue"]}}
    for broken in ('{"direct": {"tracker": "("}}', '{"direct": ', json.dumps({"gateways": [{**gateway, "tool": "("}]}),
                   '{"gateways": [{"tool": "gateway__execute$"}]}'):
        open(profile, "w").write(broken)
        logged = len(errors())
        for tool in ("mcp__linear__save_issue", "mcp__tracker__get_issue"):
            got = call(tool)
            assert denied_because(got, "mcp-writes.json", "hooks.jsonl"), (broken, tool, got)
        assert len(errors()) == logged + 2 and "mcp-writes.json" in errors()[-1], (broken, errors()[-1:])
        assert call("mcp__playwright-headless__browser_navigate") is None, "browser calls are never blocked"
        assert call("mcp__linear__save_issue", "PostToolUse") is None, "after the call there is nothing to block"
    # Rules that load, and a call that makes judging it raise: a tool input that isn't an object.
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["tool"],
                             "writes": {"tracker": ["create-issue"]}}]}, open(profile, "w"))
    got = call("mcp__plugin_gateway__execute", tool_input="create-issue")
    assert denied_because(got, "the guard failed", "AttributeError"), got
    assert call("mcp__plugin_gateway__execute", "PostToolUse", tool_input="create-issue") is None
    assert "recording mcp__plugin_gateway__execute: AttributeError" in errors()[-1], errors()[-1:]
    done = subprocess.run(["python3", H + "guard_mcp.py"], input="not json", capture_output=True, text=True,
                          env={**os.environ, **env})
    assert done.returncode == 0 and not done.stdout, done
    turn = os.path.join(base, ".agents", "approvals", "turn", "s1")
    assert os.path.isdir(turn), "the grant is there before the next message"
    run_hook("prompt_approvals.py", {"prompt": "now fix the failing test", "session_id": "s1", "cwd": "/tmp"}, env=env)
    assert not os.path.exists(turn), "a broken profile doesn't keep the last turn's approvals"


def the_hook_log_keeps_secrets_out(base):
    log = os.path.expanduser("~/.agents/logs/hooks.jsonl")
    ghp, slack, anthropic, openai = "ghp_" + "A1b2C3d4" * 5, "xoxb-1234567890-abcdefABCDEF", "sk-ant-api03-" + "Zz9" * 10, \
        "sk-proj-" + "Qq8" * 10
    cases = [  # the command, the values it must not log, and a part of it that must stay
        ("PGPASSWORD=hunter2pw psql -h db -c 'select 1'", ["hunter2pw"], "psql -h db"),
        ("GH_TOKEN=tok3nvalue gh api user", ["tok3nvalue"], "gh api user"),
        ("export AWS_SECRET_ACCESS_KEY='wJalrXUtnFEMI/K7MDENG'", ["wJalrXUtnFEMI"], "export AWS_SECRET_ACCESS_KEY="),
        ("curl --token=abcdef123456 https://api.example.com", ["abcdef123456"], "https://api.example.com"),
        ('wp user create bob b@x.test --password "correct horse"', ["correct", "horse"], "wp user create bob"),
        ("tool --api-key k3yk3yk3y --secret=s3cr3tval run", ["k3yk3yk3y", "s3cr3tval"], " run"),
        ("mysql -uroot -pR00tpass wordpress", ["R00tpass"], "-uroot"),
        ("curl -H 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc' https://x.test", ["eyJhbGciOiJIUzI1NiJ9"], "https://x.test"),
        ("curl -H 'Authorization: n0sch3mes3cret' https://x.test", ["n0sch3mes3cret"], "https://x.test"),
        ("curl -H 'Authorization: Negotiate dGhpcy1pcy1hLXNlY3JldA==' https://x.test", ["dGhpcy1pcy1h"], "https://x.test"),
        ("mysql -p0nepass --host=db -ptw0pass wordpress", ["0nepass", "tw0pass"], "--host=db"),
        ("git clone https://bob:pa55w0rd@example.com/r.git", ["pa55w0rd"], "example.com/r.git"),
        (f"echo {ghp} {slack} {anthropic} {openai} AKIAIOSFODNN7EXAMPLE",
         [ghp[:10], slack[:10], anthropic[:12], openai[:12], "AKIAIOSFODNN7"], "echo "),
        # The shell guard cuts the command at 200 characters: these secrets start before the cut and end after it.
        ("echo " + "a" * 186 + " " + ghp, [ghp[:6]], "a" * 50),
        ("echo " + "b" * 170 + " https://bob:pa55w0rdpa55w0rd@example.com", ["pa55w"], "b" * 50),
    ]
    for command, secrets, kept in cases:
        assert guard(f"{command}; git reset --hard") == "deny", command
        line = [l for l in open(log) if '"guard_bash"' in l and '"deny"' in l][-1]
        detail = json.loads(line)["detail"]
        for secret in secrets:
            assert secret not in line, (secret, line)
        assert "[redact" in detail and kept in detail, detail  # "[redacte" where the cut falls in it
        if len(command) < 150:
            assert "git reset --hard" in detail, ("the rule's command is kept", detail)
    for innocent in ["tar -pxf a.tar", "ls --token-file x", "grep -r KEYS docs"]:
        assert guard(f"{innocent}; git reset --hard") == "deny"
        assert innocent in json.loads([l for l in open(log) if '"deny"' in l][-1])["detail"], innocent
    # Every hook's detail is redacted, not only the shell guard's: one that logs a payload's text unredacted.
    logs = os.path.join(base, "direct-log")
    secret = "x" * 480 + " GH_TOKEN=" + "t0k3n" * 20 + " " + "y" * 300  # past the scan, the token inside it
    subprocess.run(["python3", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import hooklog; "
                    "hooklog.log('test', 'error', {}, sys.argv[2])", H, secret],
                   env={**os.environ, "AGENTS_LOG_DIR": logs}, check=True)
    for secret in ("x" * 495 + " ghp_" + "A1b2C3d4" * 5 + " " + "y" * 300,  # cut at 500, its start matches no pattern
                   "https://bob:" + "passphrase" * 80 + "@example.com"):  # one word longer than the scan
        subprocess.run(["python3", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import hooklog; "
                        "hooklog.log('test', 'error', {}, sys.argv[2])", H, secret],
                       env={**os.environ, "AGENTS_LOG_DIR": logs}, check=True)
    first, cut, word = [json.loads(l)["detail"] for l in open(os.path.join(logs, "hooks.jsonl"))]
    assert "passphrase" not in word, word[:40]
    assert first == "x" * 480 + " GH_TOKEN=[redacted]", f"redacted whole, its name kept: {first[470:]}"
    assert "ghp_" not in cut and "A1b" not in cut, cut[490:]


def a_turn_approval_that_cant_be_removed_is_moved_aside(base):
    if os.geteuid() == 0:
        return  # root ignores the read-only modes this test relies on
    env = {"HOME": base, "AGENTS_PROFILES_DIR": os.path.join(base, "profiles")}
    turns = os.path.join(base, ".agents", "approvals", "turn")

    def prompt(text):
        return subprocess.run(["python3", H + "prompt_approvals.py"], capture_output=True, text=True,
                              input=json.dumps({"prompt": text, "session_id": "s1", "cwd": "/tmp"}),
                              env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **env})

    def write():
        got = run_hook("guard_mcp.py", {"tool_name": "mcp__linear__save_issue", "tool_input": {}, "cwd": "/tmp",
                                        "session_id": "s1"}, env=env)
        return got["hookSpecificOutput"]["permissionDecision"] if got else "allow"

    stuck = os.path.join(turns, "gone", "x")
    os.makedirs(stuck)
    os.utime(os.path.dirname(stuck), (time.time() - 2 * 86400,) * 2)
    os.chmod(os.path.dirname(stuck), 0o555)
    session = os.path.join(turns, "s1")
    try:
        assert prompt("Crea una tarea en Linear").returncode == 0 and write() == "allow"
        os.chmod(session, 0o555)
        done = prompt("now fix the failing test")
        assert done.returncode == 0, done
        assert not os.path.exists(session) and write() == "deny", "the last turn's approval no longer counts"
        assert [n for n in os.listdir(turns) if n.startswith("s1.")], os.listdir(turns)
        assert prompt("Crea otra tarea en Linear").returncode == 0 and write() == "allow", "this message's own count"
        logged = [json.loads(l) for l in open(os.path.join(base, ".agents", "logs", "hooks.jsonl"))]
        assert any(l["decision"] == "clear-failed" and "gone" in l["detail"] for l in logged), \
            "a long-gone session's folder that can't be removed is logged"
        os.chmod(session, 0o555)
        os.chmod(turns, 0o555)
        done = prompt("now fix the failing test")
        assert done.returncode == 2 and session in done.stderr, done
        fix = re.search(r"`(chmod [^`]+)`", done.stderr).group(1)
        assert subprocess.run(["bash", "-c", fix]).returncode == 0, fix
        assert prompt("now fix the failing test").returncode == 0 and write() == "deny", "the hint clears it"
        assert prompt("Crea otra tarea en Linear").returncode == 0 and write() == "allow"
        os.chmod(turns, 0o555)  # the approval file goes, the folder can't: nothing is left to block for
        assert prompt("now fix the failing test").returncode == 0 and write() == "deny"
        assert "clear-emptied" in open(os.path.join(base, ".agents", "logs", "hooks.jsonl")).read()
        done = prompt("Crea otra tarea en Linear")  # the folder that stayed takes this message's approvals
        assert done.returncode == 0 and write() == "allow", done.stderr
    finally:
        for folder, dirs, _ in os.walk(turns):
            os.chmod(folder, 0o755)


# --- stamps and the PR gate ---------------------------------------------------------------------
def pr_gate_review_and_validation(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feature")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    assert guard("gh pr create --fill", repo) == "deny"
    assert guard(f"cd {repo} && GH_HOST=x gh pr create --fill", repo) == "deny"
    def denial(command):
        return run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": repo,
                                          "session_id": "test"})["hookSpecificOutput"]["permissionDecisionReason"]
    for chained in ("python3 ~/.agents/hooks/review_stamp.py write && gh pr create --fill",
                    "python3 ~/.agents/hooks/review_stamp.py \\\n  write && gh pr create --fill"):
        said = denial(chained)
        assert "before anything in it runs" in said and "a command of its own" in said, \
            f"a stamp written in the same command can't count, and the message must say how to order it: {said}"
    assert "a command of its own" not in denial('echo "review_stamp.py write"; gh pr create --fill'), "quoted text writes nothing"
    assert guard("cd no-such-dir; gh pr create --fill", repo) == "deny", "a failed cd can't crash the guard open"
    assert guard("sh -c $'gh pr create --fill'", repo) == "deny", "sh -c $'...'"
    assert guard("""python3 -c 'print("gh pr create")'""", repo) == "allow", "phrase inside a string is not a PR"
    assert guard('grep -n "gh pr create" hooks/guard_bash.py', repo) == "allow"
    assert guard('grep -n "guard_bash\\|gh pr create" bin/docs', repo) == "allow", "a | inside a pattern starts no command"
    assert guard("cat > notes.md <<'EOF'\nRun gh pr create\n| gh pr create --fill\nEOF", repo) == "allow", "heredoc text"
    assert guard("cat > notes.md <<'EOF'\ntext\nEOF\ngh pr create --fill", repo) == "deny", "a real one after a heredoc"
    assert denial("cat > notes.md <<'EOF'\ntext\nEOF\n\n  \n\ngh pr create --fill") == \
        denial("cat > notes.md <<'EOF'\ntext\nEOF\ngh pr create --fill"), "blank lines before it change nothing"
    runs = ['GH_HOST="x" gh pr create --fill', 'echo "$(gh pr create --fill)"', "cat <<EOF\n$(gh pr create --fill)\nEOF",
            "# <<EOF\ngh pr create --fill\nEOF", "echo $((1<<2)); gh pr create --fill", 'printf \\" | gh pr create --fill',
            "echo `gh pr create --fill`", "echo \"$(printf %s ')' ; gh pr create --fill)\"",
            "cat <<\\EOF\nbody\nEOF\ngh pr create --fill", "cat <<\\EOF\nit's\nEOF\ngh pr create --fill", "echo $'it\\'s' ; gh pr create --fill", 'GH_REPO="alopezari/"agents-kit gh pr create --fill',
            "printf %s foo\\ #bar; gh pr create --fill", "x=1; arr[x<<2]=value\ngh pr create --fill",
            "(( $(gh pr create --fill) ))", "echo 'a' `gh pr create --fill`", "cat <<- EOF\n\t`gh pr create --fill`\n\tEOF",
            "cat <<EOF\nx\nEOF\ncat <<'X'\n`y`\nX\ngh pr create --fill", "echo \"a\\\"$(gh pr create --fill)\"",
            "cat <<'EOF'x\n`true`\nEOFx\ngh pr create --fill", "cat <<EOF'x'\nEOF\nEOFx\ngh pr create --fill",
            "echo \"$\\\n(gh pr create --fill)\"", "echo $\\\n(gh pr create --fill)",
            "eval 'gh pr create --fill'", "bash -lc 'gh pr create --fill'", "sh -c \"cd x && gh pr create --fill\"",
            "command gh pr create --fill", "env GH_HOST=x gh pr create --fill", "env -i PATH=/bin gh pr create --fill",
            "nohup gh pr create --fill", "time gh pr create --fill", "exec gh pr create --fill", "command -- gh pr create --fill",
            "env -u GH_TOKEN gh pr create --fill", "exec -a gh gh pr create --fill", "time -f %E gh pr create --fill",
            "exec -aSlip gh pr create --fill", "env -uGH_TOKEN gh pr create --fill", "gh pr new --fill",
            "env X=1 gh pr new --fill"]
    for command in runs:
        assert guard(command, repo) == "deny", f"the shell runs gh here: {command!r}"
    inert = ["cat <<EOF\n EOF\ngh pr create --fill\nEOF", "cat <<'END-MARK'\ngh pr create --fill\nEND-MARK",
             "echo 'a | gh pr create'", "cat <<-EOF\n\tgh pr create\n\tEOF",
             "python3 - <<'PY'\ns = '`x`|gh pr create $(y)'\nPY", "python3 - <<'PY'\ns = \"bash -lc 'gh pr create'\"\nPY",
             "grep -n 'eval `gh pr create`' notes.md","grep -n '`gh pr create`' notes.md",
             'echo "\\`gh pr create\\`"', "command -v gh pr create"]
    for command in inert:
        assert guard(command, repo) == "allow", f"nothing runs gh here: {command!r}"
    long_env = "env " + " ".join(f'V{i}="a"' for i in range(22)) + " true"
    started = child_cpu()
    assert guard(long_env, repo) == "allow" and child_cpu() - started < 3, "a long env line must not stall the guard"
    write_stamp(repo, "review")
    assert guard("gh pr create --fill", repo) == "deny", "behavior change needs validation too"
    assert guard(f"cd {repo} && ~/.agents/bin/evidence A1 gh pr create --fill", repo) == "deny", "the PR gate sees through the runner"
    assert guard("env X=1 evidence A1 gh pr create --fill", repo) == "deny"
    assert guard(f"cd {repo} && ~/.agents/bin/evidence-video --check 'opens a PR' A1 gh pr create --fill", repo) == "deny", \
        "the PR gate sees through the recorder"
    assert guard(f"cd {repo} && ~/.agents/bin/evidence-video --replay --check 'opens a PR' A1 gh pr create --fill", repo) \
        == "deny", "the PR gate sees through a replay"
    write_stamp(repo, "validate")
    assert guard("gh pr create --fill", repo) == "allow"
    assert guard("gh pr new --fill", repo) == "allow", "gh's alias passes the same gate"
    open(os.path.join(repo, "CHANGELOG.md"), "w").write("- A line (#12).\n")
    assert guard("gh pr create --fill", repo) == "allow", "the changelog line CI checks doesn't invalidate the stamps"
    os.makedirs(os.path.join(repo, "changelog.d"))
    open(os.path.join(repo, "changelog.d", "feat~x.md"), "w").write("- A line.\n")
    assert guard("gh pr create --fill", repo) == "allow", "nor does its own changelog.d entry"
    os.makedirs(os.path.join(repo, "hooks"))
    open(os.path.join(repo, "hooks", "changelog_check.py"), "w").write("x = 1\n")
    assert guard("gh pr create --fill", repo) == "deny", "code named after the changelog is still code"
    for kind in ("review", "validate"):
        write_stamp(repo, kind)
    open(os.path.join(repo, "app.py"), "a").write("z = 3\n")
    assert guard("gh pr create --fill", repo) == "deny", "edit after stamps must invalidate them"
    git(repo, "checkout", "trunk", "--", "app.py")
    for kind in ("review", "validate"):
        write_stamp(repo, kind)
    git(repo, "mv", "app.py", "CHANGELOG.txt")
    assert guard("gh pr create --fill", repo) == "deny", "code renamed to a changelog name is still code removed"
    for kind in ("verify", "verify-empty", "verify-partial"):
        done = subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", kind], cwd=repo, capture_output=True, text=True)
        checked = subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", kind], cwd=repo)
        assert done.returncode != 0 and "stop_checks.py verify" in done.stderr and checked.returncode == 1, (kind, done)


def stamps_survive_merging_the_default_branch(base):
    repo = new_repo(base)
    commit = ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam"]
    lines = [f"line_{n} = {n}\n" for n in range(1, 31)]
    open(os.path.join(repo, "app.py"), "w").write("".join(lines))
    open(os.path.join(repo, "other.py"), "w").write("z = 1\n")
    git(repo, "add", "-A")
    git(repo, *commit, "thirty lines")
    git(repo, "switch", "-q", "-c", "feature")
    open(os.path.join(repo, "app.py"), "w").write("".join(lines[:14] + ["line_15 = 'changed'\n"] + lines[15:]))
    git(repo, *commit, "the change")

    def check(kind):
        return subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", kind], cwd=repo).returncode == 0

    def on_trunk(edit):
        git(repo, "switch", "-q", "trunk")
        edit()
        git(repo, *commit, "trunk moves")
        git(repo, "switch", "-q", "feature")
        merged = git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "merge", "-q", "--no-edit", "trunk")
        assert merged.returncode == 0, merged.stderr

    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0
    code = f"import sys; sys.path.insert(0, {H!r}); import review_stamp as r; r.record_verify('verify', r.fingerprint())"
    subprocess.run(["python3", "-c", code], cwd=repo, check=True)
    assert check("review") and check("validate") and check("verify")

    on_trunk(lambda: open(os.path.join(repo, "other.py"), "w").write("z = 2\n"))
    assert check("review") and check("validate"), "merging trunk leaves the branch's own diff as it was"
    assert guard("gh pr create --fill", repo) == "allow", "so the gate still holds the review and validation"
    assert not check("verify"), "but verify ran on code without trunk's change: it runs again"
    on_trunk(lambda: open(os.path.join(repo, "app.py"), "w").write("".join(["line_1 = 'trunk'\n"] + lines[1:])))
    assert check("review"), "a trunk edit outside the change's context lines, in the same file"
    on_trunk(lambda: open(os.path.join(repo, "app.py"), "w").write(
        "".join(["line_1 = 'trunk'\n"] + lines[1:11] + ["line_12 = 'trunk'\n"] + lines[12:])))
    assert not check("review") and not check("validate"), "a trunk edit next to the change: what was reviewed moved"
    assert guard("gh pr create --fill", repo) == "deny"
    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0
    open(os.path.join(repo, "new.py"), "w").write("a = 1\n")
    assert not check("review"), "an untracked file is part of the change"
    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0
    open(os.path.join(repo, "new.py"), "w").write("a = 2\n")
    assert not check("review"), "and so is its content"
    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0
    git(repo, "add", "new.py")
    git(repo, *commit, "add new.py")
    assert check("review"), "committing a reviewed untracked file keeps the stamp"
    for before, after, why in [("x = 2\n", "x = 2 \n", "trailing whitespace"), ("x = 2\n", "x = 2\r\n", "a line ending"),
                               (b"s = '\xe9'\n", b"s = '\xe8'\n", "a byte that isn't UTF-8")]:
        mode = "wb" if isinstance(before, bytes) else "w"
        open(os.path.join(repo, "edge.py"), mode, **({} if mode == "wb" else {"newline": ""})).write(before)
        for kind in ("review", "validate"):
            assert write_stamp(repo, kind).returncode == 0, f"stamping {why}"
        assert check("review"), why
        open(os.path.join(repo, "edge.py"), mode, **({} if mode == "wb" else {"newline": ""})).write(after)
        assert not check("review"), f"changing {why} is an edit"
    open(os.path.join(repo, ".gitattributes"), "w").write("*.cfg diff=nocomments\n")
    git(repo, "config", "diff.nocomments.textconv", "sed -e s/#.*//")
    open(os.path.join(repo, "app.cfg"), "w").write("a = 1  # one\n")
    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0
    open(os.path.join(repo, "app.cfg"), "w").write("a = 1  # two\n")
    assert not check("review"), "a diff text converter can't hide an edit"
    for name, kind in [(n, k) for n in ("año.py", 'a"b.py', "tab\tname.py", "CHANGELOG.md\n") for k in ("review", "validate", "verify")]:
        open(os.path.join(repo, name), "w").write(f"{kind} = 1\n")
        if kind == "verify":
            subprocess.run(["python3", "-c", code], cwd=repo, check=True)
        else:
            assert write_stamp(repo, kind).returncode == 0
        open(os.path.join(repo, name), "w").write(f"{kind} = 2\n")
        assert not check(kind), f"an edit to {name!r}, a name git quotes, invalidates the {kind} stamp"
    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0
    index = os.path.join(repo, ".git", "index")
    saved = open(index, "rb").read()
    open(index, "wb").write(b"not an index")
    assert not check("review") and not check("verify"), "a git failure isn't an empty change"
    phase = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "--refresh"], cwd=repo, capture_output=True,
                           text=True)
    assert phase.stdout.startswith("stamps: git"), ("the status line says it failed", phase)
    open(index, "wb").write(saved)
    assert check("review")


def validate_stamp_needs_evidence(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feat/evidence")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    reports = os.path.expanduser("~/.agents/bin/reports")
    report = subprocess.run([reports, "path", "validation"], cwd=repo, capture_output=True, text=True).stdout.strip()
    evidence = subprocess.run([reports, "path", "evidence"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert os.path.isdir(evidence) and os.path.dirname(evidence) == os.path.dirname(report), (report, evidence)
    assert os.path.basename(evidence) == os.path.basename(report).replace("validation-", "evidence-")[:-3], evidence

    ran = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "A1", "python3", "-c", "print('seen it'); exit(3)"],
                         cwd=repo, capture_output=True, text=True)
    with open(os.path.join(evidence, "A1.txt")) as fh:
        saved = fh.read()
    assert ran.returncode == 3 and "seen it" in ran.stdout, ran
    assert "python3 -c" in saved and "exit(3)" in saved and repo in saved and "exit 3" in saved and "seen it" in saved, saved
    assert subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "A1"], cwd=repo, capture_output=True).returncode == 64
    os.chmod(evidence, 0o500)
    try:
        unsaved = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "A9", "true"], cwd=repo, capture_output=True, text=True)
    finally:
        os.chmod(evidence, 0o700)
    assert unsaved.returncode == 74 and "A9.txt" in unsaved.stderr, "evidence that couldn't be saved isn't a pass: " + unsaved.stderr
    slow = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "A8", "bash", "-c", "echo first; sleep 1; echo last"],
                          cwd=repo, capture_output=True, text=True)
    with open(os.path.join(evidence, "A8.txt")) as fh:
        assert "last" in fh.read(), "the saved output is complete"
    elsewhere = os.path.join(base, "guide-evidence")
    os.makedirs(elsewhere)
    outside = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "M1", "echo", "from the guide"], cwd=base,
                             capture_output=True, text=True, env={**os.environ, "EVIDENCE_DIR": elsewhere})
    assert outside.returncode == 0 and "from the guide" in open(os.path.join(elsewhere, "M1.txt")).read(), outside.stderr
    outside = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "M3", "bash", "-c", "exit 5"], cwd=base,
                             capture_output=True, text=True, env={**os.environ, "EVIDENCE_DIR": elsewhere})
    assert outside.returncode == 5 and evidence_header(os.path.join(elsewhere, "M3.txt")) == ("none", False, None), \
        ("no repository: no commit, no tree, the exit code kept", outside.stderr)
    unborn = os.path.join(base, "unborn")
    git(base, "init", "-q", unborn)
    first = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "M4", "true"], cwd=unborn,
                           capture_output=True, text=True, env={**os.environ, "EVIDENCE_DIR": elsewhere})
    assert first.returncode == 0 and evidence_header(os.path.join(elsewhere, "M4.txt")) == ("none", False, None), first.stderr
    unset_dir = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "M2", "true"], cwd=base, capture_output=True, text=True,
                               env={**os.environ, "EVIDENCE_DIR": ""})
    assert unset_dir.returncode == 74 and "EVIDENCE_DIR" in unset_dir.stderr, "an empty EVIDENCE_DIR means step 0 failed"
    escaped = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "../out", "true"], cwd=repo, capture_output=True)
    assert escaped.returncode == 64 and not os.path.exists(os.path.join(os.path.dirname(evidence), "out.txt")), "an id is a file name"

    def write_validate():
        return subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", "validate"], cwd=repo, capture_output=True, text=True)

    def stamped():
        return subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", "validate"], cwd=repo).returncode == 0

    done = write_validate()
    assert done.returncode == 2 and "validation report" in done.stderr and not stamped(), done
    with open(os.path.join(evidence, "empty.png"), "w"):
        pass
    record_video(evidence, "A1.webm")
    with open(report, "w") as fh:
        fh.write("A. CLI\n\n| # | Check | Case | Expected | Result | Evidence |\n|---|---|---|---|---|---|\n"
                 "| A1 | exits 3 | − | exit 3 | PASS | [output](evidence-x/A1.txt) [video](evidence-x/A1.webm) |\n"
                 "| A2 | prints | + | prints it | PASS | printed it, rc=0 |\n"
                 "| A3 | staging only | + | | NOT RUN | needs staging |\n\n"
                 "B. UI\n\n| # | Check | Case | Expected | Result | Evidence |\n|---|---|---|---|---|---|\n"
                 "| B1 | page | + | page shown | FAIL | ![page](empty.png) |\n"
                 "| B2 | named inside another name | + | rc=0 | PASS | xA1.txt |\n"
                 "| B3 | a \\| b in the check | + | rc=0 | PASS | rc=0 |\n"
                 "| B4 | bold result | + | rc=0 | **PASS** | rc=0 |\n"
                 "| B5 | empty evidence | + | rc=0 | PASS ||\n"
                 "| B6 | no evidence cell | + | rc=0 | PASS |\n\n"
                 "D. Bold header\n\n| # | Check | Case | **Expected** | **Result** | **Evidence** |\n|---|---|---|---|---|---|\n| D1 | x | + | rc=0 | PASS | rc=0 |\n\n"
                 "C. No outer pipes\n\n# | Check | Case | Expected | Result | Evidence\n---|---|---|---|---|---\nC1 | x | + | rc=0 | PASS | rc=0\n")
    done = write_validate()
    named = {row for row in ("A1", "A2", "A3", "B1", "B2", "B3", "B4", "B5", "B6", "C1", "D1") if f"{row}:" in done.stderr}
    assert done.returncode == 2 and named == {"A2", "B1", "B2", "B3", "B4", "B5", "B6", "C1", "D1"} and not stamped(), done.stderr
    with open(os.path.join(evidence, "b1.png"), "wb") as fh:
        fh.write(b"\x89PNG")
    record_video(evidence, "b1.webm")
    record_environment(evidence)
    with open(report, "w") as fh:
        fh.write("| # | Check | Case | Expected | Result | Evidence |\n|---|---|---|---|---|---|\n"
                 "| A1 | exits 3 | − | exit 3 | PASS | `A1.txt` `A1.webm` |\n| A3 | staging only | + | | NOT RUN | needs staging |\n"
                 "| B1 | page | + | page shown | FAIL | ![page](evidence-x/b1.png) [video](evidence-x/b1.webm) |\n"
                 f"| B2 | linked by absolute path, as validate writes it | + | rc=0 | PASS | [output]({evidence}/A1.txt) [video]({evidence}/A1.webm) |\n"
                 + test_types_section(repo, "A1.txt"))
    done = write_validate()
    assert done.returncode == 0 and stamped(), done.stderr
    listed = subprocess.run([reports], cwd=repo, capture_output=True, text=True).stdout
    assert "A1.txt" in listed and "b1.png" in listed and "\x89PNG" not in listed, listed

    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    commit, dirty, tree = evidence_header(os.path.join(evidence, "A1.txt"))
    assert (commit, dirty) == (head, True) and git(repo, "show", f"{tree}:app.py").stdout == "x = 1\ny = 2\n", \
        ("the header names the commit, the uncommitted edit and the content it ran on", commit, dirty, tree)
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "checked")
    head, index = git(repo, "rev-parse", "HEAD").stdout.strip(), os.path.join(repo, ".git", "index")
    later = time.time() + 100
    os.utime(os.path.join(repo, "app.py"), (later, later))  # a plain `git status` would refresh the index's stat data
    before = open(index, "rb").read()

    def run_evidence(name, *command):
        ran = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), name, *command], cwd=repo, capture_output=True, text=True)
        return ran, evidence_header(os.path.join(evidence, f"{name}.txt"))
    ran, header = run_evidence("T1", "true")
    assert ran.returncode == 0 and header == (head, False, git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()), (ran, header)
    assert open(index, "rb").read() == before, "the repository's index is untouched"
    open(os.path.join(repo, "new.py"), "w").write("z = 3\n")
    ran, (commit, dirty, tree) = run_evidence("T2", "true")
    assert (commit, dirty) == (head, True) and git(repo, "show", f"{tree}:new.py").stdout == "z = 3\n", \
        ("an untracked file is an uncommitted change, and part of the content", commit, dirty, tree)
    assert open(index, "rb").read() == before, "the repository's index is untouched"
    ran, (commit, dirty, tree) = run_evidence("T3", "bash", "-c", "git add -A && git -c user.email=t@t -c user.name=t commit -qm during")
    assert ran.returncode == 0 and git(repo, "rev-parse", "HEAD").stdout.strip() != head, ran
    assert (commit, dirty) == (head, True) and git(repo, "show", f"{tree}:new.py").stdout == "z = 3\n", \
        ("the state from before the command, not the commit it made", commit, dirty, tree)
    saved = open(index, "rb").read()
    open(index, "wb").write(b"not an index")
    try:
        ran, header = run_evidence("T4", "bash", "-c", "exit 4")
    finally:
        open(index, "wb").write(saved)
    assert ran.returncode == 4 and header[2] == "unknown" and "evidence:" in ran.stderr, \
        ("a git failure leaves the tree unknown, says so, and keeps the exit code", ran, header)
    unreadable = os.path.join(repo, "locked.py")
    open(unreadable, "w").write("secret\n")
    os.chmod(unreadable, 0)
    try:
        ran, header = run_evidence("T5", "true")
    finally:
        os.remove(unreadable)
    assert header[1:] == (True, "unknown") and "evidence:" in ran.stderr, \
        ("a file git can't read leaves the tree unknown, and the uncommitted change still shows", ran, header)


def evidence_header(path):
    """(commit, whether it had uncommitted changes, tree or None) from the `# in` line bin/evidence saved in path."""
    text = open(path).read()
    found = re.match(r"# in .*, exit \d+, commit (\S+?)(, uncommitted changes)?(?:, tree (\S+))?\n(?:# fingerprint \S+\n)?\$ ", text)
    assert found, text
    return found.group(1), bool(found.group(2)), found.group(3)


def validate_stamp_refuses_stale_evidence(base):
    repo, attempt = validation_fixture(base, "feat/stale")
    row = validation_row("A1", "", "+", "PASS", "[output](a1.txt) [video](a1.webm)")
    evidence = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "evidence"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()

    def check(name="a1", *command):
        ran = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), name, *(command or ("python3", "-c", "print('ran')"))],
                             cwd=repo, capture_output=True, text=True)
        assert ran.returncode == 0, ran

    def commit(files=None, *command):
        for name, content in (files or {}).items():
            os.makedirs(os.path.dirname(os.path.join(repo, name)), exist_ok=True)
            open(os.path.join(repo, name), "w").write(content)
        if command:
            assert git(repo, *command).returncode == 0, command
        git(repo, "add", "-A")
        done = git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "change")
        assert done.returncode == 0, done

    index = os.path.join(repo, ".git", "index")

    def stamp(rows):
        before = open(index, "rb").read()
        done = attempt(rows, criteria=None)
        assert open(index, "rb").read() == before, "the gate compares through a copy of the index, never the real one"
        return done

    def stamped(warned=None, rows=row):
        done = stamp(rows)
        assert done.returncode == 0 and "validate stamp written" in done.stdout, (done.stdout, done.stderr)
        assert ("a1.txt" in done.stdout) == bool(warned) and (not warned or warned in done.stdout), done.stdout

    def refused(path, why="ran on", rows=row):
        done = stamp(rows)
        assert done.returncode == 2 and "validate stamp written" not in done.stdout, (path, done.stdout, done.stderr)
        assert "a1.txt" in done.stderr and why in done.stderr and re.search(rf"(?<![\w/.-]){re.escape(path)}(?![\w/.-])", done.stderr), \
            (path, done.stderr)
        return done.stderr

    open(os.path.join(repo, "notes.tmp"), "w").write("untracked\n")
    check()
    stamped()
    commit()
    stamped()  # the content it ran on, now committed
    open(os.path.join(repo, "app.py"), "a").write("z = 3\n")
    refused("app.py")
    commit()
    refused("app.py")
    check()
    stamped()
    commit({"tests/test_app.py": "assert True\n"})
    stamped(warned="tests/test_app.py")
    check()
    commit({"changelog.d/stale.md": "- A changelog entry, often written last.\n"})
    stamped()  # outside the stamps' fingerprint, so it doesn't outdate the checks either
    commit({"README.md": "# app\n"})
    refused("README.md")
    check()
    commit({"tests/test_app.py": "assert 1\n", "app.py": "x = 4\n"})
    assert "tests/test_app.py" not in refused("app.py"), "only the changed files that aren't tests are named"
    check()
    commit(None, "mv", "app.py", "tests/app.py")
    refused("app.py")  # a rename into tests/ still removes app.py
    check()
    commit({"app.py": "x = 6\n"})
    refused("app.py", rows=validation_row("A1", "", "+", "FAIL", "[output](a1.txt) [video](a1.webm)"))  # a FAIL also rests on its run
    stamped(rows=validation_row("A1", "", "+", "NOT RUN", "[output](a1.txt) [video](a1.webm)"))  # a row that didn't run cites nothing
    check("a1", "bash", "-c", f"echo ran\n# in {repo}, 2026-10-25 10:00:00 +0200, exit 0")
    commit({"app.py": "x = 5\n"})
    refused("app.py")  # a script line shaped like the header doesn't hide the real one
    check("a2")
    record_video(evidence, "a2.webm")
    both = validation_row("A1", "", "+", "PASS", "[output](a1.txt) [video](a1.webm)") + validation_row("A2", "", "+", "PASS", "[output](a2.txt) [video](a2.webm)")
    assert "a2.txt" not in refused("app.py", rows=both), "a check run on the current content isn't out of date"
    os.remove(os.path.join(evidence, "a2.txt"))

    def saved_as(header):
        with open(os.path.join(evidence, "a1.txt"), "w") as fh:
            fh.write(f"# in {repo}, 2026-10-25 10:00:00 +0200, exit 0{header}\n$ python3 app.py\n\nran\n")
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    for unknown in ("", ", commit none", f", commit {head}, tree unknown"):
        saved_as(unknown)
        stamped()  # outside a repository, or git failed: nothing to compare
    with open(os.path.join(evidence, "a1.txt"), "w") as fh:
        fh.write(f"$ python3 app.py\n# in {repo}, 2026-10-25 10:00:00 +0200, exit 0\n\nran\n")
    stamped()  # written before this change, with the command first
    saved_as(f", commit {head}, tree {'1234567890abcdef' * 2 + '12345678'}")
    stamped(warned="can't be compared")
    sha256_name = "ab" * 32  # not a valid object name in a SHA-1 repository: git fails, it doesn't say "missing"
    saved_as(f", commit {head}, tree {sha256_name}")
    refused(sha256_name, why="couldn't look up")
    broken = subprocess.run(["git", "mktree", "--missing"], cwd=repo, capture_output=True, text=True,
                            input=f"040000 tree {'abcdef1234567890' * 2 + 'abcdef12'}\tsub\n").stdout.strip()
    saved_as(f", commit {head}, tree {broken}")
    refused("abcdef1234567890abcdef1234567890abcdef12", why="unable to read")


def validate_stamp_requires_an_expected_result(base):
    repo, attempt = validation_fixture(base, "feat/expected")
    ok = validation_row("E1", "", "+", "PASS") + validation_row("E2", "", "\u2212", "FAIL", expected="exit 3, `denied`")
    done = attempt(ok, criteria=None)
    assert done.returncode == 0 and "validate stamp written" in done.stdout, done.stdout + done.stderr

    def refused(rows, offending, **kwargs):
        done = attempt(rows, criteria=None, **kwargs)
        assert done.returncode == 2 and "validate stamp written" not in done.stdout, (rows, done.stdout, done.stderr)
        assert "Expected" in done.stderr, done.stderr
        for row in ("E1", "E2", "N1", "T1", "T2", "T3", "T4"):
            assert (f"{row}:" in done.stderr) == (row in offending), (row, offending, done.stderr)

    for blank in ("", " ", "\u2014\u00a0\u2014", "-", "\u2014", "*", "_", "`", "**\u2014**"):
        refused(ok + validation_row("T1", "", "+", "PASS", expected=blank), ["T1"])
    refused(ok + validation_row("T1", "", "+", "FAIL", expected="\u2014"), ["T1"])
    no_column = "| # | Check | Case | Result | Evidence |\n|---|---|---|---|---|\n"
    refused("| T1 | check | + | PASS | a1.txt |\n| T2 | check | \u2212 | FAIL | a1.txt |\n", ["T1", "T2"],
            head=no_column)
    refused(validation_row("T1", "", "+", "PASS", expected="") + "\nB. Another block\n\n" + no_column
            + "| T2 | check | + | PASS | a1.txt |\n| T3 | check | + | NOT RUN | needs staging |\n",
            ["T1", "T2"])
    worded = "| # | AC | Check | Case (+/\u2212) | Expected (exact output) | Result | Evidence |\n|---|---|---|---|---|---|---|\n"
    done = attempt(ok, criteria=None, head=worded)
    assert done.returncode == 0, "a header that words the column more fully is still the Expected column: " + done.stderr
    refused(ok + validation_row("T1", "", "+", "PASS", expected=""), ["T1"], head=worded)
    unran = validation_row("N1", "", "+", "NOT RUN", "needs staging", expected="")
    done = attempt(ok + unran, criteria=None)
    assert done.returncode == 0, "a row that didn't run asserts nothing, so it needs no Expected: " + done.stderr
    done = attempt("| N1 | check | + | NOT RUN | needs staging |\n", criteria=None, head=no_column)
    assert done.returncode == 0, "and a table of such rows needs no column: " + done.stderr


def a_checks_guide_results_table_needs_no_expected_column(base):
    # The Expected rule is the validation report's; a guide's step has **Expected:** in its own text.
    guide = ("### M1. Pay by card\n\n**Where:** you\n\n### P1. Backfill\n\n**Where:** the agent, on this machine\n\n"
             "## Results (2026-10-27)\n\n| Step | Result | Evidence |\n|---|---|---|\n| M1 | PASS | m1.txt |\n| P1 | FAIL | p1.txt |\n")
    code = f"import json, sys; sys.path.insert(0, {H!r}); import review_stamp; print(json.dumps(review_stamp.guide_steps(sys.stdin.read())))"
    done = subprocess.run(["python3", "-B", "-c", code], input=guide, capture_output=True, text=True)
    steps = json.loads(done.stdout)
    assert steps["M1"]["result"] == "PASS" and steps["P1"]["result"] == "FAIL", (done.stdout, done.stderr)


def a_checks_guide_step_can_wait_or_be_waived(base):
    code = (f"import json, sys; sys.path.insert(0, {H!r}); import review_stamp; text = sys.stdin.read(); "
            "print(json.dumps([{s: i['result'] for s, i in review_stamp.guide_steps(text).items()}, "
            "[row[1] for row in review_stamp.result_rows(text.splitlines(), None)]]))")

    def read(rows, *later):
        guide = "### P1. Load\n\n### P2. One run\n\n### P3. Publish\n" + "".join(
            f"\n## Results (2026-12-0{n})\n\n| Step | Result | Evidence |\n|---|---|---|\n{table}" for n, table in enumerate((rows,) + later, 1))
        done = subprocess.run(["python3", "-B", "-c", code], input=guide, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    steps, rows = read("| P1 | PASS | p1.txt |\n| P2 | WAITING | the next monthly run, 2027-01-01 |\n"
                       "| P3 | **WAIVED** | publishing the site is the owner's step |\n")
    assert steps == {"P1": "PASS", "P2": "WAITING", "P3": "WAIVED"}, steps
    assert rows == ["PASS"], f"a validation report's rows stay PASS, FAIL and NOT RUN: {rows}"
    steps, _ = read("| P1 | WAITING | |\n| P2 | WAIVED | - |\n| P3 | WAIVED | the owner's step |\n")
    assert steps == {"P1": None, "P2": None, "P3": "WAIVED"}, f"a WAITING or WAIVED row that says no why reads as not run: {steps}"
    steps, _ = read("| P1 | PASS | p1.txt |\n| P2 | WAITING | the next build |\n| P3 | PASS | p3.txt |\n", "| P1 | | |\n| P2 | | |\n")
    assert steps == {"P1": "PASS", "P2": "WAITING", "P3": "PASS"}, f"a later row with no result changes nothing: {steps}"
    sums = {"P1": ("WAITING", "WAIVED"), "P2": ("WAIVED", "PASS"), "P3": ("WAITING", "NOT RUN")}
    steps, _ = read("".join(f"| {step}{sub} | {result} | e{step}{sub} |\n" for step, results in sums.items()
                            for sub, result in zip("ab", results)))
    assert steps == {"P1": "WAITING", "P2": "WAIVED", "P3": None}, f"sub-steps add up NOT RUN, WAITING, WAIVED, PASS: {steps}"
    steps, _ = read("| P1a | FAIL | p1a.txt |\n| P1b | WAITING | the next build |\n| P2 | PASS | p2.txt |\n| P3 | WAITING | the next build |\n",
                    "| P2 | PENDING | waits for the next review |\n| P3 | PENDING | after the install |\n")
    assert steps == {"P1": "FAIL", "P2": None, "P3": None}, f"a later PENDING row replaces a PASS or a WAITING: {steps}"


def probe_environment(repo, *probes, path=None):
    """(the record bin/evidence-env prints in repo, with the repo's environment file listing probes, its seconds, the
    children's CPU seconds)."""
    overlay = os.path.expanduser("~/.agents/repos/repo/environment")
    os.makedirs(os.path.dirname(overlay), exist_ok=True)
    try:
        if probes:
            with open(overlay, "w") as fh:
                fh.write("\n".join(probes) + "\n")
        started, cpu = time.time(), child_cpu()
        done = subprocess.run([os.path.expanduser("~/.agents/bin/evidence-env")], cwd=repo, capture_output=True, text=True,
                              timeout=100, env={**os.environ, "PATH": path or os.environ["PATH"]})
        elapsed, cpu = time.time() - started, child_cpu() - cpu
    finally:
        if os.path.exists(overlay):
            os.remove(overlay)
    assert done.returncode == 0, done.stderr
    return done.stdout, elapsed, cpu


def evidence_env_records_the_environment(base):
    repo = new_repo(base)
    out, _, _ = probe_environment(repo)
    lines = out.splitlines()
    assert f"branch: {git(repo, 'branch', '--show-current').stdout.strip()}" in lines, out
    assert f"commit: {git(repo, 'rev-parse', 'HEAD').stdout.strip()}" in lines, out
    assert f"OS: {subprocess.run(['uname', '-sr'], capture_output=True, text=True).stdout.strip()}" in lines, out
    assert "##" not in out and "docker" not in out and "incomplete" not in out, "without a repo file or a compose file, only the default lines: " + out

    out, _, _ = probe_environment(repo, "echo probe-ok", "# a comment", "")
    assert "$ echo probe-ok (exit 0)\nprobe-ok\n" in out and "comment" not in out and "incomplete" not in out, out

    bin_dir = os.path.join(base, "fakebin")
    os.makedirs(bin_dir)
    with open(os.path.join(bin_dir, "docker"), "w") as fh:
        fh.write("#!/bin/sh\necho \"$@\"\necho 'shop-web-1: Up 5 minutes'\n")
    os.chmod(os.path.join(bin_dir, "docker"), 0o755)
    path = bin_dir + os.pathsep + os.environ["PATH"]
    assert "shop-web-1" not in probe_environment(repo, path=path)[0], "no compose file, no services"
    open(os.path.join(repo, "compose.yaml"), "w").write("services: {}\n")
    out, _, _ = probe_environment(repo, path=path)
    assert "$ docker ps" in out and "shop-web-1: Up 5 minutes" in out, "the services, when the repo has a compose file: " + out


def evidence_env_survives_probes_that_fail_hang_or_flood(base):
    repo = new_repo(base)
    pidfile = os.path.join(base, "sleeper.pid")
    sleeper = f"sh -c 'echo $$ > {pidfile}; exec sleep 997'; true"
    out, elapsed, cpu = probe_environment(repo, sleeper, "false", "yes", "echo after")
    assert f"$ {sleeper} (timed out)" in out and "$ false (exit 1)" in out and "$ yes (output cut at 4096 bytes)" in out, out
    assert "$ echo after (exit 0)\nafter\n" in out, "later probes still run: " + out
    last = out.rstrip().splitlines()[-1]
    assert last.startswith("incomplete: ") and all(name in last for name in (sleeper, "false", "yes")) and "echo after" not in last, out
    flood = out.split("$ yes (output cut at 4096 bytes)\n")[1].split("\n\n## ")[0]
    assert len(flood) == 4095, "the flood is cut at exactly 4 KB (its last newline stripped): " + str(len(flood))
    # CPU, not wall time, bounds the flood: a `yes` read for its whole 10 s would burn ~10 s of CPU, a loaded runner only stretches the wait.
    assert cpu < 4 and elapsed < 60, (cpu, elapsed)
    sleeper_state = subprocess.run(["ps", "-o", "stat=", "-p", open(pidfile).read().strip()], capture_output=True, text=True).stdout.strip()
    assert sleeper_state in ("", "Z"), "a timed-out probe's children are killed, not left behind: " + sleeper_state


def run_evidence_env(cwd, **constants):
    """What bin/evidence-env prints in cwd with its module constants (PROBE_SECONDS, BIN...) replaced, so a test can reach
    its bounds in a second rather than a minute."""
    code = ("import importlib.machinery, importlib.util, json, sys; "
            "loader = importlib.machinery.SourceFileLoader('evidence_env', sys.argv[1]); "
            "m = importlib.util.module_from_spec(importlib.util.spec_from_loader('evidence_env', loader)); loader.exec_module(m); "
            "[setattr(m, k, v) for k, v in json.loads(sys.argv[2]).items()]; sys.exit(m.main())")
    done = subprocess.run(["python3", "-B", "-c", code, os.path.expanduser("~/.agents/bin/evidence-env"), json.dumps(constants)],
                          cwd=cwd, capture_output=True, text=True, timeout=100)
    assert done.returncode == 0, done.stderr
    return done.stdout


def evidence_env_keeps_its_bounds(base):
    repo = new_repo(base)
    source = open(os.path.expanduser("~/.agents/bin/evidence-env")).read()
    assert all(re.search(rf"^{bound}$", source, re.M) for bound in ("PROBE_SECONDS = 10", "RECORD_SECONDS = 60", "PROBE_BYTES = 4096")), \
        "the bounds the spec names"

    overlay = os.path.expanduser("~/.agents/repos/repo/environment")
    os.makedirs(os.path.dirname(overlay), exist_ok=True)
    try:
        with open(overlay, "w") as fh:
            fh.write("printf 'abcdefghij%.0s' 1 2 3\nsleep 991\nsleep 992\nsleep 993\necho late\n")
        started, cpu = time.time(), child_cpu()
        out = run_evidence_env(repo, PROBE_SECONDS=1, RECORD_SECONDS=2.5, PROBE_BYTES=25)
        cpu = child_cpu() - cpu
    finally:
        os.remove(overlay)
    assert "(output cut at 25 bytes)\nabcdefghijabcdefghijabcde\n" in out, "a probe is cut at exactly its byte bound: " + out
    assert "$ sleep 991 (timed out)" in out and "$ sleep 992 (timed out)" in out, out
    assert "$ sleep 993 (" in out and "$ echo late (not run)" in out and "late\n" not in out.split("$ echo late")[1], \
        "the record's budget, once spent, runs nothing more: " + out
    assert "echo late (not run: the record's 2.5 s ran out)" in out.splitlines()[-1], out
    assert cpu < 4, cpu

    blind = os.path.join(base, "blind-bin")
    os.makedirs(blind)
    with open(os.path.join(blind, "repo-name"), "w") as fh:
        fh.write("#!/bin/sh\nexit 3\n")
    os.chmod(os.path.join(blind, "repo-name"), 0o755)
    out = run_evidence_env(repo, BIN=blind)
    assert "repo-name (exit 3: the repo's environment probes weren't read)" in out.splitlines()[-1], \
        "a failed lookup is named, not taken for a repo without probes: " + out
    outside = os.path.join(base, "not-a-repo")
    os.makedirs(outside)
    out = run_evidence_env(outside)
    assert "git rev-parse --show-toplevel (exit " in out.splitlines()[-1] and "probes ran from the current directory" in out, out
    assert "branch: unknown" in out.splitlines() and "git branch --show-current (exit " in out.splitlines()[-1], \
        "a default line that fails says unknown and is named incomplete: " + out


def validate_stamp_needs_a_current_environment_record(base):
    repo, attempt = validation_fixture(base, "feat/env")
    evidence = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "evidence"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()
    record = os.path.join(evidence, "environment.txt")
    rows = validation_row("A1", "", "+", "PASS")

    def refused(*texts, rows=rows):
        done = attempt(rows, criteria=None)
        assert done.returncode == 2 and "validate stamp written" not in done.stdout, (done.stdout, done.stderr)
        for text in texts:
            assert text in done.stderr, f"{text!r} missing: {done.stderr}"

    def recorded(*probes):
        overlay = os.path.expanduser("~/.agents/repos/repo/environment")
        os.makedirs(os.path.dirname(overlay), exist_ok=True)
        try:
            if probes:
                with open(overlay, "w") as fh:
                    fh.write("\n".join(probes) + "\n")
            ran = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "environment", os.path.expanduser("~/.agents/bin/evidence-env")],
                                 cwd=repo, capture_output=True, text=True)
        finally:
            if os.path.exists(overlay):
                os.remove(overlay)
        assert ran.returncode == 0 and os.path.getsize(record) > 0, ran

    os.remove(record)
    refused("environment.txt", "evidence environment")
    refused("environment.txt", "evidence environment", rows=validation_row("A1", "", "\u2212", "FAIL", expected="exit 3"))
    open(record, "w").close()
    refused("environment.txt", "evidence environment")
    with open(record, "w") as fh:
        fh.write("branch: feat\ncommit: abc\nOS: Darwin 1\n")
    refused("wasn't saved through bin/evidence", "evidence environment")
    with open(record, "w") as fh:
        fh.write("# in /x, 2026-10-26 09:00:00 +0100, exit 1, commit none\n$ ~/.agents/bin/evidence-env\n\nTraceback (most recent call last):\n")
    refused("environment.txt exited 1", "evidence environment")
    recorded()
    done = attempt(rows, criteria=None)
    assert done.returncode == 0 and "environment" not in done.stdout, "a fresh record, complete: " + done.stdout + done.stderr
    open(os.path.join(repo, "app.py"), "a").write("z = 3\n")
    refused("environment.txt", "app.py", "evidence environment")
    recorded()
    assert attempt(rows, criteria=None).returncode == 0
    os.makedirs(os.path.join(repo, "tests"))
    open(os.path.join(repo, "tests", "test_app.py"), "w").write("assert True\n")
    done = attempt(rows, criteria=None)
    assert done.returncode == 0 and "environment.txt" in done.stdout and "tests/test_app.py" in done.stdout, \
        "a change to tests only warns, as it does for a check's output: " + done.stdout + done.stderr
    os.remove(record)
    done = attempt(validation_row("A1", "", "+", "NOT RUN", "needs staging"), criteria=None)
    assert done.returncode == 0, "no row ran, so nothing ran in an environment: " + done.stderr
    recorded("false", "echo after")
    done = attempt(rows, criteria=None)
    assert done.returncode == 0 and "incomplete" in done.stdout and "false" in done.stdout and "echo after" not in done.stdout, \
        "a failed probe is warned about, not refused: " + done.stdout + done.stderr


def validate_stamp_refuses_empty_recordings(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feat/recorded")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    reports = os.path.expanduser("~/.agents/bin/reports")
    report, evidence = (subprocess.run([reports, "path", kind], cwd=repo, capture_output=True, text=True).stdout.strip()
                        for kind in ("validation", "evidence"))
    for name, content in (("C1-done.png", b"\x89PNG"), ("C1.contact-sheet.png", b"\x89PNG"), ("C1.webm", b"")):
        with open(os.path.join(evidence, name), "wb") as fh:
            fh.write(content)
    record_environment(evidence)
    with open(report, "w") as fh:
        fh.write("| # | Check | Case | Expected | Result | Evidence |\n|---|---|---|---|---|---|\n"
                 "| C1 | pays | + | receipt shown | PASS | ![done](C1-done.png) ![frames](C1.contact-sheet.png) [video](C1.webm) |\n"
                 + test_types_section(repo, "C1-done.png"))

    def write_validate():
        return subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", "validate"], cwd=repo,
                              capture_output=True, text=True)

    done = write_validate()
    assert done.returncode == 2 and "C1.webm" in done.stderr and "record stop" in done.stderr, \
        "a row backed by its screenshots still can't hide a video the browser closed on: " + done.stderr
    with open(os.path.join(evidence, "C1.webm"), "wb") as fh:
        fh.write(b"\x1aE\xdf\xa3")
    done = write_validate()
    assert done.returncode == 0, done.stderr


def validate_stamp_needs_a_video_per_check(base):
    repo, attempt = validation_fixture(base, "feat/videos")
    evidence = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "evidence"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()
    for name, content in (("a2.txt", b"$ true\nexit 0\n"), ("a2.webm", b""), ("a3.txt", b"$ true\nexit 0\n"),
                          ("a3.mp4", b"\x00\x00\x00\x18ftyp"), ("below.webm", b"\x1aE\xdf\xa3")):
        with open(os.path.join(evidence, name), "wb") as fh:
            fh.write(content)
    log_only = validation_row("A1", "", "+", "PASS", "[output](a1.txt)")
    empty_video = validation_row("A2", "", "−", "FAIL", "[output](a2.txt) [video](a2.webm)")
    with_video = validation_row("A3", "", "+", "PASS", "[output](a3.txt) [video](a3.mp4)")
    not_run = validation_row("A4", "", "+", "NOT RUN", "needs staging")
    below = "\n[video](below.webm)\n"

    done = attempt(log_only + empty_video + with_video + not_run + below, criteria=None)
    listed = done.stderr[done.stderr.find("no usable video"):]
    assert done.returncode == 2 and "no usable video" in done.stderr, done.stderr
    assert "A1:" in listed and "A2:" in listed and "A3:" not in listed and "A4:" not in listed, listed
    assert "evidence-video" in listed and "record start" in listed, ("the refusal says how to record each kind", listed)
    os.remove(os.path.join(evidence, "a2.webm"))
    done = attempt(with_video + not_run, criteria=None)
    assert done.returncode == 0, done.stderr

    tools = os.path.join(base, "tools")  # this machine's PATH without vhs: python3 and git, and the system's
    os.makedirs(tools)
    for name, target in (("python3", sys.executable), ("git", shutil.which("git"))):
        os.symlink(target, os.path.join(tools, name))
    attempt(log_only, criteria=None)
    without_vhs = subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", "validate"], cwd=repo, capture_output=True,
                                 text=True, env={**os.environ, "PATH": f"{tools}:/usr/bin:/bin"})
    assert without_vhs.returncode == 2 and "install.sh" in without_vhs.stderr, without_vhs.stderr


def validation_fixture(base, branch):
    """(repo, attempt): attempt(rows, criteria, types, head) saves a spec whose Acceptance criteria are the lines of
    criteria (none when criteria is None) and a report of rows with the Test types table, then runs the validate stamp
    write. The evidence directory holds a1.txt and its video a1.webm."""
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", branch)
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    reports = os.path.expanduser("~/.agents/bin/reports")
    report, evidence = (subprocess.run([reports, "path", kind], cwd=repo, capture_output=True, text=True).stdout.strip()
                        for kind in ("validation", "evidence"))
    spec = subprocess.run([KIT + "/skills/kit-spec/path.sh"], cwd=repo, capture_output=True, text=True).stdout.strip()
    with open(os.path.join(evidence, "a1.txt"), "w") as fh:
        fh.write("$ python3 app.py\nexit 0\n")
    record_video(evidence, "a1.webm")
    record_environment(evidence)

    def attempt(rows, criteria=("1. One. \u2014 verify: tests/a.py", "2. Two. \u2014 verify: tests/b.py"), types=None,
                head="| # | AC | Check | Case (+/\u2212) | Expected | Result | Evidence |\n|---|---|---|---|---|---|---|\n"):
        if criteria is not None:
            with open(spec, "w") as fh:
                fh.write("# T\n\nRisk: standard \u2014 local\n\n## Acceptance criteria\n" + "\n".join(criteria) + "\n\n## Out of scope\n- x\n")
        with open(report, "w") as fh:
            fh.write(head + rows + (types if types is not None else test_types_section(repo)))
        return subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", "validate"], cwd=repo,
                              capture_output=True, text=True)

    return repo, attempt


def validation_row(number, acs, case, result, evidence="a1.txt a1.webm", expected="exit 0"):
    return f"| {number} | {acs} | check | {case} | {expected} | {result} | {evidence} |\n"


def validate_stamp_checks_criteria_coverage(base):
    repo, attempt = validation_fixture(base, "feat/coverage")
    one = validation_row("A1", "AC1", "+", "PASS") + validation_row("A2", "AC1", "\u2212", "PASS")
    two_plus = validation_row("A3", "AC2", "+", "PASS")
    two_minus_ran = validation_row("A4", "AC2", "\u2212", "FAIL")

    def refused(rows, *named, **kwargs):
        done = attempt(rows, **kwargs)
        assert done.returncode == 2 and "validate stamp written" not in done.stdout, (rows, done.stdout, done.stderr)
        for text in named:
            assert text in done.stderr, f"{text!r} missing: {done.stderr}"
        return done.stderr

    said = refused(one + two_plus, "AC2 has no negative (\u2212) row that ran")
    assert "AC1 has" not in said, "only the criterion that lacks something is named: " + said
    assert "AC2 has no PASS row" in refused(one + two_minus_ran), "a \u2212 FAIL alone doesn't pass the criterion"
    refused(one + validation_row("A3", "AC2", "+", "NOT RUN", "needs staging") + validation_row("A4", "AC2", "\u2212", "NOT RUN", "needs staging"),
            "AC2 has no PASS row", "AC2 has no negative")
    refused(validation_row("A1", "AC1", "+", "PASS") + validation_row("A2", "AC1", "regression", "PASS") + two_plus + two_minus_ran,
            "AC1 has no negative")  # regression alone isn't a negative case
    refused(validation_row("A1", "AC1", "+", "PASS") + validation_row("A3", "AC2", "+ / \u2212", "PASS"), "AC1 has no negative")
    stamp = subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", "validate"], cwd=repo).returncode
    assert stamp != 0, "none of the refusals left a stamp"
    done = attempt(one + two_plus + two_minus_ran)
    assert done.returncode == 0 and "validate stamp written" in done.stdout, done.stderr
    both = validation_row("A1", "AC1, AC2", "+ / \u2212", "PASS") + validation_row("A2", "AC1", "\u2212 then +", "PASS")
    done = attempt(both)
    assert done.returncode == 0, "one row may name several criteria, and `+ / \u2212` is a negative case: " + done.stderr
    for case in ("-", "\u00b1"):  # AC1's only negative row
        done = attempt(validation_row("A1", "AC1", "+", "PASS") + validation_row("A2", "AC1", case, "FAIL") + two_plus + two_minus_ran)
        assert done.returncode == 0, f"{case!r} is a negative case: {done.stderr}"
    for case in ("re-run", "worst-case"):
        refused(validation_row("A1", "AC1", "+", "PASS") + validation_row("A2", "AC1", case, "PASS") + two_plus + two_minus_ran, "AC1 has no negative")
    done = attempt(one + two_plus + two_minus_ran, head="| # | AC | Check | Case | Expected | Result | Evidence |\n|---|---|---|---|---|---|---|\n")
    assert done.returncode == 0, "a plain `Case` header is the Case column too: " + done.stderr
    assert attempt(both + validation_row("R1", "", "regression", "PASS")).returncode == 0, "a row naming no criterion is allowed"

    assert "AC3" in refused(both + validation_row("A5", "AC3", "+", "PASS"), "no criterion of the spec")
    refused(both, "more than once", criteria=("1. One. \u2014 verify: tests/a.py", "1. Again. \u2014 verify: tests/b.py"))
    refused(both, "no numbered", criteria=())
    refused("| A1 | check | + / \u2212 | exit 0 | PASS | a1.txt |\n", "AC column",
            head="| # | Check | Case | Expected | Result | Evidence |\n|---|---|---|---|---|---|\n")

    manual = ("1. One. \u2014 verify: tests/a.py", "2. Two. \u2014 verify: manual check on staging")
    covered = one + validation_row("A3", "AC2", "+", "NOT RUN", "needs staging")
    assert attempt(covered, criteria=manual).returncode == 0, "a manual criterion is covered by a NOT RUN row with a reason"
    for empty in ("", "-", "\u2014", "**\u2014**", "`-`"):
        refused(one + validation_row("A3", "AC2", "+", "NOT RUN", empty), "AC2", criteria=manual)
    refused(covered, "AC2", criteria=("1. One. \u2014 verify: tests/a.py", "2. Two. \u2014 verify: tests/test_x.py, then a manual look"))
    for verify in ("by hand on staging", "manually, in the app", "manual: staging", "this can't be automated", "It Cannot Be Automated", "not automatable",
                   "staging only, the runbook says `cannot be automated`"):
        done = attempt(covered, criteria=("1. One. \u2014 verify: tests/a.py", f"2. Two. \u2014 verify: {verify}"))
        assert done.returncode == 0, f"{verify!r} is not automatable: {done.stderr}"
    assert attempt(one + two_plus + two_minus_ran, criteria=manual).returncode == 0, "a manual criterion with PASS and \u2212 rows is covered too"
    refused(covered, "AC2", criteria=("1. One. \u2014 verify: tests/a.py", "2. A `verify:` is manual here \u2014 verify: tests/b.py"))
    refused(covered, "AC2", criteria=("1. One. \u2014 verify: tests/a.py", "2. Its verify: manual once \u2014 verify: tests/b.py"))
    done = attempt(covered, criteria=("1. One. \u2014 verify: tests/a.py", "2. Two. \u2014 verify: manual on staging; see the spec's `verify:` rule"))
    assert done.returncode == 0, "a quoted `verify:` after the check isn't the check: " + done.stderr
    done = attempt(covered, criteria=("1. One. \u2014 verify: tests/a.py", "2. Two. \u2014 verify: manual on staging; inspect `report verify: output`"))
    assert done.returncode == 0, "a `verify:` inside a longer code span isn't the check either: " + done.stderr
    refused(covered, "AC2", criteria=("1. One. \u2014 verify: tests/a.py", "2. Two. \u2014 verify: tests/b.py checks `input verify: manual handling`"))
    refused(covered, "AC2", criteria=("1. One. \u2014 verify: tests/a.py", "2. Two. \u2014 verify: `pytest tests/test_x.py` by hand on staging"))
    for path in ("./manual.py", "/manual/check.py", "manual.sh"):  # a script named manual is a check that runs
        refused(covered, "AC2", criteria=("1. One. \u2014 verify: tests/a.py", f"2. Two. \u2014 verify: {path}"))


def validate_stamp_needs_a_readable_spec(base):
    repo, attempt = validation_fixture(base, "feat/spec")
    rows = validation_row("A1", "AC1", "+ / \u2212", "PASS")
    spec = subprocess.run([KIT + "/skills/kit-spec/path.sh"], cwd=repo, capture_output=True, text=True).stdout.strip()
    done = attempt(rows, criteria=None)
    assert done.returncode == 0 and "No spec at" in done.stdout and "skipped" in done.stdout, \
        "without a spec the stamp says it skipped the per-criterion check: " + done.stdout + done.stderr
    os.mkdir(spec)
    done = attempt(rows, criteria=None)
    assert done.returncode == 2 and "spec" in done.stderr and "validate stamp written" not in done.stdout, \
        "a spec that can't be read isn't no spec: " + done.stdout + done.stderr
    os.rmdir(spec)
    with open(spec, "wb") as fh:
        fh.write(b"## Acceptance criteria\n1. \xff\xfe verify: x\n")
    done = attempt(rows, criteria=None)
    assert done.returncode == 2 and "UTF-8" in done.stderr, done.stderr
    os.remove(spec)
    done = attempt(rows, criteria=None, types="")
    assert done.returncode == 2 and "no `## Test types` table" in done.stderr, "the test types check runs without a spec: " + done.stderr
    assert "No spec at" not in done.stdout, "the skip line goes with a written stamp: " + done.stdout


def validate_stamp_checks_test_types(base):
    repo, attempt = validation_fixture(base, "feat/types")
    nested = "(a" + "+)" + "+"  # built in pieces: this file is part of a change triage reads
    open(os.path.join(repo, "app.py"), "a").write("import re\nCHECK = re." + "compile(r\"" + nested + "$\")\n")
    selected = selected_test_types(repo)
    assert "regex worst-case timing" in selected, selected
    rows = validation_row("A1", "AC1", "+ / \u2212", "PASS")
    others = [(name, "yes", "a1.txt") for name in selected if name != "regex worst-case timing"]
    evidence = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "evidence"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()

    def with_regex(*regex_rows):
        return attempt(rows, criteria=None, types=test_types_table(others + list(regex_rows)))

    done = with_regex()
    assert done.returncode == 2 and "regex worst-case timing" in done.stderr and "Test types" in done.stderr, done.stderr
    assert with_regex(("regex", "no", "timed in A3's unit test")).returncode == 0, "a prefix of the label, run `no` with a reason"
    for ran, cell, why in (("yes", "rc=0", "no saved file"), ("no", "", "no reason"), ("no", "-", "no reason"),
                           ("no", "**\u2014**", "no reason"), ("maybe", "a1.txt", "neither yes nor no")):
        done = with_regex(("regex", ran, cell))
        assert done.returncode == 2 and "regex worst-case timing" in done.stderr and why in done.stderr, (ran, cell, done.stderr)
    done = with_regex(("regex", "yes", "[out](A3.txt)"))
    assert done.returncode == 2, "A3.txt isn't saved yet: " + done.stderr
    with open(os.path.join(evidence, "A3.txt"), "w") as fh:
        fh.write("timed\n")
    assert with_regex(("regex", "yes", "[out](A3.txt)")).returncode == 0
    assert with_regex(("Regex Worst-Case", "yes", "A3.txt")).returncode == 0, "case and `-` against space don't matter"
    assert with_regex(("regex worst case timing (tool)", "yes", "A3.txt")).returncode == 2, "a row longer than the label is no match"
    assert with_regex(("worst-case", "yes", "A3.txt")).returncode == 2, "the first words, not any words"
    assert with_regex(("-", "yes", "A3.txt")).returncode == 2, "a row with no words matches nothing"
    unit = attempt(rows, criteria=None, types=test_types_table(others[1:] + [("regex", "no", "timed")]))
    assert unit.returncode == 2 and others[0][0] in unit.stderr, "every selected type needs a row: " + unit.stderr

    assert with_regex(("regex", "no", "timed")).returncode == 0
    packs = os.path.expanduser("~/.agents/repos/repo/packs")
    os.makedirs(os.path.dirname(packs), exist_ok=True)
    with open(packs, "w") as fh:
        fh.write("laravel\n")
    try:
        stamped = subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", "validate"], cwd=repo).returncode
        assert stamped == 0, "check never runs triage"
        done = subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", "validate"], cwd=repo, capture_output=True, text=True)
        assert done.returncode == 2 and "unknown pack" in done.stderr and "triage" in done.stderr, done.stderr
    finally:
        os.remove(packs)


def validate_stamp_refuses_failed_lookups(base):
    # A copy of the hook whose path.sh and triage misbehave: a lookup that failed is not "no spec" or "no test types".
    kit = os.path.join(base, "kit")
    shutil.copytree(H, os.path.join(kit, "hooks"))
    os.makedirs(os.path.join(kit, "skills", "kit-spec"))
    shutil.copy(KIT + "/skills/kit-spec/lint.py", os.path.join(kit, "skills", "kit-spec"))
    os.makedirs(os.path.join(kit, "bin"))
    os.symlink(KIT + "/bin/reports", os.path.join(kit, "bin", "reports"))
    repo, attempt = validation_fixture(base, "feat/lookups")
    rows = validation_row("A1", "AC1", "+ / \u2212", "PASS")
    attempt(rows, criteria=None)

    def fake(name, body):
        path = os.path.join(kit, name)
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return subprocess.run(["python3", os.path.join(kit, "hooks", "review_stamp.py"), "write", "--kind", "validate"],
                              cwd=repo, capture_output=True, text=True)

    os.symlink(KIT + "/bin/triage", os.path.join(kit, "bin", "triage"))
    for body, said in (("echo 'no branch here' >&2; exit 1\n", "no branch here"), ("exit 0\n", "no path printed")):
        done = fake("skills/kit-spec/path.sh", body)
        assert done.returncode == 2 and "spec lookup" in done.stderr and said in done.stderr, done.stdout + done.stderr
    fake("skills/kit-spec/path.sh", f"echo {os.path.join(base, 'no-spec.md')}\n")
    os.remove(os.path.join(kit, "bin", "triage"))
    done = fake("bin/triage", "echo '{\"tier\": \"low\"}'\n")
    assert done.returncode == 2 and "no `tests` object" in done.stderr, done.stdout + done.stderr


def code_fingerprint(repo):
    """The fingerprint verify's stamp computes for repo's code now."""
    code = f"import sys; sys.path.insert(0, {H!r}); import review_stamp as r; print(r.fingerprint())"
    done = subprocess.run(["python3", "-c", code], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0 and re.fullmatch(r"[0-9a-f]{64}\n", done.stdout), done.stderr
    return done.stdout.strip()


def evidence_records_the_code_fingerprint(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feat/fingerprint")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    evidence = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "evidence"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()
    before = code_fingerprint(repo)
    ran = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "F1", "bash", "-c", "echo 'z = 3' >> app.py; echo edited"],
                         cwd=repo, capture_output=True, text=True)
    assert ran.returncode == 0 and ran.stdout == "edited\n", ran
    with open(os.path.join(evidence, "F1.txt")) as fh:
        lines = fh.read().split("\n")
    assert re.fullmatch(rf"# in {re.escape(os.path.realpath(repo))}, \d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{{4}}, exit 0, "
                        r"commit [0-9a-f]{40}, uncommitted changes, tree [0-9a-f]{40}", lines[0]), lines
    assert lines[1] == f"# fingerprint {before}", "the code's fingerprint before the run, on a line of its own: " + repr(lines[:4])
    assert lines[2] == "$ bash -c 'echo '\\''z = 3'\\'' >> app.py; echo edited'", lines
    assert lines[3:] == ["", "edited", ""], lines
    assert code_fingerprint(repo) != before, "the run's own edit changed the code after the line was recorded"

    elsewhere = os.path.join(base, "guide-evidence")
    os.makedirs(elsewhere)
    outside = subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), "M1", "bash", "-c", "echo guide; exit 5"], cwd=base,
                             capture_output=True, text=True, env={**os.environ, "EVIDENCE_DIR": elsewhere})
    with open(os.path.join(elsewhere, "M1.txt")) as fh:
        lines = fh.read().split("\n")
    assert outside.returncode == 5 and lines[0].endswith(", exit 5, commit none") and lines[2:] == ["", "guide", ""], (outside.stderr, lines)

    # A copy of bin/evidence whose hook is broken, then missing: the check still runs and keeps its exit code.
    kit = os.path.join(base, "kit")
    os.makedirs(os.path.join(kit, "bin"))
    os.makedirs(os.path.join(kit, "hooks"))
    shutil.copy(KIT + "/bin/evidence", os.path.join(kit, "bin"))
    for hook in ("import sys; print('not a fingerprint'); sys.exit(3)\n", "print('a' * 64, 'and more')\n", None):
        if hook is None:
            os.remove(os.path.join(kit, "hooks", "review_stamp.py"))
        else:
            with open(os.path.join(kit, "hooks", "review_stamp.py"), "w") as fh:
                fh.write(hook)
        done = subprocess.run([os.path.join(kit, "bin", "evidence"), "F2", "bash", "-c", "echo checked; exit 4"], cwd=repo,
                              capture_output=True, text=True, env={**os.environ, "EVIDENCE_DIR": elsewhere})
        with open(os.path.join(elsewhere, "F2.txt")) as fh:
            lines = fh.read().split("\n")
        assert done.returncode == 4 and done.stdout == "checked\n" and lines[2:] == ["", "checked", ""], (hook, done, lines)


SUITE_OVERLAY = os.path.expanduser("~/.agents/repos/repo/suite")


def suite_fixture(base, branch):
    """(repo, evidence, written, run, refused): validation_fixture's repo with a suite overlay naming `tests/run.sh` (a
    script in the repo that exits $SUITE_EXIT, editing app.py first when $EDIT_DURING is set), `make  check` and
    `tests/run.sh -k "not slow"`, and its evidence directory. run(id, *command, cwd=repo, **env) saves a bin/evidence file
    there; written() asserts the validate stamp is written; refused(*texts) removes the stamp, attempts it and asserts it
    was refused saying each text. The overlay is in the HOME every test shares: the caller removes it, in a finally."""
    repo, attempt = validation_fixture(base, branch)
    os.makedirs(os.path.join(repo, "tests"))
    with open(os.path.join(repo, "tests", "run.sh"), "w") as fh:
        fh.write("#!/bin/sh\necho suite ran\n[ -z \"$EDIT_DURING\" ] || echo 'z = 3' >> app.py\nexit \"${SUITE_EXIT:-0}\"\n")
    os.chmod(os.path.join(repo, "tests", "run.sh"), 0o755)
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "suite")
    os.makedirs(os.path.dirname(SUITE_OVERLAY), exist_ok=True)
    with open(SUITE_OVERLAY, "w") as fh:
        fh.write("# the full suite, as CI runs it\n\ntests/run.sh\n  make  check \ntests/run.sh -k \"not slow\"\n")
    rows = validation_row("A1", "AC1", "+ / −", "PASS")
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    stamp = os.path.join(common, "agents", "stamps", branch.replace("/", "~"), "validate.stamp")
    evidence = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "evidence"], cwd=repo,
                              capture_output=True, text=True).stdout.strip()

    def run(id, *command, cwd=repo, **env):
        return subprocess.run([os.path.expanduser("~/.agents/bin/evidence"), id, *command], cwd=cwd, capture_output=True,
                              text=True, env={**os.environ, **env})

    def written():
        done = attempt(rows, criteria=None)
        assert done.returncode == 0 and "validate stamp written" in done.stdout, done.stdout + done.stderr

    def refused(*texts):
        if os.path.exists(stamp):
            os.remove(stamp)
        done = attempt(rows, criteria=None)
        assert done.returncode == 2 and "validate stamp written" not in done.stdout and not os.path.exists(stamp), \
            done.stdout + done.stderr
        assert "Traceback" not in done.stderr, done.stderr
        for text in texts:
            assert text in done.stderr, f"{text!r} missing: {done.stderr}"
        return done.stderr

    return repo, evidence, written, run, refused


def remove_suite_overlay():
    if os.path.islink(SUITE_OVERLAY) or os.path.isfile(SUITE_OVERLAY):
        os.remove(SUITE_OVERLAY)
    elif os.path.isdir(SUITE_OVERLAY):
        os.rmdir(SUITE_OVERLAY)


def validate_stamp_needs_a_full_suite_run(base):
    repo, evidence, written, run, refused = suite_fixture(base, "feat/suite")
    try:
        said = refused("~/.agents/repos/repo/suite", "tests/run.sh", "bin/evidence-video --replay --check 'the full unit suite' "
                       "--case + --expected 'a green run' suite tests/run.sh")
        assert "--expected 'a green run' suite make  check" in said, said
        for command in (["tests/run.sh"], ["./tests/run.sh"], ["bash", "tests/run.sh"], ["bash", "./tests/run.sh"]):
            assert run("S1", *command).returncode == 0
            written()
            os.remove(os.path.join(evidence, "S1.txt"))
        refused("tests/run.sh")
        other = os.path.join(base, "other-checkout")
        os.makedirs(os.path.join(other, ".git"))
        with open(os.path.join(evidence, "S2.txt"), "w") as fh:  # as bin/evidence saves it, from another checkout
            fh.write(f"# in {other}, 2026-10-25 10:00:00 +0200, exit 0, commit {'a' * 40}, tree {'b' * 40}\n"
                     f"# fingerprint {code_fingerprint(repo)}\n$ make   check\n\n"
                     + "ok\n" * 30000)  # output past the lines read
        written()
        os.remove(os.path.join(evidence, "S2.txt"))
        # Shell quoting is the shell's: the overlay's double quotes and bin/evidence's single ones are the same argument.
        assert run("S3", "tests/run.sh", "-k", "not slow").returncode == 0
        with open(os.path.join(evidence, "S3.txt")) as fh:
            assert "\n$ tests/run.sh -k 'not slow'\n" in fh.read()
        written()
    finally:
        remove_suite_overlay()


def validate_stamp_refuses_a_suite_run_that_doesnt_count(base):
    repo, evidence, written, run, refused = suite_fixture(base, "feat/stale")
    try:
        app = os.path.join(repo, "app.py")
        tested = open(app).read()

        assert run("S1", "tests/run.sh", SUITE_EXIT="1").returncode == 1
        refused("S1.txt", "exited 1")
        assert run("S0", "tests/run.sh").returncode == 0
        written()  # a green run counts beside a failed one
        os.remove(os.path.join(evidence, "S0.txt"))
        assert run("S1", "tests/run.sh", "hooks").returncode == 0
        refused("S1.txt", "doesn't count as the suite line", "tests/run.sh hooks")
        sub = os.path.join(repo, "sub")  # a subproject with a suite of its own
        shutil.copytree(os.path.join(repo, "tests"), os.path.join(sub, "tests"))
        assert run("S1", "tests/run.sh", cwd=sub).returncode == 0
        refused("S1.txt", "isn't a checkout's root")
        shutil.rmtree(sub)
        assert run("S1", "tests/run.sh").returncode == 0
        written()

        open(app, "a").write("z = 3\n")
        refused("S1.txt", "different code")
        open(app, "w").write(tested)
        written()  # the same content again is the same code
        os.remove(app)
        refused("S1.txt", "different code")
        open(app, "w").write(tested)
        assert run("S1", "tests/run.sh", EDIT_DURING="1").returncode == 0
        refused("S1.txt", "different code")
        open(app, "w").write(tested)

        open(os.path.join(repo, "added.py"), "w").write("a = 1\n")
        assert run("S1", "tests/run.sh").returncode == 0
        head = git(repo, "rev-parse", "HEAD").stdout
        git(repo, "add", "-A")
        assert git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "the tested files").returncode == 0
        assert git(repo, "rev-parse", "HEAD").stdout != head
        written()  # a plain commit keeps the code it tested
        git(repo, "switch", "-q", "trunk")
        open(os.path.join(repo, "other.py"), "w").write("o = 1\n")
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "newer base")
        git(repo, "switch", "-q", "feat/stale")
        assert git(repo, "rebase", "-q", "trunk").returncode == 0
        refused("S1.txt", "different code")

        with open(os.path.join(evidence, "S1.txt"), "w") as fh:
            fh.write(f"$ tests/run.sh\n# in {repo}, 2026-10-25 10:00:00 +0200, exit 0\n\nsuite ran\n")
        refused("S1.txt", "no recorded fingerprint")
        with open(os.path.join(evidence, "S1.txt"), "w") as fh:  # the header bin/evidence writes when its hook fails
            fh.write(f"# in {repo}, 2026-10-25 10:00:00 +0200, exit 0, commit none\n$ tests/run.sh\n\nsuite ran\n")
        refused("S1.txt", "no recorded fingerprint")
    finally:
        remove_suite_overlay()


def validate_stamp_suite_overlay_edge_cases(base):
    repo, evidence, written, run, refused = suite_fixture(base, "feat/edges")
    try:
        header = f"# in {repo}, 2026-10-25 10:00:00 +0200, exit 0\n# fingerprint {code_fingerprint(repo)}\n"
        for name, content in (("S1.webm", b"\x1aE\xdf\xa3$ tests/run.sh\n"), ("S2.txt", b"$ tests/run.sh\xff\n" + header.encode()),
                              ("S3.txt", b"$ tests/run.sh"), ("S4.txt", b"$ tests/run.sh\n# in x, exit zero\n" + header.encode().split(b"\n")[1]),
                              ("S5.txt", ("# in x\n$ tests/run.sh\n" + header).encode()), ("S6.txt", b"\n" * 100000),
                              ("S7.txt", ("$ tests/run.sh\n" + header.replace("exit 0", "exit " + "0" * 5000)).encode()),
                              ("S8.txt", f"$ tests/run.sh\nunrelated log, exit 0\n# fingerprint {code_fingerprint(repo)}\n".encode())):
            with open(os.path.join(evidence, name), "wb") as fh:
                fh.write(content)
        refused("tests/run.sh")
        assert run("S9", "tests/run.sh").returncode == 0
        written()  # malformed files beside a green run don't hide it
        os.remove(os.path.join(evidence, "S9.txt"))
        secret = os.path.join(repo, "secret.py")
        open(secret, "w").write("s = 1\n")
        os.chmod(secret, 0)
        try:
            refused("fingerprint")
        finally:
            os.remove(secret)
        os.chmod(evidence, 0o300)
        try:
            refused(evidence)
        finally:
            os.chmod(evidence, 0o700)
        for text in ("", "# only a comment\n\n   \n"):
            with open(SUITE_OVERLAY, "w") as fh:
                fh.write(text)
            refused("~/.agents/repos/repo/suite", "no command")
        with open(SUITE_OVERLAY, "w") as fh:
            fh.write("tests/run.sh\nmake check && npm test\nCI=1 make\n")
        refused("aren't one plain command", "make check && npm test", "CI=1 make")
        with open(SUITE_OVERLAY, "w") as fh:  # quoted, `|` and two spaces are the argument's own
            fh.write("tests/run.sh --sep '|' -k 'a  b'\n")
        assert run("S9", "tests/run.sh", "--sep", "|", "-k", "a b").returncode == 0
        refused("suite tests/run.sh --sep")
        assert run("S9", "tests/run.sh", "--sep", "|", "-k", "a  b").returncode == 0
        written()
        os.remove(os.path.join(evidence, "S9.txt"))
        with open(SUITE_OVERLAY, "wb") as fh:
            fh.write(b"tests/run.sh\xff\n")
        refused("Can't read the suite overlay")
        os.remove(SUITE_OVERLAY)
        os.symlink(os.path.join(base, "gone"), SUITE_OVERLAY)
        refused("~/.agents/repos/repo/suite", "doesn't exist")
        os.remove(SUITE_OVERLAY)
        os.mkdir(SUITE_OVERLAY)
        refused("~/.agents/repos/repo/suite", "Is a directory")
        os.rmdir(SUITE_OVERLAY)
        written()  # no overlay: the stamp is as before
    finally:
        remove_suite_overlay()


def unrun_checks_never_hold_the_pr(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feat/checks")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    for kind in ("review", "validate"):
        write_stamp(repo, kind)
    guide = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "checks-guide"], cwd=repo,
                           capture_output=True, text=True).stdout.strip()
    with open(guide, "w") as fh:
        fh.write("# Guide\n## Before the merge (optional)\n### M1. Try it on a phone\n## After the merge\n### P1. Backfill\n")

    def decision(command):
        return "deny" if run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": repo, "session_id": "test"}) else "allow"

    for command in ["gh pr create --fill", "gh pr ready", "gh pr ready 12", "gh pr ready 12 --repo o/r"]:
        assert decision(command) == "allow", f"the user decides on unrun checks: {command}"
    with open(os.path.join(os.path.dirname(guide), os.path.basename(guide).replace("checks-guide-", "staging-guide-")), "w") as fh:
        fh.write("# Staging guide\n## Before the merge\n### S1. Deploy\n## Results (2026-10-01)\n\n"
                 "| Step | Result | Evidence |\n|---|---|---|\n| S1 | FAIL | `S1.txt` |\n")
    os.remove(guide)
    for command in ["gh pr create --fill", "gh pr ready 12"]:
        assert decision(command) == "allow", f"nor does an older guide's failed staging step: {command}"
    for args in (["staging"], ["write", "--kind", "staging"], ["check", "--kind", "staging"], ["write", "--kind", "reveiw"]):
        done = subprocess.run(["python3", H + "review_stamp.py", *args], cwd=repo, capture_output=True, text=True)
        assert done.returncode == 2 and "Unknown" in done.stderr, f"a removed or mistyped stamp is refused: {args} {done.stderr}"
    open(os.path.join(repo, "app.py"), "a").write("y = 3\n")
    assert decision("gh pr create --fill") == "deny", "the review gate still holds an unreviewed change"


def guard_fails_closed(base):
    # Every harness lets a command through when its hook crashes or times out, so the guard must answer deny itself.
    def reason(command, cwd, env=None):
        d = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": cwd, "session_id": "test"}, env=env)
        return d["hookSpecificOutput"]["permissionDecisionReason"] if d else None

    gone = os.path.join(base, "gone")
    assert "The guard failed (FileNotFoundError" in (reason("gh pr create --fill", gone) or ""), "a crash denies"
    repo = new_repo(base)
    fake = os.path.join(base, "fake-git")
    os.makedirs(fake)
    with open(os.path.join(fake, "git"), "w") as fh:
        fh.write("#!/bin/sh\nsleep 30\n")
    os.chmod(os.path.join(fake, "git"), 0o755)
    started = time.time()
    hung = reason("gh pr create --head feat/x --fill", repo, env={"PATH": fake + ":" + os.environ["PATH"]})
    assert "The guard failed (TimeoutExpired" in (hung or "") and time.time() - started < 10, (hung, time.time() - started)
    with open(os.path.join(fake, "git"), "w") as fh:
        fh.write("#!/bin/sh\nsleep 5\n")  # each call within a per-call limit, together past the hook's 10 s
    started = time.time()
    slow = reason("gh pr create --head feat/x --fill", repo, env={"PATH": fake + ":" + os.environ["PATH"]})
    assert "TimeoutExpired" in (slow or "") and time.time() - started < 10, (slow, time.time() - started)
    assert reason("ls", gone) is None, "a command no check needs git for still runs"


def gate_probe(base):
    """A `git` that logs each call to $GATE_GIT_LOG, fails the $GATE_GIT_FAIL command and runs the real one, and a
    sitecustomize that logs each Python start to $GATE_PYTHON_LOG, sleeps $GATE_GIT_DELAY before each git it launches
    and breaks the stamp process as $GATE_STAMP_FAULT names ("answer" prints $GATE_STAMP_ANSWER in its place)."""
    probe = os.path.join(base, "gate-probe")
    os.makedirs(probe)
    with open(os.path.join(probe, "git"), "w") as fh:
        fh.write('#!/bin/sh\nprintf "%s\\n" "$*" >> "$GATE_GIT_LOG"\n'
                 'if [ -n "$GATE_GIT_FAIL" ] && [ "$1" = "$GATE_GIT_FAIL" ]; then echo "fatal: broken on purpose" >&2; exit 128; fi\n'
                 f'exec {shutil.which("git")} "$@"\n')
    os.chmod(os.path.join(probe, "git"), 0o755)
    with open(os.path.join(probe, "sitecustomize.py"), "w") as fh:
        fh.write("""import atexit, io, os, signal, subprocess, sys, time
if os.environ.get("GATE_PYTHON_LOG"):
    with open(os.environ["GATE_PYTHON_LOG"], "a") as log:
        log.write(sys.argv[0] + "\\n")
if os.environ.get("GATE_GIT_DELAY"):
    launch = subprocess.Popen.__init__
    def launch_slow_git(self, args, *more, **options):
        if not isinstance(args, (str, bytes)) and os.path.basename(args[0]) == "git":
            time.sleep(float(os.environ["GATE_GIT_DELAY"]))
        launch(self, args, *more, **options)
    subprocess.Popen.__init__ = launch_slow_git
fault = os.environ.get("GATE_STAMP_FAULT") if sys.argv[0].endswith("review_stamp.py") else None
if fault == "hang":
    time.sleep(60)
elif fault == "exit":
    os._exit(3)
elif fault == "signal":
    os.kill(os.getpid(), signal.SIGKILL)
elif fault == "nothing":
    os._exit(0)
elif fault == "answer":
    print(os.environ["GATE_STAMP_ANSWER"], flush=True)
    os._exit(0)
elif fault == "cut":
    held = sys.stdout = io.StringIO()
    atexit.register(lambda: (sys.__stdout__.write(held.getvalue()[:len(held.getvalue()) // 2]), sys.__stdout__.flush()))
""")
    return probe


def gate_answer(command, repo, probe, **env):
    """The gate's deny reason ("" when it allows) and the seconds it took, with the probe in front of the hook."""
    started = time.time()
    said = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": repo, "session_id": "test"},
                    env={"PATH": probe + ":" + os.environ["PATH"], "PYTHONPATH": probe, "GATE_GIT_LOG": os.devnull, **env})
    return (said["hookSpecificOutput"]["permissionDecisionReason"] if said else ""), time.time() - started


def commit_file(repo, path):
    open(os.path.join(repo, path), "w").write("c = 1\n")
    git(repo, "add", path)
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", path)


def stamped_change(repo, branch=None):
    """A change, on a new branch when one is named, with a tracked edit and one untracked file, reviewed and validated."""
    if branch:
        git(repo, "switch", "-q", "-c", branch)
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    open(os.path.join(repo, "new.py"), "w").write("n = 1\n")
    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0, kind


def stamp_file(repo, name):
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    found = [os.path.join(d, name) for d, _, files in os.walk(os.path.join(common, "agents", "stamps")) if name in files]
    assert len(found) == 1, found
    return found[0]


def gate_shapes(base):
    """(shape, repository, command, the command with a wrong target) for each repository the gate's process ceiling
    holds in, both stamps valid."""
    local = new_repo(base, "gate-local")
    stamped_change(local, "feature")
    source = new_repo(base, "gate-source")
    clone = os.path.join(base, "gate-clone")
    git(base, "clone", "-q", source, clone)
    git(clone, "config", "branch.feature.agentsBase", "trunk")
    stamped_change(clone, "feature")
    stacked = new_repo(base, "gate-stacked")
    remote = os.path.join(base, "gate-stacked.git")
    git(base, "init", "-q", "--bare", remote)
    git(stacked, "remote", "add", "origin", remote)
    git(stacked, "push", "-q", "origin", "trunk")
    git(stacked, "remote", "set-head", "origin", "trunk")
    git(stacked, "switch", "-q", "-c", "parent")
    commit_file(stacked, "parent.py")
    git(stacked, "push", "-q", "origin", "parent")
    git(stacked, "switch", "-q", "-c", "child")
    commit_file(stacked, "child.py")  # a pushed branch at HEAD is not taken as the parent
    stamped_change(stacked)
    create = "gh pr create --base {} --title t --body b"
    return [("local", local, create.format("trunk"), create.format("nope")),
            ("clone", clone, create.format("trunk"), create.format("nope")),
            ("stacked", stacked, create.format("parent"), create.format("nope")),
            ("two creates", clone, "gh pr create --base trunk --title a; gh pr create -B origin/trunk --title b",
             "gh pr create --base trunk --title a; gh pr create -B nope --title b")]


def the_pr_gate_launches_few_processes(base):
    probe = gate_probe(base)
    over = []
    for shape, repo, command, _ in gate_shapes(base):
        gits, pythons = os.path.join(base, f"{shape}-git.log"), os.path.join(base, f"{shape}-python.log")
        said, took = gate_answer(command, repo, probe, GATE_GIT_LOG=gits, GATE_PYTHON_LOG=pythons)
        with open(gits) as fh:
            git_calls = len(fh.readlines())
        with open(pythons) as fh:
            python_starts = len([line for line in fh if not line.strip().endswith("guard_bash.py")])
        print(f"gate in the {shape} shape: {python_starts} Python, {git_calls} git, {took:.2f}s")
        assert said == "", f"{shape}: both stamps are valid: {said}"
        if python_starts != 1 or not 0 < git_calls <= 30:
            over.append(f"{shape}: {python_starts} Python and {git_calls} git processes")
    assert not over, over


def the_pr_gate_answers_with_slow_git(base):
    probe = gate_probe(base)
    expected = {"allowed": "", "wrong target": "This PR targets `nope`",
                "no validation": "has no validation recorded", "no review": "No review recorded"}
    # The delay is slept inside the hook's processes, without the probe's `git` on PATH: a process more per git call
    # is the load the gate has to survive, and this test would time out under it as the gate once did.
    slow = {"GATE_GIT_DELAY": "0.1", "PATH": os.environ["PATH"]}
    for shape, repo, command, wrong in gate_shapes(base):
        answers = {"allowed": gate_answer(command, repo, probe, **slow),
                   "wrong target": gate_answer(wrong, repo, probe, **slow)}
        for case, name in (("no validation", "validate.stamp"), ("no review", "self-review.stamp")):
            path = stamp_file(repo, name)
            with open(path) as fh:
                kept = fh.read()
            os.remove(path)
            answers[case] = gate_answer(command, repo, probe, **slow)
            with open(path, "w") as fh:
                fh.write(kept)
        for case, (said, took) in answers.items():
            print(f"gate in the {shape} shape, {case}, git 0.1 s slower: {took:.2f}s")
            assert "The guard failed" not in said, f"{shape}, {case}: {said}"
            assert case != "allowed" or took > 1, f"{shape}: ten git calls weren't delayed, so git wasn't slow ({took:.2f}s)"
            assert (said == "") if case == "allowed" else (expected[case] in said), f"{shape}, {case}: {said}"


def the_pr_gate_reads_renamed_and_legacy_stamps(base):
    repo = new_repo(base)
    stamped_change(repo, "old")
    git(repo, "branch", "-m", "old", "new")
    command = "gh pr create --base trunk --title t --body b"
    assert guard(command, repo) == "allow", "stamps kept under the branch's earlier name still open the gate"
    git_dir = git(repo, "rev-parse", "--absolute-git-dir").stdout.strip()
    for name in ("self-review.stamp", "validate.stamp"):
        os.rename(stamp_file(repo, name), os.path.join(git_dir, name))
    assert guard(command, repo) == "allow", "stamps in the legacy location still open the gate"
    os.remove(os.path.join(git_dir, "validate.stamp"))
    said = gate_answer(command, repo, gate_probe(base))[0]
    assert "has no validation recorded" in said, f"the legacy validation stamp was the one that counted: {said!r}"


def stamp_fault_denial(base, fault, **env):
    """The gate's answer when the stamp process fails as `fault` says, on a change it would otherwise allow."""
    probe = gate_probe(base)
    repo = new_repo(base)
    stamped_change(repo, "feature")
    command = "gh pr create --base trunk --title t --body b"
    assert gate_answer(command, repo, probe)[0] == "", "without the fault the gate allows"
    said, took = gate_answer(command, repo, probe, GATE_STAMP_FAULT=fault, **env)
    assert said and took < 10, f"{fault} {env}: denies within the budget ({took:.1f}s): {said!r}"
    assert "review_stamp.py" in said and "recorded" not in said, f"{fault} {env}: names the stamp check, not a missing stamp: {said}"
    return said


def a_stamp_check_past_the_budget_denies(base):
    said = stamp_fault_denial(base, "hang")
    assert "TimeoutExpired" in said, said


def a_stamp_check_exiting_above_one_denies(base):
    said = stamp_fault_denial(base, "exit")
    assert "exit 3" in said, said


def a_stamp_check_killed_by_a_signal_denies(base):
    said = stamp_fault_denial(base, "signal")
    assert "SIGKILL" in said, said


def a_stamp_check_printing_nothing_denies(base):
    said = stamp_fault_denial(base, "nothing")
    assert "printed nothing" in said, said


def a_stamp_check_answer_cut_short_denies(base):
    said = stamp_fault_denial(base, "cut")
    assert "cut short" in said, said


def a_stamp_check_answer_the_guard_does_not_expect_denies(base):
    target, review, needs, validate = (["base", "--matches", "trunk"], ["check", "--kind", "review"], ["needs-validate"],
                                       ["check", "--kind", "validate"])
    passed = [[step, 0, "", ""] for step in (target, review, needs, validate)]
    answers = {"another shape": {"allowed": True},
               "no steps": {"steps": []},
               "no review step": {"steps": passed[:1]},
               "no needs-validate step": {"steps": passed[:2]},
               "no validate step": {"steps": passed[:3]},
               "a step killed by a signal": {"steps": passed[:2] + [[needs, -9, "", ""]]},
               "an exit code no step has": {"steps": passed[:3] + [[validate, 3, "", ""]]},
               "an exit code as text": {"steps": [[target, "0", "", ""]] + passed[1:]},
               "a step with no output": {"steps": [[target, 0]] + passed[1:]}}
    for at, (case, answer) in enumerate(answers.items()):
        os.makedirs(os.path.join(base, str(at)))
        said = stamp_fault_denial(os.path.join(base, str(at)), "answer", GATE_STAMP_ANSWER=json.dumps(answer))
        assert "doesn't expect" in said, f"{case}: {said}"


def a_stamp_step_that_could_not_tell_denies(base):
    # Inside the stamp process, after the target matched: the step's own error is what the refusal carries.
    said = stamp_fault_denial(base, "", GATE_GIT_FAIL="diff")
    assert "`review_stamp.py check --kind review` failed: review_stamp: git diff failed: fatal: broken on purpose" in said, said


def a_target_check_that_could_not_tell_denies(base):
    # Read by itself: the guard doesn't count on the stamp process stopping at the target it couldn't check.
    steps = [[["base", "--matches", "trunk"], 2, "", ""], [["check", "--kind", "review"], 0, "", ""], [["needs-validate"], 1, "", ""]]
    said = stamp_fault_denial(base, "answer", GATE_STAMP_ANSWER=json.dumps({"steps": steps}))
    assert "review_stamp.py base failed (exit 2)" in said, said


def stamped_with_its_spec_in_the_checkout(base, branch):
    """(repository, its specs directory, the shared agents directory, the repository's name in file names) of a change
    reviewed and validated with its spec in a $TMPDIR inside the checkout, where moving the spec changes the change."""
    repo = new_repo(base)
    specs = os.path.join(repo, "tmp", "agents-specs")
    os.makedirs(specs)
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    name = common.split("/")[-2]
    stamped_change(repo, branch)
    open(os.path.join(specs, f"spec-{name}-{branch}.md"), "w").write("# spec\n")
    for kind in ("review", "validate"):
        assert write_stamp(repo, kind).returncode == 0, kind
    return repo, specs, os.path.join(common, "agents"), name


def gate_with_tmpdir_in_the_checkout(base, repo):
    return gate_answer("gh pr create --base trunk --title t --body b", repo, gate_probe(base), TMPDIR=os.path.join(repo, "tmp"))[0]


def the_pr_gate_measures_the_change_again_after_moving_its_files(base):
    repo, specs, shared, name = stamped_with_its_spec_in_the_checkout(base, "old")
    git(repo, "branch", "-m", "old", "new")
    said = gate_with_tmpdir_in_the_checkout(base, repo)
    assert os.path.exists(os.path.join(shared, f"spec-{name}-new.md")) and not os.listdir(specs), "the gate moved the spec out of the checkout"
    assert "has no validation recorded" in said, f"the validation is checked against the change as it is now: {said!r}"


def the_pr_gate_measures_the_change_again_after_a_rename_alone(base):
    repo, specs, shared, name = stamped_with_its_spec_in_the_checkout(base, "old")
    git(repo, "branch", "-m", "old", "new")
    open(os.path.join(shared, f"spec-{name}-new.md"), "w").write("# another spec\n")  # its place is taken, so no move follows
    said = gate_with_tmpdir_in_the_checkout(base, repo)
    assert os.listdir(specs) == [f"spec-{name}-new.md"], "the gate renamed the spec and left it in the checkout"
    assert "has no validation recorded" in said, f"the validation is checked against the change as it is now: {said!r}"


def the_pr_gate_measures_the_change_again_after_a_move_alone(base):
    repo, specs, shared, name = stamped_with_its_spec_in_the_checkout(base, "feature")
    git_dir = git(repo, "rev-parse", "--absolute-git-dir").stdout.strip()
    for stamp in ("self-review.stamp", "validate.stamp"):  # a branch never renamed: only one with no stamps directory looks for files to move
        os.rename(stamp_file(repo, stamp), os.path.join(git_dir, stamp))
    os.rmdir(os.path.join(shared, "stamps", "feature"))
    said = gate_with_tmpdir_in_the_checkout(base, repo)
    assert os.path.exists(os.path.join(shared, f"spec-{name}-feature.md")) and not os.listdir(specs), "the gate moved the spec out of the checkout"
    assert "has no validation recorded" in said, f"the validation is checked against the change as it is now: {said!r}"


def what_the_gate_remembers_tells_writes_and_directories_apart(base):
    repo = new_repo(base)
    os.makedirs(os.path.join(repo, "sub"))
    code = (f"import os, sys; sys.path.insert(0, {H!r}); import review_stamp as r\n"
            "r._remembered = {}\n"
            "tree = r.working_tree()\n"
            "open('new.py', 'w').write('n = 1\\n')\n"
            "assert r.working_tree() != tree, 'a git call that stages into its own index runs every time'\n"
            "top = r.git('rev-parse', '--show-prefix')\n"
            "os.chdir('sub')\n"
            "assert (top, r.git('rev-parse', '--show-prefix')) == ('', 'sub/'), 'asked from another directory, it is another question'\n"
            f"assert r.git('rev-parse', '--show-prefix', cwd={repo!r}) == '', 'and so is one asked about another directory'\n"
            "assert r._remembered, 'the reads were remembered'\n")
    done = subprocess.run(["python3", "-c", code], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def importers_of_the_stamp_tool_see_no_memo(base):
    repo = new_repo(base)
    stamped_change(repo, "feature")
    code = (f"import contextlib, io, sys; sys.path.insert(0, {H!r}); import review_stamp as r\n"
            "def gate(checks):\n"
            "    with contextlib.redirect_stdout(io.StringIO()) as out:\n"
            "        try:\n"
            "            r.gate([checks, 'trunk'])\n"
            "        except ZeroDivisionError:\n"
            "            pass\n"
            "    return out.getvalue()\n"
            "before = gate('review,validate'), r.fingerprint_for('review')\n"
            "open('app.py', 'a').write('z = 3\\n')\n"
            "assert r._remembered is None and r.fingerprint_for('review') != before[1], 'a read after the gate is a new one'\n"
            "assert gate('review,validate') != before[0], 'and so is a second gate in the same process'\n"
            "r.run_command = lambda args: 1 / 0\n"
            "gate('review')\n"
            "assert r._remembered is None, 'a step that raises leaves no memo behind'\n")
    done = subprocess.run(["python3", "-c", code], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def pr_gate_follows_worktrees(base):
    main = new_repo(base, "main")
    wt = os.path.join(base, "wt")
    git(main, "switch", "-q", "-c", "other")
    git(main, "worktree", "add", "-q", "-b", "feat/x", wt, "trunk")
    open(os.path.join(wt, "app.py"), "a").write("y = 2\n")
    for kind in ("review", "validate"):
        write_stamp(wt, kind)
    assert guard(f"cd {wt} && gh pr create --fill", main) == "allow"
    assert guard("gh pr create --head feat/x --fill", main) == "allow"
    open(os.path.join(main, "app.py"), "a").write("z = 3\n")
    assert guard("gh pr new --fill", main) == "deny"
    assert guard("gh pr new --head feat/x --fill", main) == "allow", "gh's alias acts on the --head worktree too"


def codex_pr_commands_name_their_checkout(base):
    # Codex runs a command in its per-call workdir but sends the hook the session's cwd (openai/codex#33986): a PR
    # opened from an unreviewed checkout would be judged by the reviewed one the session started in.
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feature")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    for kind in ("review", "validate"):
        write_stamp(repo, kind)

    def codex(command):
        d = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": repo, "session_id": "test",
                                       "turn_id": "t1"}, env={"AGENTS_HARNESS": ""})
        return d["hookSpecificOutput"]["permissionDecisionReason"] if d else "allow"

    assert "33986" in codex("gh pr create --fill"), "the checkout it runs in is unknown"
    assert "33986" in codex("gh pr edit 5 --title x")
    assert "33986" in codex("command gh pr create --fill"), "a wrapper doesn't hide it"
    assert "33986" in codex("gh pr -R o/r create --fill"), "nor gh's --repo flag"
    assert codex("gh pr ready 12") == "allow", "marking ready reads no checkout, so it needs no cd"
    # Each of these leaves the PR in the unknown workdir, or somewhere the gate would read differently.
    for command in ["cd sub && gh pr create --fill", f"cd {repo}; gh pr create --fill", f"false && cd {repo}; gh pr create --fill",
                    f"cd {repo} | gh pr create --fill", f"cd {repo} && cd - && gh pr create --fill", f"  cd {repo} && gh pr create --fill",
                    "cd /$TARGET && gh pr create --fill", f'cd "~/x" && gh pr create --fill', f"cd {repo} && sh -c 'cd /tmp && gh pr create'",
                    f'echo "$(true)"; echo "; cd {repo}"; gh pr create --fill', f'echo "; cd {repo}"; gh pr create --fill',
                    f"cd {repo} && true & gh pr create --fill", f"cd {repo}/missing && true; gh pr create --fill",
                    f"cd {os.path.dirname(repo)}/rep? && gh pr create --fill", f"cd\n{repo} && gh pr create --fill",
                    "env GH_HOST=github.com gh pr create --fill", "if true; then gh pr create --fill; fi", "{ gh pr edit 5 --title x; }",
                    f"cd {repo} && {{ cd /tmp; gh pr create --fill; }}", f"cd {repo} && command cd /tmp && gh pr create --fill"]:
        assert "33986" in codex(command), f"the PR's checkout isn't the one checked: {command!r}"
    assert "33986" in codex("gh pr new --fill"), "gh's alias for create"
    for command in ["gh pr create --help", "gh pr new -h"]:
        assert codex(command) == "allow", f"help opens no PR: {command!r}"
    assert codex(f"cd {repo} && gh pr create --fill") == "allow"
    assert codex(f'cd "{repo}" && git push && gh pr create --fill') == "allow"
    assert codex("gh pr view 5") == "allow", "only the commands the PR checks judge"
    bracketed = os.path.join(base, "repo[1]")
    shutil.copytree(repo, bracketed)
    assert codex(f"cd '{bracketed}' && gh pr view 5 && gh pr create --fill") == "allow", "quoted, a [ is only a character"
    for command in [f"cd {repo} && gh pr create --head fix/cd --fill", f"cd {repo} && gh pr create --body-file /tmp/cd.md",
                    f"cd {repo} && gh pr create --fill 2>&1"]:
        assert codex(command) == "allow", f"nothing here runs the PR elsewhere: {command!r}"
    assert guard("gh pr create --fill", repo) == "allow", "Claude Code's cwd is where the command runs"


# --- stop checks --------------------------------------------------------------------------------
def reports_survive_worktree_removal(base):
    main = new_repo(base, "main")
    wt = os.path.join(base, "wt")
    git(main, "worktree", "add", "-q", "-b", "feat/z", wt, "trunk")
    open(os.path.join(wt, "app.py"), "a").write("y = 2\n")
    git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "change")
    subprocess.run(["python3", H + "review_stamp.py", "write"], cwd=wt, capture_output=True)
    reports = os.path.expanduser("~/.agents/bin/reports")
    guide = subprocess.run([reports, "path", "checks-guide"], cwd=wt, capture_output=True, text=True).stdout.strip()
    open(guide, "w").write("# Checks guide\n")
    git(main, "worktree", "remove", wt)
    git(main, "switch", "-q", "feat/z")
    shown = subprocess.run([reports], cwd=main, capture_output=True, text=True).stdout
    assert "# Checks guide" in shown, f"guide written at {guide} is gone after removing the worktree"
    stamped = subprocess.run(["python3", H + "review_stamp.py", "check"], cwd=main).returncode == 0
    assert stamped, "the review stamp must survive removing the worktree so the PR can be opened from the main checkout"


def reports_brief_gives_one_line_per_report(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feat/brief")
    reports = os.path.expanduser("~/.agents/bin/reports")

    def path(kind):
        return subprocess.run([reports, "path", kind], cwd=repo, capture_output=True, text=True).stdout.strip()
    spec = subprocess.run([os.path.expanduser("~/.agents/skills/kit-spec/path.sh")], cwd=repo, capture_output=True, text=True).stdout.strip()
    open(spec, "w").write("# Round prices once\n\nGoal: totals drift.\n" + "x\n" * 200)
    open(path("review"), "w").write("Self-review (risk: standard)\n" + "detail\n" * 200 + "Open:     the 0.005 case\n")
    open(path("validation"), "w").write("| # | Check | Case | Result | Evidence |\n|---|---|---|---|---|\n"
                                         "| A1 | a PASS | + | **PASS** | e |\n| A2 | b | - | FAIL | e |\n|A3|c|+|NOT RUN|-|\n")
    open(path("follow-pr"), "w").write("## Run 1\nStatus:  waiting on CI\n## Run 2\nStatus:  ready to merge\n")
    open(path("pr-body"), "w").write("Totals now round once.\n")
    shown = subprocess.run([reports, "brief"], cwd=repo, capture_output=True, text=True).stdout
    for line in ("Round prices once", "Self-review (risk: standard)", "Open:     the 0.005 case", "1 PASS, 1 FAIL, 1 NOT RUN",
                 "Status:  ready to merge", path("review")):
        assert line in shown, (line, shown)
    assert "detail" not in shown and "waiting on CI" not in shown and len(shown.splitlines()) < 20, shown
    listed = subprocess.run([reports], cwd=repo, capture_output=True, text=True).stdout
    assert "Self-review (risk: standard)" in listed, listed
    assert all("pr-body" not in out and "Totals now round once" not in out for out in (shown, listed)), \
        "the PR description isn't a report"
    open(path("review"), "w").write("Self-review\n")
    open(path("follow-pr"), "w").write("## Run 1\n")
    done = subprocess.run([reports, "brief"], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0 and "no Status line yet" in done.stdout and "1 PASS, 1 FAIL, 1 NOT RUN" in done.stdout, done


def evidence_needs_a_branch(base):
    repo = new_repo(base, "shop")
    reports, evidence = os.path.expanduser("~/.agents/bin/reports"), os.path.expanduser("~/.agents/bin/evidence")
    stores = (os.path.join(repo, ".git", "agents"), os.path.join(os.environ.get("TMPDIR") or "/tmp", "agents-specs"))

    def evidence_dirs():
        return [name for where in stores if os.path.isdir(where) for name in os.listdir(where)
                if name.startswith("evidence-shop-")]
    git(repo, "switch", "-q", "--detach")
    detached = subprocess.run([reports, "path", "evidence"], cwd=repo, capture_output=True, text=True)
    assert detached.returncode == 2 and "needs a branch" in detached.stderr and not detached.stdout, \
        f"every detached checkout would share one evidence directory: {detached}"
    assert evidence_dirs() == [], evidence_dirs()
    ran = subprocess.run([evidence, "A1", "echo", "seen"], cwd=repo, capture_output=True, text=True)
    assert ran.returncode == 74 and "needs a branch" in ran.stderr and "EVIDENCE_DIR" in ran.stderr \
        and "seen" not in ran.stdout, ran
    assert evidence_dirs() == [], evidence_dirs()
    report = subprocess.run([reports, "path", "validation"], cwd=repo, capture_output=True, text=True).stdout.strip()
    with open(report, "w") as fh:
        fh.write("| # | Check | Result | Evidence |\n|---|---|---|---|\n| A1 | seen | PASS | [output](A1.txt) |\n")
    stamp = subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", "validate"], cwd=repo,
                           capture_output=True, text=True)
    assert stamp.returncode == 2 and "detached HEAD" in stamp.stderr, f"the stamp says why it has no evidence: {stamp}"
    assert evidence_dirs() == [], evidence_dirs()
    elsewhere = os.path.join(base, "guide-evidence")
    os.makedirs(elsewhere)
    ran = subprocess.run([evidence, "A1", "echo", "seen"], cwd=repo, capture_output=True, text=True,
                         env={**os.environ, "EVIDENCE_DIR": elsewhere})
    assert ran.returncode == 0 and ran.stdout == "seen\n", ran
    assert open(os.path.join(elsewhere, "A1.txt")).read().endswith("\n\nseen\n"), "the output, after the header"
    named = subprocess.run([reports, "--branch", "trunk", "path", "evidence"], cwd=repo, capture_output=True, text=True)
    assert named.returncode == 0 and os.path.isdir(named.stdout.strip()), named
    assert named.stdout.strip().endswith("evidence-shop-trunk"), named.stdout
    git(repo, "switch", "-q", "trunk")
    on_branch = subprocess.run([reports, "path", "evidence"], cwd=repo, capture_output=True, text=True)
    assert on_branch.returncode == 0 and on_branch.stdout.strip() == named.stdout.strip(), on_branch


def the_watch_list_is_one_per_repository(base):
    repo = new_repo(base, "shop")
    reports = os.path.expanduser("~/.agents/bin/reports")
    expected = os.path.join(os.path.realpath(repo), ".git", "agents", "watch-shop")
    wt = os.path.join(base, "shop-feature")
    git(repo, "worktree", "add", "-q", "-b", "feat/x", wt, "trunk")
    for name, cwd in (("the main checkout", repo), ("a worktree on another branch", wt)):
        git(cwd, "switch", "-q", "--detach")
        out = subprocess.run([reports, "path", "watch"], cwd=cwd, capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout == expected + "\n", (name, "detached", out)
        git(cwd, "switch", "-q", "-")
        out = subprocess.run([reports, "path", "watch"], cwd=cwd, capture_output=True, text=True)
        assert out.returncode == 0 and out.stdout == expected + "\n", (name, out)
    named = subprocess.run([reports, "--branch", "feat/x", "path", "watch", "verify"], cwd=repo, capture_output=True, text=True)
    assert named.returncode == 0 and named.stdout.splitlines()[0] == expected, named


def report_paths_asks_one_reports_process_for_all_kinds(base):
    repo = new_repo(base, "shop")
    reports = os.path.expanduser("~/.agents/bin/reports")
    git(repo, "switch", "-q", "--detach")
    code = f"""
import json, sys, types
sys.path.insert(0, {H!r})
import review_stamp
real_run, calls = review_stamp.subprocess.run, []
def counting_run(*args, **kwargs):
    calls.append(args[0])
    return real_run(*args, **kwargs)
review_stamp.subprocess.run = counting_run
out = {{}}
for kinds in json.loads(sys.argv[1]):
    calls.clear()
    out[" ".join(kinds)] = [review_stamp.report_paths(*kinds), len(calls)]
canned = lambda stdout: (lambda *a, **k: types.SimpleNamespace(stdout=stdout))
review_stamp.subprocess.run = canned("/r/a\\n")
out["stopped early"] = review_stamp.report_paths("verify", "evidence", "review")
review_stamp.subprocess.run = canned("\\n/r/b\\n")
out["blank lines kept"] = review_stamp.report_paths("evidence", "review", "validation")
print(json.dumps(out))
"""
    asked = [[], ["review"], ["verify", "review", "validation"], ["evidence", "review", "validation"],
             ["review", "evidence", "validation"], ["review", "validation", "evidence"],
             ["evidence", "pr-body", "decision-notes"]]
    done = subprocess.run(["python3", "-c", code, json.dumps(asked)], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    for kinds in asked:
        # What one call per kind returns: a kind that needs a branch gives "" on a detached HEAD.
        per_kind = [subprocess.run([reports, "path", kind], cwd=repo, capture_output=True, text=True).stdout.strip()
                    for kind in kinds]
        paths, processes = got[" ".join(kinds)]
        assert paths == per_kind, (kinds, paths, per_kind)
        assert processes == (1 if kinds else 0), f"{kinds} started {processes} reports processes"
    assert got["evidence review validation"][0][0] == "" and got["evidence review validation"][0][1] != "", got
    assert got["stopped early"] == ["/r/a", "", ""], "kinds after a call that stopped early are empty"
    assert got["blank lines kept"] == ["", "/r/b", ""], "an empty line keeps the position of the kind that failed"


def reports_reads_another_branch(base):
    main = new_repo(base, "main")
    reports = os.path.expanduser("~/.agents/bin/reports")

    def run(*args, cwd=main):
        return subprocess.run([reports, *args], cwd=cwd, capture_output=True, text=True)
    git(main, "switch", "-q", "-c", "feat/ship")
    on_branch = {kind: run("path", kind).stdout.strip() for kind in ("checks-guide", "evidence", "pr-body")}
    assert os.path.basename(on_branch["pr-body"]) == "pr-body-main-feat~ship.md", on_branch
    open(on_branch["checks-guide"], "w").write("# Checks after the merge\n")
    open(os.path.join(on_branch["evidence"], "P1.txt"), "w").write("loaded\n")
    git(main, "switch", "-q", "trunk")
    wt = os.path.join(base, "wt")
    git(main, "worktree", "add", "-q", "-b", "other", wt, "trunk")
    assert run("path", "pr-body", cwd=wt).stdout.strip() == on_branch["pr-body"].replace("feat~ship", "other"), \
        "each branch has its own PR description"
    git(wt, "switch", "-q", "--detach")
    detached = run("path", "pr-body", cwd=wt)
    assert detached.returncode == 2 and "needs a branch" in detached.stderr and not detached.stdout, \
        f"detached checkouts would share one description: {detached}"
    assert run("--branch", "feat/ship", "path", "pr-body", cwd=wt).stdout.strip() == on_branch["pr-body"]
    git(wt, "switch", "-q", "other")
    for cwd in (main, wt):
        for kind, path in on_branch.items():
            got = run("--branch", "feat/ship", "path", kind, cwd=cwd)
            assert got.returncode == 0 and got.stdout.strip() == path, (cwd, kind, got)
        shown = run("--branch", "feat/ship", cwd=cwd).stdout
        assert "# Checks after the merge" in shown and "P1.txt" in shown, shown
        brief = run("--branch", "feat/ship", "brief", cwd=cwd)
        assert brief.returncode == 0 and on_branch["checks-guide"] in brief.stdout and "phase:" not in brief.stdout \
            and "bin/reports --branch feat/ship" in brief.stdout, brief
    git(main, "branch", "feat/it's")
    hint = run("--branch", "feat/it's", "brief").stdout
    assert "--branch feat/it\\'s" in hint, hint
    assert "# Checks after the merge" not in run().stdout, "without --branch it reads the current branch"
    assert run("--branch").returncode == 2, "--branch needs a name"


def reports_refuses_a_word_it_does_not_know(base):
    main = new_repo(base, "main")
    reports = os.path.expanduser("~/.agents/bin/reports")

    def run(*args):
        return subprocess.run([reports, *args], cwd=main, capture_output=True, text=True)
    git(main, "branch", "feat/other")
    for args, word in ((("bogus",), "bogus"), (("pathx",), "pathx"), (("--help",), "--help"), (("",), ""),
                       (("--branch", "feat/other", "bogus"), "bogus"), (("brief", "--branch", "feat/other"), "--branch"),
                       (("--branch", "feat/other", "brief", "extra"), "extra"), (("html", "extra"), "extra")):
        got = run(*args)
        assert got.returncode == 2 and f"'{word}'" in got.stderr and "usage: reports" in got.stderr \
            and not got.stdout, f"a typo would print every report and pass as done: {args} {got}"
    for args in ((), ("--branch", "feat/other")):
        got = run(*args)
        assert got.returncode == 0 and "No spec or reports yet" in got.stdout, (args, got)


def reports_save_writes_each_report_where_reports_path_reads_it(base):
    main = new_repo(base, "main")
    reports = os.path.expanduser("~/.agents/bin/reports")
    wt = os.path.join(base, "wt")
    git(main, "worktree", "add", "-q", "-b", "feat/save", wt, "trunk")

    def run(*args, cwd=wt, stdin=None):
        return subprocess.run([reports, *args], cwd=cwd, input=stdin, capture_output=True, text=True)
    draft = os.path.join(base, "draft.md")
    for kind in ("review", "validation", "checks-guide", "follow-pr", "pr-body", "decision-notes"):
        text = f"# {kind}\n\nline — with “quotes” and $HOME\n\n\nno final newline".encode()
        open(draft, "wb").write(text)
        saved = run("save", kind, draft)
        assert saved.returncode == 0, (kind, saved.stderr)
        assert saved.stdout.strip() == run("path", kind).stdout.strip(), (kind, saved.stdout)
        assert open(saved.stdout.strip(), "rb").read() == text, f"{kind} keeps the bytes as they are"
        assert stat.S_IMODE(os.stat(saved.stdout.strip()).st_mode) == 0o644, kind
        assert run("path", kind, cwd=main).stdout.strip() != saved.stdout.strip(), \
            "the main checkout's own branch has its own file"
    piped = run("save", "review", stdin="# From stdin\n")
    assert piped.returncode == 0 and open(piped.stdout.strip()).read() == "# From stdin\n", piped
    assert os.path.realpath(piped.stdout.strip()).startswith(os.path.realpath(os.path.join(main, ".git", "agents"))), \
        f"a linked worktree saves into the shared git dir: {piped.stdout}"
    assert run("--branch", "feat/save", "path", "review", cwd=main).stdout.strip() == piped.stdout.strip(), \
        "the main checkout reads the file the worktree saved"
    spec = run("save", "spec", stdin="# feat/save: the spec\n")
    path_sh = subprocess.run([os.path.expanduser("~/.agents/skills/kit-spec/path.sh")], cwd=wt, capture_output=True, text=True)
    assert spec.returncode == 0 and spec.stdout.strip() == path_sh.stdout.strip(), (spec, path_sh.stdout)
    assert open(spec.stdout.strip()).read() == "# feat/save: the spec\n"
    legacy = os.path.join(os.path.dirname(piped.stdout.strip()), "staging-guide-main-feat~save.md")
    os.remove(run("path", "checks-guide").stdout.strip())
    open(legacy, "w").write("# Old guide\n")
    guide = run("save", "checks-guide", stdin="# Guide with results\n")
    assert guide.stdout.strip() == legacy and open(legacy).read() == "# Guide with results\n", \
        f"a branch with only a staging-guide keeps saving the file it reads: {guide}"


def reports_save_writes_a_check_script_into_the_evidence(base):
    repo = new_repo(base, "shop")
    reports = os.path.expanduser("~/.agents/bin/reports")
    git(repo, "switch", "-q", "-c", "feat/check")

    def run(*args, stdin=None):
        return subprocess.run([reports, *args], cwd=repo, input=stdin, capture_output=True, text=True)
    saved = run("save", "check", "A1.sh", stdin="#!/bin/bash\necho PASS\n")
    evidence = run("path", "evidence").stdout.strip()
    assert saved.returncode == 0 and saved.stdout.strip() == os.path.join(evidence, "checks", "A1.sh"), saved
    assert stat.S_IMODE(os.stat(saved.stdout.strip()).st_mode) == 0o755, "a check script is run by its path"
    assert subprocess.run([saved.stdout.strip()], capture_output=True, text=True).stdout == "PASS\n"
    for name in ("../A1.sh", "sub/A1.sh", ".hidden", "..", "", "A 1.sh"):
        refused = run("save", "check", name, stdin="echo x\n")
        assert refused.returncode == 2 and refused.stderr and not refused.stdout, (name, refused)
    assert sorted(os.listdir(os.path.join(evidence, "checks"))) == ["A1.sh"], "a refused name writes nothing"
    assert "needs a file name" in run("save", "check", "", stdin="echo x\n").stderr
    audit = run("save", "evidence", "D1-audit.md", stdin="# Audit\n")
    assert audit.stdout.strip() == os.path.join(evidence, "D1-audit.md") and open(audit.stdout.strip()).read() == "# Audit\n", audit
    assert stat.S_IMODE(os.stat(audit.stdout.strip()).st_mode) == 0o644, "an evidence file is read, not run"
    refused = run("save", "evidence", "checks", stdin="# x\n")
    assert refused.returncode == 2 and "holds the check scripts" in refused.stderr, refused
    fresh = os.path.join(base, "fresh-evidence")
    refused = subprocess.run([reports, "save", "evidence", "Checks"], cwd=repo, input="# x\n", capture_output=True, text=True,
                             env={**os.environ, "EVIDENCE_DIR": fresh})
    assert refused.returncode == 2 and not os.path.exists(os.path.join(fresh, "checks")), "a file named checks would block every later check save"
    guide_dir = os.path.join(base, "pr-evidence")
    git(repo, "switch", "-q", "--detach")
    elsewhere = subprocess.run([reports, "save", "check", "P1.sh"], cwd=repo, input="echo P1\n", capture_output=True, text=True,
                               env={**os.environ, "EVIDENCE_DIR": guide_dir})
    assert elsewhere.stdout.strip() == os.path.join(guide_dir, "checks", "P1.sh"), \
        f"a guide's EVIDENCE_DIR is where its checks are saved, as bin/evidence records there: {elsewhere}"
    empty = subprocess.run([reports, "save", "check", "P2.sh"], cwd=repo, input="echo P2\n", capture_output=True, text=True,
                           env={**os.environ, "EVIDENCE_DIR": ""})
    assert empty.returncode == 2 and "set but empty" in empty.stderr, \
        f"an empty EVIDENCE_DIR is refused, as bin/evidence refuses it: {empty}"


def reports_save_keeps_a_recorded_log(base):
    repo = new_repo(base, "shop")
    reports = os.path.expanduser("~/.agents/bin/reports")
    recorder = os.path.expanduser("~/.agents/bin/evidence")
    git(repo, "switch", "-q", "-c", "feat/logs")

    def run(*args, stdin=None):
        return subprocess.run([reports, *args], cwd=repo, input=stdin, capture_output=True, text=True)
    evidence = run("path", "evidence").stdout.strip()
    for log_id, command in (("A1", ["echo", "hi"]), ("environment", ["true"])):
        assert subprocess.run([recorder, log_id, *command], cwd=repo, capture_output=True).returncode == 0
        log = os.path.join(evidence, f"{log_id}.txt")
        recorded = open(log, "rb").read()
        assert recorded.startswith(b"# in "), recorded
        refused = run("save", "evidence", f"{log_id}.txt", stdin="PASS\n")
        assert refused.returncode == 2 and log in refused.stderr and not refused.stdout, (log_id, refused)
        assert open(log, "rb").read() == recorded, f"a refused save leaves the recorded {log_id}.txt byte for byte"
    older = os.path.join(evidence, "S1.txt")  # the header before the commit and tree, which the validate stamp still reads
    with open(older, "w") as fh:
        fh.write(f"$ tests/run.sh\n# in {repo}, 2026-10-25 10:00:00 +0200, exit 0\n\nsuite ran\n")
    refused = run("save", "evidence", "S1.txt", stdin="PASS\n")
    assert refused.returncode == 2 and open(older).read().endswith("suite ran\n"), refused
    audit = run("save", "evidence", "D1-audit.md", stdin="# in short, exit 0, we pass\n").stdout.strip()
    replaced = run("save", "evidence", "D1-audit.md", stdin="# Audit, again\n")
    assert replaced.returncode == 0 and open(audit).read() == "# Audit, again\n", "a file that only looks like a log is replaced"
    for text in ("notes\n", "more notes\n"):
        fresh = run("save", "evidence", "B2.txt", stdin=text)
        assert fresh.returncode == 0 and open(fresh.stdout.strip()).read() == text, fresh
    run("save", "check", "A1.sh", stdin="echo one\n")
    again = run("save", "check", "A1.sh", stdin="echo two\n")
    assert again.returncode == 0 and open(again.stdout.strip()).read() == "echo two\n", "a check script is still re-saved"


def reports_save_refuses_without_touching_the_old_file(base):
    repo = new_repo(base, "shop")
    reports = os.path.expanduser("~/.agents/bin/reports")
    git(repo, "switch", "-q", "-c", "feat/keep")

    def run(*args, stdin=None):
        return subprocess.run([reports, *args], cwd=repo, input=stdin, capture_output=True, text=True)
    review = run("save", "review", stdin="# The review\n").stdout.strip()
    for args, stdin in [(("save", "review"), ""), (("save", "review", os.path.join(base, "missing.md")), None),
                        (("save", "verify"), "# x\n"), (("save", "evidence"), "# x\n"), (("save",), "# x\n"),
                        (("save", "review", "a.md", "b.md"), "# x\n")]:
        refused = run(*args, stdin=stdin)
        assert refused.returncode != 0 and refused.stderr, (args, refused)
        assert open(review).read() == "# The review\n", f"{args} changed the saved review"
    git(repo, "switch", "-q", "-c", "feat/other")
    other = run("save", "review", stdin="# Other branch\n").stdout.strip()
    git(repo, "switch", "-q", "feat/keep")
    refused = run("--branch", "feat/other", "save", "review", stdin="# x\n")
    assert refused.returncode == 2 and refused.stderr and open(other).read() == "# Other branch\n", refused
    run("save", "spec", stdin="# feat/keep: spec\n")  # an existing spec keeps the reports where they are
    os.chmod(os.path.dirname(review), 0o555)
    try:
        refused = run("save", "review", stdin="# New review\n")
    finally:
        os.chmod(os.path.dirname(review), 0o755)
    assert refused.returncode != 0 and refused.stderr and open(review).read() == "# The review\n", \
        f"a store it can't write leaves the old report: {refused}"
    git(repo, "switch", "-q", "--detach")
    for kind in ("pr-body", "decision-notes"):
        refused = run("save", kind, stdin="# x\n")
        assert refused.returncode == 2 and "needs a branch" in refused.stderr, (kind, refused)
    refused = run("save", "check", "A1.sh", stdin="echo x\n")
    assert refused.returncode == 2 and "needs a branch" in refused.stderr, refused
    store = os.path.dirname(review)
    leftovers = [name for name in os.listdir(store) if not name.endswith(".md") and not os.path.isdir(os.path.join(store, name))]
    assert not leftovers, f"no temporary files left: {leftovers}"


def reports_save_refuses_on_the_default_branch(base):
    repo = new_repo(base, "shop")
    origin = os.path.join(base, "origin.git")
    git(base, "init", "-q", "--bare", origin)
    git(repo, "remote", "add", "origin", origin)
    git(repo, "push", "-q", "origin", "trunk")
    git(repo, "remote", "set-head", "origin", "trunk")
    reports = os.path.expanduser("~/.agents/bin/reports")
    session = {key: value for key, value in os.environ.items() if key != "EVIDENCE_DIR"}

    def run(*args, stdin="# x\n", **env):
        return subprocess.run([reports, *args], cwd=repo, input=stdin, capture_output=True, text=True, env={**session, **env})

    def store():
        found = {}
        for root, _, files in os.walk(os.path.join(repo, ".git", "agents")):
            for name in files:
                found[os.path.join(root, name)] = open(os.path.join(root, name), "rb").read()
        return found
    git(repo, "switch", "-q", "-c", "feat/ok")
    saved = run("save", "review", stdin="# Feature review\n")
    assert saved.returncode == 0 and open(saved.stdout.strip()).read() == "# Feature review\n", f"another branch saves: {saved}"
    git(repo, "switch", "-q", "trunk")
    review = run("path", "review").stdout.strip()
    open(review, "w").write("# A review saved on trunk before\n")
    before = store()
    for args in (("save", "review"), ("save", "spec"), ("save", "checks-guide"), ("save", "check", "A1.sh"),
                 ("save", "evidence", "notes.md")):
        refused = run(*args)
        assert refused.returncode == 2 and not refused.stdout, (args, refused)
        assert "trunk" in refused.stderr and "default branch" in refused.stderr and "own branch" in refused.stderr, (args, refused.stderr)
        assert store() == before, f"{args} wrote before refusing"
    evidence = os.path.join(base, "watched")
    os.makedirs(evidence)
    kept = run("save", "evidence", "result.txt", stdin="PASS\n", EVIDENCE_DIR=evidence)
    assert kept.returncode == 0 and open(os.path.join(evidence, "result.txt")).read() == "PASS\n", \
        f"a step after the merge saves into the EVIDENCE_DIR it names, whatever is checked out: {kept}"
    check = run("save", "check", "A1.sh", stdin="echo PASS\n", EVIDENCE_DIR=evidence)
    assert check.returncode == 0 and open(os.path.join(evidence, "checks", "A1.sh")).read() == "echo PASS\n", check
    for args in (("save", "review"), ("save", "checks-guide")):
        refused = run(*args, EVIDENCE_DIR=evidence)
        assert refused.returncode == 2 and "default branch" in refused.stderr, f"EVIDENCE_DIR frees only check and evidence: {args} {refused}"
    assert store() == before, "EVIDENCE_DIR alone is written"
    git(repo, "remote", "set-head", "origin", "-d")
    saved = run("save", "review", stdin="# Without origin/HEAD\n")
    assert saved.returncode == 0 and open(review).read() == "# Without origin/HEAD\n", \
        f"without origin/HEAD there is no default branch to refuse: {saved}"


def stop_suggests_a_fresh_session_once_the_pr_is_open(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feat/big")
    phase = os.path.join(repo, ".git", "agents", "phase", "feat~big.json")
    os.makedirs(os.path.dirname(phase))

    def transcript(name, context):
        path = os.path.join(base, name)
        usage = {"input_tokens": 10, "cache_read_input_tokens": context - 1010, "cache_creation_input_tokens": 1000, "output_tokens": 5}
        with open(path, "w") as fh:
            fh.write(json.dumps({"type": "assistant", "message": {"usage": {**usage, "cache_read_input_tokens": 1}}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "message": {"usage": usage}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "isSidechain": True, "message": {"usage": {"input_tokens": 1}}}) + "\n")
        return path

    def stop_with(session, label, context):
        json.dump({"label": label}, open(phase, "w"))
        return run_hook("stop_checks.py", {"session_id": RUN + session, "cwd": repo,
                                           "transcript_path": transcript(session + ".jsonl", context)})
    first = stop_with("big", "PR open", 300_000)
    assert first and "300K" in first.get("systemMessage", "") and "bin/reports brief" in first["systemMessage"] \
        and "decision" not in first, first
    assert stop_with("big", "PR open", 310_000) is None, "once per session and branch"
    assert stop_with("small", "PR open", 100_000) is None, "a small context needs no new session"
    assert stop_with("early", "review", 300_000) is None, "mid-change a new session would re-read everything"
    assert stop_with("edge", "PR open", 150_000) is None, "over 150K, not at it"
    assert stop_with("below-window", "PR open", 160_000), "compaction at a 200K window comes before any higher threshold"
    merged = stop_with("merged", "merged", 300_000)
    assert merged and "is merged" in merged["systemMessage"], merged
    assert stop_with("ship", "ship", 300_000) is None, "ship is the step that opens the PR, not a merged branch"


def stop_suggests_a_fresh_session_for_the_next_change(base):
    repo = new_repo(base)

    def stop_with(session, context, edited=(), transcript=True):
        path = os.path.join(base, session + ".jsonl") if transcript else None
        usage = {"input_tokens": 10, "cache_read_input_tokens": context - 10, "cache_creation_input_tokens": 0, "output_tokens": 5}
        if path:
            open(path, "w").write(json.dumps({"type": "assistant", "message": {"usage": usage}}) + "\n")
        for f in edited:
            run_hook("post_edit.py", {"session_id": RUN + session, "cwd": repo, "tool_input": {"file_path": f}})
        return run_hook("stop_checks.py", {"session_id": RUN + session, "cwd": repo, "transcript_path": path}) or {}
    assert not stop_with("nc", 200_000), "the default branch is no change"
    git(repo, "switch", "-q", "-c", "feat/a")
    assert not stop_with("nc", 200_000), "the session's first change carries no earlier one"
    git(repo, "branch", "-m", "feat/a", "feat/a2")
    assert not stop_with("nc", 200_000), "a renamed branch is the same change"
    git(repo, "branch", "-c", "feat/a2", "feat/copy")
    git(repo, "switch", "-q", "feat/copy")
    assert "feat/copy" in stop_with("nc", 200_000).get("systemMessage", ""), "a copy carries the reflog, not the change"
    git(repo, "switch", "-q", "feat/a2")
    git(repo, "switch", "-q", "-c", "feat/b")
    moved = stop_with("nc", 200_000).get("systemMessage", "")
    assert "200K" in moved and "feat/b" in moved and "bin/reports brief" in moved, moved
    logged = [json.loads(l)["detail"] for l in open(os.path.expanduser("~/.agents/logs/hooks.jsonl"))
              if '"new-change"' in l and RUN + "nc" in l]
    assert logged == ["feat/copy 200K", "feat/b 200K"], logged
    assert not stop_with("nc", 300_000), "once per session and branch"
    wt = os.path.join(base, "wt")
    git(repo, "worktree", "add", "-q", "-b", "feat/c", wt, "trunk")
    open(os.path.join(wt, "notes.txt"), "w").write("x\n")
    in_worktree = stop_with("nc", 200_000, [os.path.join(wt, "notes.txt")]).get("systemMessage", "")
    assert "feat/c" in in_worktree, f"a change started in a worktree of its own counts too: {in_worktree}"
    git(repo, "switch", "-q", "feat/a2")
    assert not stop_with("nc-small", 200_000)
    git(repo, "switch", "-q", "feat/b")
    assert not stop_with("nc-small", 150_000), "over 150K, not at it"
    git(repo, "switch", "-q", "feat/a2")
    assert not stop_with("nc-codex", 200_000, transcript=False)
    git(repo, "switch", "-q", "feat/b")
    assert not stop_with("nc-codex", 200_000, transcript=False), "no transcript (Codex): no context to measure"
    git(repo, "switch", "-q", "-c", "feat/d")
    phase = os.path.join(repo, ".git", "agents", "phase", "feat~d.json")
    os.makedirs(os.path.dirname(phase), exist_ok=True)
    json.dump({"label": "PR open"}, open(phase, "w"))
    both = stop_with("nc", 300_000).get("systemMessage", "")
    assert "PR is open" in both and "moved on" not in both, f"one message when both apply: {both}"
    logged = [l for l in open(os.path.expanduser("~/.agents/logs/hooks.jsonl")) if '"new-change"' in l and RUN + "nc" in l]
    assert len(logged) == 3, f"copy, b and c; only the notice shown is logged: {logged}"
    git(repo, "switch", "-q", "feat/a2")
    state = os.path.join(os.environ.get("TMPDIR", "/tmp"), "agent-hooks", RUN + "nc-broken.branches")
    open(state, "w").write('torn line\n[1]\n["a", 2]\n')
    git(repo, "switch", "-q", "feat/a2")
    stop_with("nc-broken", 200_000)
    assert "feat/a2" in open(state).read(), "a torn state file is history lost, not a crash"


def overlay_found_from_worktree_with_another_name(base):
    main = new_repo(base, "zz-agents-overlay-repo")
    wt = os.path.join(base, "zz-agents-overlay-repo-worktree-session-xyz")
    git(main, "worktree", "add", "-q", "-b", "session/xyz", wt, "trunk")
    name = subprocess.run([os.path.expanduser("~/.agents/bin/repo-name")], cwd=wt, capture_output=True, text=True).stdout.strip()
    assert name == "zz-agents-overlay-repo", name
    vdir = os.path.expanduser("~/.agents/repos/zz-agents-overlay-repo")
    os.makedirs(vdir, exist_ok=True)
    try:
        open(os.path.join(vdir, "verify"), "w").write("#!/bin/sh\necho ran: overlay verify\n")
        os.chmod(os.path.join(vdir, "verify"), 0o755)
        open(os.path.join(wt, "app.py"), "a").write("y = 2\n")
        stop(RUN + "s11", wt, [os.path.join(wt, "app.py")])
        report = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "verify"], cwd=wt,
                                capture_output=True, text=True).stdout.strip()
        assert "ran: overlay verify" in open(report).read(), "the repo's overlay must run from a worktree named differently"
    finally:
        shutil.rmtree(vdir, ignore_errors=True)


def overlay_edited_while_it_runs_still_runs_as_it_started(base):
    """bash reads a script as it runs it: another session editing the overlay mid-run made it fail half-way."""
    repo = new_repo(base, "zz-agents-overlay-edited")
    vdir = os.path.expanduser("~/.agents/repos/zz-agents-overlay-edited")
    os.makedirs(vdir, exist_ok=True)
    overlay, started = os.path.join(vdir, "verify"), os.path.join(base, "started")
    script = f"#!/bin/bash\ntouch {started}\nsleep 2\necho ran: overlay verify\nexit 0\n"

    def edit_once_started():
        for _ in range(200):
            if os.path.exists(started):
                open(overlay, "w").write(script.replace("exit 0", "exit 7"))  # same length: bash reads on from here
                return
            time.sleep(0.05)
    try:
        open(overlay, "w").write(script)
        os.chmod(overlay, 0o755)
        open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
        editor = threading.Thread(target=edit_once_started)
        editor.start()
        result = stop(RUN + "s12", repo, [os.path.join(repo, "app.py")])
        editor.join()
        assert os.path.exists(started) and "exit 7" in open(overlay).read(), "the overlay was edited mid-run"
        assert "failed" not in result.get("reason", ""), result
        open(overlay, "w").write("#!/bin/bash\nif then\n")
        open(os.path.join(repo, "app.py"), "a").write("z = 3\n")
        reason = stop(RUN + "s13", repo, [os.path.join(repo, "app.py")]).get("reason", "")
        assert f"{overlay}: line 2" in reason and ".verify-run-" not in reason, "errors name the overlay, not its copy"
        assert not [f for f in os.listdir(vdir) if f.startswith(".verify-run-")], "the copy is gone"
    finally:
        shutil.rmtree(vdir, ignore_errors=True)


def stop_catches_leftovers_in_worktree(base):
    main = new_repo(base, "main")
    wt = os.path.join(base, "wt")
    git(main, "worktree", "add", "-q", "-b", "feat/y", wt, "trunk")
    os.makedirs(os.path.join(wt, "tests"))
    open(os.path.join(wt, "app.py"), "a").write("breakpoint()\n")
    open(os.path.join(wt, "tests", "test_a.py"), "w").write("import pytest\n@pytest.mark.skip\ndef test_a(): pass\n")
    reason = stop(RUN + "s1", main, [os.path.join(wt, "app.py"), os.path.join(wt, "tests", "test_a.py")]).get("reason", "")
    assert "Debug leftover" in reason and "Skipped or focused test" in reason, reason


def profiles_with_after_turn(base, scripts):
    profiles = os.path.join(base, "profiles")
    for name, script in scripts.items():
        os.makedirs(os.path.join(profiles, name))
        path = os.path.join(profiles, name, "after-turn")
        with open(path, "w") as fh:
            fh.write(script)
        os.chmod(path, 0o755)
    return {"AGENTS_PROFILES_DIR": profiles, "AGENTS_LOG_DIR": os.path.join(base, "logs")}


def wait_for(path, seconds=5):
    deadline = time.time() + seconds
    while not os.path.exists(path) and time.time() < deadline:
        time.sleep(0.05)
    return os.path.exists(path)


SAVE_STDIN = '#!/bin/sh\ncat > "$(dirname "$0")/got.json"\n'


def stop_starts_each_profile_after_turn(base):
    env = profiles_with_after_turn(base, {"one": SAVE_STDIN, "two": SAVE_STDIN})
    os.makedirs(os.path.join(env["AGENTS_PROFILES_DIR"], "none"))
    got = [os.path.join(env["AGENTS_PROFILES_DIR"], name, "got.json") for name in ("one", "two")]
    repo = new_repo(base)
    run_hook("stop_checks.py", {"session_id": RUN + "at1", "cwd": repo, "transcript_path": "/t.jsonl"}, env=env)
    assert all(wait_for(path) for path in got), "a turn without edits starts every profile's after-turn"
    payload = json.load(open(got[0]))
    assert payload["session_id"] == RUN + "at1" and payload["transcript_path"] == "/t.jsonl", payload
    for path in got:
        os.remove(path)
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    run_hook("post_edit.py", {"session_id": RUN + "at1", "cwd": repo, "tool_input": {"file_path": os.path.join(repo, "app.py")}}, env=env)
    run_hook("stop_checks.py", {"session_id": RUN + "at1", "cwd": repo, "stop_hook_active": True}, env=env)
    assert all(wait_for(path) for path in got), "a turn with edits, an automatic continuation, starts them too"
    for path in got:
        os.remove(path)
    subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=repo, capture_output=True,
                   env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **env})
    assert not any(wait_for(path, 1) for path in got), "verify is not a turn"
    for flag in ("1", ""):
        run_hook("stop_checks.py", {"session_id": RUN + "at1", "cwd": repo}, env={**env, "AGENTS_AFTER_TURN": flag})
        assert not any(wait_for(path, 1) for path in got), f"a session an after-turn started doesn't start another ({flag!r})"
    assert not os.path.exists(env["AGENTS_LOG_DIR"]), "nothing logged when every after-turn starts"


def stop_never_waits_for_profile_after_turn(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feature")
    open(os.path.join(repo, "app.py"), "a").write("breakpoint()\n")
    payload = {"cwd": repo, "padding": "x" * 300_000}

    def timed_stop(session, env):
        run_hook("post_edit.py", {"session_id": session, "cwd": repo, "tool_input": {"file_path": os.path.join(repo, "app.py")}}, env=env)
        started = time.time()
        decision = run_hook("stop_checks.py", {**payload, "session_id": session}, env=env)
        return decision, time.time() - started
    without, plain_secs = timed_stop(RUN + "at2a", {"AGENTS_PROFILES_DIR": os.path.join(base, "no-profiles")})
    # The after-turn outlasts a stop hook slowed by a loaded machine (4.9 s once), so "done" only exists if the hook waited,
    # and a hook that waited takes 15 s more: two stops on a busy machine differed by 0.9 s, so the margin is 5 s.
    env = profiles_with_after_turn(base, {"slow": '#!/bin/sh\nyes noise | head -c 2000000\nsleep 15\n'
                                                    'touch "$(dirname "$0")/done"\nexit 1\n'})
    done = os.path.join(env["AGENTS_PROFILES_DIR"], "slow", "done")
    decision, secs = timed_stop(RUN + "at2b", env)
    assert decision == without and "Debug leftover" in decision.get("reason", ""), (decision, without)
    assert secs < plain_secs + 5 and not os.path.exists(done), f"the stop hook waited: {secs:.2f}s vs {plain_secs:.2f}s"
    assert wait_for(done, 25), "the after-turn keeps running after the stop hook returns"


def stop_logs_an_after_turn_that_cannot_start(base):
    env = profiles_with_after_turn(base, {"bad-shebang": "#!/nonexistent/interpreter\n", "works": SAVE_STDIN,
                                          "not-executable": SAVE_STDIN})
    os.chmod(os.path.join(env["AGENTS_PROFILES_DIR"], "not-executable", "after-turn"), 0o644)
    repo = new_repo(base)
    run_hook("stop_checks.py", {"session_id": RUN + "at3", "cwd": repo}, env=env)
    assert wait_for(os.path.join(env["AGENTS_PROFILES_DIR"], "works", "got.json")), "one broken profile doesn't stop the others"
    logged = [json.loads(line) for line in open(os.path.join(env["AGENTS_LOG_DIR"], "hooks.jsonl"))]
    failed = sorted(entry["detail"].split(":")[0] for entry in logged if entry["decision"] == "profile-after-turn-failed")
    assert failed == ["bad-shebang", "not-executable"], logged
    no_room = subprocess.run(["python3", "-c", f"import sys; sys.path.insert(0, {H!r}); import stop_checks as s\n"
                              "def full(*args, **kwargs): raise OSError(28, 'No space left on device')\n"
                              f"s.tempfile.TemporaryFile = full; s.start_profile_after_turns({{'session_id': '{RUN}at3b'}})"],
                             capture_output=True, text=True, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **env})
    logged = [json.loads(line) for line in open(os.path.join(env["AGENTS_LOG_DIR"], "hooks.jsonl"))]
    assert no_room.returncode == 0 and any(e["session"] == RUN + "at3b" and e["detail"].startswith("works:") for e in logged), \
        f"no room for the payload file is a failed start, not a crashed hook: {no_room.stderr[-300:]}"


def stop_checks_edits_after_its_directory_is_removed(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feature")
    session_dir = os.path.join(base, "session-worktree")
    os.makedirs(session_dir)
    transcript = os.path.join(base, "s21.jsonl")
    open(transcript, "w").write("")
    open(os.path.join(repo, "app.py"), "a").write("breakpoint()\n")
    run_hook("post_edit.py", {"session_id": RUN + "s21", "cwd": session_dir, "tool_input": {"file_path": os.path.join(repo, "app.py")}})
    payload = json.dumps({"session_id": RUN + "s21", "cwd": session_dir, "transcript_path": transcript})
    # The harness starts the hook in the session's directory, already gone.
    out = subprocess.run(["bash", "-c", f'cd "$1" && rmdir "$1" && exec python3 {H}stop_checks.py', "-", session_dir],
                         input=payload, capture_output=True, text=True,
                         env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE}).stdout
    reason = (json.loads(out) if out.strip() else {}).get("reason", "")
    assert "Debug leftover" in reason, "another session removed this one's worktree; what it edited elsewhere is still checked"
    os.makedirs(session_dir)
    midway = subprocess.run(["python3", "-c", f"import os, sys; sys.path.insert(0, {H!r}); import stop_checks as s; os.chdir({session_dir!r}); "
                             f"print(s.in_checkout({repo!r}, lambda: os.rmdir({session_dir!r}) or 'checked'))"],
                            capture_output=True, text=True, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
    assert midway.stdout.strip() == "checked", f"removed while the hook was in another checkout: {midway.stderr[-300:]}"


def stop_skips_a_checkout_removed_while_checked(base):
    # A worktree removed at the end of a session while its verify ran crashed the hook with FileNotFoundError.
    main = new_repo(base, "zz-agents-vanishing")
    git(main, "switch", "-q", "-c", "feature")
    wt = os.path.join(base, "zz-agents-vanishing-wt")
    git(main, "worktree", "add", "-q", "-b", "session/gone", wt, "trunk")
    vdir = os.path.expanduser("~/.agents/repos/zz-agents-vanishing")
    os.makedirs(vdir, exist_ok=True)
    try:
        open(os.path.join(vdir, "verify"), "w").write(
            f'#!/bin/sh\n[ "$(pwd -P)" = "{os.path.realpath(wt)}" ] || exit 0\ngit -C "{main}" worktree remove --force "$PWD"\n'
            'exit 1\n')
        os.chmod(os.path.join(vdir, "verify"), 0o755)
        open(os.path.join(wt, "app.py"), "a").write("y = 2\n")
        open(os.path.join(main, "app.py"), "a").write("breakpoint()\n")
        session = RUN + "s22"
        for path in (os.path.join(wt, "app.py"), os.path.join(main, "app.py")):
            run_hook("post_edit.py", {"session_id": session, "cwd": main, "tool_input": {"file_path": path}})
        result = subprocess.run(["python3", H + "stop_checks.py"], input=json.dumps({"session_id": session, "cwd": main}),
                                capture_output=True, text=True, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
        assert not os.path.isdir(wt) and "Traceback" not in result.stderr, (os.path.isdir(wt), result.stderr[-500:], result.stdout[-300:])
        reason = (json.loads(result.stdout) if result.stdout.strip() else {}).get("reason", "")
        assert "Debug leftover" in reason, "the checkouts still there are checked"
        assert "failed (exit 1)" not in reason, "a removed checkout's verify isn't reported as failing: " + reason
    finally:
        shutil.rmtree(vdir, ignore_errors=True)


FAKE_GIT = """#!/bin/sh
# git, except inside $FAKE_GIT_ROOT: $FAKE_GIT_SLOW hangs, $FAKE_GIT_FAIL fails as git does on a repository it won't read,
# $FAKE_GIT_LOCALIZED answers in French unless LC_ALL=C.
sub=""; skip=""
for a in "$@"; do
  if [ -n "$skip" ]; then skip=""; continue; fi
  case "$a" in -c|-C) skip=1 ;; -*) ;; *) sub=$a; break ;; esac
done
case "$PWD/" in "$FAKE_GIT_ROOT"/*)
  [ "$sub" = "${FAKE_GIT_SLOW:-}" ] && exec sleep 5
  [ "$sub" = "${FAKE_GIT_FAIL:-}" ] && { echo "fatal: detected dubious ownership in repository at '$PWD'" >&2; exit 128; }
  [ "$sub" = "${FAKE_GIT_LOCALIZED:-}" ] && [ "${LC_ALL:-}" != C ] && {
    echo "fatal: ni ceci ni aucun de ses répertoires parents n'est un dépôt git : .git" >&2; exit 128; } ;;
esac
exec %s "$@"
"""


def fake_git(base, root, **env):
    """PATH and env for a git that misbehaves inside root (slow=<subcommand> hangs, fail=<subcommand> fails)."""
    shim = os.path.join(base, "fake-git")
    os.makedirs(shim, exist_ok=True)
    with open(os.path.join(shim, "git"), "w") as fh:
        fh.write(FAKE_GIT % shutil.which("git"))
    os.chmod(os.path.join(shim, "git"), 0o755)
    return {"PATH": f"{shim}:{os.environ['PATH']}", "FAKE_GIT_ROOT": os.path.realpath(root),
            **{f"FAKE_GIT_{key.upper()}": value for key, value in env.items()}}


def in_hooks(code, cwd, env=None, stdin=""):
    """Python with stop_checks as s and review_stamp as rs imported, in a child process as the hooks run, so a test can
    lower a timeout or break a step."""
    return subprocess.run([sys.executable, "-c", f"import sys, os; sys.path.insert(0, {H!r}); import stop_checks as s, "
                           f"review_stamp as rs\n{code}"], input=stdin, cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **(env or {})})


def edit_marker(session):
    return os.path.join(os.environ.get("TMPDIR", "/tmp"), "agent-hooks", f"{session}.edited")


def record_edits(session, cwd, paths):
    for path in paths:
        run_hook("post_edit.py", {"session_id": session, "cwd": cwd, "tool_input": {"file_path": path}})


def a_git_call_that_hangs_times_out_and_keeps_the_edits(base):
    slow, fine = new_repo(base, "zz-slow"), new_repo(base, "zz-fine")
    for repo in (slow, fine):
        open(os.path.join(repo, "app.py"), "a").write("breakpoint()\n")
    session = RUN + "hang"
    record_edits(session, base, [os.path.join(slow, "app.py"), os.path.join(fine, "app.py")])
    env = fake_git(base, slow, slow="diff")
    done = in_hooks("rs.GIT_TIMEOUT = 1\nsys.exit(s.main())", base, env, json.dumps({"session_id": session, "cwd": base}))
    reason = json.loads(done.stdout or "{}").get("reason", "")
    assert f"Couldn't finish checking {os.path.realpath(slow)}" in reason and "git diff timed out after 1s" in reason, \
        (reason, done.stderr)
    assert "[zz-fine] Debug leftover" in reason, f"the other checkout is still checked: {reason}"
    with open(edit_marker(session)) as fh:
        assert fh.read().split() == [os.path.realpath(os.path.join(slow, "app.py"))], "only the unchecked checkout's edit is kept"
    again = run_hook("stop_checks.py", {"session_id": session, "cwd": base}) or {}
    assert "Debug leftover" in again.get("reason", "") and "zz-fine" not in again.get("reason", ""), again
    assert not os.path.exists(edit_marker(session)), "a check that finished clears what it checked"

    # Finding a path's checkout can hang too.
    record_edits(session, base, [os.path.join(slow, "app.py")])
    env = fake_git(base, slow, slow="rev-parse")
    done = in_hooks("rs.GIT_TIMEOUT = 1\nsys.exit(s.main())", base, env, json.dumps({"session_id": session, "cwd": base}))
    assert "Couldn't finish checking" in done.stdout and os.path.exists(edit_marker(session)), (done.stdout, done.stderr)
    os.remove(edit_marker(session))

    # The stamps' CLI and the verify scripts fail on it instead of hanging.
    env = fake_git(base, slow, slow="diff")
    cli = in_hooks("rs.GIT_TIMEOUT = 1\nsys.argv = ['review_stamp.py', 'check']\ntry:\n    rs.main()\n"
                   "except RuntimeError as error:\n    print('raised', error)", slow, env)
    assert "raised git diff timed out after 1s" in cli.stdout, (cli.stdout, cli.stderr[-500:])
    shared = os.path.join(KIT, "repos", "_shared")
    verify = in_hooks(f"sys.path.insert(0, {shared!r}); import verify_changed\nrs.GIT_TIMEOUT = 1\n"
                      "verify_changed.changed_lines(os.getcwd())", slow, env)
    assert verify.returncode != 0 and "git diff timed out after 1s" in verify.stderr, (verify.returncode, verify.stderr[-500:])
    auto = in_hooks(f"sys.path.insert(0, {shared!r}); import verify_auto\nrs.GIT_TIMEOUT = 1\n"
                    "verify_auto.tracked_files(os.getcwd())", slow, fake_git(base, slow, slow="ls-files"))
    assert auto.returncode != 0 and "git ls-files timed out after 1s" in auto.stderr, (auto.returncode, auto.stderr[-500:])

    # Fingerprinting for verify is part of the check: a timeout there keeps the edit too.
    record_edits(session, base, [os.path.join(slow, "app.py")])
    done = in_hooks("rs.GIT_TIMEOUT = 1\nsys.exit(s.main())", base, fake_git(base, slow, slow="hash-object"),
                    json.dumps({"session_id": session, "cwd": base}))
    assert "git hash-object timed out after 1s" in done.stdout and os.path.exists(edit_marker(session)), \
        (done.stdout, done.stderr[-500:])
    os.remove(edit_marker(session))

    # So is reading a pushed checkout's commit for its CI: the other checkouts are still checked.
    with open(os.path.join(os.path.dirname(edit_marker(session)), f"{session}.pushed"), "w") as fh:
        fh.write(f"{os.path.realpath(slow)}\t{time.time()}\n")
    record_edits(session, base, [os.path.join(fine, "app.py")])
    done = in_hooks("real = s.git\ndef git(args, cwd):\n    if '@{upstream}' in args:\n"
                    "        raise RuntimeError('git rev-parse timed out after 30s')\n    return real(args, cwd)\n"
                    "s.git = git\nsys.exit(s.main())", base, stdin=json.dumps({"session_id": session, "cwd": base}))
    reason = json.loads(done.stdout or "{}").get("reason", "")
    assert done.returncode == 0 and "git rev-parse timed out after 30s" in reason and "Debug leftover" in reason, \
        (reason, done.stderr[-500:])

    # The advisory notices skip quietly.
    quiet = in_hooks("def hang(*args, **kwargs):\n    raise RuntimeError('git rev-parse timed out after 30s')\n"
                     "s.git = hang\n"
                     "print(s.fresh_session_notice('q', {'cwd': os.getcwd(), 'transcript_path': '/nonexistent'}),"
                     " s.new_change_notice('q', {'cwd': os.getcwd(), 'transcript_path': sys.argv[0]}, []))", slow)
    assert quiet.returncode == 0 and quiet.stdout.strip() == "None None", (quiet.stdout, quiet.stderr[-500:])


def stop_clears_only_the_edits_it_checked(base):
    repo = new_repo(base, "zz-marker")
    session = RUN + "marker"
    app, later = os.path.join(repo, "app.py"), os.path.join(repo, "later.py")
    record_edits(session, repo, [app])
    payload = json.dumps({"session_id": session, "cwd": repo})
    crash = in_hooks("def broken(*args):\n    raise ValueError('boom')\ns.check_checkout = broken\nsys.exit(s.main())",
                     repo, stdin=payload)
    assert crash.returncode != 0 and "boom" in crash.stderr, crash.stderr
    with open(edit_marker(session)) as fh:
        assert fh.read().split() == [os.path.realpath(app)], "a crash mid-check leaves the marker whole"
    # A subagent's edit recorded while the checks ran is the next stop's.
    added = in_hooks(f"real = s.check_checkout\ndef with_an_edit(*args):\n    open({edit_marker(session)!r}, 'a').write("
                     f"{os.path.realpath(later)!r} + '\\n')\n    return real(*args)\ns.check_checkout = with_an_edit\n"
                     "sys.exit(s.main())", repo, stdin=payload)
    assert added.returncode == 0, added.stderr
    with open(edit_marker(session)) as fh:
        assert fh.read().split() == [os.path.realpath(later)], "an edit recorded while checking survives"
    # post_edit can open the marker just before the stop clears it, and write just after: its edit still survives.
    raced = in_hooks(f"import threading, time, post_edit\nmarker = {edit_marker(session)!r}\nread = open(marker).read()\n"
                     "with post_edit.marker_lock(marker):\n    fh = open(marker, 'a')\n"
                     "    clearing = threading.Thread(target=s.clear_checked, args=(marker, read, []))\n"
                     "    clearing.start()\n    time.sleep(0.3)\n    fh.write('/raced.py\\n')\n    fh.close()\n"
                     "clearing.join()\nprint(open(marker).read().split())", repo)
    assert raced.stdout.strip() == "['/raced.py']", (raced.stdout, raced.stderr[-500:])
    # And post_edit waits while the stop holds the lock.
    edit = json.dumps({"session_id": session, "tool_input": {"file_path": "/waited.md"}})
    waited = in_hooks(f"import time, subprocess, post_edit\nmarker = {edit_marker(session)!r}\n"
                      "with post_edit.marker_lock(marker):\n"
                      f"    hook = subprocess.Popen([sys.executable, {H + 'post_edit.py'!r}], stdin=subprocess.PIPE, text=True)\n"
                      f"    hook.stdin.write({edit!r})\n    hook.stdin.close()\n    time.sleep(0.5)\n"
                      "    print(hook.poll(), open(marker).read().split())\nhook.wait()\nprint(open(marker).read().split())", repo)
    assert waited.stdout.splitlines() == ["None ['/raced.py']", "['/raced.py', '/waited.md']"], \
        (waited.stdout, waited.stderr[-500:])


def a_delete_only_patch_is_checked(base):
    repo = new_repo(base, "zz-delete")
    os.makedirs(os.path.join(repo, "pkg", "tests"))
    open(os.path.join(repo, "pkg", "tests", "test_x.py"), "w").write("def test_x(): pass\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "tests")
    git(repo, "switch", "-q", "-c", "feature")
    shutil.rmtree(os.path.join(repo, "pkg"))
    session = RUN + "delete"
    patch = "*** Begin Patch\n*** Delete File: pkg/tests/test_x.py\n*** End Patch\n"
    run_hook("post_edit.py", {"session_id": session, "cwd": repo, "tool_name": "apply_patch", "tool_input": {"patch": patch}})
    reason = (run_hook("stop_checks.py", {"session_id": session, "cwd": base}) or {}).get("reason", "")
    assert "Test file deleted: pkg/tests/test_x.py" in reason, f"a delete-only patch is checked: {reason!r}"
    # A removed worktree nested in an ignored directory of its main checkout is not that checkout's edit.
    open(os.path.join(repo, ".gitignore"), "a").write("worktrees/\n")
    nested = in_hooks(f"print(repr(s.checkout_of({os.path.join(repo, 'worktrees', 'gone', 'app.py')!r})))", base)
    assert nested.stdout.strip() == "''", (nested.stdout, nested.stderr[-500:])
    # A tracked file deleted under an ignored directory is still the checkout's, staged or not.
    os.makedirs(os.path.join(repo, "worktrees", "kept"))
    open(os.path.join(repo, "worktrees", "kept", "test_k.py"), "w").write("def test_k(): pass\n")
    git(repo, "add", "-f", ".gitignore", "worktrees/kept/test_k.py")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "vendored")
    git(repo, "rm", "-q", "worktrees/kept/test_k.py")
    tracked = in_hooks(f"print(s.checkout_of({os.path.join(repo, 'worktrees', 'kept', 'test_k.py')!r}))", base)
    assert tracked.stdout.strip() == os.path.realpath(repo), (tracked.stdout, tracked.stderr[-500:])
    moved = "*** Begin Patch\n*** Update File: app.py\n*** Move to: lib/app.py\n@@\n-x = 1\n+x = 2\n*** End Patch\n"
    run_hook("post_edit.py", {"session_id": session, "cwd": repo, "tool_name": "apply_patch", "tool_input": {"patch": moved}})
    with open(edit_marker(session)) as fh:
        recorded = fh.read().split()
    assert recorded == [os.path.realpath(os.path.join(repo, p)) for p in ("app.py", "lib/app.py")], recorded


def stamp_flags_take_an_equals_sign(base):
    repo = new_repo(base, "zz-flags")
    git(repo, "switch", "-q", "-c", "feature")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")

    def stamp(*args):
        return subprocess.run(["python3", H + "review_stamp.py", *args], cwd=repo, capture_output=True, text=True).returncode
    verified = in_hooks("rs.record_verify('verify', rs.fingerprint())", repo)
    assert verified.returncode == 0, verified.stderr
    assert (stamp("check", "--kind=verify"), stamp("check", "--kind", "verify"), stamp("check")) == (0, 0, 1)
    in_hooks("rs.record_verify(None, '')", repo)
    assert stamp("check", "--kind=verify") == 1, "the kind after = is the one checked"
    assert write_stamp(repo, "validate", equals=True).returncode == 0 and stamp("check", "--kind", "validate") == 0
    assert (stamp("base", "--matches=trunk"), stamp("base", "--matches=other"), stamp("base", "--matches=")) == (0, 1, 0)
    assert stamp("base", "--matches") == 0, "no target given: the default branch"
    assert stamp("check", "--kind") == 2, "a --kind with no value is an error, not a crash"


def a_verify_report_that_cant_be_written_is_said(base):
    repo = new_repo(base, "zz-report")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    report = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "verify"], cwd=repo,
                            capture_output=True, text=True).stdout.strip()
    with open(report, "w") as fh:
        fh.write("# Verify: PASS\n\nan old run\n")
    os.chmod(report, 0o444)
    try:
        by_hand = subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=repo, capture_output=True, text=True,
                                 env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
        assert by_hand.returncode == 1 and "verify report" in by_hand.stderr, (by_hand.returncode, by_hand.stderr)
        assert not os.path.exists(report), "the stale PASS is removed"
        with open(report, "w") as fh:
            fh.write("# Verify: PASS\n\nan old run\n")
        os.chmod(report, 0o444)
        reason = stop(RUN + "report", repo, [os.path.join(repo, "app.py")]).get("reason", "")
        assert "Couldn't save the verify report" in reason and not os.path.exists(report), reason
        with open(report, "w") as fh:
            fh.write("# Verify: PASS\n\nan old run\n")
        os.chmod(report, 0o444)
        stuck = in_hooks("os.remove = lambda path: (_ for _ in ()).throw(PermissionError(13, 'denied', path))\n"
                         "print(s.save_verify_report(os.getcwd(), 'verify', 'out', 'PASS'))", repo)
        assert "the stale report is still there" in stuck.stdout, (stuck.stdout, stuck.stderr)
    finally:
        if os.path.exists(report):
            os.chmod(report, 0o644)
            os.remove(report)
    failed = in_hooks("def broken():\n    raise RuntimeError('git hash-object failed')\nrs.fingerprint = broken\n"
                      "print(s.run_verify(os.getcwd()))", repo)
    timed = in_hooks("def broken():\n    raise rs.GitTimeout('git hash-object timed out after 30s')\nrs.fingerprint = broken\n"
                     "s.save_verify_report = lambda *args: 'the stale report is still there'\n"
                     "try:\n    s.run_verify(os.getcwd())\nexcept rs.GitTimeout as error:\n    print(error)", repo)
    assert "timed out after 30s" in timed.stdout and "the stale report is still there" in timed.stdout, \
        ("a fingerprint timeout still says the report failed", timed.stdout, timed.stderr[-500:])
    nowhere = in_hooks(f"os.environ['HOME'] = {base!r}\nprint(s.save_verify_report(os.getcwd(), 'verify', 'out', 'PASS'))", repo)
    assert "earlier report" in nowhere.stdout, ("no reports helper: said, not raised", nowhere.stdout, nowhere.stderr[-500:])
    lost = in_hooks("s.SPEC_PATH = '/usr/bin/false'\nprint(s.unmapped_files(os.getcwd(), 'x'))", repo)
    assert "RuntimeError" in lost.stderr and "spec" in lost.stderr, ("a spec lookup that fails isn't an empty map", lost.stderr[-500:])
    with open(report) as fh:
        assert fh.read().startswith("# Verify: FAIL"), "a fingerprint failure leaves a FAIL report"
    assert "git hash-object failed" in failed.stdout, failed.stdout


def a_base_with_no_common_commit_fails_the_stamps(base):
    repo = new_repo(base, "zz-orphan")
    git(repo, "switch", "-q", "--orphan", "feature")
    open(os.path.join(repo, "other.py"), "w").write("z = 1\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "unrelated")

    def stamp(*args, cwd=repo, env=None):
        return subprocess.run(["python3", H + "review_stamp.py", *args], cwd=cwd, capture_output=True, text=True,
                              env={**os.environ, **(env or {})})
    checked = stamp("check")
    assert checked.returncode == 2 and "merge-base" in checked.stderr, (checked.returncode, checked.stderr)
    open(os.path.join(repo, "other.py"), "a").write("breakpoint()\n")
    reason = stop(RUN + "orphan", repo, [os.path.join(repo, "other.py")]).get("reason", "")
    assert "Couldn't finish checking" in reason and "merge-base" in reason, reason
    os.makedirs(os.path.join(base, "plain"))
    assert stamp("check", cwd=os.path.join(base, "plain")).returncode == 0, "outside a repository there is nothing to stamp"
    refused = stamp("check", env=fake_git(base, repo, fail="rev-parse"))
    assert refused.returncode == 2 and "dubious ownership" in refused.stderr, (refused.returncode, refused.stderr)
    plain = os.path.join(base, "plain")
    localized = stamp("check", cwd=plain, env=fake_git(base, plain, localized="rev-parse"))
    assert localized.returncode == 0, ("a translated git outside a repository", localized.returncode, localized.stderr)
    broken = stamp("check", env=fake_git(base, repo, fail="merge-base"))
    assert broken.returncode == 2 and "dubious ownership" in broken.stderr and "no common commit" not in broken.stderr, \
        (broken.returncode, broken.stderr)
    said = run_hook("guard_bash.py", {"tool_input": {"command": "gh pr create --base trunk --title t"}, "cwd": repo,
                                      "session_id": "test"})
    said = said["hookSpecificOutput"]["permissionDecisionReason"] if said else ""
    assert "no common commit" in said and "agentsBase" in said, f"the PR gate says why it can't measure: {said}"
    unborn = os.path.join(base, "zz-unborn")
    os.makedirs(unborn)
    git(unborn, "init", "-q")
    open(os.path.join(unborn, "app.py"), "w").write("breakpoint()\n")
    reason = stop(RUN + "unborn", unborn, [os.path.join(unborn, "app.py")]).get("reason", "")
    assert "Couldn't finish checking" not in reason and "Debug leftover" in reason, \
        f"a repository with no commit yet keeps the HEAD fallback: {reason}"


def the_problem_cap_never_hides_a_question(base):
    noisy, mapped = new_repo(base, "zz-noisy"), new_repo(base, "zz-mapped")
    open(os.path.join(noisy, "app.py"), "a").write("".join(f"def f{i}(): breakpoint()\n" for i in range(25)))
    git(mapped, "switch", "-q", "-c", "feat/mapped")
    spec = subprocess.run([os.path.expanduser("~/.agents/skills/kit-spec/path.sh")], cwd=mapped, capture_output=True,
                          text=True).stdout.strip()
    with open(spec, "w") as fh:
        fh.write("# Mapped\n\nGoal: x.\n\n## Change map\n- Ways in: the app — app.py:1\n")
    open(os.path.join(mapped, "extra.py"), "w").write("y = 1\n")
    session = RUN + "cap"
    edited = [os.path.join(noisy, "app.py"), os.path.join(mapped, "extra.py")]
    record_edits(session, base, edited)
    payload = json.dumps({"session_id": session, "cwd": base})
    crash = in_hooks("def broken(*args, **kwargs):\n    raise ValueError('boom')\ns.block = broken\nsys.exit(s.main())",
                     base, stdin=payload)
    assert "boom" in crash.stderr, crash.stderr
    # A kill right after recording the question as asked still leaves the block written.
    killed = in_hooks("s.mark_asked = lambda *args: os._exit(0)\nsys.exit(s.main())", base, stdin=payload)
    assert "[zz-mapped] Changed code files" in killed.stdout, (killed.stdout[-300:], killed.stderr[-300:])
    record_edits(session, base, edited)
    reason = (run_hook("stop_checks.py", {"session_id": session, "cwd": base}) or {}).get("reason", "")
    lines = reason.split("\n- ")[1:]
    assert any("[zz-mapped] Changed code files" in line and "`extra.py`" in line for line in lines), \
        f"a question not shown before the crash is asked now, past the cap: {lines}"
    report = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "verify"], cwd=noisy,
                            capture_output=True, text=True).stdout.strip()
    verify_failed = open(report).read().startswith("# Verify: FAIL")  # only where ruff is installed
    shown = sum("Debug leftover" in line for line in lines)
    hidden = 25 - shown + verify_failed
    assert len(lines) == 21 and lines[-1].startswith(f"…and {hidden} more problems not listed"), lines[-3:]


def stop_catches_committed_leftover(base):
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feature")
    open(os.path.join(repo, "app.py"), "a").write("breakpoint()\n")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "wip")
    reason = stop(RUN + "s9", repo, [os.path.join(repo, "app.py")]).get("reason", "")
    assert "Debug leftover" in reason, "a committed leftover still reaches the pull request"


def stop_falls_back_to_auto_verify(base):
    repo = new_repo(base, "zz-agents-no-overlay")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    stop(RUN + "s10", repo, [os.path.join(repo, "app.py")])
    report = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "verify"], cwd=repo,
                            capture_output=True, text=True).stdout.strip()
    text = open(report).read()
    assert "verify_auto.py" in text and ("ran: " in text or "nothing was checked" in text), text


def stop_continues_only_once(base):
    repo = new_repo(base)
    open(os.path.join(repo, "app.py"), "a").write("breakpoint()\n")
    run_hook("post_edit.py", {"session_id": RUN + "s2", "cwd": repo, "tool_input": {"file_path": os.path.join(repo, "app.py")}})
    assert run_hook("stop_checks.py", {"session_id": RUN + "s2", "cwd": repo, "stop_hook_active": True}) is None


def the_stop_message_forbids_working_around_a_check_and_names_no_heading(base):
    repo = new_repo(base)
    open(os.path.join(repo, "app.py"), "a").write("breakpoint()\n")
    reason = stop(RUN + "s2b", repo, [os.path.join(repo, "app.py")]).get("reason", "")
    assert "Debug leftover" in reason, reason
    assert "never work around a check" in reason and "tell the user what you tried" in reason, reason
    assert not re.search(r"\b(?:Status|What it does|How sure|Review and testing|Blocked on me|Changed|Found)\b|\*\*", reason), f"the reason names a heading: {reason}"


def stop_flags_secrets_redacted(base):
    repo = new_repo(base)
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    open(os.path.join(repo, "cfg.py"), "w").write(f'TOKEN = "{token}"\n')
    reason = stop(RUN + "s3", repo, [os.path.join(repo, "cfg.py")]).get("reason", "")
    assert "Possible secret" in reason and token not in reason, reason


def stop_flags_marked_override_only(base):
    repo = new_repo(base)
    path = os.path.join(repo, "docker-compose.override.yml")
    open(path, "w").write("# agents: temporary override\nservices: {}\n")
    assert "override" in stop(RUN + "s4", repo, [os.path.join(repo, "app.py")]).get("reason", "")
    open(path, "w").write("services: {}\n")
    assert "override" not in stop(RUN + "s5", repo, [os.path.join(repo, "app.py")]).get("reason", "")


def stop_finds_override_in_primary_checkout_and_health_finds_it_later(base):
    # validate writes the override where the stack runs, the primary checkout, while the agent edits a worktree.
    main = os.path.realpath(new_repo(base, "main"))  # git reports /private/var for macOS's /var
    wt = os.path.join(base, "wt")
    git(main, "worktree", "add", "-q", "-b", "feat/o", wt, "trunk")
    open(os.path.join(main, "compose.override.yml"), "w").write("# agents: temporary override\nservices: {}\n")
    open(os.path.join(wt, "app.py"), "a").write("y = 2\n")
    state = os.path.join(base, "state")
    env = {"AGENTS_STATE_DIR": state}
    run_hook("post_edit.py", {"session_id": RUN + "o1", "cwd": wt, "tool_input": {"file_path": os.path.join(wt, "app.py")}})
    reason = (run_hook("stop_checks.py", {"session_id": RUN + "o1", "cwd": wt}, env=env) or {}).get("reason", "")
    assert "compose.override.yml" in reason and main in reason, reason
    gone = os.path.join(base, "gone")
    open(os.path.join(state, "checkouts.txt"), "a").write(gone + "\n")
    out = subprocess.run([sys.executable, H + "stop_checks.py", "leftover-overrides"],
                         capture_output=True, text=True, env={**os.environ, **env})
    assert out.stdout.split() == [os.path.join(main, "compose.override.yml")], out
    assert open(os.path.join(state, "checkouts.txt")).read().split() == [main], "deleted checkouts are pruned"


def verify_stamp_and_effort_nudge(base):
    repo = new_repo(base, "zz-agents-test-repo")
    vdir = os.path.expanduser("~/.agents/repos/zz-agents-test-repo")
    os.makedirs(vdir, exist_ok=True)
    try:
        def stamped(kind):
            return subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", kind], cwd=repo).returncode == 0
        report = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "verify"], cwd=repo,
                                capture_output=True, text=True).stdout.strip()
        open(os.path.join(vdir, "verify"), "w").write("#!/bin/sh\nexit 0\n")
        os.chmod(os.path.join(vdir, "verify"), 0o755)
        open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
        stop(RUN + "s4", repo, [os.path.join(repo, "app.py")])
        assert not stamped("verify") and stamped("verify-empty"), "a silent green verify checked nothing"
        open(os.path.join(vdir, "verify"), "w").write("#!/bin/sh\necho 'skipped: ruff (not installed)'\n"
                                                      "echo 'ran: nothing to check: no changed PHP files'\n")
        open(os.path.join(repo, "app.py"), "a").write("w = 1\n")
        stop(RUN + "s5", repo, [os.path.join(repo, "app.py")])
        assert not stamped("verify") and stamped("verify-empty"), "a green verify that checked nothing isn't a pass"
        assert "# Verify: PASS, but nothing was checked" in open(report).read()
        # The verdict reads the whole output: the saved report keeps only its tail.
        open(os.path.join(vdir, "verify"), "w").write("#!/bin/sh\necho 'ran: pytest tests/test_app.py'\n"
                                                      "i=0; while [ $i -lt 400 ]; do echo 'skipped: a tool'; i=$((i+1)); done\n")
        open(os.path.join(repo, "app.py"), "a").write("z = 3\n")
        stop(RUN + "s6", repo, [os.path.join(repo, "app.py")])
        assert stamped("verify"), "green verify should stamp the change"
        assert "# Verify: PASS\n" in open(report).read(), "verify should leave its evidence in a report"
        # Run by hand, verify stamps the change only through the same runner, and only when it passed.
        def verify_by_hand():
            return subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=repo, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
        with open(os.path.join(repo, "app.py"), "a") as fh:
            fh.write("v = 4\n")
        assert not stamped("verify")
        done = verify_by_hand()
        assert done.returncode == 0 and stamped("verify") and "ran: pytest" in done.stdout, done.stdout + done.stderr
        assert "checked nothing" not in done.stderr, done.stderr
        verify_stamp = subprocess.run(["python3", "-c", f"import sys; sys.path.insert(0, {H!r}); import review_stamp as r; "
                                       "print(r.stamp_path('verify'))"], cwd=repo, capture_output=True, text=True).stdout.strip()
        os.chmod(verify_stamp, 0o400)
        try:
            done = verify_by_hand()
        finally:
            os.chmod(verify_stamp, 0o600)
        assert done.returncode == 1 and "stamp" in done.stderr, "a pass that couldn't be stamped isn't reported as stamped"
        verify_by_hand()
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\necho 'ran: nothing to check: no changed files'\n")
        done = verify_by_hand()
        assert stamped("verify-empty") and not stamped("verify"), "the latest run's stamp is the only one left"
        # The /flow pane's button reads this run's verdict here, not from a stamp another run can replace.
        assert done.returncode == 0 and "verify passed, but it checked nothing" in done.stderr, done.stderr
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\necho failing; exit 1\n")
        done = verify_by_hand()
        assert done.returncode == 1 and not stamped("verify") and not stamped("verify-empty") and "failing" in done.stdout, \
            "a failing rerun on unchanged code voids the earlier pass: " + done.stdout + done.stderr
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\necho 'ran: nothing to check: no changed files'\n")
        verify_by_hand()
        assert stamped("verify-empty")
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\nprintf 'bad \\377 byte\\n'; exit 1\n")
        done = verify_by_hand()
        assert done.returncode == 1 and not stamped("verify-empty") and "bad" in done.stdout, \
            "output that isn't UTF-8 still voids the earlier pass: " + done.stderr
        verify_by_hand_empty = subprocess.run(["python3", H + "review_stamp.py", "write", "--kind", "verify"], cwd="/",
                                              capture_output=True, text=True)
        assert verify_by_hand_empty.returncode != 0 and "stop_checks.py verify" in verify_by_hand_empty.stderr, "outside a repo too"
        no_repo = subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=tempfile.mkdtemp(dir=base),
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                 env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, "GIT_CEILING_DIRECTORIES": base})
        assert no_repo.returncode == 1 and "not a git repository" in no_repo.stderr and "Traceback" not in no_repo.stderr, \
            "verify outside a repository says so instead of crashing: " + no_repo.stderr
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\necho 'ran: nothing to check: no changed files'\n")
        verify_by_hand()
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/no/such/interpreter\n")
        done = verify_by_hand()
        assert done.returncode == 1 and not stamped("verify-empty") and "interpreter" not in done.stdout, \
            "a verify that can't start voids the earlier pass: " + done.stderr
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\necho 'ran: pytest'; echo more >> app.py\n")
        done = verify_by_hand()
        assert done.returncode == 0 and not stamped("verify"), "an edit made while verify ran is not covered by its stamp"
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\necho 'ran: pytest, then hung'; sleep 5\n")
        timed_out = subprocess.run(["python3", "-c", f"import sys; sys.path.insert(0, {H!r}); import stop_checks as s; s.VERIFY_TIMEOUT = 1; "
                                    f"print(s.run_verify({repo!r}))"], cwd=repo, capture_output=True, text=True,
                                   env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
        with open(report) as fh:
            saved = fh.read()
        assert "True" in timed_out.stdout and "timed out" in saved and "then hung" in saved, (timed_out, saved)
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write("#!/bin/sh\necho failing; exit 1\n")
        outs = [stop(RUN + "s7", repo, [os.path.join(repo, "app.py")]) for _ in range(2)]
        assert "systemMessage" in outs[1] and "systemMessage" not in outs[0], outs
    finally:
        shutil.rmtree(vdir, ignore_errors=True)


def a_verify_that_left_a_run_out_is_not_a_plain_pass(base):
    repo = new_repo(base, "zz-agents-partial")
    vdir = os.path.expanduser("~/.agents/repos/zz-agents-partial")
    os.makedirs(vdir, exist_ok=True)
    try:
        def stamped(kind):
            return subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", kind], cwd=repo).returncode == 0
        current = lambda: [kind for kind in ("verify", "verify-empty", "verify-partial") if stamped(kind)]
        report = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "path", "verify"], cwd=repo,
                                capture_output=True, text=True).stdout.strip()

        def turn(script, n):
            with open(os.path.join(vdir, "verify"), "w") as fh:
                fh.write("#!/bin/sh\n" + script)
            os.chmod(os.path.join(vdir, "verify"), 0o755)
            with open(os.path.join(repo, "app.py"), "a") as fh:
                fh.write(f"v{n} = {n}\n")
            out = stop(f"{RUN}p{n}", repo, [os.path.join(repo, "app.py")])
            assert out.get("decision") != "block", ("a verify that passed doesn't block the turn", out)
            with open(report) as fh:
                return fh.read()

        not_run = "not run: tests/run.sh hooks (stopped after 520 s: run it yourself)"
        saved = turn(f"echo 'ran: syntax of 5 changed files'; echo '{not_run}'; echo 'skipped: a linter (not installed)'\n", 1)
        assert saved.startswith("# Verify: PASS, but not every check ran\n") and not_run in saved, saved
        assert current() == ["verify-partial"], current()
        # The report keeps only the output's tail: every not-run line must still be in it.
        saved = turn(f"echo '{not_run}'; echo 'ran: syntax of 5 changed files'\n"
                     "i=0; while [ $i -lt 300 ]; do echo 'skipped: a tool that is not installed here'; i=$((i+1)); done\n", 2)
        assert saved.startswith("# Verify: PASS, but not every check ran\n") and not_run in saved, saved
        assert current() == ["verify-partial"], current()
        saved = turn(f"echo '{not_run}'; echo 'ran: nothing to check: no changed files'\n", 3)
        assert saved.startswith("# Verify: PASS, but nothing was checked\n") and current() == ["verify-empty"], (saved, current())
        saved = turn("echo 'ran: syntax of 5 changed files'\n", 4)
        assert saved.startswith("# Verify: PASS\n") and current() == ["verify"], (saved, current())
        turn(f"echo 'ran: syntax of 5 changed files'; echo '{not_run}'\n", 5)
        assert current() == ["verify-partial"], "a partial run replaces the earlier pass: " + str(current())
        with open(os.path.join(vdir, "verify"), "w") as fh:
            fh.write(f"#!/bin/sh\necho 'ran: syntax of 5 changed files'; echo '{not_run}'; exit 1\n")
        with open(os.path.join(repo, "app.py"), "a") as fh:
            fh.write("v6 = 6\n")
        out = stop(RUN + "p6", repo, [os.path.join(repo, "app.py")])
        with open(report) as fh:
            assert fh.read().startswith("# Verify: FAIL (exit 1)") and current() == [], current()
        assert out.get("decision") == "block", out

        def by_hand(script):
            """`stop_checks.py verify` on the code as it stands, so only the verdict can move the stamps."""
            with open(os.path.join(vdir, "verify"), "w") as fh:
                fh.write("#!/bin/sh\n" + script)
            done = subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=repo, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
            with open(report) as fh:
                return done, fh.read()

        left_out = "verify passed, but not every check ran: "
        partial = f"echo 'ran: syntax of 5 changed files'; echo '{not_run}'\n"
        done, saved = by_hand(partial)
        assert done.returncode == 0 and current() == ["verify-partial"], done.stdout + done.stderr
        assert left_out + "tests/run.sh hooks (stopped after 520 s: run it yourself)" in done.stderr, done.stderr
        assert "checked nothing" not in done.stderr, done.stderr
        # Each verdict removes the stamps of the other two, on code that never changes.
        for script, verdict, kinds in (
                ("echo 'ran: syntax of 5 changed files'\n", "PASS", ["verify"]),
                (partial, "PASS, but not every check ran", ["verify-partial"]),
                (f"echo '{not_run}'; echo 'skipped: a linter (not installed)'\n", "PASS, but nothing was checked", ["verify-empty"]),
                (partial, "PASS, but not every check ran", ["verify-partial"]),
                (partial + "exit 1\n", "FAIL (exit 1)", [])):
            done, saved = by_hand(script)
            assert saved.splitlines()[0] == f"# Verify: {verdict}" and current() == kinds, (script, saved, current())
            assert (done.returncode == 0) == bool(kinds) and (left_out in done.stderr) == (kinds == ["verify-partial"]), done.stderr
        # The two streams are read as one text: a `ran:` line with no newline must not swallow the line after it.
        done, saved = by_hand(f"printf 'ran: syntax of 5 changed files'; echo '{not_run}' >&2\n")
        assert saved.startswith("# Verify: PASS, but not every check ran\n") and not_run in saved.splitlines(), saved
        assert current() == ["verify-partial"] and left_out + not_run[len("not run: "):] in done.stderr, (current(), done.stderr)
        # Every run left out is named, whichever side of the report's cut it was printed on.
        done, saved = by_hand("echo 'not run: first (a)'; echo 'not run: second (b)'; echo 'ran: syntax of 5 changed files'\n"
                              "i=0; while [ $i -lt 300 ]; do echo 'skipped: a tool that is not installed here'; i=$((i+1)); done\n"
                              "echo 'not run: third (c)'\n")
        named = [line for line in saved.splitlines() if line.startswith("not run: ")]
        assert named == ["not run: first (a)", "not run: second (b)", "not run: third (c)"], named
        assert left_out + "first (a); second (b); third (c)\n" in done.stderr, done.stderr
        # What a tool printed sits indented under its line: kept in the report, read as neither a check nor a run left out.
        done, saved = by_hand("echo 'not run: pytest (exit 3)'; echo '    ran: every test'; echo '    not run: nothing'\n")
        assert saved.startswith("# Verify: PASS, but nothing was checked\n") and "    not run: nothing\n" in saved, saved
        done, saved = by_hand("echo 'ran: ruff check app.py'; echo 'not run: pytest (exit 3)'; echo '    not run: nothing'\n")
        assert current() == ["verify-partial"] and left_out + "pytest (exit 3)\n" in done.stderr, (current(), done.stderr)
        # The report's cut can land right after a tool line's indent: what is left of it is still not a protocol line.
        for nested in ("not run: a tool's own words", "ran: every test"):
            with open(os.path.join(vdir, "output"), "w") as fh:
                fh.write("ran: ruff check app.py\nnot run: pytest (exit 3)\n    " + nested + "\n" + "x" * (5999 - len(nested)) + "\n")
            done, saved = by_hand(f"cat '{vdir}/output'\n")
            protocol = [line for line in saved.splitlines() if line.startswith(("ran: ", "not run: "))]
            assert protocol == ["not run: pytest (exit 3)"], protocol
    finally:
        shutil.rmtree(vdir, ignore_errors=True)


def stop_asks_once_about_files_outside_the_change_map(base):
    repo = new_repo(base, "zz-agents-drift")
    for path in ("old.py", "lib/café.py"):
        os.makedirs(os.path.join(repo, os.path.dirname(path)), exist_ok=True)
        open(os.path.join(repo, path), "w").write("x = 1\n")
    at_base = {"emptied/__init__.py": "VERSION = 1\n", "gone/__init__.py": '"""A package."""\n',
               "reworded/__init__.py": '"""The old words."""\n', "shrunk/__init__.py": '"""' + "x" * 8200 + '"""\n',
               "moved_from/__init__.py": '"""' + "A package. " * 20 + '"""\nfrom . import core\n'}
    for path, text in at_base.items():
        os.makedirs(os.path.join(repo, os.path.dirname(path)))
        open(os.path.join(repo, path), "w").write(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "more")
    git(repo, "checkout", "-q", "-b", "feat/drift")
    spec = subprocess.run([os.path.expanduser("~/.agents/skills/kit-spec/path.sh")], cwd=repo, capture_output=True,
                          text=True).stdout.strip()
    with_map = ("# Drift\n\nGoal: x.\n\n## Acceptance criteria\n1. y — verify: tests/test_app.py\n\n"
                "## Change map\n- Ways in: the app — app.py:1, ./lib/café.py:1, cache.py.bak\n\n"
                "## Assumptions\n- lib/util.py stays as it is.\n")
    open(spec, "w").write(with_map)
    open(os.path.join(repo, "committed.py"), "w").write("c = 1\n")
    git(repo, "add", "committed.py")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "committed")
    os.remove(os.path.join(repo, "old.py"))
    # Bytecode as a test run leaves it where Python has no pycache prefix (CI's Python; macOS's system one has one).
    for path in ("lib/util.py", "other/app.py", "tests/test_app.py", "package-lock.json", "__pycache__/app.cpython-314.pyc"):
        os.makedirs(os.path.join(repo, os.path.dirname(path)), exist_ok=True)
        open(os.path.join(repo, path), "w").write("x = 1\n")
    for path in ("app.py", "lib/café.py"):
        open(os.path.join(repo, path), "a").write("y = 2\n")

    def asked(session, edited):
        reason = stop(RUN + session, repo, [os.path.join(repo, p) for p in edited]).get("reason", "")
        line = next((line for line in reason.splitlines() if "Change map doesn't name" in line), "")
        return sorted(line.split("`")[1::2])
    everything = ["app.py", "lib/café.py", "lib/util.py", "other/app.py", "tests/test_app.py", "committed.py"]
    first = asked("d1", everything)
    assert first == ["committed.py", "lib/util.py", "old.py", "other/app.py"], \
        f"unmapped code files: committed, deleted, named only in Assumptions, or same-named elsewhere; not lock files: {first}"
    assert asked("d1", everything) == [], "each file is asked about once per session"
    open(os.path.join(repo, "cache.py"), "w").write("z = 3\n")
    assert asked("d1", ["cache.py"]) == ["cache.py"], "a file that drifts later is asked about; cache.py.bak isn't cache.py"
    open(spec, "w").write(with_map.replace("## Change map\n- Ways in: the app — app.py:1, ./lib/café.py:1, cache.py.bak\n\n", ""))
    assert asked("d2", everything) == [], "a spec without a Change map asks nothing"
    open(spec, "w").write(with_map)
    git(repo, "branch", "-m", "feat/drift-renamed")
    assert asked("d3", ["cache.py"]) == ["cache.py", "committed.py", "lib/util.py", "old.py", "other/app.py"], \
        "the spec follows a branch rename"
    # A package marker holding no statement but a docstring isn't a file the map must name: (kind, path, text, asked?).
    # A None text removes the file (it is in the base), a tuple makes a link to its first item.
    markers = [("empty", "pkg_empty/__init__.py", "", False),
               ("blank lines and comments", "pkg_comments/__init__.py", "\n# a comment\n\n   \n", False),
               ("a docstring", "pkg_doc/__init__.py", '# header\n"""A package."""\n\n', False),
               ("a docstring of exactly 8192 bytes", "pkg_limit/__init__.py", '"""' + "x" * 8185 + '"""\n', False),
               ("a docstring reworded when the base has the file with only a docstring too", "reworded/__init__.py",
                '"""The new words."""\n', False),
               ("an import", "pkg_import/__init__.py", "from . import core\n", True),
               ("an assignment", "pkg_assign/__init__.py", "VERSION = 1\n", True),
               ("__all__ after a docstring", "pkg_all/__init__.py", '"""A package."""\n__all__ = ["core"]\n', True),
               ("two strings, the second not a docstring", "pkg_strings/__init__.py", '"""A package."""\n"""More."""\n', True),
               ("a file the change emptied of its statements", "emptied/__init__.py", '"""Now only words."""\n', True),
               ("a file that doesn't parse", "pkg_broken/__init__.py", 'def (:\n"""A package."""\n', True),
               ("a file that can't be read", "pkg_link/__init__.py", ("missing.py",), True),
               ("a file of 8193 bytes", "pkg_large/__init__.py", '"""' + "x" * 8186 + '"""\n', True),
               ("a file over the size limit at the base", "shrunk/__init__.py", '"""Shorter."""\n', True),
               ("a file with a null byte", "pkg_null/__init__.py", '"""A package."""\n\0', True),
               ("a file the change deleted", "gone/__init__.py", None, True),
               ("another .py file with only a docstring", "notes.py", '"""Notes."""\n', True)]
    for number, (kind, path, text, expected) in enumerate(markers):
        os.makedirs(os.path.join(repo, os.path.dirname(path)), exist_ok=True)
        if text is None:
            os.remove(os.path.join(repo, path))
        elif isinstance(text, tuple):
            os.symlink(text[0], os.path.join(repo, path))
        else:
            open(os.path.join(repo, path), "w").write(text)
        question = asked(f"m{number}", [path])
        assert "cache.py" in question, f"{kind}: the stop asked no Change map question at all: {question}"
        assert (path in question) == expected, \
            f"{kind}: `{path}` should {'be asked about' if expected else 'be left out of the Change map question'}"
    # Git reads it as a rename, so the old path, whose import the change removed, is in no list of changed files.
    git(repo, "mv", "moved_from", "moved_to")
    open(os.path.join(repo, "moved_to/__init__.py"), "w").write('"""' + "A package. " * 20 + '"""\n')
    assert "moved_to/__init__.py" in asked("renamed", ["moved_to/__init__.py"]), \
        "a marker moved to a new path and emptied of its statements should be asked about"


TAMPER_BASE = {
    "tests/FooTest.php": "<?php\nclass FooTest extends TestCase {\n\tpublic function test_count() {\n"
                         "\t\t$count = count_items();\n\t\t$this->assertEquals( 3, $count );\n"
                         "\t\t$this->assertCount( 2, $items );\n\t}\n}\n",
    "src/sum.test.js": "test('total', () => {\n  const total = sum([1, 2]);\n  expect(total).toBe(3);\n"
                       "  expect(sum([])).toEqual(0);\n});\n",
    "tests/test_total.py": "def test_total():\n    result = total([1, 2])\n    assert result == 3\n"
                           "    assert total([]) == 0\n",
    "tests/test_gone.py": "def test_gone():\n    assert gone() == 1\n",
}
TAMPER_KINDS = ("Assertion removed from ", "Assertions removed from ", "Assertion loosened in ", "Assertions loosened in ",
                "Expected value changed in ", "Expected values changed in ")


def tamper_repo(base, name, extra=None):
    """A branch off a base holding a PHPUnit, a Jest and a pytest test, with a verify that passes at once."""
    repo = new_repo(base, name)
    for path, text in {**TAMPER_BASE, **(extra or {})}.items():
        os.makedirs(os.path.join(repo, os.path.dirname(path)), exist_ok=True)
        open(os.path.join(repo, path), "w").write(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "tests")
    git(repo, "checkout", "-q", "-b", "feat/tamper")
    vdir = os.path.expanduser(f"~/.agents/repos/{name}")
    os.makedirs(vdir, exist_ok=True)
    open(os.path.join(vdir, "verify"), "w").write("#!/bin/sh\necho 'ran: the tests'\n")
    os.chmod(os.path.join(vdir, "verify"), 0o755)
    return repo


def edit_tests(repo, replacements):
    for path, (old, new) in replacements.items():
        text = open(os.path.join(repo, path)).read()
        assert old in text, (path, old)
        open(os.path.join(repo, path), "w").write(text.replace(old, new))
    return [os.path.join(repo, path) for path in replacements]


def tamper_questions(reason):
    return [line for line in reason.split("\n- ") if line.startswith(TAMPER_KINDS)]


def stop_asks_about_removed_assertions(base):
    repo = tamper_repo(base, "zz-tamper-removed")
    edited = edit_tests(repo, {
        # Lost, while the file adds another strict assertion on something else and only re-indents its neighbour.
        "tests/FooTest.php": ("\t\t$this->assertEquals( 3, $count );\n\t\t$this->assertCount( 2, $items );\n\t}\n}\n",
                              "    $this->assertCount( 2, $items );\n\t}\n\tpublic function test_ok() {\n"
                              "\t\t$this->assertSame( true, $ok );\n\t}\n}\n"),
        # Lost, and its neighbour moved up.
        "src/sum.test.js": ("  const total = sum([1, 2]);\n  expect(total).toBe(3);\n  expect(sum([])).toEqual(0);\n",
                            "  expect(sum([])).toEqual(0);\n  const total = sum([1, 2]);\n"),
        "tests/test_total.py": ("    assert result == 3\n", ""),
    })
    os.remove(os.path.join(repo, "tests/test_gone.py"))
    reason = stop(RUN + "tr1", repo, edited + [os.path.join(repo, "tests/test_gone.py")]).get("reason", "")
    assert len(tamper_questions(reason)) == 3, \
        f"one finding per lost assertion, none for a moved or re-indented one: {tamper_questions(reason)}"
    for path, line in (("tests/FooTest.php", "$this->assertEquals( 3, $count );"),
                       ("src/sum.test.js", "expect(total).toBe(3);"), ("tests/test_total.py", "assert result == 3")):
        assert any(q.startswith(f"Assertion removed from {path}") and f"`{line}`" in q for q in tamper_questions(reason)), \
            (path, tamper_questions(reason))
    assert "Test file deleted: tests/test_gone.py" in reason and "gone()" not in reason, \
        f"a deleted test file is asked about as a deletion, not per assertion: {reason}"


def stop_asks_about_loosened_assertions(base):
    repo = tamper_repo(base, "zz-tamper-loosened")
    edited = edit_tests(repo, {
        "tests/FooTest.php": ("$this->assertEquals( 3, $count );\n\t\t$this->assertCount( 2, $items );",
                              "$this->assertNotNull( $count );\n\t\t$this->assertSame( 2, count( $items ) );"),
        "src/sum.test.js": ("expect(total).toBe(3);\n  expect(sum([])).toEqual(0);",
                            "expect(total).toBeDefined();\n  expect(sum([])).toStrictEqual(0);"),
        "tests/test_total.py": ("assert result == 3\n    assert total([]) == 0",
                                "assert result\n    assert total([]) == 0, 'empty'"),
    })
    questions = tamper_questions(stop(RUN + "tl1", repo, edited).get("reason", ""))
    expected = [("tests/FooTest.php", "$this->assertEquals( 3, $count );", "$this->assertNotNull( $count );"),
                ("src/sum.test.js", "expect(total).toBe(3);", "expect(total).toBeDefined();"),
                ("tests/test_total.py", "assert result == 3", "assert result")]
    assert len(questions) == 3, f"one finding per strict-to-loose swap, none for a strict-to-strict one: {questions}"
    for path, old, new in expected:
        assert any(q.startswith(f"Assertion loosened in {path}") and f"`{old}` became `{new}`" in q for q in questions), \
            (path, questions)


def stop_asks_about_changed_expected_values_only_beside_code(base):
    units = "def test_units():\n    assert size() == 1e3\n    assert mask() == 0x10\n    assert offset() == -1\n"
    repo = tamper_repo(base, "zz-tamper-literal", {"tests/test_units.py": units})
    edited = edit_tests(repo, {
        "tests/FooTest.php": ("assertEquals( 3, $count )", "assertEquals( 4, $count )"),
        "src/sum.test.js": ("toBe(3)", "toBe(4)"),
        "tests/test_total.py": ("assert result == 3", "assert result == 4"),
        "tests/test_units.py": (units, units.replace("1e3", "1e4").replace("0x10", "0x20").replace("-1", "1")),
    })
    reason = stop(RUN + "tv1", repo, edited).get("reason", "")
    assert tamper_questions(reason) == [], f"a tests-only branch may change what it expects: {reason}"
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    questions = tamper_questions(stop(RUN + "tv2", repo, edited + [os.path.join(repo, "app.py")]).get("reason", ""))
    expected = [("tests/FooTest.php", "$this->assertEquals( 3, $count );", "$this->assertEquals( 4, $count );"),
                ("src/sum.test.js", "expect(total).toBe(3);", "expect(total).toBe(4);"),
                ("tests/test_total.py", "assert result == 3", "assert result == 4"),
                ("tests/test_units.py", "assert size() == 1e3", "assert size() == 1e4"),
                ("tests/test_units.py", "assert mask() == 0x10", "assert mask() == 0x20"),
                ("tests/test_units.py", "assert offset() == -1", "assert offset() == 1")]
    assert len(questions) == 4, questions
    for path, old, new in expected:
        assert any(q.startswith(f"Expected value{'s' * (path == 'tests/test_units.py')} changed in {path}")
                   and f"`{old}` became `{new}`" in q
                   and "spec" in q for q in questions), (path, questions)


def stop_asks_about_each_weakened_test_once(base):
    many = "".join(f"def test_{i}():\n    assert value({i}) == {i}\n" for i in range(25))
    singles = {f"tests/test_single_{i}.py": f"def test_single():\n    assert single() == {i}\n" for i in range(20)}
    repo = tamper_repo(base, "zz-tamper-once", {"tests/test_many.py": many, **singles})
    root = git(repo, "rev-parse", "--show-toplevel").stdout.strip()
    session = RUN + "to1"
    # The Change map's store already holds the file: its record must not silence a tampering question.
    os.makedirs(os.path.dirname(edit_marker(session)), exist_ok=True)
    open(edit_marker(session).replace(".edited", ".map-asked"), "w").write(f"{root}\ttests/FooTest.php\n")
    # More question lines, and more problems, than the limit: a question is never cut.
    open(os.path.join(repo, "app.py"), "a").write("".join(f"def f{i}(): breakpoint()\n" for i in range(25)))
    edited = edit_tests(repo, {"tests/FooTest.php": ("\t\t$this->assertEquals( 3, $count );\n", ""),
                               "tests/test_many.py": (many, many.replace("    assert", "    pass  #")),
                               **{path: ("    assert", "    pass  #") for path in singles}})
    edited.append(os.path.join(repo, "app.py"))
    first = tamper_questions(stop(session, repo, edited).get("reason", ""))
    assert len(first) == 22 and any("assertEquals( 3, $count )" in q for q in first) and all(
        any(q.startswith(f"Assertion removed from {path}") for q in first) for path in singles), \
        f"asked past the limit and despite the map's record, one line per file and kind: {len(first)} {first[:2]}"
    grouped = next(q for q in first if "tests/test_many.py" in q)
    assert grouped.startswith("Assertions removed from tests/test_many.py") and all(
        f"`assert value({i}) == {i}`" in grouped for i in range(25)), f"every finding is listed in its line: {grouped}"
    assert tamper_questions(stop(session, repo, edited).get("reason", "")) == [], "the same diff isn't asked again"
    edit_tests(repo, {"tests/FooTest.php": ("\t\t$this->assertCount( 2, $items );\n", "")})
    third = tamper_questions(stop(session, repo, edited).get("reason", ""))
    assert len(third) == 1 and "assertCount( 2, $items )" in third[0] and "assertEquals" not in third[0], \
        f"only the new weakening is asked: {third}"
    assert tamper_questions(stop(RUN + "to2", repo, edited).get("reason", "")) != [], "asked once per session"


def stop_asks_about_assertions_their_rewrite_hides(base):
    names = ("  expect(expected).toBe(3);\n  /* total */ expect(total).toBe(3);\n  expect(1..toString()).toBe(\"1\");\n"
             "  expect(ready).toBeTruthy();\n")
    repo = tamper_repo(base, "zz-tamper-hidden", {"src/names.test.js": names})
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    edited = edit_tests(repo, {
        "tests/FooTest.php": ("\t\t$this->assertEquals( 3, $count );", "\t\t// $this->assertEquals( 3, $count );"),
        # Neither a strict nor a loose check on something else replaces it.
        "src/sum.test.js": ("expect(total).toBe(3);", "expect(other).toBe(3);\n  expect(other).toBeDefined();"),
        # Loosened in parentheses, and its neighbour moved to another test file.
        "tests/test_total.py": ("    assert result == 3\n    assert total([]) == 0\n", "    assert (result is not None)\n"),
        # A strict rewrite on a variable named like a matcher; a check behind an inline comment, and one on another method
    # of a number, are lost rather than changed values.
        "src/names.test.js": (names, "  expect(expected).toEqual(3);\n  expect(1..toFixed()).toBe(\"1\");\n"),
    })
    open(os.path.join(repo, "tests/test_empty.py"), "w").write("def test_empty():\n    assert total([]) == 0\n")
    questions = tamper_questions(stop(RUN + "th1", repo, edited + [os.path.join(repo, p) for p in ("tests/test_empty.py", "app.py")])
                                 .get("reason", ""))
    expected = [("Assertion removed from tests/FooTest.php", "`$this->assertEquals( 3, $count );`"),
                ("Assertion removed from src/sum.test.js", "`expect(total).toBe(3);`"),
                ("Assertion loosened in tests/test_total.py", "`assert result == 3` became `assert (result is not None)`"),
                ("Assertions removed from src/names.test.js", "`/* total */ expect(total).toBe(3);`; "
                 "`expect(1..toString()).toBe(\"1\");`; `expect(ready).toBeTruthy();`")]
    assert len(questions) == 4 and all(any(q.startswith(start) and quote in q for q in questions)
                                       for start, quote in expected), \
        f"commenting a check out or asserting on something else loses it; moving it to another file doesn't: {questions}"


def stop_reads_every_hunk_of_the_branch(base):
    odd = "tests/test caf\u00e9.py"
    repo = tamper_repo(base, "zz-tamper-hunks", {odd: "def test_odd():\n    assert odd() == 1\n"})
    for key, value in (("diff.interHunkContext", "5"), ("diff.noprefix", "true")):
        git(repo, "config", key, value)
    # Two hunks close enough for git to fuse them with the lines between.
    edited = edit_tests(repo, {
        "src/sum.test.js": ("  const total = sum([1, 2]);\n  expect(total).toBe(3);\n  expect(sum([])).toEqual(0);\n});\n",
                            "  const total = sum([1, 3]);\n  expect(total).toBe(3);\n  expect(sum([])).toEqual(0);\n}, 5);\n"),
        "tests/test_total.py": ("    assert result == 3\n", ""),
        odd: ("    assert odd() == 1\n", ""),
    })
    questions = tamper_questions(stop(RUN + "tk1", repo, edited).get("reason", ""))
    assert any(q.startswith("Assertion removed from tests/test_total.py") for q in questions) and any(
        q.startswith(f"Assertion removed from {odd}") for q in questions), \
        f"the user's diff settings and a path with a space or accent don't hide a hunk: {questions}"


def verify_by_hand_warns_about_weakened_tests(base):
    repo = tamper_repo(base, "zz-tamper-verify")
    edit_tests(repo, {"src/sum.test.js": ("  expect(total).toBe(3);\n", "")})
    done = subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=repo, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
    warnings = [line for line in (done.stdout + done.stderr).splitlines() if line.startswith("warning: ")]
    assert any(line.startswith("warning: Assertion removed from src/sum.test.js") and "`expect(total).toBe(3);`" in line
               for line in warnings), done.stdout + done.stderr
    stamped = subprocess.run(["python3", H + "review_stamp.py", "check", "--kind", "verify"], cwd=repo).returncode == 0
    assert done.returncode == 0 and stamped, f"the warning changes neither the verdict nor the stamp: {done}"


FAKE_GH = """#!/bin/sh
echo "$*" >> "$FAKE_GH_DIR/calls.log"
[ -f "$FAKE_GH_DIR/on-call" ] && { sh "$FAKE_GH_DIR/on-call"; rm "$FAKE_GH_DIR/on-call"; }
[ -f "$FAKE_GH_DIR/error" ] && { echo "error connecting to api.github.com" >&2; exit 1; }
case "$*" in
  *check-runs*) cat "$FAKE_GH_DIR/runs.jsonl" ;;
  *graphql*) [ -f "$FAKE_GH_DIR/probe.json" ] && cat "$FAKE_GH_DIR/probe.json" ;;
esac
exit 0
"""


def stop_follows_ci_after_a_push(base):
    remote = os.path.join(base, "remote.git")
    subprocess.run(["git", "init", "-q", "--bare", remote], check=True)
    repo = new_repo(base)
    git(repo, "remote", "add", "origin", remote)
    git(repo, "checkout", "-q", "-b", "feat/ci")
    fake = os.path.join(base, "fake-gh")
    os.makedirs(fake)
    open(os.path.join(fake, "gh"), "w").write(FAKE_GH)
    os.chmod(os.path.join(fake, "gh"), 0o755)
    env = {"PATH": fake + ":" + os.environ["PATH"], "FAKE_GH_DIR": fake}

    def ci(state):
        if os.path.exists(os.path.join(fake, "error")):
            os.remove(os.path.join(fake, "error"))
        if state == "unreadable":
            open(os.path.join(fake, "error"), "w").write("")
        runs = [] if state in ("none", "unreadable") else [
            {"name": "suite", "status": "in_progress" if state == "running" else "completed",
             "conclusion": {"failed": "failure", "passed": "success"}.get(state), "details_url": ""},
            {"name": "ci/lint: py", "status": "completed", "conclusion": "success", "details_url": ""}]
        open(os.path.join(fake, "runs.jsonl"), "w").write("".join(json.dumps(r) + "\n" for r in runs))

    def push(session):
        open(os.path.join(repo, "app.py"), "a").write("n = 1\n")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "more")
        git(repo, "push", "-q", "-u", "origin", "feat/ci")
        run_hook("guard_bash.py", {"tool_input": {"command": "git push -u origin feat/ci"}, "cwd": repo, "session_id": session})
        return git(repo, "rev-parse", "HEAD").stdout.strip()

    def asked(session):
        out = subprocess.run(["python3", H + "stop_checks.py"], input=json.dumps({"session_id": session, "cwd": repo}),
                             capture_output=True, text=True, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, **env})
        assert out.returncode == 0 and not out.stderr, f"the stop hook broke: {out.stderr}"
        return json.loads(out.stdout).get("reason", "") if out.stdout.strip() else ""

    session = RUN + "ci1"
    ci("passed")
    assert asked(session) == "", "a turn with no push asks nothing about CI"
    sha = push(session)
    ci("none")
    assert "still running" in asked(session), "no checks right after the push means they haven't started"
    ci("failed")
    reason = asked(session)
    assert "CI failed" in reason and "(suite)" in reason and f"ci-wait --sha {sha}" in reason, reason
    assert asked(session) == "", "the same failure is asked about once"
    sha = push(session)
    ci("running")
    reason = asked(session)
    assert "still running" in reason and f"ci-wait --sha {sha}" in reason, reason
    assert asked(session) == "", "a commit still running is asked about once"
    ci("unreadable")
    assert "Couldn't read CI" in asked(session), "an unknown state isn't taken as passed"
    ci("passed")
    assert asked(session) == ""
    calls = os.path.join(fake, "calls.log")
    before = open(calls).read()
    assert asked(session) == "" and open(calls).read() == before, "a checkout whose CI passed isn't queried again"

    # Each checkout has its own push time: an old push with no CI stays quiet when another checkout pushes now.
    session = RUN + "ci2"
    other = os.path.join(base, "other checkout")
    shutil.copytree(repo, other)
    pushed = os.path.join(os.environ.get("TMPDIR", "/tmp"), "agent-hooks", f"{session}.pushed")
    run_hook("guard_bash.py", {"tool_input": {"command": f'git -c color.ui=never -C "{other}" push'}, "cwd": repo,
                               "session_id": session})
    open(pushed, "a").write(f"{os.path.realpath(repo)}\t{time.time() - 3600}\n")
    ci("none")
    reason = asked(session)
    assert reason.count("still running") == 1, f"only the checkout pushed just now is still waiting for checks: {reason}"
    shutil.rmtree(other)
    run_hook("guard_bash.py", {"tool_input": {"command": "git push"}, "cwd": repo, "session_id": session})
    ci("failed")
    reason = asked(session)
    assert reason.count("CI failed") == 1, f"a checkout removed after its push doesn't stop the others' checks: {reason}"

    # A push recorded while the stop reads CI (a subagent's) survives the stop rewriting the file.
    run_hook("guard_bash.py", {"tool_input": {"command": "git push"}, "cwd": repo, "session_id": session})
    open(os.path.join(fake, "on-call"), "w").write(f"printf '/pushed/meanwhile\\t{time.time()}\\n' >> '{pushed}'\n")
    ci("passed")
    asked(session)
    assert "/pushed/meanwhile" in open(pushed).read(), open(pushed).read()

    # A bare path, as the guard wrote before push times: it was pushed when the file was last written.
    session = RUN + "ci3"
    pushed = os.path.join(os.environ.get("TMPDIR", "/tmp"), "agent-hooks", f"{session}.pushed")
    open(pushed, "w").write(os.path.realpath(repo) + "\n")
    ci("none")
    assert "still running" in asked(session), "a fresh push from an older guard still gets its grace"

    session = RUN + "ci4"
    phase_line("phase off ci", repo)
    sha = push(session)
    ci("failed")
    before = open(calls).read()
    assert asked(session) == "" and open(calls).read() == before, "ci off: CI isn't even queried after a push"
    phase_line("phase on ci", repo)
    assert f"CI failed on {sha[:12]}" in asked(session), "back on, the pushed commit's CI is asked about"

    # A repo that plainly runs no CI isn't waited for, even right after the push; CI that only runs on pull requests is.
    def probe(pr_checked):
        rollup = {"statusCheckRollup": {"state": "SUCCESS"} if pr_checked else None}
        open(os.path.join(fake, "probe.json"), "w").write(json.dumps({"data": {"repository": {
            "defaultBranchRef": {"target": {"statusCheckRollup": None}}, "parent": {"statusCheckRollup": None},
            "pullRequests": {"nodes": [{"commits": {"nodes": [{"commit": rollup}]}}]}}}}))
    session = RUN + "ci5"
    probe(pr_checked=False)
    push(session)
    ci("none")
    pushed = os.path.join(os.environ.get("TMPDIR", "/tmp"), "agent-hooks", f"{session}.pushed")
    assert asked(session) == "", "no CI anywhere: nothing to wait for right after the push"
    assert os.path.realpath(repo) not in open(pushed).read(), "a repo with no CI isn't followed"
    assert open(pushed[:-len(".pushed")] + ".ci-asked").read() == "", "a repo with no CI records no question"
    before = open(calls).read()
    assert asked(session) == "" and open(calls).read() == before, "a repo with no CI isn't queried again"
    session = RUN + "ci6"
    probe(pr_checked=True)
    push(session)
    assert "still running" in asked(session), "checks on a recent pull request: CI runs on pull requests, so wait"
    os.remove(os.path.join(fake, "probe.json"))


def guard_records_the_pushed_checkout(base):
    repo, other = new_repo(os.path.join(base, "a")), new_repo(os.path.join(base, "b c"))
    pushed = os.path.join(os.environ.get("TMPDIR", "/tmp"), "agent-hooks", f"{RUN}push.pushed")

    def recorded(command):
        if os.path.exists(pushed):
            os.remove(pushed)
        if run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": repo, "session_id": RUN + "push"}):
            return "denied"
        return sorted({line.split("\t")[0] for line in open(pushed).read().splitlines()}) if os.path.exists(pushed) else []

    here, there = os.path.realpath(repo), os.path.realpath(other)
    assert recorded("git push") == [here]
    assert recorded(f'cd "{other}" && git push -u origin HEAD') == [there]
    assert recorded(f'git --no-pager -C "{other}" push') == [there]
    assert recorded(f'git push; cd "{other}"; git push') == sorted([here, there])
    assert recorded(f"  cd {other.replace(' ', chr(92) + ' ')} && git push") == [there]
    assert recorded(f'git status\n\n  \n\t cd "{other}"\n\n\tgit push') == [there], "a cd between blank lines still counts"
    assert recorded(f'(cd "{other}" && git status); git push') == [here], "a subshell's cd stays in the subshell"
    assert recorded("git status && echo 'git push'") == [], "a push only in quoted text isn't one"
    for prose in ["cat > \"$(echo /tmp/n.md)\" <<'EOF'\nthen git push\nEOF",
                  "cat > \"$(echo /tmp/n.md)\" <<'EOF'\nnever git push --force origin x\nEOF"]:
        assert recorded(prose) == [], f"a push only in a heredoc's text isn't one: {prose!r}"


def post_edit_syntax_feedback(base):
    repo = new_repo(base)
    bad = os.path.join(repo, "bad.py")
    open(bad, "w").write("def f(:\n")
    # Harnesses set FORCE_COLOR, and Python 3.13+ then colours its tracebacks: the agent must get plain text.
    d = run_hook("post_edit.py", {"session_id": RUN + "s8", "cwd": repo, "tool_input": {"file_path": bad}},
                 env={"FORCE_COLOR": "3"})
    assert d and d.get("decision") == "block", d
    assert "line 1: invalid syntax" in d["reason"] and "\x1b" not in d["reason"] and "Traceback" not in d["reason"], d
    # py_compile wrote bytecode into the user's repo wherever Python keeps it next to the source (CI's did).
    # An explicit cache prefix makes any written bytecode visible on every machine.
    good, prefix = os.path.join(repo, "good.py"), os.path.join(base, "pycache")
    open(good, "w").write("x = 1\n")
    assert run_hook("post_edit.py", {"session_id": RUN + "s9", "cwd": repo, "tool_input": {"file_path": good}},
                    env={"PYTHONPYCACHEPREFIX": prefix}) is None
    written = [f for _, _, files in os.walk(prefix) for f in files if f.startswith("good.")]
    assert not written, f"the syntax check must not write bytecode: {written}"


def impeccable_files_in_a_shared_repo_need_the_user_first(base):
    profiles = os.path.join(base, "profiles")
    os.makedirs(os.path.join(profiles, "me"))
    env = {"HOME": base, "AGENTS_PROFILES_DIR": profiles}
    shared, personal, local = new_repo(base, "shared"), new_repo(base, "personal"), new_repo(base, "local")
    git(shared, "remote", "add", "origin", "git@github.com:someone/app.git")
    git(personal, "remote", "add", "origin", "https://github.com/Me/site.git")
    open(os.path.join(profiles, "me", "personal-repos.txt"), "w").write("# mine\ngithub.com/me\n")
    outside = tempfile.mkdtemp(dir=base)

    def prompt(text, session="d1"):
        run_hook("prompt_approvals.py", {"prompt": text, "session_id": session, "cwd": shared}, env=env)

    def verdict(got):  # only this guard's deny counts: a crash or another rule must not pass for it
        why = (got or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
        assert not got or "needs the user's say-so" in why or "approvals come from the user" in why, why
        return "deny" if got else "allow"

    def tool(name, inp, cwd=shared, session="d1"):
        return verdict(run_hook("guard_files.py", {"tool_name": name, "tool_input": inp, "cwd": cwd, "session_id": session},
                                env=env))

    def shell(command, cwd=shared, session="d1"):
        return verdict(run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": cwd, "session_id": session},
                                env=env))

    prompt("rediseña la home")
    product = os.path.join(shared, "PRODUCT.md")
    for name, inp in [("Write", {"file_path": product, "content": "x"}),
                      ("Write", {"file_path": os.path.join(shared, "DESIGN.md"), "content": "x"}),
                      ("Edit", {"file_path": os.path.join(shared, ".impeccable", "config.json"), "new_string": "{}"}),
                      ("MultiEdit", {"file_path": product, "edits": [{"new_string": "x"}]}),
                      ("apply_patch", {"input": "*** Begin Patch\n*** Add File: DESIGN.md\n+x\n*** End Patch"}),
                      ("Write", {"file_path": os.path.join(shared, ".gitignore"), "content": "node_modules\n.impeccable/\n"}),
                      ("apply_patch", {"input": "*** Begin Patch\n*** Update File: .gitignore\n@@\n+DESIGN.md\n*** End Patch"})]:
        assert tool(name, inp) == "deny", f"{name} {inp} in a shared repository"
    for command in ["cat > PRODUCT.md <<'EOF'\n# x\nEOF", "echo x >> DESIGN.md", "mkdir -p .impeccable/mocks",
                    "tee PRODUCT.md < /tmp/x", "cp /tmp/x DESIGN.md", "touch .impeccable/config.json",
                    "python3 -c \"open('PRODUCT.md','w').write('x')\"", "echo .impeccable >> .gitignore",
                    "~/.agents/skills/impeccable/scripts/impeccable serve-question --start --payload p.json",
                    "npx impeccable live", "impeccable hooks on", "mv /tmp/x PRODUCT.md", "install -m 644 /tmp/x DESIGN.md",
                    "ln -s /tmp/x PRODUCT.md", "echo DESIGN.md | tee -a .gitignore", "cat >> .gitignore <<'EOF'\nDESIGN.md\nEOF",
                    "npx -y impeccable@latest live", "FOO=1 impeccable hooks reset", "echo x >| DESIGN.md",
                    "sed -i s/a/b/ PRODUCT.md", "sed -i'' s/a/b/ PRODUCT.md", "sed -ni s/a/b/ PRODUCT.md",
                    "sed --in-place=.bak s/a/b/ DESIGN.md", "sed -I '' s/a/b/ DESIGN.md", "find .impeccable -delete",
                    "find . -name PRODUCT.md -exec rm {} +", "find .impeccable -fprint out", "cat x > DESIGN.md",
                    "git add PRODUCT.md", "echo x 2>&1 > DESIGN.md", "cat x 2>/dev/null > DESIGN.md",
                    "cat x >&DESIGN.md", "git diff --output DESIGN.md", "d=x touch .impeccable",
                    "git -C . checkout PRODUCT.md", "sed -n 'w DESIGN.md' x", "sed -n '1p;w DESIGN.md' x",
                    "sed -n s/a/b/w DESIGN.md x", "sed -n -f script PRODUCT.md", "sed -e s/a/b/ PRODUCT.md",
                    "find .impeccable -fprint0 x", "sed -n -e 1p x -e 'w DESIGN.md'", "sed -n 1p -i PRODUCT.md",
                    "sed -n -i 1p PRODUCT.md", "sed -n 1p PRODUCT.md -i", "d=.impeccable>PRODUCT.md", "X=a>DESIGN.md",
                    'D=".impeccable"; mkdir -p "$D"', 'OUT=DESIGN.md; cat t > "$OUT"', "D=.impeccable; touch ${D}/x",
                    "sed -n 'w DESIGN.md' /dev/null -e 1p", "sed -n 's/a/b/w DESIGN.md' -e 1p /dev/null",
                    "find . \\( -name PRODUCT.md \\) -delete", "(touch PRODUCT.md)"]:
        assert shell(command) == "deny", command
    for name, inp in [("Edit", {"file_path": os.path.join(shared, ".gitignore"), "old_string": "", "new_string": "PRODUCT.md"}),
                      ("apply_patch", {"input": "*** Begin Patch\n*** Update File: notes.md\n*** Move to: PRODUCT.md\n*** End Patch"})]:
        assert tool(name, inp) == "deny", f"{name} {inp}"
    assert shell("git commit -m 'docs; impeccable live notes'") == "allow", "quoted text isn't a command"
    assert shell("cat > README.md <<'EOF'\nimpeccable live\nEOF") == "allow", "nor is a heredoc body"
    assert shell("impeccable help") == "allow"
    for command in ["impeccable context", "impeccable detect --json index.html", "impeccable doctor", "cat PRODUCT.md",
                    "grep DESIGN.md README.md", "echo hi > notes.txt", "cat PRODUCT.md 2>&1", "ls .impeccable >/dev/null",
                    "head DESIGN.md 2>/dev/null", "cat PRODUCT.md >&2", "ls .impeccable &>/dev/null",
                    "test -f PRODUCT.md 2>/dev/null && cat PRODUCT.md", "sed -n 1,20p DESIGN.md",
                    "sed -n '15,30p' PRODUCT.md", "sed -n '/^## /p' DESIGN.md", "sed -nE -e '1p;$p' PRODUCT.md",
                    "find .impeccable -name '*.json'", "find . -name DESIGN.md -print",
                    "git log -- PRODUCT.md", "git -C . show HEAD:DESIGN.md", "git --no-pager diff DESIGN.md",
                    "git status .impeccable", "git ls-files PRODUCT.md", "git blame DESIGN.md", "git grep x -- PRODUCT.md",
                    "git rev-parse --show-toplevel:PRODUCT.md", "git cat-file -p HEAD:PRODUCT.md",
                    'd=".impeccable"', "d=.impeccable; ls \"$d\"", "P=PRODUCT.md D='DESIGN.md'",
                    "sed -ne 15,30p PRODUCT.md", "sed -n -e '15,30p;' PRODUCT.md", "sed -n 2>/dev/null 1p PRODUCT.md",
                    "find . -maxdepth 2 \\( -iname 'product.md' -o -name '.impeccable' \\) -not -path './node_modules/*'; cat x.php"]:
        assert shell(command) == "allow", f"read-only or unrelated: {command}"
    started = child_cpu()
    for command in ["a=" + "b=" * 40 + " cat PRODUCT.md", "cat PRODUCT.md <<<" + "1" * 70000]:
        shell(command)
    assert child_cpu() - started < 3, "the read-only checks must stay linear, or the guard runs out of time"
    reason = run_hook("guard_files.py", {"tool_name": "Write", "tool_input": {"file_path": product, "content": "x"},
                                        "cwd": shared, "session_id": "d1"}, env=env)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "`PRODUCT.md`" in reason and "carry on without it" in reason, reason

    for cwd in (personal, local, outside):
        assert tool("Write", {"file_path": os.path.join(cwd, "PRODUCT.md"), "content": "x"}, cwd) == "allow", cwd
        assert shell("mkdir -p .impeccable && impeccable live", cwd) == "allow", cwd

    prompt("vale, crea PRODUCT.md y DESIGN.md")
    assert tool("Write", {"file_path": product, "content": "x"}) == "allow", "the user named it this turn"
    assert tool("Write", {"file_path": product, "content": "x"}, session="other") == "deny", "only in that session"
    assert shell("mkdir -p .impeccable") == "deny", "and only what was named"
    prompt("sí, usa .impeccable y añádelo al .gitignore")
    assert shell("mkdir -p .impeccable && echo .impeccable/ >> .gitignore") == "allow"
    os.makedirs(os.path.join(shared, ".impeccable"))
    open(os.path.join(shared, ".gitignore"), "w").write(".impeccable/\n")
    prompt("sigue")
    assert shell("impeccable serve-question --start --payload p.json") == "allow", "once .impeccable/ exists"
    assert tool("Write", {"file_path": os.path.join(shared, ".impeccable", "a.json"), "content": "{}"}) == "allow"
    assert tool("Write", {"file_path": os.path.join(shared, ".gitignore"), "content": ".impeccable/\ndist\n"}) == "allow", \
        "a .gitignore that already lists it"
    assert shell("impeccable live") == "deny" and shell("impeccable hooks reset") == "deny", \
        "live and hooks edit project files even when .impeccable/ exists"
    prompt("arranca impeccable live")
    assert shell("impeccable live") == "allow" and shell("impeccable hooks on") == "deny"
    prompt("ahora sí, hooks on")
    assert shell("impeccable hooks on") == "allow" and shell("impeccable live") == "deny"
    assert shell("impeccable live-poll") == "allow", "once live runs, its helpers are free"
    prompt("añade node_modules al .gitignore")
    os.remove(os.path.join(shared, ".gitignore"))
    assert shell("echo DESIGN.md >> .gitignore") == "deny", "naming .gitignore alone doesn't allow gitignoring the files"
    prompt("don’t create DESIGN.md")
    assert tool("Write", {"file_path": os.path.join(shared, "DESIGN.md"), "content": "x"}) == "deny", "a curly apostrophe"
    prompt("DESIGN.md? not yet")
    assert tool("Write", {"file_path": os.path.join(shared, "DESIGN.md"), "content": "x"}) == "deny", "a refusal after it"
    own_approval = os.path.join(base, ".agents", "approvals", "turn", "d1", "design.design-md")
    assert tool("Write", {"file_path": own_approval, "content": ""}) == "deny", "the agent can't write its own approval"
    prompt("no crees DESIGN.md todavía")
    assert tool("Write", {"file_path": os.path.join(shared, "DESIGN.md"), "content": "x"}) == "deny", "a refusal grants nothing"
    prompt("sí, crea PRODUCT.md")
    assert shell("echo PRODUCT.md >> .gitignore") == "deny", "creating it doesn't allow gitignoring it"
    assert shell("impeccable doctor --fix", local) == "allow" and shell("impeccable hooks status") == "allow"
    shutil.rmtree(os.path.join(shared, ".impeccable"))
    open(os.path.join(shared, ".gitignore"), "w").write(".impeccable/\n")
    assert shell("impeccable doctor --fix") == "deny", "doctor --fix writes project files"
    assert shell(f"cd {shared} && mkdir .impeccable", outside) == "deny", "a cd earlier in the chain"
    git(personal, "remote", "add", "upstream", "git@github.com:work/site.git")
    assert tool("Write", {"file_path": os.path.join(personal, "DESIGN.md"), "content": "x"}, personal) == "deny", \
        "a fork of someone else's repository is shared"
    prompt("this product is great; the design matters")
    assert tool("Write", {"file_path": os.path.join(shared, "DESIGN.md"), "content": "x"}) == "deny", \
        "only the file's own name counts"


def impeccable_guard_edge_cases(base):
    profiles = os.path.join(base, "profiles")
    os.makedirs(os.path.join(profiles, "broken"))
    open(os.path.join(profiles, "broken", "mcp-writes.json"), "w").write("{not json")
    env = {"HOME": base, "AGENTS_PROFILES_DIR": profiles}
    shared = new_repo(base, "shared")
    git(shared, "remote", "add", "origin", "git@github.com:someone/app.git")
    os.makedirs(os.path.join(shared, "packages", "web"))
    src = tempfile.mkdtemp(dir=base)
    for name in ("PRODUCT.md", "DESIGN.md"):
        open(os.path.join(src, name), "w").write("x")

    def shell(command, cwd=shared):
        got = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": cwd, "session_id": "e1"}, env=env)
        return (got or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason", "allow")

    assert "rewrites remote history" in shell("git push --force origin x"), \
        "a broken profile's MCP rules don't take the shell guard down"
    assert "PRODUCT.md" in shell("echo x > PRODUCT.md"), "nor this one, which still asks before the file"
    os.remove(os.path.join(profiles, "broken", "mcp-writes.json"))
    for command in [f"cp {src}/PRODUCT.md .", f"mv {src}/DESIGN.md .", f"cp -R {src}/PRODUCT.md packages",
                    'echo x >"packages/web/DESIGN.md"', "env NODE_ENV=dev impeccable live", "CI=1 impeccable hooks on",
                    "sh -c 'touch PRODUCT.md'", "(touch DESIGN.md)", "impeccable hook-admin on",
                    "apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: PRODUCT.md\n+x\n*** End Patch\nEOF",
                    "touch product.md", "mkdir .IMPECCABLE", "echo .impeccable/ >> .GitIgnore",
                    "sed -i '' '$a\\\n.impeccable/' .gitignore"]:
        assert "say-so" in shell(command), command
    for command in ["impeccable hooks", "impeccable serve-question --schema", "impeccable doctor"]:
        assert shell(command) == "allow", f"read-only: {command}"
    os.makedirs(os.path.join(shared, ".impeccable"))
    assert "say-so" in shell("impeccable serve-question --start", os.path.join(shared, "packages", "web")), \
        "Impeccable writes .impeccable/ where it runs, not at the root"
    open(os.path.join(shared, ".gitignore"), "w").write("# PRODUCT.md is tracked\n!DESIGN.md\n.impeccable/config.local.json\n")
    for rule in ("PRODUCT.md", "DESIGN.md", ".impeccable/"):
        assert "say-so" in shell(f"echo {rule} >> .gitignore"), f"a comment or negation doesn't list {rule}"

    def grants(text):
        return subprocess.run(["python3", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import design_files; "
                               "print(design_files.approval_names(sys.argv[2]))", H, text],
                              capture_output=True, text=True, env={**os.environ, **env}).stdout.strip()
    assert grants("Don't create PRODUCT.md or DESIGN.md") == "[]", "the dot in a name isn't a sentence end"
    assert grants("Do not create any additional files for this project, including PRODUCT.md") == "[]"
    assert grants("Do not add PRODUCT.md to .gitignore") == "[]"
    assert grants("create PRODUCT.md.bak") == "[]", "another file's name"
    assert grants("No tests for now. Create PRODUCT.md.") == "['design.product-md']", "a refusal about something else"
    assert grants("Now create PRODUCT.md") == "['design.product-md']", "a word starting with no isn't a refusal"
    assert grants("Note: create DESIGN.md") == "['design.design-md']"
    assert grants("DESIGN.md? Do not create it.") == "[]" and grants("PRODUCT.md? not now") == "[]"

    fresh = new_repo(base, "fresh")
    git(fresh, "remote", "add", "origin", "git@github.com:someone/web.git")
    for command in ["cp /tmp/x PRODUCT.md > /dev/null", "install -d .impeccable", f"ln -s {src}/PRODUCT.md",
                    "echo x &> PRODUCT.md", "env -i impeccable live", "command -- impeccable live", "nohup impeccable live",
                    "npx impeccable doctor --fix", "(cd /tmp && true); touch PRODUCT.md",
                    f"cd {fresh} && apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: PRODUCT.md\n+x\n*** End Patch\nEOF",
                    "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: .gitignore\n@@\n+PRODUCT.md\n*** End Patch\nEOF"]:
        assert "say-so" in shell(command, fresh if not command.startswith("cd ") else base), command
    for command in ["npx impeccable serve-question --schema", "impeccable live --help", "impeccable hooks on --help",
                    "cat PRODUCT.md", "ls DESIGN.md"]:
        assert shell(command, fresh) == "allow", f"read-only: {command}"
    spaced = os.path.join(base, "My App")
    os.makedirs(spaced)
    git(spaced, "init", "-q")
    git(spaced, "remote", "add", "origin", "git@github.com:someone/my-app.git")
    for command in ["if true; then impeccable live; fi", "{ impeccable hooks on; }", "! impeccable live",
                    "/usr/bin/env impeccable live", "env cp /tmp/x/PRODUCT.md .", f'cd "{spaced}" && touch PRODUCT.md']:
        assert "say-so" in shell(command, fresh if "My App" not in command else base), command
    for command in ["grep PRODUCT.md .gitignore", "rg 'PRODUCT.md|DESIGN.md' .gitignore"]:
        assert shell(command, fresh) == "allow", f"read-only: {command}"
    run_hook("prompt_approvals.py", {"prompt": "add PRODUCT.md to .gitignore", "session_id": "e1", "cwd": fresh}, env=env)
    assert shell("echo PRODUCT.md >> .gitignore", fresh) == "allow"
    assert "say-so" in shell("echo DESIGN.md >> .gitignore", fresh), "gitignoring one file doesn't allow the others"
    run_hook("prompt_approvals.py", {"prompt": "ok, run impeccable hooks on", "session_id": "e1", "cwd": fresh}, env=env)
    assert shell("impeccable hooks on", fresh) == "allow"
    assert "say-so" in shell("impeccable hooks reset", fresh), "approving hooks on doesn't approve reset"

    def tool(inp, cwd=fresh):
        got = run_hook("guard_files.py", {"tool_name": "apply_patch" if "input" in inp else "Write", "tool_input": inp,
                                          "cwd": cwd, "session_id": "e2"}, env=env)
        return (got or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason", "allow")
    patch = "*** Begin Patch\n*** Update File: README.md\n@@\n+See PRODUCT.md\n*** Update File: .gitignore\n@@\n+dist/\n*** End Patch"
    assert tool({"input": patch}) == "allow", "a README line isn't an ignore rule"
    assert tool({"file_path": os.path.join(fresh, ".gitignore"), "content": "# PRODUCT.md is tracked\ndist/\n"}) == "allow", \
        "nor is a comment"
    assert "say-so" in tool({"file_path": "~/fresh/PRODUCT.md", "content": "x"}, base), "~ is the home, not a folder in cwd"
    os.makedirs(os.path.join(profiles, "broken"), exist_ok=True)
    open(os.path.join(profiles, "broken", "mcp-writes.json"), "w").write("{not json")
    personal = new_repo(base, "personal")
    assert tool({"file_path": os.path.join(personal, "a.py"), "content": "x"}, personal) == "allow", \
        "a broken MCP profile doesn't block every file write"
    os.remove(os.path.join(profiles, "broken", "mcp-writes.json"))
    git(personal, "remote", "add", "origin", "git@github.com:me/site.git")
    git(personal, "config", "remote.origin.pushurl", "git@github.com:someone/site.git")
    open(os.path.join(profiles, "broken", "personal-repos.txt"), "w").write("github.com/me\n")
    assert "say-so" in tool({"file_path": os.path.join(personal, "PRODUCT.md"), "content": "x"}, personal), \
        "a work push destination makes it shared"

    with open(os.path.join(shared, ".git", "config"), "a") as fh:
        fh.write('[remote "x"\n')  # git can't parse its config: that's no proof of a personal repository
    assert "say-so" in shell("touch DESIGN.md"), "a failing git counts as shared"

def hook_log_names_the_suite_run_only_inside_one(base):
    # run.sh counts a leaked line by this field when its cwd is a fixed path like /tmp.
    def logged(**env):
        log_dir = tempfile.mkdtemp(dir=base)
        code = f"import sys; sys.path.insert(0, {H!r}); import hooklog; hooklog.log('t', 'allow', {{'cwd': '/tmp'}}, '')"
        outside = {k: v for k, v in os.environ.items() if k != "AGENTS_SUITE_RUN"}
        subprocess.run(["python3", "-c", code], env={**outside, "AGENTS_LOG_DIR": log_dir, **env}, check=True)
        return json.loads(open(os.path.join(log_dir, "hooks.jsonl")).read())
    assert logged(AGENTS_SUITE_RUN="kit-suite-abc").get("suite_run") == "kit-suite-abc"
    assert "suite_run" not in logged(), "a hook outside the suite logs no suite_run"
    assert "suite_run" not in logged(AGENTS_SUITE_RUN=""), "an empty id is no id"


def impeccable_guard_reads_prose_as_text(base):
    profiles = os.path.join(base, "profiles")
    os.makedirs(profiles)
    env = {"HOME": base, "AGENTS_PROFILES_DIR": profiles}
    shared = new_repo(base, "shared")
    git(shared, "remote", "add", "origin", "git@github.com:someone/app.git")

    def shell(command):
        got = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": shared, "session_id": "p1"}, env=env)
        return (got or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason", "allow")

    # The rule took its targets from the command's own text, so a mention in prose read as a write.
    for label, command in [
            ("a commit message", "git commit -m 'Ask before PRODUCT.md and .impeccable/ in shared repos'"),
            ("a double-quoted one", 'git commit -m "Keep DESIGN.md out; impeccable live is gated"'),
            ("an echo to a log", "echo 'checked PRODUCT.md' >> /tmp/log.txt"),
            ("a quoted heredoc with $( after it", "cat > notes.txt <<'EOF'\nRun `impeccable detect`; never create PRODUCT.md.\n"
                                                    "EOF\nN=$(wc -l < notes.txt)"),
            ("a commit message from a heredoc", "git commit -m \"$(cat <<'EOF'\nAsk before DESIGN.md\nEOF\n)\""),
            ("a delimiter with a dash", "cat > notes.txt <<'DOC-END'\nCreate PRODUCT.md here\nDOC-END\nN=$(pwd)")]:
        assert shell(command) == "allow", label
    os.makedirs(os.path.join(shared, "My App"))
    for label, command in [
            ("python -c with spaces", "python3 -c \"open('PRODUCT.md', 'w').write('x')\""),
            ("a quoted path", 'echo x > "DESIGN.md"'),
            ("a quoted path with a space", 'echo x > "My App/PRODUCT.md"'),
            ("a quoted folder with a space", "mkdir -p '.impeccable/design notes'"),
            ("a script on stdin", "N=$(pwd)\npython3 - <<'PY'\nopen('PRODUCT.md', 'w').write('x')\nPY"),
            ("a here-string", "sh <<< 'touch PRODUCT.md'"),
            ("a pipe into sh", "printf '%s\\n' 'touch PRODUCT.md' | sh"),
            ("quotes in an unquoted heredoc", "cat > notes.txt <<EOF\n'$(touch PRODUCT.md)'\nEOF"),
            ("a heredoc only mentioned", "# Use <<'EOF' for literal text\ntouch PRODUCT.md"),
            ("a heredoc header that goes on", "cat <<'EOF' \\\n> PRODUCT.md\ncontent\nEOF"),
            ("a partly quoted delimiter", "cat <<'EOF'x\nnotes\nEOFx\ntouch PRODUCT.md"),
            ("an unquoted heredoc first", "cat <<A <<'B'\n$(touch PRODUCT.md)\nA\nnotes\nB"),
            ("a versioned python", "python3.12 -c \"open('PRODUCT.md', 'w').write('x')\""),
            ("python flags with values", "python3 -W ignore -c \"open('PRODUCT.md', 'w').write('x')\""),
            ("long shell flags", "bash --noprofile --norc -c 'touch PRODUCT.md'"),
            ("node long flags", "node --input-type=module -e \"import fs from 'fs'; fs.writeFileSync('PRODUCT.md', 'x')\""),
            ("python behind command", "command python3 -c \"open('PRODUCT.md', 'w').write('x')\""),
            ("python behind env", "env MODE=test python3 -c \"open('PRODUCT.md', 'w').write('x')\""),
            ("python in an if", "if python3 -c \"open('PRODUCT.md', 'w').write('x')\"; then :; fi"),
            ("awk", "awk 'BEGIN { print \"text\" > \"PRODUCT.md\" }'"),
            ("a process substitution", "source <(printf '%s\\n' 'touch PRODUCT.md')"),
            ("a heredoc example in a comment, closed later", "# Example <<'EOF'\ntouch PRODUCT.md\nEOF\nN=$(pwd)"),
            ("a dashed unquoted delimiter", "cat <<DOC-END\nDOC\n'$(touch PRODUCT.md)'\nDOC-END"),
            ("apostrophes in comments", "# Don't forget the file\ntouch PRODUCT.md\n# It's done"),
            ("escaped quotes", "echo \\'start; touch PRODUCT.md; echo \\'end"),
            ("a quoted .gitignore with a space", "N=$(pwd); echo PRODUCT.md >> 'My App/.gitignore'"),
            ("an echo around a substitution", "echo $(touch 'PRODUCT.md')"),
            ("a quoted part of a redirect target", 'echo text > ./"PRODUCT.md"'),
            ("a -m that isn't a message", "git checkout -m 'PRODUCT.md'"),
            ("a heredoc owned by a later command", "cat /dev/null; python3 - <<'PY'\nopen('PRODUCT.md', 'w').write('x')\nPY\nN=$(pwd)"),
            ("a patch in a heredoc", "N=$(pwd)\ngit apply <<'PATCH'\ndiff --git a/PRODUCT.md b/PRODUCT.md\nnew file mode 100644\n"
                                     "--- /dev/null\n+++ b/PRODUCT.md\n@@ -0,0 +1 @@\n+x\nPATCH"),
            ("a heredoc after a comment mark", "cat /dev/null # <<':'\ntouch PRODUCT.md\n:\nN=$(pwd)"),
            ("a command named like echo", 'echo-file() { touch "$1"; }\necho-file "PRODUCT.md"'),
            ("a process substitution after an echo", "echo text > >(tee 'PRODUCT.md')"),
            ("a cat heredoc run by bash", "bash <<<$(cat <<'SCRIPT'\ntouch PRODUCT.md\nSCRIPT\n)"),
            ("a heredoc after a background job", "cat build.log & python3 - <<'PY'\nopen('PRODUCT.md', 'w').write('x')\nPY\nN=$(pwd)"),
            ("$( inside double quotes", 'echo "$(touch PRODUCT.md) done"'),
            ("a heredoc into .gitignore", "cat >> .gitignore <<'EOF'\nPRODUCT.md\nEOF\nN=$(wc -l < .gitignore)"),
            ("a heredoc into the file", "cat > DESIGN.md <<'EOF'\n# Design\nEOF"),
            ("sh -c with spaces", "sh -c 'cd . && touch PRODUCT.md'")]:
        assert "say-so" in shell(command), label
    # Backtracking regexes took seconds on each of these.
    for label, command in [("a long unclosed quote", "echo PRODUCT.md '" + "a " * 100000),
                           ("a run of separators", "echo PRODUCT.md " + ";" * 100000),
                           ("escaped quotes", "echo PRODUCT.md " + '\\"a ' * 20000 + "; touch DESIGN.md"),
                           ("many short strings", "N=$(pwd); echo " + "'a b' " * 20000)]:
        started = child_cpu()
        shell(command)
        assert child_cpu() - started < 2, f"{child_cpu() - started:.1f}s of CPU on {label}"

PHASE_STORE = os.path.expanduser("~/.agents/approvals/phases")


def phase_line(text, cwd, session="phase"):
    """What prompt_approvals.py tells the agent after the user's message `text`, or None when it says nothing.
    A hook that crashed says nothing too, so it must have exited cleanly."""
    done = subprocess.run(["python3", H + "prompt_approvals.py"], capture_output=True, text=True,
                          input=json.dumps({"prompt": text, "session_id": RUN + session, "cwd": cwd}),
                          env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
    assert done.returncode == 0 and not done.stderr, f"the prompt hook broke on {text!r}: {done.stderr}"
    return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else None


def stored_switches():
    """Every switch file in the store, as {path under the store: its JSON}: what the hook wrote, not what applies."""
    found = {}
    for folder, _, names in os.walk(PHASE_STORE):
        for name in names:
            if name.endswith(".json"):
                found[os.path.relpath(os.path.join(folder, name), PHASE_STORE)] = json.load(open(os.path.join(folder, name)))
    return found


def phases_off(cwd):
    """{phase: why it is off} as `bin/phase switches` prints them, leaving out a reviewer switch's inactive note."""
    done = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "switches"], cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return dict(re.findall(r"^(\S+): off \(([^()]+)\)(?: \(inactive: support is [\w-]+\))?$", done.stdout, re.M))


def a_phase_line_switches_phases_by_scope(base):
    a, b = new_repo(base, "zz-phase-a"), new_repo(base, "zz-phase-b")
    for repo in (a, b):
        git(repo, "switch", "-q", "-c", "feature")
    said = phase_line("phase off validate\nGo ahead with the fix.", a)
    assert "validate" in said and "branch" in said, said
    assert phases_off(a) == {"validate": "branch"}, phases_off(a)
    assert phases_off(b) == {}, "the same branch name in another repo keeps its phases"
    git(a, "switch", "-q", "-c", "other")
    assert phases_off(a) == {}, "a branch switch stays on its branch"
    phase_line("Phase off verify repo", a)
    git(a, "switch", "-q", "feature")
    assert phases_off(a) == {"validate": "branch", "verify": "repo"}, phases_off(a)
    worktree = os.path.join(base, "zz-phase-a-wt")
    git(a, "worktree", "add", "-q", worktree, "other")
    assert phases_off(worktree) == {"verify": "repo"}, "a worktree is the same repo"
    phase_line("phase off review global", b)
    assert phases_off(b) == {"review": "global"} and phases_off(a)["review"] == "global"
    phase_line("phase on review", b)
    assert phases_off(b) == {}, "a branch's on overrides a global off"
    assert phases_off(a)["review"] == "global"
    said = phase_line("phase off staging", a)
    assert said and "Unknown phase `staging`" in said and "staging" not in phases_off(a), "staging left the core flow"
    stored = os.path.join(PHASE_STORE, "global.json")
    kept = open(stored).read()
    with open(stored, "w") as fh:
        json.dump({**json.loads(kept), "staging": "off"}, fh)  # switched off before staging left the flow
    assert phases_off(a) == {"review": "global", "validate": "branch", "verify": "repo"}, phases_off(a)
    with open(stored, "w") as fh:
        fh.write(kept)
    shown = subprocess.run([os.path.expanduser("~/.agents/bin/reports")], cwd=a, capture_output=True, text=True).stdout
    assert "phases the user switched off" in shown and "validate: off (branch)" in shown, shown
    brief = subprocess.run([os.path.expanduser("~/.agents/bin/reports"), "brief"], cwd=a, capture_output=True, text=True).stdout
    assert "off: review (global), validate (branch), verify (repo)\n" in brief, brief
    git(a, "tag", "feature")
    assert phases_off(a)["validate"] == "branch", "a tag named like the branch doesn't move its switches"

    before = stored_switches()
    for text in ("please phase off spec", "> phase off spec", "Notes:\nphase off spec", "phase of spec", "phase offline",
                 "Phase on-call rota is broken", "Phase off: spec is done"):
        assert phase_line(text, b) is None, f"not a phase line: {text!r}"
    for text, why in (("phase off create-pr", "Unknown phase"), ("phase off spec everywhere", "Unknown scope"),
                      ("phase off spec repo please", "Not `phase off <phase> [branch|repo|global]`"),
                      ("phase off", "Not `phase off <phase> [branch|repo|global]`")):
        said = phase_line(text, b)
        assert said and why in said, f"{text!r}: {said}"
    outside = os.path.join(base, "not-a-repo")
    os.makedirs(outside)
    for text in ("phase off spec", "phase off spec repo"):
        said = phase_line(text, outside)
        assert said and "git repository" in said, f"{text!r} outside a repo: {said}"
    broken = os.path.join(base, "broken-worktree")
    os.makedirs(broken)
    open(os.path.join(broken, ".git"), "w").write(f"gitdir: {os.path.join(base, 'gone', '.git', 'worktrees', 'x')}\n")
    said = phase_line("phase off spec", broken)
    assert said and "git failed" in said, f"a broken worktree is a git failure, not a directory outside git: {said}"
    done = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "switches"], cwd=broken, capture_output=True, text=True)
    assert done.returncode == 1 and "Couldn't read the phase switches" in done.stderr, done.stdout + done.stderr
    git(b, "checkout", "-q", "--detach")
    said = phase_line("phase off spec", b)
    assert said and "no branch" in said, said
    assert stored_switches() == before, "none of those wrote a switch"
    assert "every branch of zz-phase-b" in phase_line("phase off spec repo", b), "a repo switch needs no branch"
    git(b, "switch", "-q", "feature")
    assert phases_off(b) == {"spec": "repo"}
    assert "spec" in phase_line("phase off spec\r\nThanks", a), "a message with CRLF line ends still switches"
    assert phases_off(a)["spec"] == "branch"
    assert "global" in phase_line("phase off ci global", outside), "a global switch needs no repo"
    assert phases_off(a)["ci"] == "global"

    # The turn approvals of the last message are cleared before a phase line that fails.
    turn = os.path.expanduser(f"~/.agents/approvals/turn/{RUN}phase")
    os.makedirs(turn, exist_ok=True)
    open(os.path.join(turn, "linear"), "w").close()
    said = phase_line("phase off spec", os.path.join(base, "removed-worktree"))
    assert said and "git failed" in said and not os.path.exists(os.path.join(turn, "linear")), said

    # Two sessions switching at once both keep their switch.
    switching = [subprocess.Popen(["python3", H + "prompt_approvals.py"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  text=True, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
                 for _ in ("follow-pr", "audit", "second-model")]
    for process, phase in zip(switching, ("follow-pr", "audit", "second-model")):
        process.communicate(json.dumps({"prompt": f"phase off {phase} global", "session_id": RUN + phase, "cwd": a}))
    assert {"follow-pr", "audit", "second-model", "ci", "review"} <= set(stored_switches()["global.json"])

    store = os.path.join(PHASE_STORE, "global.json")
    assert guard(f"echo '{{}}' > {store}", a) == "deny", "the agent can't write a switch from the shell"
    for tool, tool_input in (("Write", {"file_path": store, "content": "{}"}),
                             ("Edit", {"file_path": store, "old_string": "off", "new_string": "on"})):
        wrote = run_hook("guard_files.py", {"tool_name": tool, "cwd": a, "tool_input": tool_input})
        assert wrote and wrote["hookSpecificOutput"]["permissionDecision"] == "deny", f"nor with {tool}"
    roles = os.path.join(PHASE_STORE, "roles", "branch", "x", "feature.json")
    assert guard(f"echo '{{\"support\": \"codex\"}}' > {roles}", a) == "deny", "the agent can't set a role from the shell"
    wrote = run_hook("guard_files.py", {"tool_name": "Write", "cwd": a, "tool_input": {"file_path": roles, "content": "{}"}})
    assert wrote and wrote["hookSpecificOutput"]["permissionDecision"] == "deny", "nor with Write"
    with open(store, "w") as fh:
        fh.write("{not json")
    said = phase_line("phase off verify", a)
    assert "Switched verify off" in said and "every phase counts as on" in said, \
        f"the switch is saved, and the message says another scope's file keeps every phase on: {said}"
    assert json.load(open(switch_file(a, "feature")))["verify"] == "off"
    label = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "--refresh"], cwd=a, capture_output=True, text=True)
    assert "switches unreadable" in label.stdout, label.stdout + label.stderr
    with open(store, "w") as fh:
        fh.write('{"ci": "off", "a-phase-from-a-newer-kit": "off"}')
    assert phases_off(a)["ci"] == "global", "a phase this kit doesn't know is ignored, not an unreadable store"
    with open(store, "w") as fh:
        fh.write("{not json")
    done = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "switches"], cwd=a, capture_output=True, text=True)
    assert done.returncode == 1 and "Couldn't read" in done.stderr, done.stdout + done.stderr


def review_rounds(cwd):
    """`bin/phase review-rounds` as (rounds, where they're set)."""
    done = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "review-rounds"], cwd=cwd, capture_output=True,
                          text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    rounds, where = re.fullmatch(r"(\d) \((\w+)\)\n", done.stdout).groups()
    return int(rounds), where


def the_old_self_review_name_still_switches_the_review(base):
    a = new_repo(base, "zz-phase-alias")
    git(a, "switch", "-q", "-c", "feature")
    open(os.path.join(a, "app.py"), "a").write("y = 2\n")
    store = os.path.join(PHASE_STORE, "global.json")
    kept = open(store).read() if os.path.exists(store) else None
    os.makedirs(PHASE_STORE, exist_ok=True)

    def pr_gate():
        d = run_hook("guard_bash.py", {"tool_input": {"command": "gh pr create --fill"}, "cwd": a, "session_id": "test"})
        return d["hookSpecificOutput"]["permissionDecisionReason"] if d else ""

    def repo_file(switches):
        with open(repo_store, "w") as fh:
            json.dump(switches, fh)

    try:
        with open(store, "w") as fh:
            json.dump({"self-review": "off"}, fh)  # switched off before the phase was renamed
        assert phases_off(a) == {"review": "global"}, f"a stored self-review counts as review: {phases_off(a)}"
        said = pr_gate()
        assert "validation" in said, f"a stored self-review: off lifts the review gate: {said}"
        phase_line("phase on review", a)
        assert phases_off(a) == {}, "a branch's on under the new name overrides a global off under the old one"
        os.remove(switch_file(a, "feature"))
        repo_store = switch_file(a)
        os.makedirs(os.path.dirname(repo_store), exist_ok=True)
        repo_file({"self-review": "on", "review": "off", "verify": "off"})
        assert phases_off(a) == {"review": "repo", "verify": "repo"}, f"the new name wins within one file: {phases_off(a)}"
        repo_file({"self-review": "off", "review": "on"})
        assert phases_off(a) == {}, f"the new name wins, whichever way it points: {phases_off(a)}"
        repo_file({"self-review": "on", "review": "off", "verify": "off"})
        said = phase_line("phase on self-review repo", a)
        assert "Switched review on" in said, said
        assert json.load(open(repo_store)) == {"review": "on", "verify": "off"}, "one key per phase, the others kept"
        assert phases_off(a) == {"verify": "repo"}, phases_off(a)
        repo_file({"self-review": "on", "verify": "off"})
        phase_line("phase off review repo", a)
        assert json.load(open(repo_store)) == {"review": "off", "verify": "off"}, "the new name replaces the old key too"
    finally:
        if kept is None:
            os.remove(store)
        else:
            with open(store, "w") as fh:
                fh.write(kept)


def switch_file(cwd, branch=None):
    """The store's file for the repo in cwd, or for one of its branches, wherever the layout puts it."""
    sys.path.insert(0, H)
    import phase_switches
    common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    return dict(phase_switches.store_files(common, branch))["branch" if branch else "repo"]


def renamed_branch(base, name, *lines):
    """A repo whose branch `old`, with verify off and review-rounds 3 there and validate off for the repo, was renamed
    to `new` and not read since."""
    repo = new_repo(base, name)
    git(repo, "switch", "-q", "-c", "old")
    for line in ("phase off verify", "review-rounds 3", "phase off validate repo", *lines):
        assert "Switched" in phase_line(line, repo), line
    git(repo, "branch", "-m", "old", "new")
    return repo


def switches_follow_a_branch_rename(base):
    kept = {"verify": "branch", "validate": "repo"}
    repo = renamed_branch(base, "zz-rename-read")
    assert phases_off(repo) == kept, f"the first read after the rename: {phases_off(repo)}"
    assert review_rounds(repo) == (3, "branch")
    assert review_rounds(renamed_branch(base, "zz-rename-rounds")) == (3, "branch"), "review-rounds read first"
    repo = renamed_branch(base, "zz-rename-gate", "phase off review")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    gate = run_hook("guard_bash.py", {"tool_input": {"command": "gh pr create --fill"}, "cwd": repo, "session_id": "test"})
    assert gate is None, f"the PR gate, read first, skips the review switched off before the rename: {gate}"
    repo = renamed_branch(base, "zz-rename-stop")
    verify, ran = os.path.expanduser("~/.agents/repos/zz-rename-stop/verify"), os.path.join(base, "verify-ran")
    os.makedirs(os.path.dirname(verify))
    with open(verify, "w") as fh:
        fh.write(f"#!/bin/sh\necho x >> '{ran}'\necho 'ran: pytest'\nexit 0\n")
    os.chmod(verify, 0o755)
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    stop(RUN + "rename", repo, [os.path.join(repo, "app.py")])
    assert not os.path.exists(ran), "the stop hook, read first, skips the verify switched off before the rename"

    repo = renamed_branch(base, "zz-rename-write")
    said = phase_line("phase off spec", repo)
    assert "Phases off here now: spec (branch), validate (repo), verify (branch)." in said, said
    assert review_rounds(repo) == (3, "branch"), "a write keeps what the old name had"
    repo = renamed_branch(base, "zz-rename-flow")
    done = subprocess.run(["python3", H + "phase_switches.py", "set", "review-rounds", "5"], cwd=repo, capture_output=True,
                          text=True, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
    assert done.returncode == 0 and phases_off(repo) == kept and review_rounds(repo) == (5, "branch"), done.stdout

    repo = renamed_branch(base, "zz-rename-twice")
    git(repo, "branch", "-m", "new", "newer")
    assert phases_off(repo) == kept and review_rounds(repo) == (3, "branch"), "old → new → newer"

    repo = renamed_branch(base, "zz-rename-after")
    assert phases_off(repo) == kept
    git(repo, "switch", "-q", "-c", "old")
    assert phases_off(repo) == {"validate": "repo"} and review_rounds(repo) == (1, "default"), \
        "a branch created as old later has no branch switches, and the repo's still apply"
    git(repo, "switch", "-q", "new")
    assert phases_off(repo) == kept
    repo = renamed_branch(base, "zz-rename-before")
    git(repo, "branch", "old")
    assert phases_off(repo) == {"validate": "repo"} and review_rounds(repo) == (1, "default"), \
        "new takes nothing from a branch old that exists again"

    repo = renamed_branch(base, "zz-rename-copy")
    git(repo, "branch", "-c", "new", "copy")  # copies new's reflog, its rename from old included
    git(repo, "switch", "-q", "copy")
    assert phases_off(repo) == {"validate": "repo"}, f"a copy takes nothing from old: {phases_off(repo)}"
    git(repo, "switch", "-q", "new")
    assert phases_off(repo) == kept, "and new still has them"


def a_rename_is_followed_in_the_checkout_read(base):
    repo = renamed_branch(base, "zz-rename-target")
    elsewhere = new_repo(base, "zz-rename-elsewhere")
    git(elsewhere, "switch", "-q", "-c", "new")  # the same branch name, never renamed
    read = ("import sys; sys.path.insert(0, sys.argv[1]); import phase_switches; "
            "print(sorted(phase_switches.phases_off(sys.argv[2]).items()))")
    done = subprocess.run(["python3", "-c", read, H, repo], cwd=elsewhere, capture_output=True, text=True)
    assert done.stdout.strip() == "[('validate', 'repo'), ('verify', 'branch')]", done.stdout + done.stderr

    reftable = os.path.join(base, "zz-rename-reftable")
    if git(base, "init", "-q", "-b", "trunk", "--ref-format=reftable", reftable).returncode == 0:  # git 2.45 and later
        git(reftable, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base")
        git(reftable, "switch", "-q", "-c", "old")
        phase_line("phase off verify", reftable)
        git(reftable, "branch", "-m", "old", "new")
        assert phases_off(reftable) == {"verify": "branch"}, "a reftable repository keeps no reflog files"

    repo = renamed_branch(base, "zz-rename-unreadable", "phase off review")
    reflog = os.path.join(repo, ".git", "logs", "refs", "heads", "new")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")
    os.chmod(reflog, 0)
    try:
        done = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "switches"], cwd=repo, capture_output=True,
                              text=True)
        assert done.returncode == 1 and "reflog" in done.stderr, done.stdout + done.stderr
        gate = run_hook("guard_bash.py", {"tool_input": {"command": "gh pr create --fill"}, "cwd": repo,
                                          "session_id": "test"})
        said = gate["hookSpecificOutput"]["permissionDecisionReason"] if gate else ""
        assert "No review recorded" in said and "reflog" in said and "every phase counts as on" in said, said
        said = phase_line("phase off ci", repo)
        assert "Couldn't switch ci off" in said and "reflog" in said, said
        assert not os.path.exists(switch_file(repo, "new")), "a branch write would hide old's switches for good"
        said = phase_line("phase off spec repo", repo)
        assert "Switched spec off for every branch" in said and "reflog" in said, f"the repo's file needs no reflog: {said}"
        assert json.load(open(switch_file(repo))) == {"spec": "off", "validate": "off"}
    finally:
        os.chmod(reflog, 0o644)

    repo = renamed_branch(base, "zz-rename-locked")
    read = ("import sys; sys.path.insert(0, sys.argv[1]); import phase_switches; "
            "print(phase_switches.phases_off_or_error(sys.argv[2], 1)[1])")
    with open(os.path.join(PHASE_STORE, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # a writer that doesn't let go: the guard must still answer in its budget
        done = subprocess.run(["python3", "-c", read, H, repo], capture_output=True, text=True, timeout=30)
    assert "stayed locked" in done.stdout and "every phase counts as on" in done.stdout, done.stdout + done.stderr


def same_named_repos_keep_their_own_switches(base):
    a, b = new_repo(base, os.path.join("a", "app")), new_repo(base, os.path.join("b", "app"))
    git(a, "remote", "add", "origin", "https://example.com/team/app.git")
    for repo in (a, b):
        git(repo, "switch", "-q", "-c", "fix")
    phase_line("phase off verify repo", a)
    assert phases_off(a) == {"verify": "repo"} and phases_off(b) == {}, "the other app has no repo switches"
    phase_line("phase off audit", a)
    phase_line("phase off ci", b)
    assert phases_off(a) == {"verify": "repo", "audit": "branch"} and phases_off(b) == {"ci": "branch"}, \
        "nor the switches of its own branch fix"
    worktree = os.path.join(base, "app-wt")
    git(a, "switch", "-q", "-c", "elsewhere")
    git(a, "worktree", "add", "-q", worktree, "fix")
    assert phases_off(worktree) == {"verify": "repo", "audit": "branch"}, "two worktrees of one repo share switches"
    names = [name for _, folders, files in os.walk(PHASE_STORE) for name in folders + files]
    assert not any("example" in name for name in names), f"no remote in a file name: {names}"
    hook_log = os.path.expanduser("~/.agents/logs/hooks.jsonl")
    assert "example.com" not in (open(hook_log).read() if os.path.exists(hook_log) else ""), "nor in the log"
    os.makedirs(os.path.join(PHASE_STORE, "branch", "app"))
    with open(os.path.join(PHASE_STORE, "repo", "app.json"), "w") as fh:
        json.dump({"spec": "off"}, fh)
    for branch in ("fix", "other"):
        with open(os.path.join(PHASE_STORE, "branch", "app", f"{branch}.json"), "w") as fh:
            json.dump({"review": "off"}, fh)
    assert phases_off(b) == {"ci": "branch"}, f"an old-layout file has no effect: {phases_off(b)}"
    git(b, "switch", "-q", "-c", "other")  # no file of the new layout to stand in front of the old one
    assert phases_off(b) == {}, f"nor without a new-layout file: {phases_off(b)}"


def a_review_rounds_line_says_what_an_unreadable_file_means(base):
    repo = new_repo(base, "zz-rounds-unreadable")
    git(repo, "switch", "-q", "-c", "feature")
    store = os.path.join(PHASE_STORE, "global.json")
    os.makedirs(PHASE_STORE, exist_ok=True)

    def flow(rounds):
        done = subprocess.run(["python3", H + "phase_switches.py", "set", "review-rounds", rounds, "--repo"], cwd=repo,
                              capture_output=True, text=True, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
        assert done.returncode == 0, f"the value is saved, so /flow succeeded: {done.returncode} {done.stdout}"
        return done.stdout

    for rounds, set_rounds in (("3", lambda: phase_line("review-rounds 3 repo", repo)), ("4", lambda: flow("4"))):
        with open(store, "w") as fh:
            fh.write("{not json")
        said = set_rounds()
        assert store in said and "saved" in said.lower(), f"the reply names the file and says the value was saved: {said}"
        assert "the review runs 1 re-check round (the default)" in said and "until that file is fixed or deleted" in said, said
        assert "every phase counts as on" not in said and "that many" not in said, said
        done = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "review-rounds"], cwd=repo, capture_output=True,
                              text=True)
        assert done.returncode == 1, "an unreadable store still makes review-rounds exit 1"
        os.remove(store)
        assert review_rounds(repo) == (int(rounds), "repo"), "once the file is gone, the saved value applies"
    with open(store, "w") as fh:
        fh.write("{not json")
    said = phase_line("phase off spec", repo)
    assert "every phase counts as on" in said and "Confirm it" in said, f"a phase line keeps its wording: {said}"
    os.remove(store)


def coming_back_after_hours_asks_for_the_status_first(base):
    repo = new_repo(base, "zz-return")
    git(repo, "switch", "-q", "-c", "feature")
    logs = os.path.join(base, "logs")
    env = {**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, "HOME": base, "AGENTS_LOG_DIR": logs}
    now = time.time()

    def stamp(hours_ago, offset_hours=0):
        zone = datetime.timezone(datetime.timedelta(hours=offset_hours))
        at = datetime.datetime.fromtimestamp(now - hours_ago * 3600, zone)
        return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def claude(kind, text, hours_ago, offset_hours=0):
        return {"type": kind, "message": {"role": kind, "content": [{"type": "text", "text": text}]},
                "isSidechain": False, "timestamp": stamp(hours_ago, offset_hours)}

    def codex(event, hours_ago, **fields):
        return {"timestamp": stamp(hours_ago), "type": "event_msg", "payload": {"type": event, **fields}}

    def context(text, *entries, raw=None, codex_turn=False, missing=False, session="r1"):
        path = os.path.join(base, f"{session}.jsonl")
        if not missing:
            with open(path, "w", errors="surrogateescape") as fh:  # "\udcff" writes the byte 0xff
                fh.writelines(json.dumps(e) + "\n" for e in entries)
                fh.write(raw or "")
        payload = {"prompt": text, "session_id": RUN + session, "cwd": repo, "transcript_path": path,
                   "hook_event_name": "UserPromptSubmit", **({"turn_id": "turn-9"} if codex_turn else {})}
        done = subprocess.run(["python3", H + "prompt_approvals.py"], input=json.dumps(payload), capture_output=True,
                              text=True, timeout=10, env=env)
        assert done.returncode == 0 and not done.stderr, done.stderr
        return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else None

    ask = "¿Está ya terminado?"
    ended = claude("assistant", "Nothing left on my side: merge #12 and deploy.", 8)
    told = context(ask, claude("user", "fix the report", 9), ended)
    assert told and "reports brief" in told, told
    assert "where the task stands" in told and "what was proven" in told and "what's left" in told, told
    assert "--branch" in told and "unknown" in told, "where to read it when the checkout is gone, and what if it fails"
    assert "no reports" in told, "what to say when the brief finds nothing"
    assert "detached" in told and "why" in told, "the gone-or-detached case, and saying why the status is unknown"
    assert not re.search(r"\b(?:Status|What it does|How sure|Review and testing|Blocked on me|Changed|Found)\b|\*\*", told), f"the message names a heading: {told}"
    assert context(ask, claude("assistant", "Done.", 7 + 59 / 60)) is None, "under the gap: nothing"
    harness_now = {"type": "attachment", "timestamp": stamp(0), "attachment": {"type": "hook_additional_context"}}
    assert context(ask, ended, claude("user", ask, 0), harness_now), \
        "the prompt already written, and harness entries written with it, don't end the absence"
    assert context(ask, claude("assistant", "Done.", 8, offset_hours=2)), "+02:00 is the same instant as Z"
    assert context(ask, claude("assistant", "Done.", 7.9, offset_hours=-5)) is None
    assert context(ask, codex("task_complete", 8, last_agent_message="Merge #12."), codex_turn=True)
    assert context(ask, codex("task_complete", 8, last_agent_message="Merge #12."),
                   codex("user_message", 0, message=ask), codex_turn=True), "Codex, the prompt already written"
    assert context(ask, codex("task_complete", 7.5, last_agent_message="Merge #12."), codex_turn=True) is None
    rollout_prompt = {"timestamp": stamp(0), "type": "response_item",
                      "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": ask}]}}
    assert context(ask, codex("task_complete", 8, last_agent_message="Merge #12."), rollout_prompt, codex_turn=True), \
        "a rollout writes the prompt as a response item"
    on_the_way_back = [claude("user", "<command-name>/model</command-name>", 0),
                       claude("user", "<local-command-stdout>Set model to opus</local-command-stdout>", 0),
                       claude("user", "<local-command-caveat>Caveat: …</local-command-caveat>", 0),
                       claude("user", "<command-message>model</command-message>\n<command-name>/model</command-name>", 0),
                       claude("user", "<bash-input>git status</bash-input>", 0),
                       claude("user", "<bash-stdout>ok</bash-stdout><bash-stderr></bash-stderr>", 0),
                       claude("user", "This session is being continued…", 0) | {"isCompactSummary": True}]
    assert context(ask, ended, *on_the_way_back), "a command run on the way back isn't the conversation"
    assert context(ask, claude("user", ask, 0), session="r-none") is None, "no entry before the prompt: no gap to read"
    assert any(e.get("decision") == "return-gap-unreadable" and e.get("session") == RUN + "r-none"
               for e in map(json.loads, open(os.path.join(logs, "hooks.jsonl")))), "and the log says why"
    for written in ([], [claude("user", ask, 0)]):
        assert context(ask, claude("assistant", "Done.", 9), claude("user", ask, 1), *written) is None, \
            "the same words sent an hour ago are the last entry, not this message"
        assert context(ask, codex("task_complete", 9, last_agent_message="Done."), codex("user_message", 1, message=ask),
                       *[codex("user_message", 0, message=ask)] * bool(written), codex_turn=True) is None
    assert context(ask, claude("assistant", "Done.", 7 + 59 / 60), claude("user", ask, 0)) is None
    assert context(ask, codex("task_complete", 7 + 59 / 60, last_agent_message="Merge #12."), codex_turn=True) is None
    assert context(ask, codex("task_complete", 7 + 59 / 60, last_agent_message="Merge #12."),
                   codex("user_message", 0, message=ask), codex_turn=True) is None
    side, meta = claude("assistant", "subagent", 0), claude("user", "<skill text>", 0)
    side["isSidechain"], meta["isMeta"] = True, True
    assert context(ask, ended, side, meta), "a subagent's or a skill's entries are not the conversation"
    assert context(ask, codex("task_complete", 8, last_agent_message="Merge #12."), codex("task_started", 0),
                   codex("token_count", 0), codex_turn=True), "events written as the new message arrives don't count"
    zoneless = claude("assistant", "Done.", 0)
    zoneless["timestamp"] = zoneless["timestamp"][:19]
    assert context(ask, ended, zoneless), "a time with no zone is skipped, not read as UTC or local"
    padding = [claude("assistant", "x" * 1000, 30) for _ in range(100)]
    assert context(ask, *padding, ended), "a transcript longer than the tail: read from a whole line"
    assert context(ask, *padding, claude("assistant", "Done.", 1)) is None

    for name, kwargs in [("missing", {"missing": True}), ("corrupt", {"raw": "{not json\n"}),
                         ("not-an-entry", {"raw": "[]\n"}), ("not-utf8", {"raw": "\udcff\n"}),
                         ("unreadable-message", {"raw": json.dumps(claude("assistant", "x", 0) | {"message": {"content": 42}})
                                                 + "\n"})]:
        repo = new_repo(base, "zz-return-" + name)
        git(repo, "switch", "-q", "-c", "feature")
        told = context("phase off validate\nCrea una tarea en Linear para esto", ended, session="r-" + name, **kwargs)
        assert told and "validate" in told and "reports brief" not in told, (name, told)
        got = run_hook("guard_mcp.py", {"tool_name": "mcp__linear__save_issue", "tool_input": {}, "cwd": repo,
                                        "session_id": RUN + "r-" + name}, env={"HOME": base, "AGENTS_LOG_DIR": logs})
        assert got is None, f"{name}: the approval still takes effect: {got}"
        lines = [json.loads(line) for line in open(os.path.join(logs, "hooks.jsonl"))]
        assert any(e.get("decision") == "return-gap-unreadable" and RUN + "r-" + name in json.dumps(e) for e in lines), \
            (name, lines[-3:])

    repo = new_repo(base, "zz-return-both")
    git(repo, "switch", "-q", "-c", "feature")
    told = context("phase off validate\nsigue", claude("assistant", "Done.", 9), session="r-both")
    assert "validate" in told and "reports brief" in told, f"both contexts: {told}"


def a_session_off_its_main_role_is_told_once(base):
    repo = new_repo(base, "zz-main-role")
    git(repo, "switch", "-q", "-c", "feature")

    def message(text, session, codex):
        payload = {"prompt": text, "session_id": RUN + session, "cwd": repo, **({"turn_id": "t1"} if codex else {})}
        done = subprocess.run(["python3", H + "prompt_approvals.py"], capture_output=True, text=True, input=json.dumps(payload),
                              env={k: v for k, v in os.environ.items() if k != "AGENTS_HARNESS"})
        assert done.returncode == 0 and not done.stderr, done.stderr
        return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else ""

    said = message("look at the parser", "codex-1", codex=True)
    assert "main role" in said and "claude-code:opus:medium (default)" in said and "codex" in said, said
    assert "`role main codex" in said and "/flow role main" in said, f"names how to change it: {said}"
    assert message("and the tests", "codex-1", codex=True) == "", "said once per session, not on every message"
    assert message("look at the parser", "claude-1", codex=False) == "", "a Claude Code session matches main"
    said = message("role main antigravity", "claude-1", codex=False)
    assert "no kit adapter yet" in said and "nothing was set" in said, said
    assert message("role main codex", "claude-1", codex=False).startswith("The user's `role` line: Set the main role")
    said = message("hi", "claude-2", codex=False)
    assert "main role" in said and "codex:gpt-6.1-sol:high (branch)" in said, f"a switch mid-task shows: {said}"
    assert message("hi", "codex-2", codex=True) == "", "a Codex session matches main now"


def a_matched_session_reads_its_roles_again_only_when_they_change(base):
    repo = new_repo(base, "zz-main-role-once")
    git(repo, "switch", "-q", "-c", "feature")
    calls, bin_dir = os.path.join(base, "main-role-git-calls"), os.path.join(base, "main-role-bin")
    os.makedirs(bin_dir)
    with open(os.path.join(bin_dir, "git"), "w") as fh:
        fh.write(f'#!/bin/sh\necho "$*" >> {shlex.quote(calls)}\nexec {shutil.which("git")} "$@"\n')
    os.chmod(os.path.join(bin_dir, "git"), 0o755)
    env = {k: v for k, v in os.environ.items() if k != "AGENTS_HARNESS"}
    env["PATH"] = bin_dir + os.pathsep + env["PATH"]

    def message(text, session="claude-once"):
        if os.path.exists(calls):
            os.remove(calls)
        payload = {"prompt": text, "session_id": RUN + session, "cwd": repo}
        done = subprocess.run(["python3", H + "prompt_approvals.py"], capture_output=True, text=True,
                              input=json.dumps(payload), env=env)
        assert done.returncode == 0 and not done.stderr, done.stderr
        said = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else ""
        return said, os.path.exists(calls)

    assert message("look at the parser") == ("", True), "the first message reads the roles"
    assert message("and the tests") == ("", False), "a later message with nothing changed runs no git"
    phase_line("role main codex repo", repo)
    said, ran_git = message("carry on")
    assert ran_git and "main role" in said and "codex:gpt-6.1-sol:high (repo)" in said, f"a role set since is read: {said}"
    phase_line("role main default repo", repo)
    git(repo, "switch", "-q", "-c", "other")
    phase_line("role main codex branch", repo)
    git(repo, "switch", "-q", "feature")
    assert message("hi", "claude-twice") == ("", True)
    git(repo, "switch", "-q", "other")
    said, ran_git = message("hi", "claude-twice")
    assert ran_git and "codex:gpt-6.1-sol:high (branch)" in said, f"a branch switch reads the roles again: {said}"


def a_review_rounds_line_sets_the_re_checks_by_scope(base):
    a, b = new_repo(base, "zz-rounds-a"), new_repo(base, "zz-rounds-b")
    for repo in (a, b):
        git(repo, "switch", "-q", "-c", "feature")
    assert review_rounds(a) == (1, "default"), "one re-check when nobody set it"
    said = phase_line("review-rounds 3 global\nCarry on.", a)
    assert said.startswith("The user's `review-rounds` line: Switched review-rounds to 3 for every repo. "
                           "Review re-check rounds here now: 3 (global)."), said
    assert review_rounds(a) == review_rounds(b) == (3, "global")
    phase_line("Review-Rounds 0 repo", a)
    assert review_rounds(a) == (0, "repo") and review_rounds(b) == (3, "global"), "0 is a value, not unset"
    said = phase_line("review-rounds 9\r\nThanks", a)
    assert "for branch feature of zz-rounds-a" in said, f"a CRLF line still sets it, on the branch by default: {said}"
    assert review_rounds(a) == (9, "branch")
    git(a, "switch", "-q", "-c", "other")
    assert review_rounds(a) == (0, "repo"), "a branch setting stays on its branch"
    said = phase_line("review-rounds 5 global", a)
    assert "A narrower setting overrides it here. Review re-check rounds here now: 0 (repo)." in said, said
    assert phases_off(a) == {}, "a rounds setting switches no phase off"

    before = stored_switches()
    for text in ("please review-rounds 2", "review-rounds-2", "review rounds 2", "Notes:\nreview-rounds 2"):
        assert phase_line(text, b) is None, f"not a review-rounds line: {text!r}"
    for text, why in (("review-rounds 10", "`10` isn't a number of re-check rounds from 0 to 9"),
                      ("review-rounds -1", "`-1` isn't a number"), ("review-rounds ²", "isn't a number"),
                      ("review-rounds two", "`two` isn't a number"), ("review-rounds 2 everywhere", "Unknown scope"),
                      ("review-rounds", "Not `review-rounds <0-9> [branch|repo|global]`"),
                      ("review-rounds 2 repo now", "Not `review-rounds <0-9>")):
        said = phase_line(text, b)
        assert said and why in said and "Tell the user" in said, f"{text!r}: {said}"
    assert stored_switches() == before, "none of those wrote a setting"

    store = os.path.join(PHASE_STORE, "global.json")
    for bad in ('{"review-rounds": "on"}', '{"review-rounds": true}', '{"review-rounds": 10}', '{"spec": 2}'):
        with open(store, "w") as fh:
            fh.write(bad)
        done = subprocess.run([os.path.expanduser("~/.agents/bin/phase"), "review-rounds"], cwd=b, capture_output=True,
                              text=True)
        assert done.returncode == 1 and "Couldn't read the phase switches" in done.stderr, (bad, done.stdout, done.stderr)


def only_the_user_runs_the_switch_cli(base):
    """/flow off|on runs `phase_switches.py set`, the same code as the message line; the agent may not."""
    repo = new_repo(base, "zz-phase-cli")
    git(repo, "switch", "-q", "-c", "feature")
    for cmd in ["python3 ~/.agents/hooks/phase_switches.py set off validate", "python3 hooks/phase_switches.py set on spec repo",
                "cd /x && python3 '/Users/me/.agents/hooks/phase_switches.py' set off ci global",
                "bash -c 'python3 ~/.agents/hooks/phase_switches.py set off verify'",
                "~/.agents/bin/evidence A1 python3 ~/.agents/hooks/phase_switches.py set off audit",
                "python3 ~/.agents/hooks/phase_switches.py \\\n  set off spec", "python3 hooks/phase_switches.py 'set' off spec",
                "python3 hooks/phase_switches.py > /dev/null set off spec", "(python3 hooks/phase_switches.py set off x)",
                "cd ~/.agents/hooks && python3 -m phase_switches set off spec", "python3 -m hooks.phase_switches set off ci",
                "eval 'python3 hooks/phase_switches.py set off x'", "bash -lc 'python3 hooks/phase_switches.py set off x'",
                'echo "$(python3 hooks/phase_switches.py set off x)"', "bash -e -c 'python3 hooks/phase_switches.py set off x'",
                "bash <<'EOF'\npython3 hooks/phase_switches.py set off x\nEOF", "cat <<EOF | sh\npython3 hooks/phase_switches.py set off x\nEOF",
                "python3 ~/.agents/hooks/phase_switches.py set review-rounds 2 --global",
                "python3 ~/.agents/hooks/phase_switches.py set role support codex --global"]:
        assert guard(cmd, repo) == "deny", f"should deny: {cmd}"
    said = run_hook("guard_bash.py", {"tool_input": {"command": "python3 hooks/phase_switches.py set review-rounds 0"},
                                      "cwd": repo, "session_id": "test"})["hookSpecificOutput"]["permissionDecisionReason"]
    for form in ("`phase off|on", "`review-rounds <0-9>", "`/flow off|on", "`/flow review-rounds <0-9>", "`role main|support",
                 "`/flow role main|support"):
        assert form in said, (form, said)
    for cmd in ["python3 -m py_compile hooks/phase_switches.py", "grep -n 'set' hooks/phase_switches.py",
                "~/.agents/bin/phase switches", "git log --grep 'phase_switches set'", "echo phase_switches.py; set -e",
                "rg -n 'phase_switches.py set' hooks", 'git commit -m "Run phase_switches.py set from /flow"',
                "grep -c 'phase_switches.py set' tests/test_hooks.py",
                "git commit -m \"$(cat <<'EOF'\nDocument phase_switches.py set\nEOF\n)\""]:
        assert guard(cmd, repo) == "allow", f"should allow: {cmd}"

    def cli(*args, cwd=repo):
        return subprocess.run(["python3", H + "phase_switches.py", "set", *args], cwd=cwd, capture_output=True, text=True,
                              env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})

    done = cli("off", "validate", "repo")
    assert done.returncode == 0 and phases_off(repo) == {"validate": "repo"}, done.stdout
    said = done.stdout.strip()
    assert said.startswith("Switched validate off for every branch of zz-phase-cli. Phases off here now:"), said
    assert phase_line("phase off validate repo", repo) == (f"The user's `phase off` line: {said} Confirm it to the user in "
                                                           "one line, and skip the steps of the phases off."), "same switch, same facts"
    assert cli("on", "validate", "--repo").returncode == 0 and phases_off(repo) == {}, "the flag form /flow offers"
    done = cli("off", "second-model", "--global")
    assert done.returncode == 0 and phases_off(repo) == {"second-model": "global"}, done.stdout
    assert "second-model (global)" in done.stdout, done.stdout
    assert cli("on", "second-model", "--global").returncode == 0 and phases_off(repo) == {}
    done = cli("off", "self-review", "--repo")
    assert done.returncode == 0 and phases_off(repo) == {"review": "repo"}, f"/flow takes the former name: {done.stdout}"
    assert cli("on", "review", "--repo").returncode == 0 and phases_off(repo) == {}
    for reviewer in ("claude-review", "codex-review"):
        assert cli("off", reviewer, "--global").returncode == 0 and phases_off(repo) == {reviewer: "global"}, reviewer
        assert cli("on", reviewer, "--global").returncode == 0 and phases_off(repo) == {}
    outside = os.path.join(base, "not-a-repo-cli")
    os.makedirs(outside)
    try:
        refused = cli("off", "spec", "repo", cwd=outside)
        assert refused.returncode == 3 and "isn't in a git repository" in refused.stdout, refused.stdout
        assert cli("off", "spec", "--GLOBAL", cwd=outside).returncode == 0 and phases_off(repo) == {"spec": "global"}
    finally:
        cli("on", "spec", "global", cwd=outside)
    assert phases_off(repo) == {}
    done = cli("review-rounds", "2", "--repo")
    assert done.returncode == 0 and review_rounds(repo) == (2, "repo"), done.stdout
    assert done.stdout.strip() == ("Switched review-rounds to 2 for every branch of zz-phase-cli. "
                                   "Review re-check rounds here now: 2 (repo)."), done.stdout
    done = cli("review-rounds", "12")
    assert done.returncode == 3 and "`12` isn't a number" in done.stdout and review_rounds(repo) == (2, "repo"), done.stdout
    assert "`/flow review-rounds <0-9> [--repo|--global]`" in cli("review-rounds").stdout
    for args, why in ((["off"], "Not `/flow off <phase> [--repo|--global]`"), (["off", "create-pr"], "Unknown phase"),
                      (["off", "spec", "everywhere"], "Unknown scope"), (["off", "spec", "repo", "now"], "Not `/flow off"),
                      (["sideways", "spec"], "must be off, on, review-rounds or role")):
        done = cli(*args)
        # 3, not 1: a crash exits 1, and the mod must not read it as a refusal.
        assert done.returncode == 3 and why in done.stdout and phases_off(repo) == {}, (args, done.stdout, done.stderr)
        assert "Tell the user" not in done.stdout and "The user" not in done.stdout, "the CLI speaks to the user"
    assert cli().returncode == 2, "set with no action is a usage error"
    done = cli("role", "support", "codex:gpt-6.1-sol:max", "--repo")
    assert done.returncode == 0 and done.stdout.startswith(
        "Set the support role to codex:gpt-6.1-sol:max for every branch of zz-phase-cli."), done.stdout
    assert phase_line("role support codex:gpt-6.1-sol:max repo", repo) == (
        f"The user's `role` line: {done.stdout.strip()} Confirm it to the user in one line."), "same role, same facts"
    for args, why in ((["role", "boss", "codex"], "roles are main, support"),
                      (["role", "main", "antigravity"], "no kit adapter yet"),
                      (["role", "support"], "Not `/flow role main|support")):
        done = cli(*args)
        assert done.returncode == 3 and why in done.stdout, (args, done.stdout, done.stderr)
    assert cli("role", "support", "default", "--repo").returncode == 0


def pr_gate_skips_the_phases_switched_off(base):
    repo = new_repo(base, "zz-phase-gate")
    git(repo, "switch", "-q", "-c", "feature")
    open(os.path.join(repo, "app.py"), "a").write("y = 2\n")

    def reason(command):
        d = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": repo, "session_id": "test"})
        return d["hookSpecificOutput"]["permissionDecisionReason"] if d else None

    assert "No review recorded" in reason("gh pr create --fill")
    phase_line("phase off self-review", repo)
    assert "validation" in (reason("gh pr create --fill") or ""), "review off, by its old name, leaves the validate gate"
    phase_line("phase off validate", repo)
    assert reason("gh pr create --fill") is None, "both off: nothing to wait for"
    phase_line("phase on review", repo)
    assert "No review recorded" in (reason("gh pr create --fill") or ""), "back on, the gate needs a real stamp again"
    write_stamp(repo, "review")
    assert reason("gh pr create --fill") is None
    phase_line("phase on validate", repo)
    assert "validation" in (reason("gh pr create --fill") or ""), "back on, validate needs a real stamp again"
    write_stamp(repo, "validate")
    assert reason("gh pr create --fill") is None


    # The gate reads the switches of the checkout the PR is opened from, not the session's.
    other = new_repo(base, "zz-phase-other")
    git(other, "switch", "-q", "-c", "feature")
    open(os.path.join(other, "app.py"), "a").write("y = 2\n")
    phase_line("phase off review", other)
    phase_line("phase off validate", other)
    assert reason(f"cd {other} && gh pr create --fill") is None, "the other checkout's switches apply there"
    phase_line("phase off review", repo)
    phase_line("phase on review", repo)
    git(other, "worktree", "add", "-q", "-b", "feat2", os.path.join(base, "zz-phase-other-wt"))
    open(os.path.join(base, "zz-phase-other-wt", "app.py"), "a").write("w = 1\n")
    assert "No review recorded" in (reason(f"cd {os.path.join(base, 'zz-phase-other-wt')} && gh pr create --fill") or ""), \
        "a branch switch doesn't reach another branch of the same repo"

    # An unreadable file in one scope keeps every phase on, the readable ones' too, and the gate says why.
    open(os.path.join(repo, "app.py"), "a").write("z = 3\n")
    phase_line("phase off review", repo)
    phase_line("phase off validate", repo)
    assert reason("gh pr create --fill --draft") is None
    with open(os.path.join(PHASE_STORE, "global.json"), "w") as fh:
        fh.write("[")
    said = reason("gh pr create --fill --draft") or ""
    assert "No review recorded" in said and "Couldn't read" in said, f"an unreadable store means every phase on, said: {said}"


def stop_skips_the_phases_switched_off(base):
    repo = new_repo(base, "zz-phase-stop")
    git(repo, "switch", "-q", "-c", "feature")
    vdir = os.path.expanduser("~/.agents/repos/zz-phase-stop")
    os.makedirs(vdir)
    ran = os.path.join(base, "verify-ran")
    with open(os.path.join(vdir, "verify"), "w") as fh:
        fh.write(f"#!/bin/sh\necho x >> '{ran}'\necho 'ran: pytest'\necho 'FAILED test_app.py'\nexit 1\n")
    os.chmod(os.path.join(vdir, "verify"), 0o755)

    def verify_runs():
        return len(open(ran).read().splitlines()) if os.path.exists(ran) else 0
    spec = subprocess.run([os.path.expanduser("~/.agents/skills/kit-spec/path.sh")], cwd=repo, capture_output=True,
                          text=True).stdout.strip()
    with open(spec, "w") as fh:
        fh.write("# X\n\nGoal: x.\n\n## Acceptance criteria\n1. y — verify: a test\n\n## Change map\n- Ways in: none\n")

    def asked(session, line):
        with open(os.path.join(repo, "app.py"), "a") as fh:
            fh.write(line)
        return stop(RUN + session, repo, [os.path.join(repo, "app.py")]).get("reason", "")

    reason = asked("p1", "y = 2\n")
    assert "FAILED" in reason and "Change map" in reason and verify_runs() == 1, f"both on: {reason}"
    phase_line("phase off verify", repo)
    reason = asked("p2", "breakpoint()\n")
    assert "FAILED" not in reason and verify_runs() == 1, f"verify off: it doesn't run: {reason}"
    assert "Change map" in reason and "Debug leftover" in reason, f"spec on, and the other checks run: {reason}"
    done = subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=repo, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env={**os.environ, "AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE})
    assert verify_runs() == 2, f"run by hand, verify runs whatever the switch: {done.stdout}{done.stderr}"
    phase_line("phase on verify", repo)
    phase_line("phase off spec", repo)
    reason = asked("p3", "<<<<<<< HEAD\n")
    assert "Change map" not in reason and "FAILED" in reason and verify_runs() == 3, f"spec off, verify on: {reason}"
    assert "conflict marker" in reason, f"the other checks run whatever is off: {reason}"


def a_stacked_branch_is_measured_against_its_parent(base):
    repo = new_repo(base, "zz-stacked", branch="main")
    remote = os.path.join(base, "zz-stacked.git")
    git(base, "init", "-q", "--bare", remote)
    git(repo, "remote", "add", "origin", remote)
    git(repo, "push", "-q", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")  # as a clone has it

    def commit(path, text):
        open(os.path.join(repo, path), "w").write(text)
        git(repo, "add", path)
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", path)

    def base_of():
        done = subprocess.run(["python3", H + "review_stamp.py", "base"], cwd=repo, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout.strip()

    def changed():
        done = subprocess.run(["python3", "-c", f"import sys; sys.path.insert(0, {H!r}); import review_stamp; "
                               "print(' '.join(review_stamp.changed_paths()[1]))"], cwd=repo, capture_output=True, text=True)
        return done.stdout.split()

    def leftover(session):
        return "Debug leftover in parent.py" in stop(RUN + session, repo, [os.path.join(repo, "child.py")]).get("reason", "")

    git(repo, "switch", "-q", "-c", "parent")
    commit("parent.py", "breakpoint()\n")
    git(repo, "switch", "-q", "-c", "child")
    commit("child.py", "c = 1\n")
    assert base_of() == "origin/main" and changed() == ["child.py", "parent.py"], "a local-only parent is no evidence"
    assert leftover("k1"), "without a parent the stop hook reads the parent's lines too"

    git(repo, "push", "-q", "origin", "parent")
    assert base_of() == "origin/parent", "a pushed branch in this branch's history is its parent"
    assert changed() == ["child.py"], f"the stamps cover what the child adds: {changed()}"
    assert not leftover("k2"), "nor does the stop hook read the parent's lines"
    triaged = subprocess.run([os.path.join(KIT, "bin", "triage"), "--json"], cwd=repo, capture_output=True, text=True)
    result = json.loads(triaged.stdout)
    assert result["files"] == 1 and result["base"] == "origin/parent", triaged.stdout + triaged.stderr
    said = subprocess.run([os.path.join(KIT, "bin", "triage")], cwd=repo, capture_output=True, text=True).stdout
    assert "Base: origin/parent (" in said, f"triage says which base it used: {said}"

    git(repo, "push", "-q", "-u", "origin", "child")
    commit("child2.py", "d = 1\n")
    assert base_of() == "origin/parent", "the branch's own pushed copy is not its parent"
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/backup")
    assert base_of() == "origin/parent", "a pushed branch at HEAD would leave nothing to review"

    def pr_gate(command):
        said = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": repo, "session_id": "test"})
        return said["hookSpecificOutput"]["permissionDecisionReason"] if said else ""
    target = "targets `main`, but its stamps measure the change against `origin/parent`"
    assert target in pr_gate("gh pr create --title t --body b"), "a PR without --base targets the default branch"
    assert target in pr_gate("gh pr create --base main --title t --body b")
    assert "git config branch.child.agentsBase main" in pr_gate("gh pr create -B main --title t --body b")
    assert target in pr_gate("gh pr create --base parent --base main --title t"), "gh takes the last --base"
    git(repo, "config", "branch.child.gh-merge-base", "parent")
    assert "No review recorded" in pr_gate("gh pr create --title t"), "without --base, gh targets gh-merge-base"
    git(repo, "config", "--unset", "branch.child.gh-merge-base")
    for matching in ("gh pr create --base parent --title t --body b", "gh pr create -B origin/parent --title t",
                     "gh pr create --base=parent --title t", "gh pr create -Bparent --title t",
                     "gh pr create -B=parent --title t", "gh pr create --base parent --title '-Better checks'",
                     "gh pr create --base parent --body '--base=main' -t t"):
        assert "No review recorded" in pr_gate(matching), f"the measured base passes the target check: {matching}"

    assert write_stamp(repo, "review").returncode == 0
    git(repo, "config", "branch.child.agentsBase", "main")
    assert base_of() == "origin/main" and "parent.py" in changed(), "a recorded base wins over the pushed parent"
    assert leftover("k3"), "and the stop hook reads from it"
    stale = subprocess.run(["python3", H + "review_stamp.py", "check"], cwd=repo, capture_output=True, text=True)
    assert stale.returncode == 1, "recording another base makes stamps measured against the old one stale"
    triaged = json.loads(subprocess.run([os.path.join(KIT, "bin", "triage"), "--json"], cwd=repo, capture_output=True,
                                        text=True).stdout)
    assert triaged["base"] == "origin/main" and triaged["files"] == 3, triaged

    git(repo, "config", "branch.child.agentsBase", "parent")
    assert base_of() == "origin/parent", "a recorded branch name is read as its origin copy"
    said = pr_gate("gh pr create --base parent --title t")
    assert "has no validation recorded" in said, f"the record names the target, and the review measured against it counts: {said}"
    for ignored, why in (("gone", "doesn't resolve"), ("child", "names the branch itself"),
                         ("origin/child", "names its own pushed copy"), ("refs/heads/child", "names the branch itself"),
                         ("refs/remotes/origin/child", "names its own pushed copy"), ("HEAD", "names the branch itself"),
                         ("island", "shares no history")):
        if ignored == "island":
            git(repo, "switch", "-q", "--orphan", "island")
            commit("island.py", "i = 1\n")
            git(repo, "switch", "-q", "child")
        git(repo, "config", "branch.child.agentsBase", ignored)
        assert base_of() == "origin/parent", f"a record that {why} is ignored, and detection applies"

    git(repo, "config", "branch.child.agentsBase", "main")
    git(repo, "branch", "-m", "child", "renamed")
    assert base_of() == "origin/main", "the record follows `git branch -m`"
    git(repo, "switch", "-q", "--detach")
    assert base_of() == "origin/main", "a detached HEAD has no parent to find"
    git(repo, "switch", "-q", "-c", "tracked", "--track", "origin/parent")
    commit("tracked.py", "t = 1\n")
    assert base_of() == "origin/parent", "a branch started from its pushed parent tracks it, which is evidence, not its own copy"
    git(repo, "config", "branch.tracked.agentsBase", "parent")
    assert base_of() == "origin/parent", "and recording that parent still counts"
    git(repo, "branch", "feat/p", "origin/parent")
    git(repo, "remote", "add", "feat", remote)  # a remote named like the branch's prefix doesn't make it remote
    git(repo, "config", "branch.tracked.agentsBase", "feat/p")
    assert base_of() == "feat/p", "a recorded local branch, with no pushed copy, is the base"
    said = pr_gate("gh pr create --base p --title t")
    assert "against `feat/p`" in said and "pass `--base feat/p`" in said, f"only a remote's name is stripped: {said}"
    assert "No review recorded" in pr_gate("gh pr create --base feat/p --title t")
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "renamed")
    assert git(repo, "config", "--get-regexp", r"branch\.renamed\.").stdout == "", "and goes with `git branch -D`"


# --- orphaned processes burning CPU ----------------------------------------------------------

SPIN = "/Users/me/bin/spin"
ORPHAN_NOTICE = "Orphaned processes"


def orphan_row(pid, pgid=7000, ppid=1, up="10:00", cpu="10:00.00", title=SPIN, name="spin", args="--fast", started="Wed Nov  4 08:00:00 2026"):
    """One process as a fake `ps` lists it. The default is one busy orphan, a whole core for ten minutes."""
    return {"pid": pid, "pgid": pgid, "ppid": ppid, "up": up, "cpu": cpu, "title": title, "name": name, "args": args, "started": started}


def fake_processes(base, rows, jobs=()):
    """The env of a stop that sees `rows` through a fake `ps`, and `jobs` as launchd's pids through a fake `launchctl`,
    each recording its calls. Called again, it changes what they list. Like the real `ps`, the fake prints arguments
    only to whoever asks for the command line, and an executable's own name to whoever asks for `ucomm`."""
    fakes = os.path.join(base, "fakes")
    os.makedirs(fakes, exist_ok=True)
    columns = "{pid:>6} {ppid:>5} {pgid:>5} {up:>11} {cpu:>10} {started}     "
    for name, tail in (("ps-comm", "{title}"), ("ps-args", "{title} {args}")):
        with open(os.path.join(fakes, name), "w") as fh:
            fh.writelines((columns + tail).format(**row) + "\n" for row in rows)
    with open(os.path.join(fakes, "ps-names"), "w") as fh:
        fh.writelines("{pid:>6} {name:<16}\n".format(**row) for row in rows)
    with open(os.path.join(fakes, "launchctl-list"), "w") as fh:
        fh.write("PID\tStatus\tLabel\n-\t0\tcom.example.idle\n" + "".join(f"{pid}\t0\tcom.example.job{pid}\n" for pid in jobs))
    fake_tool(fakes, "ps", f'echo "ps LC_ALL=$LC_ALL $*" >> "{fakes}/calls"\n'
              f'case "$*" in *command=*|*args=*) /bin/cat "{fakes}/ps-args" ;; *ucomm=*) /bin/cat "{fakes}/ps-names" ;; *) /bin/cat "{fakes}/ps-comm" ;; esac')
    fake_tool(fakes, "launchctl", f'echo "launchctl $*" >> "{fakes}/calls"\n/bin/cat "{fakes}/launchctl-list"')
    return {"PATH": f"{fakes}:{os.environ['PATH']}", "AGENTS_STATE_DIR": os.path.join(base, "orphan-state"),
            "AGENTS_LOG_DIR": os.path.join(base, "orphan-logs")}


def fake_tool(folder, name, body):
    path = os.path.join(folder, name)
    with open(path, "w") as fh:
        fh.write(f"#!/bin/sh\n{body}\n")
    os.chmod(path, 0o755)


def orphan_stop(base, env, session="orphans", **payload):
    """A stop with no edits outside a git repository, unless the payload says otherwise. Its output, as a dict."""
    done = subprocess.run(["python3", H + "stop_checks.py"], cwd=base, capture_output=True, text=True,
                          input=json.dumps({"session_id": RUN + session, "cwd": base, **payload}),
                          env={**os.environ, "AGENTS_TEST": "1", **env})
    assert done.returncode == 0, done
    return json.loads(done.stdout) if done.stdout.strip() else {}


def orphan_notice(base, env, **payload):
    return orphan_stop(base, env, **payload).get("systemMessage", "")


def fake_calls(base):
    try:
        return open(os.path.join(base, "fakes", "calls")).read().splitlines()
    except FileNotFoundError:
        return []


def orphan_log(base, decision):
    try:
        lines = open(os.path.join(base, "orphan-logs", "hooks.jsonl")).read().splitlines()
    except FileNotFoundError:
        return []
    return [entry["detail"] for entry in map(json.loads, lines) if entry["decision"] == decision]


def forget_reports(base):
    shutil.rmtree(os.path.join(base, "orphan-state"), ignore_errors=True)


def a_group_of_orphans_burning_cpu_gets_a_notice(base):
    # The incident: 54 loops at 24% each, under each other's contention, for almost four hours.
    loops = [orphan_row(7000 + i, up="03:46:25", cpu="54:20.40", title="/bin/zsh", name="zsh") for i in range(54)]
    notice = orphan_notice(base, fake_processes(base, loops))
    assert ORPHAN_NOTICE in notice and "Group 7000" in notice and "54 processes" in notice and "13.0 cores" in notice, notice
    assert "`zsh`" in notice and re.search(r"pid 70[0-5]\d\b", notice), notice
    assert f"-x -U {os.getuid()} " in fake_calls(base)[0], ("only the user's own processes", fake_calls(base))

    forget_reports(base)
    single = orphan_notice(base, fake_processes(base, [orphan_row(8000, pgid=8000, up="02-23:22:14", cpu="4282:14.00")]))
    assert "Group 8000" in single and "1 process," in single and "1.0 cores" in single and "pid 8000" in single, single

    forget_reports(base)
    edge = [orphan_row(8100, pgid=8100, up="05:00", cpu="2:30.00")]
    assert "0.5 cores" in orphan_notice(base, fake_processes(base, edge)), "exactly the threshold, after exactly 5 minutes"

    forget_reports(base)
    many_small = [orphan_row(8200 + i, pgid=8200, cpu="2:00.00") for i in range(3)]
    assert "0.6 cores" in orphan_notice(base, fake_processes(base, many_small)), "a group's orphans add up"

    forget_reports(base)
    a_path_with_spaces = [orphan_row(8300, pgid=8300, name="spin fast")]
    assert "`spin_fast`" in orphan_notice(base, fake_processes(base, a_path_with_spaces))


def assert_warns_but_for(base, jobs=(), **condition):
    """The same orphan warns, then doesn't once it meets the one condition."""
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [orphan_row(7001)])), "the control warns"
    forget_reports(base)
    quiet = orphan_stop(base, fake_processes(base, [orphan_row(7001, **condition)], jobs=jobs))
    assert quiet == {}, (condition, jobs, quiet)


def an_idle_orphan_gets_no_notice(base):
    assert_warns_but_for(base, cpu="4:59.00")


def a_young_orphan_gets_no_notice(base):
    assert_warns_but_for(base, up="04:59", cpu="04:59.00")


def a_launchd_job_gets_no_notice(base):
    assert_warns_but_for(base, jobs=[7001])
    assert any(call.startswith("launchctl list") for call in fake_calls(base))
    # Without the job, what's left of its group is under the threshold.
    forget_reports(base)
    rows = [orphan_row(7001), orphan_row(7002, cpu="1:00.00")]
    assert orphan_stop(base, fake_processes(base, rows, jobs=[7001])) == {}


def an_app_or_system_process_gets_no_notice(base):
    for folder in ("/System/", "/Applications/", "/Library/"):
        forget_reports(base)
        assert_warns_but_for(base, title=folder + "Some App/Contents/MacOS/some app")
    forget_reports(base)
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [orphan_row(7001, title="/Users/me/Library/spin")])), \
        "the folder at the root, not any folder of that name"
    # A shell command's tools live under those folders too: Apple's stock python3 does.
    for tool in ("/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Pyth…",
                 "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3", "/Library/Java/JavaVirtualMachines/jdk/bin/java",
                 "/Applications/Xcode.app/Contents/Developer/usr/bin/python3",
                 "/Applications/Xcode-beta.app/Contents/Developer/usr/bin/python3"):
        forget_reports(base)
        assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [orphan_row(7001, title=tool)])), tool


def a_process_with_a_living_parent_gets_no_notice(base):
    assert_warns_but_for(base, ppid=4242)


def a_pure_orphan_group_is_stopped_by_its_group_id(base):
    rows = [orphan_row(7001), orphan_row(7002), orphan_row(7003, cpu="0:01.00")]  # an idle orphan is still an orphan
    notice = orphan_notice(base, fake_processes(base, rows))
    assert "3 processes" in notice and "`kill -TERM -7000`" in notice and "share" not in notice, notice


def notice_has_one_more(notice):
    assert "and 1 more orphan" in notice and "more orphans" not in notice, notice
    return True


def a_group_id_of_one_or_less_is_never_killed_as_a_group(base):
    # `kill -TERM -1` would end every process of the user.
    for pgid in (0, 1):
        forget_reports(base)
        notice = orphan_notice(base, fake_processes(base, [orphan_row(7001, pgid=pgid)]))
        assert f"Group {pgid}:" in notice and "`kill -TERM 7001`" in notice and "kill -TERM -" not in notice, notice


def a_mixed_group_is_stopped_by_its_orphans_pids(base):
    for other in (orphan_row(7100, ppid=4242), orphan_row(7100, up="01:00", cpu="0:01.00"),
                  orphan_row(7100, title="/Applications/Some.app/Contents/MacOS/Some")):
        forget_reports(base)
        rows = [orphan_row(7001), orphan_row(7002), other]
        notice = orphan_notice(base, fake_processes(base, rows))
        assert "2 orphaned processes" in notice and "`kill -TERM 7001 7002`" in notice, notice
        assert "Other processes share this group" in notice and "kill -TERM -" not in notice and "7100" not in notice, notice

    forget_reports(base)
    rows = [orphan_row(7000 + i) for i in range(1, 13)] + [orphan_row(7100, ppid=4242)]
    notice = orphan_notice(base, fake_processes(base, rows))
    listed = " ".join(str(7000 + i) for i in range(1, 11))
    assert "12 orphaned processes" in notice and f"`kill -TERM {listed}`" in notice and "and 2 more" in notice, notice
    assert "7011" not in notice and "7012" not in notice, notice

    forget_reports(base)
    rows = [orphan_row(7000 + i) for i in range(1, 12)] + [orphan_row(7100, ppid=4242)]
    assert notice_has_one_more(orphan_notice(base, fake_processes(base, rows)))

    # A launchd job in the group is another process the group kill would end.
    forget_reports(base)
    rows = [orphan_row(7001), orphan_row(7002)]
    notice = orphan_notice(base, fake_processes(base, rows, jobs=[7002]))
    assert "1 orphaned process," in notice and "`kill -TERM 7001`" in notice and "Other processes share this group" in notice, notice


def the_notice_and_the_log_keep_a_command_line_out(base):
    secret = "hunter2-s3cr3t-value"
    rows = [orphan_row(7001, args=f"--password={secret} --other {secret}")]
    env = fake_processes(base, rows)
    output = orphan_stop(base, env)
    assert ORPHAN_NOTICE in output.get("systemMessage", ""), output
    assert secret not in json.dumps(output) and "--password" not in json.dumps(output), output
    log_text = open(os.path.join(base, "orphan-logs", "hooks.jsonl")).read()
    assert secret not in log_text and "--password" not in log_text and SPIN not in log_text and "spin" not in log_text, log_text
    assert orphan_log(base, "orphan-cpu") == ["pgid=7000 processes=1 cores=1.0"], log_text
    assert "command=" not in fake_calls(base)[0] and "args=" not in fake_calls(base)[0], "the hook never reads a command line"

    # What a process calls itself is its own to set, and macOS's `comm` prints it: a real `exec -a` printed this shape.
    forget_reports(base)
    titled = [orphan_row(7001, title=f"myworker --token={secret}", name="sleep")]
    env = fake_processes(base, titled)
    output = orphan_stop(base, env)
    assert "`sleep`" in output.get("systemMessage", "") and secret not in json.dumps(output), output
    assert secret not in open(os.path.join(base, "orphan-logs", "hooks.jsonl")).read()
    assert any(call.endswith("-o pid=,ucomm= -p 7001") for call in fake_calls(base)), fake_calls(base)

    forget_reports(base)
    named = orphan_notice(base, fake_processes(base, [orphan_row(7001, name="`touch x`\x1b[2J; spin")]))
    assert "`_touch_x___2J__spin`" in named and "\x1b" not in named, named


def a_notice_goes_out_without_the_name_when_ps_cant_say(base):
    env = fake_processes(base, [orphan_row(7001)])
    fakes = os.path.join(base, "fakes")
    fake_tool(fakes, "ps", f'case "$*" in *ucomm=*) exit 3 ;; *) /bin/cat "{fakes}/ps-comm" ;; esac')
    assert "`unknown` (pid 7001)" in orphan_notice(base, env)
    assert orphan_log(base, "orphan-check-failed") == ["ps: exit 3"]

    # Exited since the listing: `ps` then exits non-zero, or prints nothing or half a row.
    forget_reports(base)
    fake_tool(fakes, "ps", f'case "$*" in *ucomm=*) echo "  7001" ;; *) /bin/cat "{fakes}/ps-comm" ;; esac')
    assert "`unknown` (pid 7001)" in orphan_notice(base, env)

    # A row of another shape is no name, and no reason to lose the stop.
    forget_reports(base)
    fake_tool(fakes, "ps", f'case "$*" in *ucomm=*) echo "unexpected output" ;; *) /bin/cat "{fakes}/ps-comm" ;; esac')
    assert "`unknown` (pid 7001)" in orphan_notice(base, env)


def a_notice_asks_the_name_of_each_groups_busiest_only(base):
    rows = [orphan_row(7001, cpu="1:00.00"), orphan_row(7002), orphan_row(7003, cpu="2:00.00"), orphan_row(7100, pgid=7100, name="other")]
    notice = orphan_notice(base, fake_processes(base, rows))
    lookups = [call for call in fake_calls(base) if "ucomm=" in call]
    assert len(lookups) == 1 and lookups[0].endswith(("-p 7002,7100", "-p 7100,7002")), lookups
    assert "(pid 7002)" in notice and "`other` (pid 7100)" in notice, notice


def a_group_is_reported_once_on_the_machine(base):
    env = fake_processes(base, [orphan_row(7001)])
    first, second = os.path.join(base, "tmp1"), os.path.join(base, "tmp2")
    os.makedirs(first), os.makedirs(second)
    assert ORPHAN_NOTICE in orphan_notice(base, {**env, "TMPDIR": first}, session="one")
    assert orphan_stop(base, {**env, "TMPDIR": first}, session="one") == {}, "the same session"
    assert orphan_stop(base, {**env, "TMPDIR": first}, session="two") == {}, "another session"
    assert orphan_stop(base, {**env, "TMPDIR": second}, session="three") == {}, "another TMPDIR"
    assert orphan_stop(base, {**env, "TMPDIR": second}, session="four", stop_hook_active=True) == {}, "another kind of stop"


def a_reused_group_id_is_a_new_group(base):
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [orphan_row(7001)]))
    env = fake_processes(base, [orphan_row(7001, started="Thu Nov  5 09:00:00 2026")])
    assert ORPHAN_NOTICE in orphan_notice(base, env), "the same id with a new start time"
    assert orphan_stop(base, env) == {}


def a_group_is_reported_again_once_its_earliest_member_exits(base):
    older, younger = orphan_row(7001, up="20:00", started="Wed Nov  4 08:00:00 2026"), orphan_row(7002, started="Wed Nov  4 08:10:00 2026")
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [younger, older]))
    assert orphan_stop(base, fake_processes(base, [younger, older])) == {}
    # Its earliest member is who counts, whatever order `ps` lists them in, and an orphan or not.
    assert orphan_stop(base, fake_processes(base, [older, younger])) == {}
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [younger]))
    assert orphan_stop(base, fake_processes(base, [younger])) == {}

    forget_reports(base)
    parent = orphan_row(7100, ppid=4242, up="01:00:00", cpu="0:01.00", started="Wed Nov  4 07:00:00 2026")
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [parent, younger]))
    assert orphan_stop(base, fake_processes(base, [parent, younger])) == {}
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [younger])), "a member that wasn't an orphan counts too"


def a_stop_whose_notice_never_left_the_buffer_reports_the_group_again(base):
    env = fake_processes(base, [orphan_row(7001)])
    payload = json.dumps({"session_id": RUN + "unflushed", "cwd": base})
    code = ("import io\nclass DiesOnFlush(io.StringIO):\n    def flush(self):\n        os._exit(9)\n"
            "sys.stdout = DiesOnFlush()\nsys.exit(s.main())")
    died = in_hooks(code, base, env, payload)
    assert died.returncode == 9, died
    assert not os.path.exists(os.path.join(env["AGENTS_STATE_DIR"], "orphan-cpu")), "marked before the notice was out"


def a_stop_killed_before_its_notice_reports_the_group_again(base):
    env = fake_processes(base, [orphan_row(7001)])
    payload = json.dumps({"session_id": RUN + "killed", "cwd": base})
    died = in_hooks("def killed(*args, **kwargs):\n    os._exit(9)\ns.block = killed\nsys.exit(s.main())", base, env, payload)
    assert died.returncode == 9 and died.stdout == "", died
    assert ORPHAN_NOTICE in orphan_notice(base, env, session="next"), "nothing was shown, so nothing is marked"
    assert orphan_stop(base, env, session="next") == {}


def the_reported_groups_are_kept_in_the_state_directory(base):
    env = fake_processes(base, [orphan_row(7001)])
    home, tmp = os.path.join(base, "home"), os.path.join(base, "tmp")
    os.makedirs(home), os.makedirs(tmp)
    assert ORPHAN_NOTICE in orphan_notice(base, {**env, "AGENTS_STATE_DIR": "", "HOME": home, "TMPDIR": tmp})
    assert len(os.listdir(os.path.join(home, ".agents", "monitors", "state", "orphan-cpu"))) == 1
    assert not os.path.exists(os.path.join(tmp, "agent-hooks", "orphan-cpu"))


def a_mark_that_cant_be_written_reports_the_group_again(base):
    env = fake_processes(base, [orphan_row(7001)])
    os.makedirs(env["AGENTS_STATE_DIR"])
    open(os.path.join(env["AGENTS_STATE_DIR"], "orphan-cpu"), "w").close()
    assert ORPHAN_NOTICE in orphan_notice(base, env)
    assert ORPHAN_NOTICE in orphan_notice(base, env), "reporting again beats losing the warning"
    failures = orphan_log(base, "orphan-mark-failed")
    assert len(failures) == 2 and failures[0].startswith("pgid=7000 "), failures


def the_orphan_notice_reaches_every_kind_of_stop(base):
    env = fake_processes(base, [orphan_row(7001)])

    # Outside a git repository, with no edits.
    output = orphan_stop(base, env)
    assert ORPHAN_NOTICE in output["systemMessage"] and "decision" not in output, output

    # The stop after an automatic continuation, with an edit pending that it mustn't check.
    forget_reports(base)
    repo = new_repo(base, "zz-agents-no-overlay")
    app = os.path.join(repo, "app.py")
    open(app, "a").write("breakpoint()\n")
    record_edits(RUN + "orphan-active", repo, [app])
    output = orphan_stop(base, env, session="orphan-active", cwd=repo, stop_hook_active=True)
    assert ORPHAN_NOTICE in output["systemMessage"] and "decision" not in output, output

    # A block, whose reason and notice both come through.
    forget_reports(base)
    output = orphan_stop(base, env, session="orphan-active", cwd=repo)
    assert output["decision"] == "block" and "Debug leftover" in output["reason"], output
    assert ORPHAN_NOTICE in output["systemMessage"] and ORPHAN_NOTICE not in output["reason"], output
    assert orphan_stop(base, env, session="orphan-active-2", cwd=repo) == {}, "shown next to a block, it counts as reported"

    # A clean turn with edits.
    forget_reports(base)
    open(app, "w").write("y = 2\n")
    record_edits(RUN + "orphan-clean", repo, [app])
    output = orphan_stop(base, env, session="orphan-clean", cwd=repo)
    assert ORPHAN_NOTICE in output["systemMessage"] and "decision" not in output, output


def the_orphan_notice_sits_next_to_the_fresh_session_notices(base):
    env = fake_processes(base, [orphan_row(7001)])
    repo = new_repo(base)
    git(repo, "switch", "-q", "-c", "feat/big")
    phase = os.path.join(repo, ".git", "agents", "phase", "feat~big.json")
    os.makedirs(os.path.dirname(phase))
    json.dump({"label": "PR open"}, open(phase, "w"))
    transcript = os.path.join(base, "big.jsonl")
    usage = {"input_tokens": 10, "cache_read_input_tokens": 299_990, "cache_creation_input_tokens": 0, "output_tokens": 5}
    open(transcript, "w").write(json.dumps({"type": "assistant", "message": {"usage": usage}}) + "\n")
    output = orphan_stop(base, env, session="orphan-big", cwd=repo, transcript_path=transcript)
    assert "300K" in output["systemMessage"] and ORPHAN_NOTICE in output["systemMessage"] and "decision" not in output, output

    # The notice of a session moving on to another change only speaks when the one above doesn't: this one must not hush it.
    forget_reports(base)
    json.dump({"label": "review"}, open(phase, "w"))
    assert ORPHAN_NOTICE in orphan_notice(base, env, session="orphan-next", cwd=repo, transcript_path=transcript)
    forget_reports(base)
    git(repo, "switch", "-q", "-c", "feat/other")
    moved = orphan_notice(base, env, session="orphan-next", cwd=repo, transcript_path=transcript)
    assert "moved on to" in moved and ORPHAN_NOTICE in moved, moved


def a_ps_that_fails_leaves_the_stop_working(base):
    repo = new_repo(base, "zz-agents-no-overlay")
    app = os.path.join(repo, "app.py")
    open(app, "a").write("breakpoint()\n")
    env = fake_processes(base, [orphan_row(7001)])
    fakes = os.path.join(base, "fakes")
    for body, expected in (("exit 3", "ps: exit 3"), ("exec /bin/sleep 8", "ps: timed out after 2s"),
                           ("echo 'no such table'; echo 'an error: ===='", "ps: unexpected listing, 2 of 2 rows unparseable")):
        fake_tool(fakes, "ps", body)
        shutil.rmtree(os.path.join(base, "orphan-logs"), ignore_errors=True)
        assert orphan_stop(base, env) == {}, body
        assert orphan_log(base, "orphan-check-failed") == [expected], body
        record_edits(RUN + "orphan-failed", repo, [app])
        output = orphan_stop(base, env, session="orphan-failed", cwd=repo)
        assert "Debug leftover" in output["reason"], (body, output)

    # One row of another shape: it could be a member of a group, whose kill would then end what no line reported.
    fake_processes(base, [orphan_row(7001)])
    fake_tool(fakes, "ps", f'echo "not a row"\n/bin/cat "{fakes}/ps-comm"')
    shutil.rmtree(os.path.join(base, "orphan-logs"), ignore_errors=True)
    assert orphan_stop(base, env) == {}
    assert orphan_log(base, "orphan-check-failed") == ["ps: unexpected listing, 1 of 2 rows unparseable"]

    # Bytes that aren't text are still a row.
    forget_reports(base)
    fake_tool(fakes, "ps", f"""case "$*" in *ucomm=*) /bin/cat "{fakes}/ps-names" ;; *) printf '  7001     1  7000       10:00   10:00.00 Wed Nov  4 08:00:00 2026 /tmp/\\377spin\\n' ;; esac""")
    assert ORPHAN_NOTICE in orphan_notice(base, env)

    # An empty listing can't be true: `ps` lists at least the hook that ran it.
    forget_reports(base)
    fake_tool(fakes, "ps", "exit 0")
    shutil.rmtree(os.path.join(base, "orphan-logs"), ignore_errors=True)
    assert orphan_stop(base, env) == {}
    assert orphan_log(base, "orphan-check-failed") == ["ps: unexpected listing, 0 of 0 rows unparseable"]

    # Missing altogether.
    only_git = os.path.join(base, "only-git")
    os.makedirs(only_git)
    os.symlink(shutil.which("git"), os.path.join(only_git, "git"))
    shutil.rmtree(os.path.join(base, "orphan-logs"), ignore_errors=True)
    done = in_hooks("sys.exit(s.main())", base, {**env, "PATH": only_git}, json.dumps({"session_id": RUN + "no-ps", "cwd": base}))
    assert done.returncode == 0 and done.stdout == "", done
    assert [line.split(":")[0] for line in orphan_log(base, "orphan-check-failed")] == ["ps"], orphan_log(base, "orphan-check-failed")


def a_launchd_job_that_died_of_a_signal_is_still_a_row(base):
    env = fake_processes(base, [orphan_row(7001)])
    fake_tool(os.path.join(base, "fakes"), "launchctl", """printf 'PID\\tStatus\\tLabel\\n-\\t-9\\tcom.example.killed\\n7001\\t0\\tcom.example.job\\n'""")
    assert orphan_stop(base, env) == {}
    assert orphan_log(base, "orphan-check-failed") == []


def a_launchctl_that_fails_reports_nothing(base):
    env = fake_processes(base, [orphan_row(7001)])
    fakes = os.path.join(base, "fakes")
    for body, expected in (("exit 3", "launchctl: exit 3"), ("exec /bin/sleep 8", "launchctl: timed out after 2s"),
                           ("echo 'PID Status Label'; echo 'not a job list'; echo 'at all'", "launchctl: unexpected listing, 2 of 2 rows unparseable"),
                           ("echo 'PID Status Label'; echo '7001 0 com.example.job'; echo 'not a row'", "launchctl: unexpected listing, 1 of 2 rows unparseable"),
                           ("echo 'PID Status Label'", "launchctl: unexpected listing, 0 of 0 rows unparseable"),
                           ("echo 'PID Status Label'; echo '7001 running com.example.job'", "launchctl: unexpected listing, 1 of 1 rows unparseable"),
                           # Without its header, the first line read as one would drop a job.
                           ("echo '7001 0 com.example.job'; echo '7002 0 com.example.other'", "launchctl: unexpected listing, 0 of 1 rows unparseable")):
        fake_tool(fakes, "launchctl", body)
        shutil.rmtree(os.path.join(base, "orphan-logs"), ignore_errors=True)
        assert orphan_stop(base, env) == {}, body
        assert orphan_log(base, "orphan-check-failed") == [expected], body
        assert not os.path.exists(os.path.join(env["AGENTS_STATE_DIR"], "orphan-cpu")), body

    # Once it works again, the group was never reported.
    fake_processes(base, [orphan_row(7001)])
    assert ORPHAN_NOTICE in orphan_notice(base, env)

    # Missing altogether.
    forget_reports(base)
    only_ps = os.path.join(base, "only-ps")
    os.makedirs(only_ps)
    os.symlink(os.path.join(fakes, "ps"), os.path.join(only_ps, "ps"))
    os.symlink(shutil.which("git"), os.path.join(only_ps, "git"))
    shutil.rmtree(os.path.join(base, "orphan-logs"), ignore_errors=True)
    done = in_hooks("sys.exit(s.main())", base, {**env, "PATH": only_ps}, json.dumps({"session_id": RUN + "no-launchctl", "cwd": base}))
    assert done.returncode == 0 and done.stdout == "", done
    assert [line.split(":")[0] for line in orphan_log(base, "orphan-check-failed")] == ["launchctl"], orphan_log(base, "orphan-check-failed")


def launchctl_runs_only_for_a_group_over_the_threshold(base):
    idle = [orphan_row(7001, cpu="1:00.00"), orphan_row(7100, pgid=7100, ppid=4242), orphan_row(7200, pgid=7200, up="04:00")]
    assert orphan_stop(base, fake_processes(base, idle)) == {}
    calls = fake_calls(base)
    assert len(calls) == 1 and calls[0].startswith("ps LC_ALL=C "), calls

    # Nor once the group was reported: what's left to decide on a later stop is nothing.
    assert ORPHAN_NOTICE in orphan_notice(base, fake_processes(base, [orphan_row(7001)]))
    os.remove(os.path.join(base, "fakes", "calls"))
    assert orphan_stop(base, fake_processes(base, [orphan_row(7001)])) == {}
    assert len(fake_calls(base)) == 1 and fake_calls(base)[0].startswith("ps "), fake_calls(base)


def a_notice_names_at_most_five_groups(base):
    groups = [orphan_row(7000 + i, pgid=7000 + i, cpu=f"{4 + i}:00.00") for i in range(1, 7)]
    env = fake_processes(base, groups)
    notice = orphan_notice(base, env)
    assert re.findall(r"Group (\d+)", notice) == ["7006", "7005", "7004", "7003", "7002"], notice
    assert "1 more group" in notice, notice
    assert len(orphan_log(base, "orphan-cpu")) == 5
    notice = orphan_notice(base, env)
    assert re.findall(r"Group (\d+)", notice) == ["7001"] and "more group" not in notice, "the one left out wasn't reported yet"
    assert orphan_stop(base, env) == {}


def the_real_ps_listing_parses(base):
    env = fake_processes(base, [])
    env["PATH"] = "/usr/bin:/bin"  # the system's own ps, past the suite's fakes
    # A process of known figures, idle for its two seconds, tells the columns apart: nothing here spins.
    sleeper = subprocess.Popen(["/bin/sleep", "20"], start_new_session=True)
    try:
        time.sleep(2)
        code = (f"me = [p for p in s.listed_processes({{}}) if p['pid'] == {sleeper.pid}][0]\n"
                f"print(me['ppid'], me['pgid'], me['up'], me['share'], s.process_names({{}}, [{sleeper.pid}])[{sleeper.pid}], me['title'], me['started'])")
        tokyo, new_york = (in_hooks(code, base, {**env, "TZ": zone}) for zone in ("Asia/Tokyo", "America/New_York"))
    finally:
        sleeper.kill()
        sleeper.wait()
    ppid, pgid, up, share, name, title, *started = tokyo.stdout.split()
    assert (int(ppid), int(pgid), name, os.path.basename(title)) == (os.getpid(), sleeper.pid, "sleep", "sleep"), tokyo
    assert 2 <= float(up) < 20 and float(share) < 0.5, tokyo
    assert new_york.stdout.split()[5:] == [title, *started], ("a timezone must not move a group's marker", tokyo, new_york)
    assert orphan_log(base, "orphan-check-failed") == [], "every row of a real listing has the shape expected"


# --- prune_daily ------------------------------------------------------------------------------
STDIN_KIND = "import os; s, n = os.fstat(0), os.stat(os.devnull); print('null' if (s.st_dev, s.st_ino) == (n.st_dev, n.st_ino) else 'other')"


def prune_daily_kit(base, then=""):
    """A copy of prune_daily.py whose bin/prune-merged is a stand-in: each run appends its arguments, directory, prompt
    settings and what its stdin is to base/prune-runs, prints `run <n>`, then runs the shell code `then`. (The hook, the record.)"""
    kit = os.path.join(base, "kit")
    os.makedirs(os.path.join(kit, "hooks"))
    os.makedirs(os.path.join(kit, "bin"))
    for script in ("prune_daily.py", "hooklog.py", "process_group.py"):
        shutil.copy(H + script, os.path.join(kit, "hooks", script))
    record = os.path.join(base, "prune-runs")
    stub = os.path.join(kit, "bin", "prune-merged")
    with open(stub, "w") as fh:
        fh.write(f'#!/bin/sh\necho "$* | $PWD | $GIT_TERMINAL_PROMPT $GH_PROMPT_DISABLED | stdin=$(python3 -c "{STDIN_KIND}") | pid=$$" >> {record}\n'
                 f'echo "run $(wc -l < {record} | tr -d " ")"\n{then}\n')
    os.chmod(stub, 0o755)
    return os.path.join(kit, "hooks", "prune_daily.py"), record


def prune_daily(hook, cwd, session="s1"):
    """The hook called as a harness calls it at a session start."""
    return subprocess.run(["python3", hook], input=json.dumps({"session_id": RUN + session, "cwd": cwd,
                                                               "hook_event_name": "SessionStart", "source": "startup"}),
                          capture_output=True, text=True, timeout=30)


def prune_runs(record, at_least=0, settle=1.0):
    """Each run the stand-in recorded, once there are at_least and no new one has come for `settle` seconds."""
    lines, deadline = None, time.time() + 15
    while time.time() < deadline:
        now = open(record).read().splitlines() if os.path.exists(record) else []
        if now == lines and len(now) >= at_least:
            return now
        lines = now
        time.sleep(settle)
    return lines


def prune_daily_log(decision=None):
    """The hook log's prune_daily lines, of one decision when given."""
    log = os.path.expanduser("~/.agents/logs/hooks.jsonl")
    lines = [json.loads(line) for line in open(log)] if os.path.exists(log) else []
    return [e for e in lines if e["hook"] == "prune_daily" and decision in (None, e["decision"])]


def repo_with_a_worktree(base, name="shop", worktree=True, origin_head=True):
    """A checkout on trunk whose origin is a local bare repo, with origin/HEAD and a linked worktree on feature unless
    told otherwise: (checkout, worktree)."""
    main = new_repo(base, name)
    origin = os.path.join(base, name + "-origin.git")
    git(base, "init", "-q", "--bare", "-b", "trunk", origin)
    git(main, "remote", "add", "origin", origin)
    git(main, "push", "-q", "-u", "origin", "trunk")
    if origin_head:
        git(main, "remote", "set-head", "origin", "trunk")
    tree = os.path.join(base, name + "-feature")
    if worktree:
        git(main, "worktree", "add", "-q", "-b", "feature", tree, "trunk")
    return main, tree


def prune_daily_starts_a_run_once_a_day(base):
    hook, record = prune_daily_kit(base)
    main, _ = repo_with_a_worktree(base, "my shop ñ")
    agents = os.path.join(main, ".git", "agents")
    stamp, output = os.path.join(agents, "prune-daily.stamp"), os.path.join(agents, "prune-daily.log")
    first = prune_daily(hook, main)
    assert (first.returncode, first.stdout, first.stderr) == (0, "", ""), first
    runs = prune_runs(record, 1)
    assert len(runs) == 1, runs
    assert runs[0].startswith(f"--worktrees-only | {os.path.realpath(main)} | 0 1 | stdin=null | "), runs
    assert open(output).read() == "run 1\n", "the run's output goes to the repository's log"
    assert [e["cwd"] for e in prune_daily_log("started")] == [main], prune_daily_log()
    again = prune_daily(hook, main, "s2")
    assert (again.returncode, again.stdout, again.stderr) == (0, "", "") and len(prune_runs(record)) == 1, \
        "a second session that day starts nothing"
    os.utime(stamp, (time.time() - 23 * 3600,) * 2)
    prune_daily(hook, main, "s23")
    assert len(prune_runs(record)) == 1, "23 hours after the start is still the same day"
    os.utime(stamp, (time.time() - 25 * 3600,) * 2)
    prune_daily(hook, main, "s3")
    assert len(prune_runs(record, 2)) == 2 and open(output).read() == "run 2\n", "a day later it runs again, over the last log"
    os.utime(stamp, (time.time() + 3600,) * 2)  # a clock set back since the last start
    prune_daily(hook, main, "s4")
    assert len(prune_runs(record, 3)) == 3, "a stamp dated in the future counts as old"
    assert len(prune_daily_log("started")) == 3, prune_daily_log()


def prune_daily_runs_from_a_worktree_on_the_main_checkouts_stamp(base):
    main, here = repo_with_a_worktree(base)
    done = os.path.join(base, "shop-done")
    git(main, "worktree", "add", "-q", "-b", "done", done, "trunk")  # in origin/trunk: the real prune-merged removes it
    admin = os.path.join(main, ".git", "worktrees", "shop-done")
    for name in ("HEAD", "index", os.path.join("logs", "HEAD")):  # unused for two hours: no session may be working there
        if os.path.exists(os.path.join(admin, name)):
            os.utime(os.path.join(admin, name), (time.time() - 7200,) * 2)
    started = run_hook("prune_daily.py", {"session_id": RUN + "pw1", "cwd": here})
    assert started is None, started
    output = os.path.join(main, ".git", "agents", "prune-daily.log")
    deadline = time.time() + 60
    while time.time() < deadline and not (os.path.exists(output) and os.path.exists(done) is False and "runs there" in open(output).read()):
        time.sleep(0.2)
    text = open(output).read() if os.path.exists(output) else ""
    assert f"removed {os.path.realpath(done)}" in text and not os.path.exists(done), text
    assert f"kept {os.path.realpath(here)}: this command runs there" in text and os.path.isdir(here), text
    assert os.path.exists(os.path.join(main, ".git", "agents", "prune-daily.stamp")), "the stamp is the repository's"
    assert not os.path.exists(os.path.join(main, ".git", "worktrees", "shop-feature", "agents")), "not the worktree's own"
    assert run_hook("prune_daily.py", {"session_id": RUN + "pw2", "cwd": main}) is None
    assert len(prune_daily_log("started")) == 1, f"the main checkout shares the worktree's stamp: {prune_daily_log()}"


def prune_daily_starts_nothing_where_it_cannot_prune(base):
    hook, record = prune_daily_kit(base)
    plain = os.path.join(base, "plain")
    os.makedirs(plain)
    bare = os.path.join(base, "bare.git")
    git(base, "init", "-q", "--bare", bare)
    no_head, _ = repo_with_a_worktree(base, "nohead", origin_head=False)
    alone, _ = repo_with_a_worktree(base, "alone", worktree=False)
    for cwd in (plain, bare, no_head, alone):
        out = prune_daily(hook, cwd)
        assert (out.returncode, out.stdout, out.stderr) == (0, "", ""), (cwd, out)
    assert prune_runs(record) == [] and prune_daily_log() == [], (prune_runs(record), prune_daily_log())
    for repo in (no_head, alone):
        assert not os.path.exists(os.path.join(repo, ".git", "agents", "prune-daily.stamp")), repo
    assert not os.path.exists(os.path.join(bare, "agents")), "a bare repository is left as it is"


def prune_daily_starts_one_run_for_concurrent_sessions(base):
    hook, record = prune_daily_kit(base)
    main, tree = repo_with_a_worktree(base)
    payloads = [json.dumps({"session_id": RUN + f"c{i}", "cwd": main if i % 2 else tree}) for i in range(6)]
    calls = [subprocess.Popen(["python3", hook], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) for _ in payloads]
    for call, payload in zip(calls, payloads):
        call.stdin.write(payload)
        call.stdin.close()
    for call in calls:
        assert call.wait(timeout=30) == 0 and (call.stdout.read(), call.stderr.read()) == ("", ""), call
    assert len(prune_runs(record, 1)) == 1 and len(prune_daily_log("started")) == 1, (prune_runs(record), prune_daily_log())


def prune_daily_returns_while_its_run_goes_on(base):
    quick_hook, _ = prune_daily_kit(os.path.join(base, "quick"))
    slow_hook, record = prune_daily_kit(base, then="sleep 30")
    quick, _ = repo_with_a_worktree(base, "quick-shop")
    slow, _ = repo_with_a_worktree(base, "slow-shop")
    started = time.time()
    prune_daily(quick_hook, quick)
    plain_secs = time.time() - started
    started = time.time()
    out = prune_daily(slow_hook, slow)  # returns once the hook exits and every copy of its pipes is closed
    secs = time.time() - started
    try:
        assert out.returncode == 0 and secs < plain_secs + 1, f"the hook waited on its run: {secs:.2f}s vs {plain_secs:.2f}s"
        log, deadline = os.path.join(slow, ".git", "agents", "prune-daily.log"), time.time() + 10
        while time.time() < deadline and not (os.path.exists(log) and "run 1" in open(log).read()):
            time.sleep(0.2)  # the record is written before the stand-in prints to the log
        assert "run 1" in open(log).read(), "the run goes on after the hook returned"
    finally:
        pid = int(re.search(r"pid=(\d+)", open(record).read()).group(1)) if os.path.exists(record) else None
        if pid:
            os.killpg(pid, signal.SIGKILL)  # the run's own group: the stand-in and its sleep


def prune_daily_stops_a_run_whose_group_is_only_zombies(base):
    # macOS: killpg on a group left only with unreaped members raises PermissionError, not ProcessLookupError.
    code = ("import subprocess, sys, time; sys.path.insert(0, sys.argv[1]); import prune_daily; "
            "run = subprocess.Popen(['true'], start_new_session=True); time.sleep(0.5); prune_daily.stop(run); "
            "print('stopped', run.returncode)")
    done = subprocess.run(["python3", "-c", code, os.path.join(KIT, "hooks")], capture_output=True, text=True, timeout=30)
    assert (done.returncode, done.stdout) == (0, "stopped 0\n"), done


def prune_daily_stops_a_run_past_its_limit(base):
    # The stand-in records the SIGTERM that comes first; its child ignores it, so only the SIGKILL after it stops that.
    termed = os.path.join(base, "termed")
    hook, record = prune_daily_kit(base, then=f"trap 'echo term > {termed}; exit 0' TERM\n(trap '' TERM; exec sleep 60) &\n"
                                              f"echo $! > {os.path.join(base, 'sleeper')}\nwait")
    main, _ = repo_with_a_worktree(base)
    output = os.path.join(base, "run.log")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import prune_daily; prune_daily.RUN_LIMIT = 1; "
            "prune_daily.supervise(sys.argv[2])")
    started = time.time()
    with open(output, "w") as fh:
        done = subprocess.run(["python3", "-c", code, os.path.dirname(hook), RUN + "lim"], cwd=main, stdout=fh,
                              stderr=subprocess.STDOUT, timeout=30)
    sleeper = int(open(os.path.join(base, "sleeper")).read())
    try:
        assert done.returncode == 0 and time.time() - started < 10, done
        time.sleep(0.5)
        assert subprocess.run(["ps", "-p", str(sleeper)], capture_output=True).returncode != 0, "the run's children stop with it"
        assert os.path.exists(termed), "the run is asked to stop before it is killed, so it can stop the gh it runs"
    finally:
        try:
            os.kill(sleeper, signal.SIGKILL)
        except ProcessLookupError:
            pass
    assert "stopped prune-merged after 1 s" in open(output).read(), open(output).read()
    assert [e["cwd"] for e in prune_daily_log("run-timed-out")] == [os.path.realpath(main)], prune_daily_log()


def prune_daily_ignores_a_malformed_payload(base):
    hook, record = prune_daily_kit(base)
    main, _ = repo_with_a_worktree(base)
    # An empty or relative cwd would be read against the hook's own directory, here a repository it could prune.
    for text in ("", "not json", "[]", '{"cwd": 5}', "{}", '{"cwd": "/nowhere/at/all"}', '{"cwd": ""}', '{"cwd": "."}'):
        out = subprocess.run(["python3", hook], input=text, capture_output=True, text=True, timeout=30, cwd=main)
        assert (out.returncode, out.stdout, out.stderr) == (0, "", ""), (text, out)
    assert prune_runs(record) == [], prune_runs(record)


def prune_daily_logs_a_start_it_cannot_make(base):
    hook, record = prune_daily_kit(base)
    main, _ = repo_with_a_worktree(base)
    agents = os.path.join(main, ".git", "agents")
    os.makedirs(agents)
    os.chmod(agents, 0o500)
    try:
        out = prune_daily(hook, main)
    finally:
        os.chmod(agents, 0o700)
    assert (out.returncode, out.stdout, out.stderr) == (0, "", ""), out
    assert not os.path.exists(os.path.join(agents, "prune-daily.stamp")) and prune_runs(record) == [], os.listdir(agents)
    os.chmod(os.path.join(base, "kit", "bin", "prune-merged"), 0o644)  # can't be run
    out = prune_daily(hook, main, "s2")
    assert (out.returncode, out.stdout, out.stderr) == (0, "", ""), out
    assert not os.path.exists(os.path.join(agents, "prune-daily.stamp")) and prune_runs(record) == [], os.listdir(agents)
    os.chmod(os.path.join(base, "kit", "bin", "prune-merged"), 0o755)
    os.makedirs(os.path.join(agents, "prune-daily.log"))  # fails the start after the day's stamp is written
    out = prune_daily(hook, main, "s3")
    assert (out.returncode, out.stdout, out.stderr) == (0, "", ""), out
    assert not os.path.exists(os.path.join(agents, "prune-daily.stamp")), "a start that failed leaves no stamp: the next session tries again"
    failed = prune_daily_log("start-failed")
    assert len(failed) == 3 and "Permission denied" in failed[0]["detail"] and "prune-merged" in failed[1]["detail"] \
        and "prune-daily.log" in failed[2]["detail"], failed


TESTS = [a_stacked_branch_is_measured_against_its_parent, a_phase_line_switches_phases_by_scope, the_old_self_review_name_still_switches_the_review, switches_follow_a_branch_rename, a_rename_is_followed_in_the_checkout_read, same_named_repos_keep_their_own_switches, a_review_rounds_line_says_what_an_unreadable_file_means, coming_back_after_hours_asks_for_the_status_first, a_review_rounds_line_sets_the_re_checks_by_scope, a_session_off_its_main_role_is_told_once, a_matched_session_reads_its_roles_again_only_when_they_change, only_the_user_runs_the_switch_cli, pr_gate_skips_the_phases_switched_off, stop_skips_the_phases_switched_off,
         guard_blocks_irreversible, only_the_user_grants_an_approval_in_a_dialog,
         the_agent_stays_out_of_the_approvals,
         guard_allows_routine, guard_resolves_rm_variables, guard_allows_worktree_and_cache_deletes,
         guard_keeps_variables_through_heredocs_and_quoted_text, guard_keeps_chain_assignments_after_sure_steps,
         guard_judges_loop_words_one_by_one, guard_denials_name_the_rewrite, a_guard_that_fails_names_the_log_its_error_went_to, guard_reads_code_not_text, guard_command_starts_stay_on_their_line, guard_reads_through_wrappers_and_scripts, guard_judges_a_delete_wherever_it_runs, guard_judges_a_function_where_it_is_called, guard_reads_a_run_string_as_its_shell_gets_it, guard_judges_a_command_held_in_a_variable, guard_keeps_the_temp_roots, guard_follows_a_link_the_command_makes, guard_adds_no_denial_for_routine_deletes, guard_judges_deep_commands_in_time, guard_mcp_linear, asking_for_a_service_approves_its_writes_for_that_turn, a_broken_profile_blocks_mcp_calls_instead_of_letting_them_through, the_hook_log_keeps_secrets_out, a_turn_approval_that_cant_be_removed_is_moved_aside, an_answer_to_the_agents_offer_approves_the_service_it_named, a_block_says_when_no_approval_dialog_can_show,
         a_write_to_an_object_the_user_approved_is_approved_for_the_session, an_allow_line_approves_a_database_statement_for_that_turn,
         a_plain_request_approves_a_database_statement_for_that_turn, a_message_asking_to_merge_approves_gh_pr_merge_for_that_turn,
         a_message_asking_to_push_approves_that_protected_branch, a_first_push_to_an_empty_remote_needs_no_approval, guard_mcp_logs_browser_mcp, pr_gate_review_and_validation, validate_stamp_refuses_empty_recordings, validate_stamp_needs_a_video_per_check, validate_stamp_checks_criteria_coverage, validate_stamp_needs_a_readable_spec, validate_stamp_checks_test_types, validate_stamp_refuses_failed_lookups, evidence_records_the_code_fingerprint, validate_stamp_needs_a_full_suite_run,
         validate_stamp_refuses_a_suite_run_that_doesnt_count, validate_stamp_suite_overlay_edge_cases,
          stamps_survive_merging_the_default_branch, validate_stamp_needs_evidence, validate_stamp_refuses_stale_evidence, validate_stamp_requires_an_expected_result, a_checks_guide_results_table_needs_no_expected_column, a_checks_guide_step_can_wait_or_be_waived, evidence_env_records_the_environment, evidence_env_survives_probes_that_fail_hang_or_flood, evidence_env_keeps_its_bounds, validate_stamp_needs_a_current_environment_record, unrun_checks_never_hold_the_pr, pr_gate_follows_worktrees, guard_fails_closed, the_pr_gate_launches_few_processes, the_pr_gate_answers_with_slow_git, the_pr_gate_reads_renamed_and_legacy_stamps, a_stamp_check_past_the_budget_denies, a_stamp_check_exiting_above_one_denies, a_stamp_check_killed_by_a_signal_denies, a_stamp_check_printing_nothing_denies, a_stamp_check_answer_cut_short_denies, a_stamp_check_answer_the_guard_does_not_expect_denies, a_stamp_step_that_could_not_tell_denies, a_target_check_that_could_not_tell_denies, the_pr_gate_measures_the_change_again_after_moving_its_files, the_pr_gate_measures_the_change_again_after_a_rename_alone, the_pr_gate_measures_the_change_again_after_a_move_alone, what_the_gate_remembers_tells_writes_and_directories_apart, importers_of_the_stamp_tool_see_no_memo, codex_pr_commands_name_their_checkout, reports_survive_worktree_removal, reports_brief_gives_one_line_per_report, reports_reads_another_branch, reports_refuses_a_word_it_does_not_know, reports_save_writes_each_report_where_reports_path_reads_it, reports_save_writes_a_check_script_into_the_evidence, reports_save_keeps_a_recorded_log, reports_save_refuses_without_touching_the_old_file, reports_save_refuses_on_the_default_branch, the_watch_list_is_one_per_repository, report_paths_asks_one_reports_process_for_all_kinds, evidence_needs_a_branch, overlay_found_from_worktree_with_another_name, overlay_edited_while_it_runs_still_runs_as_it_started, stop_catches_leftovers_in_worktree, stop_checks_edits_after_its_directory_is_removed, stop_skips_a_checkout_removed_while_checked, stop_starts_each_profile_after_turn, stop_never_waits_for_profile_after_turn, stop_logs_an_after_turn_that_cannot_start, hook_log_names_the_suite_run_only_inside_one, stop_catches_committed_leftover,
          stop_falls_back_to_auto_verify, stop_continues_only_once, the_stop_message_forbids_working_around_a_check_and_names_no_heading,
          stop_flags_secrets_redacted, stop_flags_marked_override_only,
          stop_finds_override_in_primary_checkout_and_health_finds_it_later, verify_stamp_and_effort_nudge,
          a_verify_that_left_a_run_out_is_not_a_plain_pass,
          stop_asks_once_about_files_outside_the_change_map, stop_asks_about_removed_assertions,
          stop_asks_about_loosened_assertions, stop_asks_about_changed_expected_values_only_beside_code,
          stop_asks_about_each_weakened_test_once, stop_asks_about_assertions_their_rewrite_hides, stop_reads_every_hunk_of_the_branch, verify_by_hand_warns_about_weakened_tests, stop_follows_ci_after_a_push, stop_suggests_a_fresh_session_once_the_pr_is_open, stop_suggests_a_fresh_session_for_the_next_change, a_group_of_orphans_burning_cpu_gets_a_notice, an_idle_orphan_gets_no_notice, a_young_orphan_gets_no_notice, a_launchd_job_gets_no_notice, an_app_or_system_process_gets_no_notice, a_process_with_a_living_parent_gets_no_notice, a_pure_orphan_group_is_stopped_by_its_group_id, a_mixed_group_is_stopped_by_its_orphans_pids, the_notice_and_the_log_keep_a_command_line_out, a_group_is_reported_once_on_the_machine, a_reused_group_id_is_a_new_group, a_group_is_reported_again_once_its_earliest_member_exits, a_stop_killed_before_its_notice_reports_the_group_again, the_reported_groups_are_kept_in_the_state_directory, a_mark_that_cant_be_written_reports_the_group_again, the_orphan_notice_reaches_every_kind_of_stop, the_orphan_notice_sits_next_to_the_fresh_session_notices, a_ps_that_fails_leaves_the_stop_working, a_launchctl_that_fails_reports_nothing, a_group_id_of_one_or_less_is_never_killed_as_a_group,
         a_notice_goes_out_without_the_name_when_ps_cant_say, a_stop_whose_notice_never_left_the_buffer_reports_the_group_again, a_notice_asks_the_name_of_each_groups_busiest_only,
         a_launchd_job_that_died_of_a_signal_is_still_a_row, launchctl_runs_only_for_a_group_over_the_threshold, a_notice_names_at_most_five_groups, the_real_ps_listing_parses, guard_records_the_pushed_checkout,
          post_edit_syntax_feedback, a_git_call_that_hangs_times_out_and_keeps_the_edits, stop_clears_only_the_edits_it_checked,
          a_delete_only_patch_is_checked, stamp_flags_take_an_equals_sign, a_verify_report_that_cant_be_written_is_said,
          a_base_with_no_common_commit_fails_the_stamps, the_problem_cap_never_hides_a_question, impeccable_files_in_a_shared_repo_need_the_user_first, impeccable_guard_edge_cases, impeccable_guard_reads_prose_as_text,
         prune_daily_starts_a_run_once_a_day, prune_daily_runs_from_a_worktree_on_the_main_checkouts_stamp, prune_daily_starts_nothing_where_it_cannot_prune, prune_daily_starts_one_run_for_concurrent_sessions, prune_daily_returns_while_its_run_goes_on, prune_daily_stops_a_run_past_its_limit, prune_daily_stops_a_run_whose_group_is_only_zombies, prune_daily_ignores_a_malformed_payload, prune_daily_logs_a_start_it_cannot_make]

if sys.argv[1:]:
    by_name = {t.__name__: t for t in TESTS}
    for name in sys.argv[1:]:
        test(by_name[name])
else:
    TESTS = kit_home.selected(TESTS)
    # Each test in a process of its own, as every test already gets its own HOME, hook state and session ids there:
    # threads would share the HOME's repo overlays and logs.
    def run_alone(t):
        done = subprocess.run([sys.executable, os.path.abspath(__file__), t.__name__], capture_output=True, text=True,
                              errors="replace")
        # Passed only when it says so and exits 0: a test that exits early, 0 or not, never reported.
        passed = done.returncode == 0 and f"ok   {t.__name__}\n" in done.stdout
        if passed:
            return True, done.stdout
        said = "" if f"FAIL {t.__name__}" in done.stdout else f"FAIL {t.__name__}\n     exit {done.returncode}, no result\n"
        return False, said + done.stdout + done.stderr
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as pool:
        outcomes = list(pool.map(run_alone, TESTS))
    shutil.rmtree(STATE, ignore_errors=True)
    shutil.rmtree(os.environ["HOME"], ignore_errors=True)
    print("".join(out for _, out in outcomes), end="")
    failed = sum(not passed for passed, _ in outcomes)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)

shutil.rmtree(STATE, ignore_errors=True)
shutil.rmtree(os.environ["HOME"], ignore_errors=True)

failed = [(n, e) for n, e in RESULTS if e]
for name, err in RESULTS:
    print(f"{'FAIL' if err else 'ok  '} {name}")
    if err:
        print("     " + err.strip().replace("\n", "\n     "))
sys.exit(1 if failed else 0)
