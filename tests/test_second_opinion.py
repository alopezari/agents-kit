#!/usr/bin/env python3
"""bin/second-opinion: the read-only command of each reviewer, and every way it can fail, against stub CLIs."""
import kit_home  # first: sets HOME
import json
import os
import signal
import subprocess
import sys
import time

SECOND_OPINION = os.path.join(kit_home.CHECKOUT, "bin", "second-opinion")
AGY_BRAIN = os.path.expanduser("~/.gemini/antigravity-cli/brain")
CONVERSATION = "f9e8a5b5-5f60-43f0-8415-0bdc55b29b05"
PROMPT = "Review this change: \u201cna\u00efve\u201d 'quoted' \"text\" $HOME `x`.\n" + "diff line\n" * 2000
ANSWER = "No findings.\n"
DEFAULT_AGY_MODEL, DEFAULT_CODEX, DEFAULT_CLAUDE = "gemini-4-neon-high", ("gpt-6.1-sol", "high"), ("opus", "medium")

# Each stub records how it was called, then acts as $STUB says: answer, fail, fail-after-start, fail-mentions-sign-in, signed-out, no-output, garbled, stops-itself or hang.
# agy answers in its JSON shape, and its `conversations clean` is logged apart, failing or hanging when $STUB_CLEAN says so.
STUB = r'''#!{python}
import json, os, subprocess, sys, time
argv = sys.argv[1:]
agy = os.path.basename(sys.argv[0]) == "agy"
if argv[:1] == ["conversations"]:
    open(os.environ["STUB_LOG"] + ".clean", "w").write(json.dumps(argv))
    if os.environ.get("STUB_CLEAN") == "fail":
        sys.stderr.write("conversation is locked\n"); sys.exit(1)
    if os.environ.get("STUB_CLEAN") == "hang":
        time.sleep(30)
    sys.exit(0)
def said(answer, **more):
    if not agy:
        return answer
    return json.dumps(dict(conversation_id={conversation!r}, status="SUCCESS", response=answer, **more))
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
    sys.stdout.write(said({answer!r}))
elif mode == "fail":
    sys.stdout.write("partial thoughts\n"); sys.stderr.write("loading model\nError: model overloaded\n"); sys.exit(7)
elif mode == "fail-mentions-sign-in":
    sys.stdout.write("Please sign in to read the rest\n"); sys.stderr.write("Error: quota exceeded\n"); sys.exit(7)
elif mode == "signed-out":
    sys.stderr.write({signed_out!r}); sys.exit(1)
elif mode == "no-output":
    sys.stdout.write(said("", denied_actions=[dict(action="command", display_name="Bash")]) if agy else "\n")
elif mode == "fail-after-start":
    sys.stdout.write(json.dumps(dict(conversation_id={conversation!r}, status="ERROR", response="")) if agy else ""); sys.stderr.write("Error: model overloaded\n"); sys.exit(3)
elif mode == "garbled":
    sys.stdout.write("jetski: something else entirely\n")
elif mode == "stops-itself":  # agy's own --print-timeout ends the run
    # the real agy ends about 3 s past its --print-timeout (measured with 15s: 18 s)
    time.sleep(float(argv[argv.index("--print-timeout") + 1].rstrip("s")) + float(os.environ.get("STUB_OVERRUN", "0")))
    sys.stdout.write(json.dumps(dict(conversation_id={conversation!r}, status="TIMEOUT", response=""))); sys.exit(1)
elif mode == "hang":
    time.sleep(60)
'''
SIGN_IN_FIX = {"agy": "run `agy`", "codex": "codex login", "claude": "/login"}
SIGNED_OUT = {"agy": "Error: not signed in. Run agy to sign in.\n", "codex": "Error: Not logged in. Run `codex login`.\n",
              "claude": "Invalid API key · Please run /login\n"}


def stubs(base, clis=("agy", "codex", "claude")):
    """A PATH with the stub CLIs and python3, and none of the real reviewers."""
    folder = os.path.join(base, "bin")
    os.makedirs(folder, exist_ok=True)
    for cli in clis:
        path = os.path.join(folder, cli)
        open(path, "w").write(STUB.format(python=sys.executable, answer=ANSWER, signed_out=SIGNED_OUT[cli],
                                              conversation=CONVERSATION))
        os.chmod(path, 0o755)
    os.symlink(sys.executable, os.path.join(folder, "python3"))
    return folder + os.pathsep + "/usr/bin:/bin"


