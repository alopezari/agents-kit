#!/usr/bin/env python3
"""Runs the kit's hooks in Antigravity: its event on stdin becomes the one the hooks read, and their answer its own.

Antigravity carries on when a hook crashes, times out or prints something it can't read, so a failure here is an answer
too: it denies the tool call, ends the turn before it starts, or tells the agent its checks didn't run.
"""
import collections
import json
import os
import re
import shlex
import subprocess
import sys
import traceback

HOOKS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "hooks")
GUARD_SECONDS = 12  # over the guards' own limit
STOP_SECONDS = 660


def kit_call(tool):
    """(guard, the hook that runs after the tool, tool name, tool input) in the kit's terms, or None."""
    name, args = tool["name"], tool.get("args") or {}
    if name == "run_command":
        return "guard_bash.py", None, "Bash", {"command": args["CommandLine"]}
    if name == "run_workflow" and "ScriptPath" not in args:  # Python, run outside any other tool
        return "guard_bash.py", None, "Bash", {"command": f"python3 -c {shlex.quote(args['Script'])}"}
    if name == "manage_task" and args["Action"] == "send_input":  # typed into a running command, which may be a shell
        return "guard_bash.py", None, "Bash", {"command": args["Input"]}
    if name == "write_file":
        return "guard_files.py", "post_edit.py", "Write", {"file_path": args["Path"], "content": args["Content"]}
    if name == "edit_file":
        edits = args["Edits"] if "Edits" in args else [args]
        return "guard_files.py", "post_edit.py", "Edit", {
            "file_path": args["Path"], "edits": [{"new_string": edit["Replacement"]} for edit in edits]}
    if name == "call_mcp_tool":
        server = re.sub(r"[^\w-]", "_", args["ServerName"])
        return "guard_mcp.py", "guard_mcp.py", f"mcp__{server}__{args['ToolName']}", args.get("Arguments") or {}
    return None


def run(script, payload, seconds):
    """The hook's answer, or {}."""
    done = subprocess.run([sys.executable, os.path.join(HOOKS, script)], input=json.dumps(payload), capture_output=True,
                          text=True, timeout=seconds)
    sys.stderr.write(done.stderr)
    if done.returncode:
        raise RuntimeError(f"{script} ended with exit {done.returncode}: {done.stderr.strip()}")
    return json.loads(done.stdout or "{}")


def user_started(event):
    """Whether this turn starts with a message of the user's. One that starts because a background task ended carries the
    user's last message again, which may be a "yes" to something else."""
    if event.get("invocationNum") != 0:
        return False
    try:
        with open(event["transcriptPath"], encoding="utf-8") as fh:
            tail = [json.loads(line) for line in collections.deque(fh, 50) if line.strip()]
        return next((entry["source"] for entry in reversed(tail) if entry["source"] != "SYSTEM"), "USER_EXPLICIT") == "USER_EXPLICIT"
    except (KeyError, TypeError, OSError, ValueError):  # prompt_approvals.py says so when it needs the transcript
        return True


def answer(event):
    """What to print for Antigravity, or None to let it carry on."""
    name = event["hookEventName"]
    # A subagent has a conversation of its own, and shares the approvals and the end-of-turn checks of the main one.
    session = event.get("rootConversationId") or event.get("conversationId")
    is_main = event.get("conversationId") == session
    payload = {"hook_event_name": name, "session_id": session, "cwd": event.get("cwd")}
    if name in ("PreToolUse", "PostToolUse"):
        call = kit_call(event["toolCall"])
        if not call:
            return None
        guard, after, payload["tool_name"], payload["tool_input"] = call
        payload["tool_use_id"] = event["toolCall"].get("id")
        if name == "PreToolUse":
            said = run(guard, payload, GUARD_SECONDS)
            decision = said.get("hookSpecificOutput") or {}
            if decision.get("permissionDecision") == "deny":
                return {"decision": "deny", "reason": decision["permissionDecisionReason"]}
        elif after and not event.get("error"):
            payload["tool_response"] = event.get("result")
            said = run(after, payload, 30)
            if said.get("decision") == "block":
                return {"overwriteResult": f"{event.get('result') or ''}\n\n{said['reason']}"}
    elif name == "PreInvocation" and is_main and user_started(event):
        said = run("prompt_approvals.py", {**payload, "prompt": event.get("lastUserInput"),
                                           "transcript_path": event.get("transcriptPath")}, GUARD_SECONDS)
        if said.get("systemMessage"):
            return {"injectSteps": [{"systemMessage": {"systemMessage": said["systemMessage"]}}]}
    elif name == "Stop" and is_main and event.get("terminationReason") == "NO_TOOL_CALL":  # not cancelled or failed
        said = run("stop_checks.py", {**payload, "stop_hook_active": event.get("continuationActive")}, STOP_SECONDS)
        if said.get("decision") == "block":
            return {"decision": "continue", "reason": said["reason"]}
    elif name == "SessionStart":
        run("prune_daily.py", payload, GUARD_SECONDS)
    return None


def failure(event, error):
    """What to print when a hook couldn't do its work, or None where that does no harm."""
    name, why = event.get("hookEventName", "PreToolUse"), f"{type(error).__name__}: {error}"
    if name == "PreToolUse":
        return {"decision": "deny", "reason": f"The kit's guard failed ({why}), so it can't tell whether this call is safe. "
                                              "Tell the user."}
    if name == "PreInvocation":
        said = f"The kit couldn't clear what your last message approved, so it would still be in force ({why})."
        return {"injectSteps": [{"errorMessage": {"userMessage": said}}], "terminationBehavior": "terminate"}
    if name == "Stop" and not event.get("continuationActive"):
        return {"decision": "continue", "reason": f"The kit's checks of this turn didn't finish ({why}). Run the project's "
                                                  "checks yourself and tell the user."}
    return None


def main():
    event = {}
    try:
        event = dict(json.load(sys.stdin))
        said = answer(event)
    except Exception as error:
        traceback.print_exc()
        said = failure(event, error)
    if said:
        print(json.dumps(said))


if __name__ == "__main__":
    main()
