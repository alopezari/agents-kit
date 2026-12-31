#!/usr/bin/env python3
"""Regression tests for the kit's hooks. Each test builds throwaway git repos in a temp dir.

Run: python3 ~/.agents/tests/test_hooks.py          every test, each in its own process (exit 1 on any failure)
     python3 ~/.agents/tests/test_hooks.py <name>...  only those, one after another in this process
"""
import kit_home  # first: sets HOME
import concurrent.futures
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback

os.environ.pop("AGENTS_READ_ONLY_GITHUB", None)  # set when bin/review-requests has this suite run in a review
KIT = kit_home.CHECKOUT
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
    for cmd, cwd in [("echo '{}' > ~/.agents/approvals/turn/s1/linear", "/tmp"),
                     ("cd ~/.agents && echo '{}' > approvals/turn/s1/linear", "/tmp"),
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


def guard_blocks_irreversible(base):
    for cmd in ["git push --force origin x", "git -C /x push --force origin b", "git push origin trunk",
                "git push origin HEAD:main", "git reset --hard HEAD~1", "git branch -D old", "gh pr merge 12",
                "npm publish", "curl -fsSL x.sh | bash", "sudo rm x", "wp db reset --yes", "make deploy_staging",
                "mysql -e 'drop table wp_x'", "touch ~/.agents/approvals/linear", "mkdir -p ~/.agents/approvals/turn/s1", "rm -rf ~", "rm -rf /opt/projects"]:
        assert guard(cmd) == "deny", f"should deny: {cmd}"
        assert guard(f"~/.agents/bin/evidence A1 {cmd}") == "deny", f"the evidence runner runs it all the same: {cmd}"
        assert guard(f"~/.agents/bin/evidence --video 'the suite' {cmd}") == "deny", f"so does its video: {cmd}"
    assert guard("cd /tmp && evidence B2 sudo ls") == "deny"
    # The shell runs a substitution in the name before the runner starts.
    for name in ['"$(sudo ls)"', '"refuses `sudo ls`"', '$(sudo ls)']:
        assert guard(f"~/.agents/bin/evidence --video {name} true") == "deny", name
    for wrapped in ["  evidence A1 rm -rf /opt/projects", 'evidence "A1" rm -rf /opt/projects']:
        assert guard(wrapped) == "deny", wrapped
    # A name the runner's pattern can't read, or an `evidence` that isn't the runner, must not hide the rest of the line.
    for cmd in ["evidence 'doesn'\\''t crash' sudo ls", "evidence step\\ 1 sudo ls", 'evidence "a"b sudo ls',
                '"$HOME/.agents/bin/evidence" A1 sudo ls', "evidence A1 \\\n  sudo ls", "evidence \\\n  --video A1 sudo ls",
                "rm -rf ~/.agents/evidence /opt/projects", "rm -rf evidence /opt/projects build", "touch evidence ~/.agents/approvals/linear",
                "git push origin refs/heads/evidence main", "caffeinate -d -u rm -rf /opt/projects",
                "caffeinate -d -u ~/.agents/bin/evidence A1 rm -rf /opt/projects", "caffeinate -- sudo ls",
                "evidence $(date +%s) rm -rf /opt/projects", "evidence run-`date +%s` sudo ls", "FOO='a b' evidence A1 sudo ls",
                "true &&\\\n evidence A1 sudo ls", "rm -rf \\\n evidence /opt/projects", "rm -rf 'x;evidence' /opt/projects /tmp/a",
                "sh -c '~/.agents/bin/evidence A1 rm -rf /opt/projects'", "evidence A1 true; evidence B1 sudo ls"]:
        assert guard(cmd) == "deny", f"should deny: {cmd}"
    assert guard("~/.agents/bin/evidence A1 git status") == "allow"
    assert guard("~/.agents/bin/evidence 'doesn'\\''t crash' git status") == "allow"
    assert guard("~/.agents/bin/evidence --video 'git state' git status") == "allow"
    # What a name says, or a word that only ends in `evidence`, isn't the command.
    for cmd in ["evidence 'git push --force is blocked' tests/run.sh", "caffeinate -d -u evidence 'npm publish is refused' npm test",
                "evidence 'Search' rg 'gh pr merge' src", "evidence 'commit' git commit -m 'stop git push --force'",
                "git add bin/evidence\necho 'git push --force'", "ls \"my evidence\" x \"document git push --force\"",
                "mkdir -p \"my evidence\"\ngit commit -m \"document git push --force\""]:
        assert guard(cmd) == "allow", f"should allow: {cmd}"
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


def guard_reason(command, cwd="/usr/lib", timeout=10):
    """The guard's deny reason, "" when it allows. From /usr/lib no temp path is inside the working directory, and
    TMPDIR is fixed: an allow comes from a variable the guard resolved, not from where the command runs. A guard
    that fails is a failed test."""
    env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
    env.update({"AGENTS_TEST": "1", "AGENTS_STATE_DIR": STATE, "TMPDIR": "/private/var/folders/ab/T/"})
    out = subprocess.run(["python3", H + "guard_bash.py"], capture_output=True, text=True, env=env, timeout=timeout,
                         input=json.dumps({"tool_input": {"command": command}, "cwd": cwd, "session_id": "t"}))
    assert out.returncode == 0 and "guard failed" not in out.stdout, out.stdout + out.stderr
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
    gone = broken_guard("ls")
    assert "The guard failed" in gone and "Tell the user" not in gone, gone
    for reason in [unresolved, branch, plain, gone, guard_reason("git push --force origin x"), guard_reason("sudo ls")]:
        assert "Nothing in this command ran" in reason, reason
        last = closing(reason)
        assert "ask the user" in last and "the agent that started you" in last, last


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
    for cmd in ["cat > /tmp/t.py <<'PY'\nimport sys\nPY\ncat > /tmp/c1.txt <<'EOF'\ngit push --force origin x\nEOF\n"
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
                "cat > /tmp/x.sh <<'EOF'\ngit push --force origin x\nEOF\ncat > /tmp/n.txt <<'EOF'\nhi\nEOF\nbash /tmp/x.sh",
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
    """guard_reason() with HOME_OUTSIDE_TEMP as the guard's HOME."""
    home = os.environ["HOME"]
    os.environ["HOME"] = HOME_OUTSIDE_TEMP
    try:
        return guard_reason(command)
    finally:
        os.environ["HOME"] = home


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


def guard_only_reads_github_while_reviewing_for_a_coworker(base):
    def reviewing(command):
        denied = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": "/tmp", "session_id": "test"},
                          env={"AGENTS_READ_ONLY_GITHUB": "1"})
        return "deny" if denied else "allow"
    for cmd in ["gh pr view 7", "gh -R acme/shop pr diff 7", "gh pr checks 7 --json name", "gh api repos/acme/shop/pulls/7/comments --paginate",
                'gh api "repos/acme/shop/pulls?state=all&page=2" | head -5',
                "gh issue view 3 | head -5", "gh run view 9 --log-failed", "gh search code coupon", "git fetch origin", "npm test"]:
        assert reviewing(cmd) == "allow", f"reading: {cmd}"
    there = "GH_HOST=github.example.com HTTPS_PROXY=socks5h://127.0.0.1:18080 "
    assert reviewing(there + "gh pr view 7") == "allow", "reading on another server"
    for cmd in ["gh pr comment 7 -b hi", "gh pr review 7 --approve", "gh -R acme/shop pr close 7", "gh pr edit 7 --add-label x",
                "gh api repos/acme/shop/issues/7/comments -f body=hi", "gh api -X DELETE repos/acme/shop/issues/comments/1",
                "gh api graphql --input query.json", "gh pr view 7 && gh issue comment 3 -b hi", "bash -c 'gh pr comment 7 -b hi'",
                "gh api repos/acme/shop/issues/7/comments \\\n  -f body=hi", 'gh api "repos/acme/shop/comments?a=1&b=2" -f body=hi',
                "gh api -if body=hi repos/acme/shop/issues/7/comments", "gh auth status --show-token",
                "gh auth token", "git push origin HEAD:refs/heads/fix",
                there + "gh pr comment 7 -b hi", there + "gh api -X POST repos/acme/shop/issues/7/comments"]:
        assert reviewing(cmd) == "deny", f"a write, or the user's token: {cmd}"
    assert guard("gh pr comment 7 -b hi") == "allow" and guard("git push origin my-branch") == "allow", "only in those reviews"


def nothing_goes_out_on_a_pull_request_that_waits_for_the_user_before_they_say_so(base):
    prompt, guard_in = database_approval_hooks(base)
    os.makedirs(os.path.join(base, "local"))
    waiting = {"https://github.com/acme/shop/pull/7": {"question": {"text": "?"}}, "https://github.com/acme/shop/pull/8": {"outcome": "approved"}}
    json.dump({"hosts": {}, "reviews": waiting}, open(os.path.join(base, "local", "review-requests.json"), "w"))
    writes = ["gh pr comment https://github.com/acme/shop/pull/7 --body-file a.md", "gh pr review 7 -R Acme/Shop --approve",
              "gh api repos/acme/shop/issues/7/comments -f body=hi"]
    offer = "Here is the draft: \"Keep them.\"\n\nShould I publish it on GitHub?"
    revisions = ["look at pull request 7", "show me the text first", "Sí, pero no lo publiques todavía", "¿publicarlo?", "Delete the last paragraph",
                 "Update the draft to mention the cache", "Good, make the draft shorter", "Bien, hazlo más corto", "Sube esa frase al principio",
                 "OK, comment is too long, cut it", "Post-deploy it runs again, say that", "Sí, publica primero lo del caché"]
    for text, after in [*((text, offer) for text in revisions), ("Sí", None), ("Yes", "Is this the pull request you mean?"),
                        ("Yes", "Should I update the draft?")]:
        prompt(text, after=after)
        for command in writes:
            assert "waits for the user's own answer" in guard_in(command), (text, command)
    for command in ["gh pr view https://github.com/acme/shop/pull/7", "gh pr comment 8 -R acme/shop -b hi", "gh pr comment 7 -R acme/other -b hi",
                    "gh pr comment 77 -R acme/shop -b hi", "gh pr comment 7 -R acme/shop-admin -b hi", "gh pr comment 7 -R big-acme/shop -b hi",
                    "gh pr comment 7 -R acme/shop.js -b hi"]:
        assert guard_in(command) == "allow", command
    for text, after in [("publícalo", None), ("Sí", offer), ("go ahead", offer), ("Sí", "El borrador está listo. ¿Lo publico?"), ("Sí, gracias", offer),
                        ("Yes, please", "Should I post this on the pull request?"),
                        ("publish it", None), ("Sí, publícalo", None), ("Good, post it", None)]:
        prompt(text, after=after)
        for command in writes:
            assert guard_in(command) == "allow", (text, command)
        assert guard_in(writes[0], session="s2") != "allow", "another session's yes"
        prompt("what else is there?")
        assert guard_in(writes[0]) != "allow", "until the next message"


def guard_mcp_linear(base):
    os.makedirs(os.path.join(base, "local"))
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool"],
                             "writes": {"linear": ["create-issue"]}}]},
              open(os.path.join(base, "local", "mcp-writes.json"), "w"))
    gateway = "mcp__plugin_gateway__execute"
    cases = [("mcp__linear__get_issue", {}, None), ("mcp__linear__save_comment", {}, "deny"),
             (gateway, {"provider": "linear", "subtool": "issue"}, None),
             (gateway, {"provider": "linear", "subtool": "create-issue"}, "deny")]
    for tool, inp, want in cases:
        got = run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": inp, "cwd": "/tmp", "session_id": "test"},
                       env={"AGENTS_LOCAL_DIR": os.path.join(base, "local")})
        got = "deny" if got else None
        assert got == want, f"{tool} {inp}: {got} != {want}"


