#!/usr/bin/env python3
"""adapters/antigravity/hook.py as Antigravity calls it: one of its events on stdin, its answer on stdout."""
import kit_home  # first: sets HOME
import contextlib
import json
import os
import re
import shutil
import subprocess

HOOK = os.path.join(kit_home.CHECKOUT, "adapters", "antigravity", "hook.py")
BROKEN = ("raise SystemExit(1)", "print('not json')", "import time; time.sleep(30)")  # a hook's whole text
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
                       ("run_workflow", {"Script": "import os\nos.system('git push --force origin main')\n"}),
                       ("write_file", {"Path": approval, "Content": ""}),
                       ("edit_file", {"Path": approval, "Target": "a", "Replacement": "b"}),
                       ("call_mcp_tool", LINEAR)]:
        assert denied(tool(base, name, args)), (name, args)
    for name, args in [("run_command", {"Command": "ls"}), ("write_file", {"File": approval}), ("call_mcp_tool", {"Tool": "x"}),
                       ("run_workflow", {"Code": "x"}), ("manage_task", {"Action": "send_input", "Text": "x"}),
                       ("write_file", {"Path": f"{base}/a.txt", "Text": "x"}), ("edit_file", {"Path": f"{base}/a.txt", "New": "x"}),
                       ("edit_file", {"Path": f"{base}/a.txt", "Edits": [{"Target": "a", "New": "x"}]})]:
        assert "guard failed" in tool(base, name, args)["reason"], f"{name} no longer says what it does where this looks"
    for name, args in [("run_command", {"CommandLine": "git status"}), ("manage_task", {"Action": "list"}),
                       ("run_workflow", {"Script": "print('fine')"}), ("run_workflow", {"ScriptPath": "/tmp/flow.py"}),
                       ("write_file", {"Path": f"{base}/a.txt", "Content": "a"}), ("read_file", {"Path": approval}),
                       ("edit_file", {"Path": f"{base}/a.txt", "Edits": [{"Target": "a", "Replacement": "b"}]}),
                       ("call_mcp_tool", {**LINEAR, "ToolName": "get_issue"})]:
        assert tool(base, name, args) is None, (name, args)
    repo = os.path.join(base, "repo")
    subprocess.run(["git", "init", "-q", repo], check=True)
    subprocess.run(["git", "-C", repo, "remote", "add", "origin", "https://example.com/theirs/repo.git"], check=True)
    ignore = os.path.join(repo, ".gitignore")
    for text, want in (("PRODUCT.md\n", True), ("dist/\n", False)):
        for name, args in [("write_file", {"Content": text}), ("edit_file", {"Target": "a", "Replacement": text}),
                           ("edit_file", {"Edits": [{"Target": "a", "Replacement": "b"}, {"Target": "c", "Replacement": text}]})]:
            assert denied(tool(repo, name, {"Path": ignore, **args})) is want, (name, args, "the guard judges what is written")


@contextlib.contextmanager
def mcp_rules(text):
    local = os.path.join(os.environ["HOME"], ".agents", "local")
    os.makedirs(local)
    with open(os.path.join(local, "mcp-writes.json"), "w") as fh:
        fh.write(text)
    try:
        yield
    finally:
        shutil.rmtree(local)


def a_server_keeps_its_name(base):
    call = {"ServerName": "plugin_my-gateway", "ToolName": "execute", "Arguments": {"provider": "linear", "tool": "create-issue"}}
    with mcp_rules(json.dumps({"gateways": [{"tool": "my-gateway__execute$", "service_field": "provider",
                                             "operation_fields": ["tool"], "writes": {"linear": ["create-issue"]}}],
                               "direct": {"my-notes": "^create_"}})):
        assert denied(tool(base, "call_mcp_tool", call)), "a rule names the server as its user wrote it, hyphens and all"
        call["Arguments"]["tool"] = "get-issue"
        assert tool(base, "call_mcp_tool", call) is None
        for name, want in (("create_note", True), ("get_note", False)):
            assert denied(tool(base, "call_mcp_tool", {"ServerName": "my-notes", "ToolName": name, "Arguments": {}})) is want, name
    with mcp_rules("{"):
        assert denied(tool(base, "call_mcp_tool", {"ServerName": "notes", "ToolName": "read", "Arguments": {}}))
        assert tool(base, "call_mcp_tool", {"ServerName": "chrome-devtools", "ToolName": "click", "Arguments": {}}) is None


def what_a_turn_created_stays_writable(base):
    def call(name, args, **fields):
        return tool(base, "call_mcp_tool", {"ServerName": "notes", "ToolName": name, "Arguments": args}, **fields)

    with mcp_rules(json.dumps({"direct": {"notes": "^(create|update)_"},
                               "direct_objects": {"notes": {"fields": ["id"], "created": {"create_note": "id"}}}})):
        fire(base, "PreInvocation", invocationNum=0, lastUserInput="create it in notes")
        assert call("create_note", {"title": "a"}) is None
        call("create_note", {"title": "a"}, event="PostToolUse", result='{"id": "NOTE-1"}')
        fire(base, "PreInvocation", invocationNum=0, lastUserInput="go on")
        assert call("update_note", {"id": "NOTE-1"}) is None
        assert denied(call("update_note", {"id": "NOTE-2"})) and denied(call("create_note", {"title": "b"}))


