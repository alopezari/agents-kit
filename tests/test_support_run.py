#!/usr/bin/env python3
"""bin/support-run: the support role's command per harness, read-only, and every way it can fail, against stub CLIs."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

# The tests set roles and switch phases: a home of our own keeps them out of the real approvals.
KIT = os.path.realpath(os.path.expanduser("~/.agents"))
os.environ["HOME"] = tempfile.mkdtemp(prefix="agents-test-support-run-home-")
os.makedirs(os.path.expanduser("~/.agents/logs"))
for entry in set(os.listdir(KIT)) - {"logs", "approvals"}:
    os.symlink(os.path.join(KIT, entry), os.path.expanduser(f"~/.agents/{entry}"))
os.environ.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
# The session these tests run in must not decide the same-harness warning.
for name in ("CLAUDECODE", "CODEX_THREAD_ID", "AGENTS_HARNESS"):
    os.environ.pop(name, None)
SUPPORT_RUN = os.path.expanduser("~/.agents/bin/support-run")
SWITCHES = os.path.expanduser("~/.agents/hooks/phase_switches.py")
ROLES_STORE = os.path.join(os.path.expanduser("~/.agents"), "approvals", "phases")
PROMPT = "Review this change: \u201cna\u00efve\u201d 'quoted' \"text\" $HOME `x`.\n" + "diff line\n" * 2000
ANSWER = "No findings.\n"
DEFAULT_AGY_MODEL, DEFAULT_CODEX, DEFAULT_CLAUDE = "gemini-4-neon-high", ("gpt-6.1-sol", "high"), ("opus", "medium")

# Each stub records how it was called, then acts as $STUB says: answer, fail, signed-out, no-output, empty or hang.
STUB = r'''#!{python}
import json, os, subprocess, sys, time
argv = sys.argv[1:]
record = {{"argv": argv, "stdin": "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()}}
if "--add-dir" in argv:
    folder = argv[argv.index("--add-dir") + 1]
    record["folder"] = folder
    record["prompt_file"] = open(os.path.join(folder, "prompt.md")).read()
mode = os.environ.get("STUB", "answer")
if mode == "hang":
    record["child"] = subprocess.Popen(["sleep", "60"]).pid
open(os.environ["STUB_LOG"], "w").write(json.dumps(record))
if mode == "answer":
    sys.stdout.write({answer!r})
elif mode == "fail":
    sys.stderr.write("panic: model overloaded\nmore detail\n"); sys.exit(7)
elif mode == "signed-out":
    sys.stderr.write({signed_out!r}); sys.exit(1)
elif mode == "no-output":
    sys.stdout.write({no_output!r})
elif mode == "hang":
    time.sleep(60)
'''
# agy's own words, as it prints them with exit 0 when its headless mode denied a tool the reviewer asked for
AGY_NO_OUTPUT = 'jetski: no output produced \u2014 a tool required the "command" permission, which headless mode denies\n'
SIGNED_OUT = {"agy": "Error: not signed in. Run agy to sign in.\n", "codex": "Error: Not logged in. Run `codex login`.\n",
              "claude": "Invalid API key · Please run /login\n"}


def sh(cwd, *cmd):
    done = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, (cmd, done.stdout, done.stderr)
    return done.stdout


def new_repo(base):
    repo = os.path.join(base, "repo")
    os.makedirs(repo)
    sh(repo, "git", "init", "-q", "-b", "main")
    sh(repo, "git", "commit", "-q", "--allow-empty", "-m", "base")
    sh(repo, "git", "checkout", "-q", "-b", "feat")
    return repo


def stubs(base, clis=("agy", "codex", "claude")):
    """A PATH with the stub CLIs, python3 and git, and none of the real reviewers."""
    folder = os.path.join(base, "bin")
    os.makedirs(folder, exist_ok=True)
    for cli in clis:
        path = os.path.join(folder, cli)
        open(path, "w").write(STUB.format(python=sys.executable, answer=ANSWER, signed_out=SIGNED_OUT[cli], no_output=AGY_NO_OUTPUT))
        os.chmod(path, 0o755)
    for tool in ("python3", "git"):
        os.symlink(sys.executable if tool == "python3" else shutil.which(tool), os.path.join(folder, tool))
    return folder + os.pathsep + "/usr/bin:/bin"


def support_run(cwd, path, prompt=PROMPT, *args, stub="answer", env=None, timeout=60):
    log = os.path.join(cwd, "..", "stub.json")
    if os.path.exists(log):
        os.remove(log)
    done = subprocess.run([SUPPORT_RUN, *args], cwd=cwd, input=prompt, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "PATH": path, "STUB": stub, "STUB_LOG": log, **(env or {})})
    called = json.load(open(log)) if os.path.exists(log) else None
    return done, called


def role(cwd, *words):
    sh(cwd, sys.executable, SWITCHES, "set", "role", *words)


def runs_each_harness_with_its_own_read_only_command(base):
    repo, path = new_repo(base), stubs(base)
    done, called = support_run(repo, path)
    assert done.returncode == 0 and done.stdout == ANSWER, done
    folder = called["folder"]
    assert called["argv"][:-1] == ["--mode", "plan", "--model", DEFAULT_AGY_MODEL, "--add-dir", folder,
                                   "--print-timeout", "900s", "-p"], called["argv"]
    assert os.path.join(folder, "prompt.md") in called["argv"][-1], "the instruction names the prompt file"
    assert called["prompt_file"] == PROMPT and called["stdin"] == "", "the prompt goes through the file, not stdin"
    assert not os.path.exists(folder), "the prompt's folder is removed after a run"

    role(repo, "support", "codex", "--global")
    done, called = support_run(repo, path, PROMPT, "--timeout", "30")
    assert done.returncode == 0 and done.stdout == ANSWER, done
    assert called["argv"] == ["exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "-m", DEFAULT_CODEX[0],
                              "-c", f"model_reasoning_effort={DEFAULT_CODEX[1]}", "-"], called["argv"]
    assert called["stdin"] == PROMPT

    role(repo, "support", "claude-code:sonnet:low")  # the branch's own beats the global codex
    done, called = support_run(repo, path)
    assert done.returncode == 0 and done.stdout == ANSWER, done
    assert called["argv"] == ["-p", "--model", "sonnet", "--effort", "low", "--no-session-persistence",
                              "--strict-mcp-config", "--allowedTools", "Read,Grep,Glob",
                              "--disallowedTools", "Edit,Write,Bash"], called["argv"]
    assert called["stdin"] == PROMPT

    role(repo, "support", "antigravity:gemini-4-flash", "repo")
    role(repo, "support", "default")
    done, called = support_run(repo, path, PROMPT, "--timeout", "45")
    assert called["argv"][3] == "gemini-4-flash" and called["argv"][7] == "45s", called["argv"]


def refuses_before_running_with_the_fix(base):
    repo, path = new_repo(base), stubs(base)
    for prompt in ("", " \n\t\n"):
        done, called = support_run(repo, path, prompt)
        assert done.returncode != 0 and called is None and "stdin" in done.stderr, done
    done, called = support_run(repo, path, PROMPT, "--timeout", "soon")
    assert done.returncode != 0 and called is None and "--timeout" in done.stderr, done

    no_agy = stubs(os.path.join(base, "no-agy"), clis=("codex", "claude"))
    done, called = support_run(repo, no_agy)
    assert done.returncode != 0 and called is None, done
    assert "agy" in done.stderr and "PATH" in done.stderr and "role support" in done.stderr, done.stderr

    sh(repo, sys.executable, SWITCHES, "set", "off", "second-model")
    done, called = support_run(repo, path)
    assert done.returncode == 3 and called is None and "second-model" in done.stderr, done
    sh(repo, sys.executable, SWITCHES, "set", "on", "second-model")

    # codex-review names the reading only while codex is support.
    sh(repo, sys.executable, SWITCHES, "set", "off", "codex-review", "--global")
    done, called = support_run(repo, path)
    assert done.returncode == 0 and called, ("an inactive alias leaves antigravity's reading on", done)
    role(repo, "support", "codex")
    done, called = support_run(repo, path)
    assert done.returncode == 3 and called is None and "codex-review" in done.stderr, done
    sh(repo, sys.executable, SWITCHES, "set", "on", "codex-review", "--global")

    roles = os.path.join(ROLES_STORE, "global.roles.json")
    os.makedirs(ROLES_STORE, exist_ok=True)
    open(roles, "w").write("{not json")
    done, called = support_run(repo, path)
    assert done.returncode == 1 and called is None and roles in done.stderr, done
    os.remove(roles)


def reports_each_reviewer_failure_with_the_fix(base):
    repo, path = new_repo(base), stubs(base)
    for support, cli in (("antigravity", "agy"), ("codex", "codex"), ("claude-code", "claude")):
        role(repo, "support", support)
        done, called = support_run(repo, path, stub="signed-out")
        assert done.returncode != 0 and called, done
        assert "signed in" in done.stderr and cli in done.stderr, (support, done.stderr)
        done, called = support_run(repo, path, stub="fail")
        assert done.returncode != 0 and "exit 7" in done.stderr and "model overloaded" in done.stderr, (support, done)
        assert "more detail" not in done.stdout, "a failure prints no answer"
        done, called = support_run(repo, path, stub="no-output")
        if support == "antigravity":
            assert done.returncode != 0 and done.stdout == "", done
            assert "no output produced" in done.stderr and "run no commands" in done.stderr, done.stderr
            assert not os.path.exists(called["folder"]), "the prompt's folder is removed after a failure"
        else:
            assert done.returncode == 0 and done.stdout == AGY_NO_OUTPUT, "only agy's own message is no answer"


def a_timeout_kills_the_reviewers_process_group(base):
    repo, path = new_repo(base), stubs(base)
    started = time.monotonic()
    done, called = support_run(repo, path, PROMPT, "--timeout", "1", stub="hang")
    assert done.returncode != 0 and time.monotonic() - started < 20, done
    assert "1 s" in done.stderr and "--timeout" in done.stderr, done.stderr
    assert called["argv"][7] == "1s"
    for _ in range(40):  # the orphan is reaped a moment after its group is killed
        try:
            os.kill(called["child"], 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the reviewer's own child outlived the timeout")
    assert not os.path.exists(called["folder"]), "the prompt's folder is removed after a timeout"


def a_killed_run_removes_the_prompt(base):
    repo, path = new_repo(base), stubs(base)
    log = os.path.join(base, "stub.json")
    proc = subprocess.Popen([SUPPORT_RUN], cwd=repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            env={**os.environ, "PATH": path, "STUB": "hang", "STUB_LOG": log})
    proc.stdin.write(PROMPT)
    proc.stdin.close()
    for _ in range(200):
        if os.path.exists(log) and os.path.getsize(log):
            break
        time.sleep(0.05)
    called = json.load(open(log))
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=20)
    assert proc.returncode != 0
    assert not os.path.exists(called["folder"]), "the prompt's folder is removed when the run is killed"
    for _ in range(40):
        try:
            os.kill(called["child"], 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the reviewer outlived support-run")


def warns_when_support_is_the_sessions_own_harness(base):
    repo, path = new_repo(base), stubs(base)
    done, _ = support_run(repo, path, env={"CLAUDECODE": "1"})
    assert done.returncode == 0 and "warning:" not in done.stderr, done.stderr
    role(repo, "support", "claude-code")
    done, called = support_run(repo, path, env={"CLAUDECODE": "1"})
    warnings = [line for line in done.stderr.splitlines() if line.startswith("warning:")]
    assert done.returncode == 0 and done.stdout == ANSWER and called, done
    assert len(warnings) == 1 and "claude-code" in warnings[0] and "role support" in warnings[0], done.stderr
    done, _ = support_run(repo, path, env={"AGENTS_HARNESS": "codex"})
    assert "warning:" not in done.stderr, ("a Codex session reviewed by Claude", done.stderr)
    done, _ = support_run(repo, path)  # no known session: main (claude-code by default) decides
    assert done.returncode == 0 and done.stderr.startswith("warning:") and "main" in done.stderr, done.stderr
    role(repo, "main", "codex")
    done, _ = support_run(repo, path)
    assert "warning:" not in done.stderr, done.stderr

    outside = os.path.join(base, "loose")
    os.makedirs(outside)
    done, called = support_run(outside, path)
    assert done.returncode == 0 and called["argv"][3] == DEFAULT_AGY_MODEL, ("outside a repo, global roles", done)


TESTS = kit_home.selected([runs_each_harness_with_its_own_read_only_command, refuses_before_running_with_the_fix,
                           reports_each_reviewer_failure_with_the_fix, a_timeout_kills_the_reviewers_process_group,
                           a_killed_run_removes_the_prompt, warns_when_support_is_the_sessions_own_harness])

failed = 0
for test in TESTS:
    base = tempfile.mkdtemp(prefix="agents-test-support-run-")
    shutil.rmtree(ROLES_STORE, ignore_errors=True)  # each test starts from the default roles and no switches
    try:
        test(base)
        print(f"ok   {test.__name__}")
    except Exception as error:  # noqa: BLE001 - report every failure, keep running the rest
        failed += 1
        print(f"FAIL {test.__name__}\n     {type(error).__name__}: {error}")
    finally:
        shutil.rmtree(base, ignore_errors=True)
shutil.rmtree(os.environ["HOME"], ignore_errors=True)
print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
sys.exit(1 if failed else 0)