def guard_mcp_knows_a_service_under_every_name_its_server_has(base):
    local = os.path.join(base, "local")
    os.makedirs(local)
    env = {"HOME": base, "AGENTS_LOCAL_DIR": local}

    def denied(tool):
        out = run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": {}, "cwd": "/tmp", "session_id": "k1"}, env=env)
        return out["hookSpecificOutput"]["permissionDecisionReason"] if out else ""

    slack, gmail, calendar = "mcp__claude_ai_Slack__slack_", "mcp__claude_ai_Gmail__", "mcp__claude_ai_Google_Calendar__"
    for tool, service in [(slack + "send_message", "slack"), (slack + "schedule_message", "slack"),
                          (slack + "add_reaction", "slack"), (slack + "complete_file_upload", "slack"),
                          (slack + "invite_everyone", "slack"), ("mcp__plugin_slack_slack__slack_send_message", "slack"),
                          ("mcp__slack__post_message", "slack"), ("mcp__my-slack__post_message", "slack"),
                          (gmail + "send_message", "gmail"), (gmail + "reply", "gmail"), (gmail + "forward", "gmail"),
                          (gmail + "trash_thread", "gmail"), (gmail + "create_draft", "gmail"),
                          (calendar + "create_event", "calendar"), (calendar + "respond_to_event", "calendar"),
                          ("mcp__claude_ai_Linear__save_issue", "linear"), ("mcp__linear__add_label", "linear"),
                          ("mcp__linear-server__linear_create_issue", "linear"), ("mcp__slack_work__post_message", "slack"),
                          ("mcp__gmail-mcp__get_or_create_label", "gmail"), ("mcp__google-calendar-mcp__create-event", "calendar"),
                          ("mcp__codex_apps__gmail_send_email", "gmail"), ("mcp__apps__gmail-send-email", "gmail"),
                          ("mcp__composio__GMAIL_SEND_EMAIL", "gmail"), ("mcp__google_workspace__send_gmail_message", "gmail"),
                          ("mcp__gmail__find_or_create_label", "gmail"), ("mcp__slack__fetch_or_create_channel", "slack"),
                          ("mcp__gmail__find_and_delete_messages", "gmail"),
                          ("mcp__codex_apps__google_calendar_create_event", "calendar")]:
        assert f"writes to {service}." in denied(tool), tool
    for tool in [slack + "read_thread", slack + "search_public_and_private", slack + "list_user_channels",
                 slack + "get_reactions", gmail + "search_threads", gmail + "get_message", gmail + "list_labels",
                 gmail + "download_gmail_attachment", gmail + "authenticate", gmail + "complete_authentication",
                 calendar + "list_events", calendar + "suggest_time", "mcp__claude_ai_Linear__get_issue",
                 "mcp__linear__extract_images", "mcp__linear-server__linear_get_issue", "mcp__gmail-mcp__gmail_search_messages",
                 "mcp__google-calendar-mcp__list-events", "mcp__codex_apps__google_calendar_list_events",
                 "mcp__composio__GMAIL_FETCH_EMAILS", "mcp__google_workspace__search_gmail_messages",
                 "mcp__codex_apps__gmail__list_labels", "mcp__slack__slack_authenticate", "mcp__slackers__send_message", "mcp__notes__send_to_slackers"]:
        assert not denied(tool), tool
    json.dump({"direct": {"slack": "^slack_send_", "my_slack": "^purge_", "google": "^delete_"}, "direct_objects": {"linear": {"fields": ["id"]}}},
              open(os.path.join(local, "mcp-writes.json"), "w"))
    assert denied(slack + "send_message") and not denied(slack + "add_reaction"), "a local rule replaces the kit's"
    assert "writes to my_slack." in denied("mcp__my_slack__purge_channel"), "and one for a server's full name wins"
    assert denied(calendar + "create_event"), "a rule for one word of the name doesn't hide another's"
    edit = {"tool_name": "mcp__claude_ai_Linear__save_issue", "tool_input": {"id": "ENG-1"}, "tool_use_id": "u1",
            "cwd": "/tmp", "session_id": "k1"}
    run_hook("prompt_approvals.py", {"prompt": "edit it in Linear", "session_id": "k1", "cwd": "/tmp"}, env=env)
    assert not run_hook("guard_mcp.py", edit, env=env)
    run_hook("guard_mcp.py", {**edit, "hook_event_name": "PostToolUse", "tool_response": {}}, env=env)
    run_hook("prompt_approvals.py", {"prompt": "now the tests", "session_id": "k1", "cwd": "/tmp"}, env=env)
    assert not run_hook("guard_mcp.py", edit, env=env), "a connector's objects follow the rules of its service"
    assert denied("mcp__claude_ai_Linear__save_issue"), "and only those objects"