def kit_with(base, **scripts):
    """The adapter of a kit whose hooks are these, and which waits a second for them."""
    kit = os.path.join(base, "kit")
    shutil.rmtree(kit, ignore_errors=True)
    shutil.copytree(os.path.join(kit_home.CHECKOUT, "adapters", "antigravity"), os.path.join(kit, "adapters", "antigravity"))
    os.makedirs(os.path.join(kit, "hooks"))
    for name, text in scripts.items():
        with open(os.path.join(kit, "hooks", f"{name}.py"), "w") as fh:
            fh.write(text)
    hook = os.path.join(kit, "adapters", "antigravity", "hook.py")
    with open(hook) as fh:
        text, waits = re.subn(r"(?m)^(GUARD_SECONDS|STOP_SECONDS) = \d+", r"\1 = 1", fh.read())
    assert waits == 2
    with open(hook, "w") as fh:
        fh.write(text)
    return hook


def a_guard_that_fails_denies(base):
    for event in ("not json", "[]", "null"):
        done = subprocess.run(["python3", HOOK], input=event, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and denied(json.loads(done.stdout)), done
    call = {"id": "call-1", "name": "run_command", "args": {"CommandLine": "ls"}}
    for scripts in [{}, *({"guard_bash": script} for script in BROKEN)]:
        said, done = fire(base, "PreToolUse", hook=kit_with(base, **scripts), toolCall=call)
        assert done.returncode == 0 and denied(said) and "guard failed" in said["reason"], (scripts, done)


def a_hook_that_fails_does_not_pass_for_one_that_ran(base):
    for script in BROKEN:
        hook = kit_with(base, prompt_approvals=script, stop_checks=script)
        said, done = fire(base, "PreInvocation", hook=hook, invocationNum=0, lastUserInput="go on")
        assert done.returncode == 0 and said and said["terminationBehavior"] == "terminate" and "still be in force" in json.dumps(said), (script, done)
        ended = {"hook": hook, "terminationReason": "NO_TOOL_CALL"}
        said, done = fire(base, "Stop", continuationActive=False, **ended)
        assert done.returncode == 0 and said and said["decision"] == "continue" and "didn't finish" in said["reason"], (script, done)
        assert fire(base, "Stop", continuationActive=True, **ended)[0] is None, "it was told once"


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

    path = os.path.join(base, "t.jsonl")

    def write(history):
        with open(path, "w") as fh:
            fh.writelines(json.dumps(line) + "\n" for line in history)

    offer = entry("MODEL", "PLANNER_RESPONSE", "The draft is ready.\n\nShould I create the issue in Linear?")
    call = entry("MODEL", "PLANNER_RESPONSE", "", tool_calls=[{"name": "run_command"}])
    stop = entry("SYSTEM", "SYSTEM_MESSAGE", "a stop hook")
    for want, history in [("allow", [user("look at the test"), offer, user("yes")]), ("allow", [offer, stop, user("yes")]),
                          ("deny", [offer, call, user("yes")]),
                          ("deny", [offer, entry("MODEL", "GENERIC", "output"), user("yes")]),
                          ("deny", [offer, entry("SOMETHING_NEW", "NEW", ""), user("yes")]),
                          ("deny", [offer, user("look at the CI"), user("yes")]), ("deny", [user("yes")])]:
        write(history)
        message("yes", path)
        got = "deny" if tool(base, "call_mcp_tool", LINEAR) else "allow"
        assert got == want, (want, history)

    write([user("yes"), entry("MODEL", "PLANNER_RESPONSE", "The tests are running."), offer, stop])
    message("yes", path)
    assert denied(tool(base, "call_mcp_tool", LINEAR)), "a turn a background task started isn't a yes to what came after it"
    write([offer, user("yes"), stop])
    message("yes", path)
    write([offer, user("yes"), call])
    message("yes", path)
    assert tool(base, "call_mcp_tool", LINEAR) is None, "nor does it take back what the user's message approved"
    write([offer, user("yes")])
    with open(path) as fh:
        text = fh.read()
    with open(path, "w") as fh:
        fh.write(text.replace("{", "", 1))
    assert "systemMessage" in json.dumps(message("yes", path)), "the user hears that the offer could not be read"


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
    assert fire(repo, "Stop", **{**ended, "terminationReason": "USER_CANCELED"})[0] is None
    said, done = fire(repo, "Stop", **ended)
    assert said and said["decision"] == "continue" and "the total is wrong" in said["reason"], done
    assert fire(repo, "Stop", **{**ended, "continuationActive": True})[0] is None, "once a turn"


kit_home.run([the_guards_see_every_way_to_write, a_server_keeps_its_name, what_a_turn_created_stays_writable,
              a_guard_that_fails_denies, a_hook_that_fails_does_not_pass_for_one_that_ran, the_users_message_approves_one_write,
              a_syntax_error_reaches_the_agent_and_red_checks_keep_it_working], "antigravity")
