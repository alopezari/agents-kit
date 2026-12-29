#!/usr/bin/env python3
"""adapters/antigravity/hook.py as Antigravity calls it: one of its events on stdin, its answer on stdout."""
import kit_home  # first: sets HOME
import json
import os
import shutil
import subprocess

HOOK = os.path.join(kit_home.CHECKOUT, "adapters", "antigravity", "hook.py")
LINEAR = {"ServerName": "linear", "ToolName": "create_issue", "Arguments": {"title": "Flaky test"}}


def fire(base, event, hook=HOOK, **fields):
    """(the answer or None, the finished process) for an event of the main conversation."""
    payload = {"hookEventName": event, "conversationId": "main", "rootConversationId": "main", "cwd": base, **fields}
    done = subprocess.run(["python3", hook], input=json.dumps(payload), capture_output=True, text=True, timeout=60,
                          env={**os.environ, "AGENTS_TEST": "1", "TMPDIR": os.environ["HOME"]})
    return json.loads(done.stdout) if done.stdout.strip() else None, done


def tool(base, name, args, event="PreToolUse", **fields):
    said, done = fire(base, event, toolCall={"id": "call-1", "name": name, "args": args}, **fields)
    assert done.returncode == 0, done
    return said


def denied(said):
    return bool(said) and said["decision"] == "deny" and bool(said["reason"])


def the_guards_see_every_way_to_write(base):
    approval = os.path.join(os.environ["HOME"], ".agents", "approvals", "linear")
    for name, args in [("run_command", {"CommandLine": "git push --force origin main"}),
                       ("manage_task", {"Action": "send_input", "TaskId": "t1", "Input": "git push --force origin main\n"}),
                       ("write_file", {"Path": approval, "Content": ""}),
                       ("edit_file", {"Path": approval, "Target": "a", "Replacement": "b"}),
                       ("call_mcp_tool", LINEAR)]:
        assert denied(tool(base, name, args)), (name, args)
    for name, args in [("run_command", {"CommandLine": "git status"}), ("manage_task", {"Action": "list"}),
                       ("write_file", {"Path": f"{base}/a.txt", "Content": "a"}), ("read_file", {"Path": approval}),
                       ("edit_file", {"Path": f"{base}/a.txt", "Edits": [{"Target": "a", "Replacement": "b"}]}),
                       ("call_mcp_tool", {**LINEAR, "ToolName": "get_issue"})]:
        assert tool(base, name, args) is None, (name, args)


def a_guard_that_fails_denies(base):
    done = subprocess.run(["python3", HOOK], input="not json", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and denied(json.loads(done.stdout)), done
    kit = os.path.join(base, "kit")
    shutil.copytree(os.path.join(kit_home.CHECKOUT, "adapters"), os.path.join(kit, "adapters"))
    os.makedirs(os.path.join(kit, "hooks"))
    call = {"id": "call-1", "name": "run_command", "args": {"CommandLine": "ls"}}
    for guard in ("raise SystemExit(1)", "print('not json')", None):
        path = os.path.join(kit, "hooks", "guard_bash.py")
        if guard:
            with open(path, "w") as fh:
                fh.write(guard)
        else:
            os.remove(path)
        said, done = fire(base, "PreToolUse", hook=os.path.join(kit, "adapters", "antigravity", "hook.py"), toolCall=call)
        assert done.returncode == 0 and denied(said) and "guard failed" in said["reason"], (guard, done)


def the_users_message_approves_one_write(base):
    def message(text, transcript=None, **fields):
        said, done = fire(base, "PreInvocation", **{"invocationNum": 0, "lastUserInput": text, "transcriptPath": transcript, **fields})
        assert done.returncode == 0, done
        return said

    assert denied(tool(base, "call_mcp_tool", LINEAR))
    message("create the issue in Linear", conversationId="subagent")
    message("create the issue in Linear", invocationNum=3)
    assert denied(tool(base, "call_mcp_tool", LINEAR)), "only a message of the user's approves"
    message("create the issue in Linear")
    assert tool(base, "call_mcp_tool", LINEAR, conversationId="subagent") is None, "a subagent works under the same approval"
    tool(base, "call_mcp_tool", LINEAR, event="PostToolUse", result="created")
    message("now fix the test")
    assert denied(tool(base, "call_mcp_tool", LINEAR)), "until the next message"

    def entry(source, kind, content, **extra):
        return {"source": source, "type": kind, "content": content, **extra}

    def user(text):
        return entry("USER_EXPLICIT", "USER_INPUT", f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nnow\n</ADDITIONAL_METADATA>")

    offer = entry("MODEL", "PLANNER_RESPONSE", "The draft is ready.\n\nShould I create the issue in Linear?")
    call = entry("MODEL", "PLANNER_RESPONSE", "", tool_calls=[{"name": "run_command"}])
    stop = entry("SYSTEM", "SYSTEM_MESSAGE", "a stop hook")
    for want, history in [("allow", [user("look at the test"), offer, user("yes")]), ("allow", [offer]), ("allow", [offer, stop]),
                          ("deny", [offer, call]), ("deny", [offer, entry("MODEL", "GENERIC", "output")]),
                          ("deny", [offer, user("look at the CI"), user("yes")]), ("deny", [user("yes")])]:
        path = os.path.join(base, "t.jsonl")
        with open(path, "w") as fh:
            fh.writelines(json.dumps(line) + "\n" for line in history)
        message("yes", path)
        got = "deny" if tool(base, "call_mcp_tool", LINEAR) else "allow"
        assert got == want, (want, history)


def a_syntax_error_reaches_the_agent_and_red_checks_keep_it_working(base):
    repo = os.path.join(base, "repo")
    subprocess.run(["git", "init", "-q", repo], check=True)
    path = os.path.join(repo, "a.py")
    for text, want in (("def broken(:\n", True), ("fine = 1\n", False)):
        with open(path, "w") as fh:
            fh.write(text)
        said = tool(repo, "write_file", {"Path": path, "Content": text}, event="PostToolUse", result="Created a.py")
        assert bool(said) is want and (not want or said["overwriteResult"].startswith("Created a.py\n\n")
                                       and "line 1" in said["overwriteResult"]), said
    checks = os.path.join(os.environ["HOME"], ".agents", "repos", "repo", "verify")
    os.makedirs(os.path.dirname(checks))
    with open(checks, "w") as fh:
        fh.write("#!/bin/sh\necho 'the total is wrong'\nexit 1\n")
    os.chmod(checks, 0o755)
    ended = {"terminationReason": "NO_TOOL_CALL", "continuationActive": False}
    assert fire(repo, "Stop", **{**ended, "conversationId": "subagent"})[0] is None
    assert fire(repo, "Stop", **{**ended, "terminationReason": "USER_CANCELLED"})[0] is None
    said, done = fire(repo, "Stop", **ended)
    assert said and said["decision"] == "continue" and "the total is wrong" in said["reason"], done


kit_home.run([the_guards_see_every_way_to_write, a_guard_that_fails_denies, the_users_message_approves_one_write,
              a_syntax_error_reaches_the_agent_and_red_checks_keep_it_working], "antigravity")