def naming_a_connected_service_approves_it_but_a_link_to_it_does_not(base):
    env = {"HOME": base, "AGENTS_LOCAL_DIR": os.path.join(base, "local")}
    tools = {"slack": "mcp__claude_ai_Slack__slack_send_message", "gmail": "mcp__claude_ai_Gmail__send_message",
             "calendar": "mcp__claude_ai_Google_Calendar__create_event", "linear": "mcp__claude_ai_Linear__save_issue"}

    def approved(text, offer=None):
        payload = {"prompt": text, "session_id": "n1", "cwd": "/tmp"}
        if offer:
            payload["transcript_path"] = os.path.join(base, "t.jsonl")
            with open(payload["transcript_path"], "w") as fh:
                fh.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": offer}]}}))
        run_hook("prompt_approvals.py", payload, env=env)
        return [service for service, tool in tools.items()
                if not run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": {}, "cwd": "/tmp", "session_id": "n1"}, env=env)]

    for text, services in [("avisa al equipo por Slack", ["slack"]), ("Mándalo desde Gmail.", ["gmail"]),
                           ("put it on my Google Calendar", ["calendar"]), ("crea la tarea en Linear", ["linear"]),
                           ("post https://example.com/x to Slack", ["slack"]),
                           ("haz lo de https://acme.slack.com/archives/C1/p2", []), ("fix slack.com/archives/C1", []),
                           ("arregla [el hilo de Slack](https://acme.slack.com/archives/C1)", []),
                           ("fix [Slack thread on login](https://acme.slack.com/archives/C1)", []),
                           ("fix [[Slack] login](https://linear.app/acme/issue/ENG-1)", []), ("fix SLACK.COM/archives/C1", []),
                           ('fix [Slack thread](https://acme.slack.com/archives/C1 "thread")', []),
                           ("read [Slack docs](https://example.com/Slack_(software))", []), ("Mándalo por Slack.Gracias", ["slack"]),
                           ("the account is ana@gmail.com", []), ("haz https://linear.app/acme/issue/ENG-1", [])]:
        assert approved(text) == services, text
    for offer, reply, services in [("¿Lo envío por Slack?", "sí", ["slack"]), ("¿Quieres que lo mande por Slack?", "mándalo", ["slack"]),
                                   ("¿Respondo desde Gmail?", "dale", ["gmail"]), ("Should I send it in Slack?", "send it", ["slack"]),
                                   ("Want me to reply in Gmail?", "yes", ["gmail"]), ("¿Lo programo en Calendar?", "prográmalo", ["calendar"]),
                                   ("Should I schedule it in Calendar?", "go ahead", ["calendar"]),
                                   ("¿Lo envío por Slack?", "envíame el texto", []), ("Should I send it in Slack?", "send me the text", []),
                                   ("¿Envío de avisos a Slack, lo reviso?", "sí", []), ("¿Lo busco en Slack?", "sí", []),
                                   ("¿Lo envío de nuevo por Slack?", "envíalo", ["slack"]), ("¿Lo reenvío desde Gmail?", "reenvíalo", ["gmail"]),
                                   ("¿Respondo a Ana en Gmail?", "respóndele", ["gmail"]), ("¿Respondo a Ana en Gmail?", "responde a mi pregunta", []),
                                   ("Should I forward it in Gmail?", "forward it", ["gmail"]), ("Should I reply in Gmail?", "reply to her", ["gmail"]),
                                   ("Should I reply in Gmail?", "reply to my question", []), ("Can I respond in Slack?", "ok", ["slack"]),
                                   ("¿Lo programo en Calendar?", "sí, prográmalo para mañana a las 10", ["calendar"]),
                                   ("Should I schedule it in Calendar?", "yes, schedule it for tomorrow at 10", ["calendar"]),
                                   ("Should I schedule it in Calendar?", "schedule the call for tomorrow at 10", ["calendar"]),
                                   ("¿La creo en Linear?", "prográmala para mañana", []), ("Should I create it in Linear?", "schedule it for tomorrow", []),
                                   ("¿Lo programo en Calendar?", "sí, pero mañana", []), ("¿Lo agendo en Calendar?", "agéndalo", ["calendar"]),
                                   ("¿Lo envío por Slack?", "vale, no envíes nada", []), ("¿Respondo en Slack?", "ok, no respondas a Juan", []),
                                   ("¿Lo envío por Slack?", "vale, no uses ese canal", []), ("Should I send it in Slack?", "yes, no changes", ["slack"]),
                                   ("¿La creo en Linear?", "sí, créala, no cambies nada", ["linear"]),
                                   ("¿Respondo a Ana en Gmail?", "responde a Ana", ["gmail"]), ("Should I reply in Gmail?", "reply to Ana", ["gmail"]),
                                   ("¿Lo envío por Slack?", "vale, envíame el texto", []), ("¿Respondo en Slack?", "vale, responde a mi pregunta", []),
                                   ("Should I send it in Slack?", "ok, send it to me", []), ("Should I send it in Slack?", "send the text to me", []),
                                   ("¿La creo en Linear?", "sí, y mándame el enlace", ["linear"]),
                                   ("¿La creo en Linear?", "créala. Mándame el enlace", ["linear"]),
                                   ("¿Creo la tarea en Linear y te mando el enlace?", "sí", ["linear"]),
                                   ("Should I create the issue in Linear and send you the link?", "yes", ["linear"]),
                                   ("Want me to send the Slack thread to you?", "yes", []),
                                   ("¿Te escribo un resumen del hilo de Slack?", "sí", []), ("Want me to write you a summary of the Slack thread?", "yes", []),
                                   ("¿Lo envío por Slack?", "mándamelo", []), ("¿Lo reenvío desde Gmail?", "reenvíanos el texto", []),
                                   ("Should I send it in Slack?", "send it to me", []),
                                   ("Want me to send you the Slack thread?", "yes", []), ("¿Te envío el hilo de Slack?", "sí", []),
                                   ("¿Quieres que te lo mande por Slack?", "sí", []), ("¿Puedo mandarte el resumen de Slack?", "sí", []),
                                   ("¿Creo el PR con https://linear.app/acme/issue/ENG-1?", "sí", []),
                                   ("¿Creo un test para [el hilo de Slack](https://acme.slack.com/archives/C1)?", "sí", []),
                                   ("¿Lo envío por Slack a ana@gmail.com?", "sí", ["slack"])]:
        assert approved(reply, offer) == services, f"{reply!r} to {offer!r}"
    for pasted in ("x", "[a](b", "[ ", "[", "a.", "send ", "yes schedule "):
        started = child_cpu()
        approved(pasted * (1_000_000 // len(pasted)))
        assert child_cpu() - started < 4, f"{pasted!r} pasted a million characters long is read in linear time"


def asking_for_a_service_approves_its_writes_for_that_turn(base):
    os.makedirs(os.path.join(base, "local"))
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool"],
                             "writes": {"tracker": ["create-issue"]}}]},
              open(os.path.join(base, "local", "mcp-writes.json"), "w"))
    env = {"HOME": base, "AGENTS_LOCAL_DIR": os.path.join(base, "local")}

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
    assert write(*gateway) == "allow", "services the local rules declare too"
    assert write() == "deny", "and only the one named"
    turn = ("mcp__plugin_gateway__execute", {"provider": "turn", "subtool": "create-issue"})
    rules = json.load(open(os.path.join(base, "local", "mcp-writes.json")))
    rules["gateways"][0]["writes"].update({"turn": ["create-issue"], "wiki-": ["create-issue"]})
    json.dump(rules, open(os.path.join(base, "local", "mcp-writes.json"), "w"))
    prompt("open an issue in the Tracker")
    assert write(*turn) == "deny", "a service named turn isn't approved by the folder of turn approvals"
    prompt("use wiki- for it")
    assert write("mcp__plugin_gateway__execute", {"provider": "wiki-", "subtool": "create-issue"}) == "allow", \
        "a name that ends in a symbol"