def ask(base, path, *args, prompt=PROMPT, stub="answer", env=None):
    log = os.path.join(base, "stub.json")
    if os.path.exists(log):
        os.remove(log)
    done = subprocess.run([SECOND_OPINION, *args], cwd=base, input=prompt, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PATH": path, "STUB": stub, "STUB_LOG": log, **(env or {})})
    called = json.load(open(log)) if os.path.exists(log) else None
    if called is not None and os.path.exists(log + ".clean"):
        called["cleaned"] = json.load(open(log + ".clean"))
        os.remove(log + ".clean")
    return done, called


def runs_each_reviewer_with_its_own_read_only_command(base):
    path = stubs(base)
    os.makedirs(os.path.join(AGY_BRAIN, CONVERSATION, ".system_generated"))
    done, called = ask(base, path)
    assert done.returncode == 0 and done.stdout == ANSWER, done
    folder = called["folder"]
    assert called["argv"][:-1] == ["--mode", "plan", "--model", DEFAULT_AGY_MODEL, "--add-dir", folder,
                                   "--print-timeout", "840s", "--output-format", "json", "-p"], called["argv"]
    assert called["cleaned"] == ["conversations", "clean", "--yes", CONVERSATION], "agy forgets the run's conversation"
    assert not os.path.exists(os.path.join(AGY_BRAIN, CONVERSATION)), "and the brain folder holding its transcript"
    assert "warning:" not in done.stderr, done.stderr
    assert os.path.join(folder, "prompt.md") in called["argv"][-1], "the instruction names the prompt file"
    assert called["prompt_file"] == PROMPT and called["stdin"] == "", "the prompt goes through the file, not stdin"
    assert not os.path.exists(folder), "the prompt's folder is removed after a run"

    done, called = ask(base, path, "--timeout", "30", env={"SECOND_OPINION": "codex"})
    assert done.returncode == 0 and done.stdout == ANSWER, done
    assert called["argv"] == ["exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "-m", DEFAULT_CODEX[0],
                              "-c", f"model_reasoning_effort={DEFAULT_CODEX[1]}", "-"], called["argv"]
    assert called["stdin"] == PROMPT

    done, called = ask(base, path, "--with", "claude:sonnet:low", env={"SECOND_OPINION": "codex"})
    assert done.returncode == 0 and done.stdout == ANSWER, done
    assert called["argv"] == ["-p", "--model", "sonnet", "--effort", "low", "--no-session-persistence",
                              "--strict-mcp-config", "--tools", "Read,Grep,Glob"], called["argv"]
    assert called["stdin"] == PROMPT

    done, called = ask(base, path, "--with", "agy:gemini-4-flash", "--timeout", "45")
    assert called["argv"][3] == "gemini-4-flash" and called["argv"][7] == "35s", called["argv"]

    os.makedirs(os.path.join(AGY_BRAIN, CONVERSATION))
    done, called = ask(base, path, env={"STUB_CLEAN": "fail"})
    assert done.returncode == 0 and done.stdout == ANSWER, "a failed cleanup keeps the answer"
    assert CONVERSATION in done.stderr and "conversation is locked" in done.stderr, done.stderr
    assert not os.path.exists(os.path.join(AGY_BRAIN, CONVERSATION)), "the transcript goes even when agy's clean fails"


def refuses_before_running_with_the_fix(base):
    path = stubs(base)
    for prompt in ("", " \n\t\n"):
        done, called = ask(base, path, prompt=prompt)
        assert done.returncode == 2 and called is None and "stdin" in done.stderr, done
    for wrong in ("soon", "0", "\u00b2", "-5"):
        done, called = ask(base, path, "--timeout", wrong)
        assert done.returncode == 2 and called is None and "--timeout" in done.stderr, (wrong, done)
    for wrong in ("gemini", ":opus"):
        done, called = ask(base, path, "--with", wrong)
        assert done.returncode == 2 and called is None and "agy, codex, claude" in done.stderr, (wrong, done)


def asks_the_first_installed_reviewer_and_says_when_there_is_none(base):
    done, called = ask(base, stubs(os.path.join(base, "no-agy"), clis=("codex", "claude")))
    assert done.returncode == 0 and called["argv"][0] == "exec" and "asking codex" in done.stderr, done
    done, called = ask(base, stubs(os.path.join(base, "no-codex"), clis=("agy", "claude")), "--with", "codex")
    assert done.returncode == 3 and called is None and "`codex` isn't on PATH" in done.stderr, done
    done, called = ask(base, stubs(os.path.join(base, "none"), clis=()))
    assert done.returncode == 3 and called is None and "no reviewer is installed" in done.stderr, done


def prefers_another_provider_than_the_agent_asking(base):
    path = stubs(base, clis=("codex", "claude"))
    in_codex = {"CODEX_THREAD_ID": "t1", "CLAUDECODE": "1"}  # a Codex run started from Claude Code
    done, called = ask(base, path, env=in_codex)
    assert "asking claude" in done.stderr and "warning:" not in done.stderr, done.stderr
    done, called = ask(base, path, env={"CLAUDECODE": "1"})
    assert "asking codex" in done.stderr and "warning:" not in done.stderr, done.stderr
    done, called = ask(base, stubs(os.path.join(base, "all")), env={"ANTIGRAVITY_CONVERSATION_ID": "c1", "CLAUDECODE": "1"})
    assert "asking codex" in done.stderr and "warning:" not in done.stderr, "an Antigravity run started from Claude Code"
    done, called = ask(base, path, env={**in_codex, "SECOND_OPINION": "codex"})
    assert done.returncode == 0 and "warning: codex is the agent asking" in done.stderr, done.stderr
    done, called = ask(base, stubs(os.path.join(base, "alone"), clis=("claude",)), env={"CLAUDECODE": "1"})
    assert done.returncode == 0 and "warning: claude is the agent asking" in done.stderr, "the only one installed still answers"


def reports_each_reviewer_failure_with_the_fix(base):
    path = stubs(base)
    for cli in ("agy", "codex", "claude"):
        reviewer = {"SECOND_OPINION": cli}
        done, called = ask(base, path, stub="signed-out", env=reviewer)
        assert done.returncode == 1 and called, done
        assert "signed in" in done.stderr and SIGN_IN_FIX[cli] in done.stderr, (cli, done.stderr)
        done, called = ask(base, path, stub="fail-mentions-sign-in", env=reviewer)
        assert done.returncode == 1 and "signed in" not in done.stderr and "quota" in done.stderr, (cli, done.stderr)
        done, called = ask(base, path, stub="fail", env=reviewer)
        assert done.returncode == 1 and "exit 7" in done.stderr and "model overloaded" in done.stderr, (cli, done)
        assert "loading model" not in done.stderr, "the error is the last thing the CLI said, not its first"
        assert done.stdout == "", "a failure prints no answer"
        done, called = ask(base, path, stub="no-output", env=reviewer)
        if cli == "agy":
            assert done.returncode == 1 and done.stdout == "", done
            assert "empty answer" in done.stderr and "Bash" in done.stderr, done.stderr
            assert not os.path.exists(called["folder"]), "the prompt's folder is removed after a failure"
            assert called["cleaned"][-1] == CONVERSATION, "a failed run is forgotten too"
            done, called = ask(base, path, stub="fail-after-start", env=reviewer)
            assert done.returncode == 1 and "exit 3" in done.stderr and "model overloaded" in done.stderr, done
            assert called.get("cleaned", [None])[-1] == CONVERSATION, "a run agy ended with an error is forgotten too"
            done, called = ask(base, path, stub="garbled", env=reviewer)
            assert done.returncode == 1 and done.stdout == "" and "JSON" in done.stderr, done
            assert "agy conversations list" in done.stderr and "antigravity-cli/brain" in done.stderr, \
                "with no id to forget, it says where the prompt may still be"
            done, called = ask(base, path, "--timeout", "3", stub="stops-itself", env=reviewer)
            assert float(called["argv"][7].rstrip("s")) < 3, "agy stops before second-opinion, even on a short timeout"
            assert done.returncode == 1 and "--timeout" in done.stderr, f"a run agy stopped at its limit says so: {done}"
            done, called = ask(base, path, "--timeout", "14", stub="stops-itself", env={"STUB_OVERRUN": "3"})
            assert called.get("cleaned", [None])[-1] == CONVERSATION, \
                f"agy, running past its own limit as the real one does, still ends in time to be forgotten: {done.stderr}"
            done, called = ask(base, path, stub="fail-after-start", env=reviewer)
            assert "--timeout" not in done.stderr, f"a run that failed early isn't told to take longer: {done.stderr}"
            started = time.monotonic()
            done, called = ask(base, path, "--timeout", "3", stub="stops-itself", env={"STUB_CLEAN": "hang"})
            assert time.monotonic() - started < 6, "a hung cleanup still ends within --timeout"
            assert "warning:" in done.stderr and "agy conversations clean" in done.stderr, done.stderr
            done, called = ask(base, path, "--timeout", "3", stub="fail-after-start", env={"STUB_CLEAN": "hang"})
            assert "time limit" not in done.stderr, f"a slow cleanup isn't the reviewer's time limit: {done.stderr}"
        else:
            assert done.returncode == 1 and done.stdout == "" and "empty answer" in done.stderr, done


def a_timeout_kills_the_reviewers_process_group(base):
    path = stubs(base)
    started = time.monotonic()
    done, called = ask(base, path, "--timeout", "1", stub="hang")
    assert done.returncode == 1 and time.monotonic() - started < 20, done
    assert "1 s" in done.stderr and "--timeout" in done.stderr, done.stderr
    assert "agy conversations list" in done.stderr and "antigravity-cli/brain" in done.stderr, \
        "a killed agy run may keep the prompt: say where to find and delete it"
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
    path = stubs(base)
    log = os.path.join(base, "stub.json")
    proc = subprocess.Popen([SECOND_OPINION], cwd=base, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
    assert proc.returncode == 128 + signal.SIGTERM
    assert not os.path.exists(called["folder"]), "the prompt's folder is removed when the run is killed"
    for _ in range(40):
        try:
            os.kill(called["child"], 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("the reviewer outlived second-opinion")


kit_home.run([runs_each_reviewer_with_its_own_read_only_command, refuses_before_running_with_the_fix,
              asks_the_first_installed_reviewer_and_says_when_there_is_none,
              prefers_another_provider_than_the_agent_asking, reports_each_reviewer_failure_with_the_fix,
              a_timeout_kills_the_reviewers_process_group, a_killed_run_removes_the_prompt], "second-opinion")
