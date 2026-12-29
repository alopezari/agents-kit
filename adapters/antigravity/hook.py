#!/usr/bin/env python3
"""Runs the kit's hooks in Antigravity: its event on stdin becomes the one the hooks read, and their answer its own.

Antigravity runs the tool when a PreToolUse hook crashes, times out or prints something it can't read, so any failure
here prints a deny.
"""
import json
import os
import re
import subprocess
import sys

HOOKS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "hooks")
GUARD_SECONDS = 12  # over the guards' own limit
STOP_SECONDS = 660


def kit_call(tool):
    """(guard, the hook that runs after the tool, tool name, tool input) in the kit's terms, or None."""
    name, args = tool.get("name") or "", tool.get("args") or {}
    if name == "run_command":
        return "guard_bash.py", None, "Bash", {"command": args.get("CommandLine")}
    if name == "manage_task" and args.get("Input"):  # typed into a running command, which may be a shell
        return "guard_bash.py", None, "Bash", {"command": args["Input"]}
    if name == "write_file":
        return "guard_files.py", "post_edit.py", "Write", {"file_path": args.get("Path"), "content": args.get("Content")}
    if name == "edit_file":
        edits = [args, *(args.get("Edits") or [])]
        return "guard_files.py", "post_edit.py", "Edit", {
            "file_path": args.get("Path"), "edits": [{"new_string": edit.get("Replacement")} for edit in edits]}
    if name == "call_mcp_tool":
        server = re.sub(r"\W", "_", args.get("ServerName") or "")
        return "guard_mcp.py", "guard_mcp.py", f"mcp__{server}__{args.get('ToolName')}", args.get("Arguments") or {}
    return None


def run(script, payload, seconds):
    """(the hook's answer or {}, the reason a prompt hook gives when it blocks with exit 2)"""
    done = subprocess.run([sys.executable, os.path.join(HOOKS, script)], input=json.dumps(payload), capture_output=True,
                          text=True, timeout=seconds)
    sys.stderr.write(done.stderr)
    blocked = script == "prompt_approvals.py" and done.returncode == 2  # any other script exits 2 when Python can't open it
    if done.returncode and not blocked:
        raise RuntimeError(f"{script} ended with exit {done.returncode}")
    return json.loads(done.stdout or "{}"), done.stderr.strip() if blocked else ""


def answer(event):
    """What to print for Antigravity, or None to let it carry on."""
    name = event["hookEventName"]
    # A subagent has a conversation of its own, and shares the approvals and the end-of-turn checks of the main one.
    session = event.get("rootConversationId") or event.get("conversationId")
    is_main = event.get("conversationId") == session
    payload = {"hook_event_name": name, "session_id": session, "cwd": event.get("cwd")}
    if name in ("PreToolUse", "PostToolUse"):
        call = kit_call(event.get("toolCall") or {})
        if not call:
            return None
        guard, after, payload["tool_name"], payload["tool_input"] = call
        payload["tool_use_id"] = event["toolCall"].get("id")
        if name == "PreToolUse":
            said, _ = run(guard, payload, GUARD_SECONDS)
            decision = said.get("hookSpecificOutput") or {}
            if decision.get("permissionDecision") == "deny":
                return {"decision": "deny", "reason": decision["permissionDecisionReason"]}
        elif after and not event.get("error"):
            payload["tool_response"] = event.get("result")
            said, _ = run(after, payload, 30)
            if said.get("decision") == "block":
                return {"overwriteResult": f"{event.get('result') or ''}\n\n{said['reason']}"}
    elif name == "PreInvocation" and event.get("invocationNum") == 0 and is_main:  # the user's message just came in
        said, blocked = run("prompt_approvals.py", {**payload, "prompt": event.get("lastUserInput"),
                                                    "transcript_path": event.get("transcriptPath")}, GUARD_SECONDS)
        if blocked:
            return {"injectSteps": [{"errorMessage": {"userMessage": blocked}}], "terminationBehavior": "terminate"}
        if said.get("systemMessage"):
            return {"injectSteps": [{"systemMessage": {"systemMessage": said["systemMessage"]}}]}
    elif name == "Stop" and is_main and event.get("terminationReason") == "NO_TOOL_CALL":  # not cancelled or failed
        said, _ = run("stop_checks.py", {**payload, "stop_hook_active": event.get("continuationActive")}, STOP_SECONDS)
        if said.get("decision") == "block":
            return {"decision": "continue", "reason": said["reason"]}
    elif name == "SessionStart":
        run("prune_daily.py", payload, GUARD_SECONDS)
    return None


def main():
    name = "PreToolUse"  # until the event says otherwise
    try:
        event = json.load(sys.stdin)
        name = event["hookEventName"]
        said = answer(event)
    except Exception as error:
        if name != "PreToolUse":
            raise
        said = {"decision": "deny", "reason": f"The kit's guard failed ({type(error).__name__}: {error}), so it can't tell "
                                              "whether this call is safe. Tell the user."}
    if said:
        print(json.dumps(said))


if __name__ == "__main__":
    main()