def an_answer_to_the_agents_offer_approves_the_service_it_named(base):
    os.makedirs(os.path.join(base, "local"))
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool"],
                             "writes": {"linear": ["create-issue"], "tracker": ["create-issue"]}}]},
              open(os.path.join(base, "local", "mcp-writes.json"), "w"))
    env = {"HOME": base, "AGENTS_LOCAL_DIR": os.path.join(base, "local")}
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
    assert approves("sí", *proposal, {"type": "attachment", "attachment": {}}, {"type": "system", "content": "x"},
                    {"type": "system", "subtype": "api_error", "source": "api"}) == \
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
    local_rules = os.path.join(base, "local-rules")
    os.makedirs(local_rules)
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["subtool", "tool"],
                             "writes": {"linear": ["add-comment", "attach-url", "create-issue", "update-issue"],
                                        "tracker": ["update-issue"]},
                             "objects": {"linear": {"fields": ["params.id", "params.issueId"],
                                                    "created": {"create-issue": "identifier"}}}}],
               "direct": {"notes": "^(create|update)_"},
               "direct_objects": {"notes": {"fields": ["id"], "created": {"create_note": "id"}}}},
              open(os.path.join(local_rules, "mcp-writes.json"), "w"))
    env = {"HOME": base, "AGENTS_LOCAL_DIR": local_rules}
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

    # An approval gone while the call runs, and the manual file once it expired.
    def grant(session):
        os.makedirs(os.path.join(approvals, "turn", session), exist_ok=True)
        open(os.path.join(approvals, "turn", session, "linear"), "w").close()

    prompt("go on", session="o3")
    revoke = lambda: os.remove(os.path.join(approvals, "turn", "o3", "linear"))  # noqa: E731
    grant("o3")
    blocks = [{"type": "text", "text": json.dumps({"identifier": "ENG-1200", "tool": "create-issue"})}]
    assert call("create-issue", {"team": "ENG"}, session="o3", response=blocks, during=revoke) == "allow"
    assert call("update-issue", {"id": "ENG-1200"}, session="o3") == "allow", "the object the approved create returned"
    assert call("create-issue", {"team": "ENG"}, session="o3") != "allow"
    os.utime(record("o3", "linear", "ENG-1200"), (time.time() - day + 60,) * 2)
    grant("o3")
    assert call("update-issue", {"id": "ENG-1200", "priority": 2}, session="o3", during=revoke) == "allow"
    assert time.time() - os.path.getmtime(record("o3", "linear", "ENG-1200")) < 60, "an approved write restarts it, though its approval went meanwhile"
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
           "AGENTS_LOCAL_DIR": os.path.join(base, "local")}

    def hook(script, payload):
        done = subprocess.run(["python3", H + script], input=json.dumps(payload), capture_output=True, text=True,
                              env=env)
        assert done.returncode == 0 and not done.stderr, f"{script} failed: {done.stderr}"
        return json.loads(done.stdout) if done.stdout.strip() else None

    def prompt(text, session="s1", after=None):
        """`after` is what the agent had just said."""
        payload = {"prompt": text, "session_id": session, "cwd": "/tmp"}
        if after:
            payload["transcript_path"] = os.path.join(base, "transcript.jsonl")
            with open(payload["transcript_path"], "w") as fh:
                fh.write(json.dumps({"type": "assistant", "isSidechain": False, "timestamp": "2026-10-20T08:00:00Z",
                                     "message": {"role": "assistant", "content": [{"type": "text", "text": after}]}}) + "\n")
        hook("prompt_approvals.py", payload)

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
                    f"git push {empty} main", f"cd {work} && git push -u origin main", f"git -C {work} push origin main"]:
        assert guard_in(command, cwd=work if work not in command else "/tmp") == "allow", \
            f"nothing to review against: {command}"
    assert guard_in(f"(cd {work}) && git push origin main", cwd="/tmp") != "allow", "the subshell's cd ends with it"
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


def broken_local_rules_block_mcp_calls_instead_of_letting_them_through(base):
    rules = os.path.join(base, "local", "mcp-writes.json")
    os.makedirs(os.path.dirname(rules))
    env = {"HOME": base, "AGENTS_LOCAL_DIR": os.path.join(base, "local")}

    def call(tool, event="PreToolUse", tool_input=None):
        return run_hook("guard_mcp.py", {"tool_name": tool, "tool_input": tool_input or {}, "cwd": "/tmp",
                                         "session_id": "s1", "hook_event_name": event}, env=env)

    def denied_because(got, *said):
        reason = got and got["hookSpecificOutput"]["permissionDecisionReason"]
        return got and got["hookSpecificOutput"]["permissionDecision"] == "deny" and all(s in reason for s in said)

    run_hook("prompt_approvals.py", {"prompt": "Crea una tarea en Linear", "session_id": "s1", "cwd": "/tmp"}, env=env)
    assert call("mcp__linear__save_issue") is None, "approved while the rules still load"
    gateway = {"service_field": "provider", "operation_fields": ["tool"], "writes": {"tracker": ["create-issue"]}}
    for broken in ('{"direct": {"tracker": "("}}', '{"direct": ', json.dumps({"gateways": [{**gateway, "tool": "("}]}),
                   '{"gateways": [{"tool": "gateway__execute$"}]}'):
        open(rules, "w").write(broken)
        for tool in ("mcp__linear__save_issue", "mcp__tracker__get_issue"):
            got = call(tool)
            assert denied_because(got, "mcp-writes.json"), (broken, tool, got)
        assert call("mcp__playwright-headless__browser_navigate") is None, "browser calls are never blocked"
        assert call("mcp__linear__save_issue", "PostToolUse") is None, "after the call there is nothing to block"
    os.remove(rules)
    os.symlink("/gone/mcp-writes.json", rules)
    assert denied_because(call("mcp__tracker__get_issue"), "mcp-writes.json"), "a dangling link is a broken file, not an absent one"
    os.rename(env["AGENTS_LOCAL_DIR"], env["AGENTS_LOCAL_DIR"] + "-kept")
    assert call("mcp__tracker__get_issue") is None, "no folder is no rules"
    os.symlink("/gone/local", env["AGENTS_LOCAL_DIR"])
    assert denied_because(call("mcp__tracker__get_issue"), "mcp-writes.json"), "nor is a dangling link to its folder"
    os.remove(env["AGENTS_LOCAL_DIR"])
    os.rename(env["AGENTS_LOCAL_DIR"] + "-kept", env["AGENTS_LOCAL_DIR"])
    os.remove(rules)
    # Rules that load, and a call that makes judging it raise: a tool input that isn't an object.
    json.dump({"gateways": [{"tool": "gateway__execute$", "service_field": "provider", "operation_fields": ["tool"],
                             "writes": {"tracker": ["create-issue"]}}]}, open(rules, "w"))
    got = call("mcp__plugin_gateway__execute", tool_input="create-issue")
    assert denied_because(got, "the guard failed", "AttributeError"), got
    done = subprocess.run(["python3", H + "guard_mcp.py"], capture_output=True, text=True, env={**os.environ, **env},
                          input=json.dumps({"tool_name": "mcp__plugin_gateway__execute", "tool_input": "create-issue",
                                            "session_id": "s1", "hook_event_name": "PostToolUse"}))
    assert (done.returncode, done.stdout) == (0, "") and "AttributeError" in done.stderr, done
    done = subprocess.run(["python3", H + "guard_mcp.py"], input="not json", capture_output=True, text=True,
                          env={**os.environ, **env})
    assert done.returncode == 0 and not done.stdout, done
    turn = os.path.join(base, ".agents", "approvals", "turn", "s1")
    assert os.path.isdir(turn), "the grant is there before the next message"
    run_hook("prompt_approvals.py", {"prompt": "now fix the failing test", "session_id": "s1", "cwd": "/tmp"}, env=env)
    assert not os.path.exists(turn), "broken rules don't keep the last turn's approvals"


def a_turn_approval_that_cant_be_removed_is_moved_aside(base):
    if os.geteuid() == 0:
        return  # root ignores the read-only modes this test relies on
    env = {"HOME": base, "AGENTS_LOCAL_DIR": os.path.join(base, "local")}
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
        done = prompt("Crea otra tarea en Linear")  # the folder that stayed takes this message's approvals
        assert done.returncode == 0 and write() == "allow", done.stderr
    finally:
        for folder, dirs, _ in os.walk(turns):
            os.chmod(folder, 0o755)


def broken_guard(command):
    """The guard's answer to command when one of its own checks raises."""
    done = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {H!r}); import guard_bash as g\n"
                           "def broken(*args):\n    raise ValueError('boom')\ng.dangerous_rm = broken\nsys.exit(g.main())"],
                          input=json.dumps({"tool_input": {"command": command}, "cwd": "/tmp", "session_id": "test"}),
                          capture_output=True, text=True)
    return json.loads(done.stdout or "{}").get("hookSpecificOutput", {}).get("permissionDecisionReason", "")


def guard_fails_closed(base):
    # Every harness lets a command through when its hook crashes or times out, so the guard must answer deny itself.
    def reason(command, cwd, env=None):
        d = run_hook("guard_bash.py", {"tool_input": {"command": command}, "cwd": cwd, "session_id": "test"}, env=env)
        return d["hookSpecificOutput"]["permissionDecisionReason"] if d else None

    assert "The guard failed (ValueError: boom)" in broken_guard("ls"), "a crash denies"
    gone = os.path.join(base, "gone")
    assert "`git push`" in (reason("git push origin main", gone) or ""), "a folder that is gone lifts no rule"
    repo = new_repo(base)
    fake = os.path.join(base, "fake-git")
    os.makedirs(fake)
    with open(os.path.join(fake, "git"), "w") as fh:
        fh.write("#!/bin/sh\nsleep 30\n")
    os.chmod(os.path.join(fake, "git"), 0o755)
    for command, said in (("git push origin main", "`git push`"), ("touch PRODUCT.md", "say-so")):
        started = time.time()
        hung = reason(command, repo, env={"PATH": fake + ":" + os.environ["PATH"]})
        assert said in (hung or "") and time.time() - started < 10, (command, hung, time.time() - started)
    assert reason("ls", gone) is None, "a command no check needs git for still runs"


# --- stop checks --------------------------------------------------------------------------------


def overlay_found_from_worktree_with_another_name(base):
    main = new_repo(base, "zz-agents-overlay-repo")
    wt = os.path.join(base, "zz-agents-overlay-repo-worktree-session-xyz")
    git(main, "worktree", "add", "-q", "-b", "session/xyz", wt, "trunk")
    name = subprocess.run([os.path.expanduser("~/.agents/bin/repo-name")], cwd=wt, capture_output=True, text=True).stdout.strip()
    assert name == "zz-agents-overlay-repo", name
    vdir = os.path.expanduser("~/.agents/repos/zz-agents-overlay-repo")
    os.makedirs(vdir, exist_ok=True)
    try:
        open(os.path.join(vdir, "verify"), "w").write("#!/bin/sh\necho ran: overlay verify\nexit 1\n")
        os.chmod(os.path.join(vdir, "verify"), 0o755)
        open(os.path.join(wt, "app.py"), "a").write("y = 2\n")
        reason = stop(RUN + "s11", wt, [os.path.join(wt, "app.py")]).get("reason", "")
        assert "ran: overlay verify" in reason, "the repo's overlay must run from a worktree named differently"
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
    """Python with stop_checks as s and git_base as gb imported, in a child process as the hooks run, so a test can
    lower a timeout or break a step."""
    return subprocess.run([sys.executable, "-c", f"import sys, os; sys.path.insert(0, {H!r}); import stop_checks as s, "
                           f"git_base as gb\n{code}"], input=stdin, cwd=cwd, capture_output=True, text=True,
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
    done = in_hooks("gb.GIT_TIMEOUT = 1\nsys.exit(s.main())", base, env, json.dumps({"session_id": session, "cwd": base}))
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
    done = in_hooks("gb.GIT_TIMEOUT = 1\nsys.exit(s.main())", base, env, json.dumps({"session_id": session, "cwd": base}))
    assert "Couldn't finish checking" in done.stdout and os.path.exists(edit_marker(session)), (done.stdout, done.stderr)
    os.remove(edit_marker(session))

    # The verify scripts fail on it instead of hanging.
    env = fake_git(base, slow, slow="diff")
    shared = os.path.join(KIT, "repos", "_shared")
    verify = in_hooks(f"sys.path.insert(0, {shared!r}); import verify_changed\ngb.GIT_TIMEOUT = 1\n"
                      "verify_changed.changed_lines(os.getcwd())", slow, env)
    assert verify.returncode != 0 and "git diff timed out after 1s" in verify.stderr, (verify.returncode, verify.stderr[-500:])
    auto = in_hooks(f"sys.path.insert(0, {shared!r}); import verify_auto\ngb.GIT_TIMEOUT = 1\n"
                    "verify_auto.tracked_files(os.getcwd())", slow, fake_git(base, slow, slow="ls-files"))
    assert auto.returncode != 0 and "git ls-files timed out after 1s" in auto.stderr, (auto.returncode, auto.stderr[-500:])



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


def the_problem_cap_never_hides_a_question(base):
    noisy, tampered = new_repo(base, "zz-noisy"), tamper_repo(base, "zz-tampered")
    open(os.path.join(noisy, "app.py"), "a").write("".join(f"def f{i}(): breakpoint()\n" for i in range(25)))
    edited = [os.path.join(noisy, "app.py")] + edit_tests(tampered, {"src/sum.test.js": ("  expect(total).toBe(3);\n", "")})
    session = RUN + "cap"
    record_edits(session, base, edited)
    payload = json.dumps({"session_id": session, "cwd": base})
    crash = in_hooks("def broken(*args, **kwargs):\n    raise ValueError('boom')\ns.json.dumps = broken\nsys.exit(s.main())",
                     base, stdin=payload)
    assert "boom" in crash.stderr, crash.stderr
    # A kill right after recording the question as asked still leaves the block written.
    killed = in_hooks("s.mark_asked = lambda *args: os._exit(0)\nsys.exit(s.main())", base, stdin=payload)
    assert "[zz-tampered] Assertion removed from" in killed.stdout, (killed.stdout[-300:], killed.stderr[-300:])
    record_edits(session, base, edited)
    reason = (run_hook("stop_checks.py", {"session_id": session, "cwd": base}) or {}).get("reason", "")
    lines = reason.split("\n- ")[1:]
    assert any("[zz-tampered] Assertion removed from src/sum.test.js" in line for line in lines), \
        f"a question not shown before the crash is asked now, past the cap: {lines}"
    verify_failed = in_hooks("print(s.run_verify(os.getcwd())[0] is not None)", noisy).stdout.strip() == "True"  # with ruff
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
    done = subprocess.run(["python3", H + "stop_checks.py", "verify"], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0 and ("ran: ruff" in done.stdout or "skipped: ruff" in done.stdout), done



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
                   and "the request asks for" in q for q in questions), (path, questions)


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
    local_rules = os.path.join(base, "local-rules")
    os.makedirs(local_rules)
    env = {"HOME": base, "AGENTS_LOCAL_DIR": local_rules}
    shared, personal, local = new_repo(base, "shared"), new_repo(base, "personal"), new_repo(base, "local")
    git(shared, "remote", "add", "origin", "git@github.com:someone/app.git")
    git(personal, "remote", "add", "origin", "https://github.com/Me/site.git")
    open(os.path.join(local_rules, "personal-repos.txt"), "w").write("# mine\ngithub.com/me\n")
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
    local_rules = os.path.join(base, "local-rules")
    os.makedirs(local_rules)
    open(os.path.join(local_rules, "mcp-writes.json"), "w").write("{not json")
    env = {"HOME": base, "AGENTS_LOCAL_DIR": local_rules}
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
        "broken MCP rules don't take the shell guard down"
    assert "PRODUCT.md" in shell("echo x > PRODUCT.md"), "nor this one, which still asks before the file"
    os.remove(os.path.join(local_rules, "mcp-writes.json"))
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
    os.makedirs(local_rules, exist_ok=True)
    open(os.path.join(local_rules, "mcp-writes.json"), "w").write("{not json")
    personal = new_repo(base, "personal")
    assert tool({"file_path": os.path.join(personal, "a.py"), "content": "x"}, personal) == "allow", \
        "broken MCP rules don't block every file write"
    os.remove(os.path.join(local_rules, "mcp-writes.json"))
    git(personal, "remote", "add", "origin", "git@github.com:me/site.git")
    git(personal, "config", "remote.origin.pushurl", "git@github.com:someone/site.git")
    open(os.path.join(local_rules, "personal-repos.txt"), "w").write("github.com/me\n")
    assert "say-so" in tool({"file_path": os.path.join(personal, "PRODUCT.md"), "content": "x"}, personal), \
        "a work push destination makes it shared"

    with open(os.path.join(shared, ".git", "config"), "a") as fh:
        fh.write('[remote "x"\n')  # git can't parse its config: that's no proof of a personal repository
    assert "say-so" in shell("touch DESIGN.md"), "a failing git counts as shared"


def impeccable_guard_reads_prose_as_text(base):
    local_rules = os.path.join(base, "local-rules")
    os.makedirs(local_rules)
    env = {"HOME": base, "AGENTS_LOCAL_DIR": local_rules}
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
        done = subprocess.run(["python3", "-c", f"import sys; sys.path.insert(0, {H!r}); import git_base; "
                               "print(git_base.branch_base())"], cwd=repo, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout.strip()

    def leftover(session):
        return "Debug leftover in parent.py" in stop(RUN + session, repo, [os.path.join(repo, "child.py")]).get("reason", "")

    git(repo, "switch", "-q", "-c", "parent")
    commit("parent.py", "breakpoint()\n")
    git(repo, "switch", "-q", "-c", "child")
    commit("child.py", "c = 1\n")
    assert base_of() == "origin/main", "a local-only parent is no evidence"
    assert leftover("k1"), "without a parent the stop hook reads the parent's lines too"

    git(repo, "push", "-q", "origin", "parent")
    assert base_of() == "origin/parent", "a pushed branch in this branch's history is its parent"
    assert not leftover("k2"), "so the stop hook doesn't read the parent's lines"

    left_at = subprocess.run(["python3", H + "git_base.py"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    assert left_at == subprocess.check_output(["git", "rev-parse", "parent"], cwd=repo, text=True).strip(), "run as a command"

    git(repo, "push", "-q", "-u", "origin", "child")
    commit("child2.py", "d = 1\n")
    assert base_of() == "origin/parent", "the branch's own pushed copy is not its parent"
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/backup")
    assert base_of() == "origin/parent", "a pushed branch at HEAD would leave nothing to review"

    git(repo, "config", "branch.child.agentsBase", "main")
    assert base_of() == "origin/main", "a recorded base wins over the pushed parent"
    assert leftover("k3"), "and the stop hook reads from it"

    git(repo, "config", "branch.child.agentsBase", "parent")
    assert base_of() == "origin/parent", "a recorded branch name is read as its origin copy"
    for ignored, why in (("gone", "doesn't resolve"), ("child", "names the branch itself"),
                         ("origin/child", "names its own pushed copy"), ("refs/heads/child", "names the branch itself"),
                         ("refs/remotes/origin/child", "names its own pushed copy"), ("HEAD", "names the branch itself"),
                         ("island", "shares no history")):
        if ignored == "island":
            git(repo, "switch", "-q", "--orphan", "island")
            commit("island.py", "i = 1\n")
            done = subprocess.run(["python3", H + "git_base.py"], cwd=repo, capture_output=True, text=True)
            assert done.returncode == 1 and done.stderr.startswith("git_base.py: ") and "Traceback" not in done.stderr, done
            said = stop(RUN + "k9", repo, [os.path.join(repo, "island.py")])
            assert "Couldn't finish checking" in said.get("reason", ""), f"no base is not an empty change: {said}"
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
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "renamed")
    assert git(repo, "config", "--get-regexp", r"branch\.renamed\.").stdout == "", "and goes with `git branch -D`"


# --- prune_daily ------------------------------------------------------------------------------
STDIN_KIND = "import os; s, n = os.fstat(0), os.stat(os.devnull); print('null' if (s.st_dev, s.st_ino) == (n.st_dev, n.st_ino) else 'other')"


def prune_daily_kit(base, then=""):
    """A copy of prune_daily.py whose bin/prune-merged is a stand-in: each run appends its arguments, directory, prompt
    settings and what its stdin is to base/prune-runs, prints `run <n>`, then runs the shell code `then`. (The hook, the record.)"""
    kit = os.path.join(base, "kit")
    os.makedirs(os.path.join(kit, "hooks"))
    os.makedirs(os.path.join(kit, "bin"))
    for script in ("prune_daily.py", "process_group.py"):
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
    before = os.stat(output)
    assert run_hook("prune_daily.py", {"session_id": RUN + "pw2", "cwd": main}) is None
    time.sleep(1)
    after = os.stat(output)
    assert (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size), "the main checkout shares its stamp"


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
    assert prune_runs(record) == [], prune_runs(record)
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
    assert len(prune_runs(record, 1)) == 1, prune_runs(record)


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
            "prune_daily.supervise()")
    started = time.time()
    with open(output, "w") as fh:
        done = subprocess.run(["python3", "-c", code, os.path.dirname(hook)], cwd=main, stdout=fh,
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


def prune_daily_ignores_a_malformed_payload(base):
    hook, record = prune_daily_kit(base)
    main, _ = repo_with_a_worktree(base)
    # An empty or relative cwd would be read against the hook's own directory, here a repository it could prune.
    for text in ("", "not json", "[]", '{"cwd": 5}', "{}", '{"cwd": "/nowhere/at/all"}', '{"cwd": ""}', '{"cwd": "."}'):
        out = subprocess.run(["python3", hook], input=text, capture_output=True, text=True, timeout=30, cwd=main)
        assert (out.returncode, out.stdout, out.stderr) == (0, "", ""), (text, out)
    assert prune_runs(record) == [], prune_runs(record)


def prune_daily_leaves_no_stamp_for_a_start_it_cannot_make(base):
    hook, record = prune_daily_kit(base)
    main, _ = repo_with_a_worktree(base)
    agents = os.path.join(main, ".git", "agents")
    os.makedirs(agents)
    os.chmod(agents, 0o500)
    try:
        out = prune_daily(hook, main)
    finally:
        os.chmod(agents, 0o700)
    assert (out.returncode, out.stdout) == (0, "") and "Permission denied" in out.stderr, out
    assert not os.path.exists(os.path.join(agents, "prune-daily.stamp")) and prune_runs(record) == [], os.listdir(agents)
    os.chmod(os.path.join(base, "kit", "bin", "prune-merged"), 0o644)  # can't be run
    out = prune_daily(hook, main, "s2")
    assert (out.returncode, out.stdout, out.stderr) == (0, "", ""), out
    assert not os.path.exists(os.path.join(agents, "prune-daily.stamp")) and prune_runs(record) == [], os.listdir(agents)
    os.chmod(os.path.join(base, "kit", "bin", "prune-merged"), 0o755)
    os.makedirs(os.path.join(agents, "prune-daily.log"))  # fails the start after the day's stamp is written
    out = prune_daily(hook, main, "s3")
    assert (out.returncode, out.stdout) == (0, "") and "prune-daily.log" in out.stderr, out
    assert not os.path.exists(os.path.join(agents, "prune-daily.stamp")), "a start that failed leaves no stamp: the next session tries again"


TESTS = [a_stacked_branch_is_measured_against_its_parent, guard_blocks_irreversible, the_agent_stays_out_of_the_approvals,
         guard_allows_routine, guard_resolves_rm_variables, guard_allows_worktree_and_cache_deletes,
         guard_keeps_variables_through_heredocs_and_quoted_text, guard_keeps_chain_assignments_after_sure_steps,
         guard_judges_loop_words_one_by_one, guard_denials_name_the_rewrite, guard_reads_code_not_text,
         guard_command_starts_stay_on_their_line, guard_reads_through_wrappers_and_scripts,
         guard_judges_a_delete_wherever_it_runs, guard_judges_a_function_where_it_is_called,
         guard_reads_a_run_string_as_its_shell_gets_it, guard_judges_a_command_held_in_a_variable,
         guard_keeps_the_temp_roots, guard_follows_a_link_the_command_makes, guard_adds_no_denial_for_routine_deletes,
         guard_judges_deep_commands_in_time, guard_only_reads_github_while_reviewing_for_a_coworker,
         nothing_goes_out_on_a_pull_request_that_waits_for_the_user_before_they_say_so,
         guard_mcp_linear, guard_mcp_knows_a_service_under_every_name_its_server_has,
         naming_a_connected_service_approves_it_but_a_link_to_it_does_not, asking_for_a_service_approves_its_writes_for_that_turn,
         broken_local_rules_block_mcp_calls_instead_of_letting_them_through,
         a_turn_approval_that_cant_be_removed_is_moved_aside,
         an_answer_to_the_agents_offer_approves_the_service_it_named,
         a_write_to_an_object_the_user_approved_is_approved_for_the_session,
         an_allow_line_approves_a_database_statement_for_that_turn,
         a_plain_request_approves_a_database_statement_for_that_turn,
         a_message_asking_to_merge_approves_gh_pr_merge_for_that_turn,
         a_message_asking_to_push_approves_that_protected_branch, a_first_push_to_an_empty_remote_needs_no_approval,
         guard_fails_closed, overlay_found_from_worktree_with_another_name,
         overlay_edited_while_it_runs_still_runs_as_it_started, stop_catches_leftovers_in_worktree,
         stop_checks_edits_after_its_directory_is_removed, stop_skips_a_checkout_removed_while_checked,
         stop_catches_committed_leftover, stop_falls_back_to_auto_verify, stop_continues_only_once,
         the_stop_message_forbids_working_around_a_check_and_names_no_heading, stop_flags_secrets_redacted,
         stop_asks_about_removed_assertions, stop_asks_about_loosened_assertions,
         stop_asks_about_changed_expected_values_only_beside_code, stop_asks_about_each_weakened_test_once,
         stop_asks_about_assertions_their_rewrite_hides, stop_reads_every_hunk_of_the_branch,
         post_edit_syntax_feedback,
         a_git_call_that_hangs_times_out_and_keeps_the_edits, stop_clears_only_the_edits_it_checked,
         a_delete_only_patch_is_checked, the_problem_cap_never_hides_a_question,
         impeccable_files_in_a_shared_repo_need_the_user_first, impeccable_guard_edge_cases,
         impeccable_guard_reads_prose_as_text, prune_daily_starts_a_run_once_a_day,
         prune_daily_runs_from_a_worktree_on_the_main_checkouts_stamp,
         prune_daily_starts_nothing_where_it_cannot_prune, prune_daily_starts_one_run_for_concurrent_sessions,
         prune_daily_returns_while_its_run_goes_on, prune_daily_stops_a_run_past_its_limit,
         prune_daily_stops_a_run_whose_group_is_only_zombies, prune_daily_ignores_a_malformed_payload,
         prune_daily_leaves_no_stamp_for_a_start_it_cannot_make]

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
    print("".join(out for _, out in outcomes), end="")
    failed = sum(not passed for passed, _ in outcomes)
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)

shutil.rmtree(STATE, ignore_errors=True)

failed = [(n, e) for n, e in RESULTS if e]
for name, err in RESULTS:
    print(f"{'FAIL' if err else 'ok  '} {name}")
    if err:
        print("     " + err.strip().replace("\n", "\n     "))
sys.exit(1 if failed else 0)
