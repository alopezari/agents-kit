#!/usr/bin/env python3
"""PreToolUse guard for MCP tools that write to shared systems, and the PostToolUse hook that records what they wrote to.

It guards Linear, Slack, Gmail and Google Calendar, through their own servers or claude.ai's connectors, and the services
this machine's rules add. Reads pass. Writes are allowed when the user's current message names the service or accepts
the agent's offer to write to it (prompt_approvals.py), or the user approved it in the last APPROVAL_MINUTES by creating
~/.agents/approvals/<service> themselves. The shell guard (guard_bash.py) never lets agents create any of them.

A write the user approved records the objects it touched, where the service's rules say which they are: the ids in
the input's object fields, and the id a create returns. For OBJECT_APPROVAL_HOURS from the last write the user
approved, the same session can write to those objects again without a new approval (an edit, a comment, an
attachment), but not create one; prompt_approvals.py deletes expired records.

Local rules that don't load, or an error while judging a call, block every MCP call but the browser's, naming
the error: Claude Code and Codex let a call through when its hook crashes.

This machine's own rules, which git ignores, go in ~/.agents/local/mcp-writes.json:
  {"direct": {"<server's full name, or a word of it in lowercase>": "<regex of the operations that write>"},
   "gateways": [{"tool": "<tool-name regex>", "service_field": "provider",
                 "operation_fields": ["subtool", "tool"], "writes": {"<service>": ["<operation>", ...]},
                 "objects": {"<service>": OBJECT_RULES}}],
   "direct_objects": {"<the key the server has in direct, or linear, slack, gmail, calendar>": OBJECT_RULES}}
where OBJECT_RULES is {"fields": ["<dotted input path>", ...], "created": {"<create operation>": "<response field>"}}.
"""
import json
import os
import re
import sys
import time

APPROVALS = os.path.expanduser("~/.agents/approvals")
TURN_APPROVALS = os.path.join(APPROVALS, "turn")
SESSION_APPROVALS = os.path.join(APPROVALS, "session")  # <session>/<service>/<object id>, kept across messages
APPROVAL_MINUTES = 15
OBJECT_APPROVAL_HOURS = 24
OBJECT_ID = re.compile(r"\w[\w.-]{0,199}")  # a file name of its own: never a path, never hidden

LOCAL = os.environ.get("AGENTS_LOCAL_DIR") or os.path.expanduser("~/.agents/local")
LOCAL_RULES = os.path.join(LOCAL, "mcp-writes.json")

# An operation this doesn't know counts as a write, so a service's new one asks instead of passing.
NOT_A_READ = re.compile(r"^(?!((google[_-])?(linear|slack|gmail|calendar)[_-])?"
                        r"((get(?![_-]or[_-])|list|read|search|find|fetch|extract|download|suggest)[_-]|"
                        r"(complete[_-])?authenticat))")
# MCP servers called directly: mcp__<server>__<operation>
DIRECT_WRITE = {"linear": NOT_A_READ, "slack": NOT_A_READ, "gmail": NOT_A_READ, "calendar": NOT_A_READ}
BROWSER_MCP = re.compile(r"^mcp__(playwright|chrome-devtools|claude-in-chrome)[\w-]*__")
DIRECT_OBJECTS = {}
GATEWAYS = []  # MCP tools that reach several services through one generic "execute" tool
LOAD_ERROR = None  # local rules that didn't load: main() denies every call, and each importer decides for itself
try:
    with open(LOCAL_RULES) as fh:
        rules = json.load(fh)
    DIRECT_WRITE.update({server: re.compile(rx) for server, rx in rules.get("direct", {}).items()})
    DIRECT_OBJECTS.update(rules.get("direct_objects", {}))
    for gateway in rules.get("gateways", []):  # checked here, so a broken one is a LOAD_ERROR, not a crash on a call
        re.compile(gateway["tool"])
        gateway["service_field"], gateway["operation_fields"], gateway["writes"].items()
    GATEWAYS += rules.get("gateways", [])
except Exception as error:
    # No file is no rules; a dangling link, to the file or to its folder, is a broken file.
    if not isinstance(error, FileNotFoundError) or os.path.islink(LOCAL_RULES) or os.path.islink(LOCAL.rstrip(os.sep)) and not os.path.exists(LOCAL):
        LOAD_ERROR = f"{LOCAL_RULES}: {type(error).__name__}: {error}"


def classify(tool_name, tool_input):
    """Return (service, operation, object rules) for a write we guard, else None."""
    m = re.match(r"^mcp__([\w-]+?)__(.+)$", tool_name)
    if m:
        server, operation = m.groups()
        # One service has many server names (slack, claude_ai_Slack, slack-mcp), and a server for several services
        # names it in the operation (gmail_send_email).
        words = re.split("[_-]", server.lower()) + re.findall(r"^(?:google[_-])?([a-z]+)[_-]", operation)
        service = server if server in DIRECT_WRITE else next((word for word in words if word in DIRECT_WRITE), None)
        if service and DIRECT_WRITE[service].match(operation):
            return service, operation, DIRECT_OBJECTS.get(service, {})
    for gateway in GATEWAYS:
        if re.search(gateway["tool"], tool_name):
            service = tool_input.get(gateway["service_field"])
            operation = next((tool_input[f] for f in gateway["operation_fields"] if tool_input.get(f)), None)
            if operation in gateway["writes"].get(service, []):
                return service, operation, gateway.get("objects", {}).get(service, {})
    return None


def guarded_services():
    return set(DIRECT_WRITE) | {service for gateway in GATEWAYS for service in gateway["writes"]}


def approved(service, session):
    if os.path.exists(os.path.join(TURN_APPROVALS, re.sub(r"[^\w-]", "", str(session or "")) or "-", service)):
        return True
    manual = os.path.join(APPROVALS, service)
    try:  # a file: a service named "turn" must not read TURN_APPROVALS as the user's approval
        return os.path.isfile(manual) and time.time() - os.path.getmtime(manual) < APPROVAL_MINUTES * 60
    except OSError:
        return False


def session_folder(session):
    """The session's own folder name, or "" without one: unlike approved(), no "-" every sessionless call would share."""
    return re.sub(r"[^\w-]", "", str(session or ""))


def object_ids(tool_input, objects):
    """The ids in the call's object fields, or None when one of them isn't a plain id."""
    ids = []
    for path in objects.get("fields", []):
        value = tool_input
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value not in (None, ""):
            if not (isinstance(value, str) and OBJECT_ID.fullmatch(value)):
                return None
            ids.append(value)
    return ids


def object_record(session, service, object_id):
    return os.path.join(SESSION_APPROVALS, session, service, object_id)


def approved_call(session, service, tool_use_id):
    """The mark a write the user approved leaves for its PostToolUse, which can't ask approved() again: by then a
    manual approval may have expired."""
    call = re.sub(r"[^\w-]", "", str(tool_use_id or ""))
    return os.path.join(SESSION_APPROVALS, session, service, ".call-" + call) if session and call else None


def object_approved(service, operation, objects, tool_input, session):
    """Every object the write names was recorded for this session within OBJECT_APPROVAL_HOURS. Never a create."""
    session, ids = session_folder(session), object_ids(tool_input, objects)
    if not session or not ids or operation in objects.get("created", {}):
        return False
    for object_id in ids:
        path = object_record(session, service, object_id)
        try:
            with open(path) as record:
                exact = record.read() == object_id  # a case-insensitive disk finds ENG-1's record for eng-1 too
            if not exact or time.time() - os.path.getmtime(path) >= OBJECT_APPROVAL_HOURS * 3600:
                return False
        except OSError:
            return False
    return True


def response_field(response, name):
    """`name` in a tool's response: a dict, JSON text, or MCP content (a result's `content`, or its text blocks)."""
    if isinstance(response, dict) and name not in response:
        for part in (response.get("structuredContent"), response.get("content")):
            found = response_field(part, name)
            if found is not None:
                return found
        return None
    if isinstance(response, list):
        response = "".join(block.get("text", "") for block in response if isinstance(block, dict) and block.get("type") == "text")
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return None
    return response.get(name) if isinstance(response, dict) else None


def mark_approved_call(payload, service, operation):
    mark = approved_call(session_folder(payload.get("session_id")), service, payload.get("tool_use_id"))
    if not mark:
        return
    try:
        os.makedirs(os.path.dirname(mark), exist_ok=True)
        open(mark, "w").close()
    except OSError:  # unrecorded, a follow-up write only asks again
        pass


def record_objects(payload):
    """Only a call PreToolUse marked as approved by the user records, and restarts, its objects' window: a follow-up
    its record allowed leaves no mark, so it can't stretch the window, nor bring back a record the sweep removed."""
    tool_input = payload.get("tool_input") or {}
    hit = classify(payload.get("tool_name") or "", tool_input)
    session = session_folder(payload.get("session_id"))
    if not hit or not hit[2] or not session:
        return
    service, operation, objects = hit
    mark = approved_call(session, service, payload.get("tool_use_id"))
    if not mark or not os.path.exists(mark):
        return
    ids = object_ids(tool_input, objects) or []
    created = objects.get("created", {})
    returned = response_field(payload.get("tool_response"), created[operation]) if operation in created else None
    if isinstance(returned, str) and OBJECT_ID.fullmatch(returned):
        ids.append(returned)
    try:
        for object_id in ids:
            path = object_record(session, service, object_id)
            with open(f"{mark}-{object_id}", "w") as record:  # whole, or not at all: a follow-up may be reading it
                record.write(object_id)
            os.replace(f"{mark}-{object_id}", path)
        os.remove(mark)  # last: until then it keeps the sweep from removing the folder
    except OSError:  # unrecorded, a follow-up write only asks again
        pass


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    tool_name = payload.get("tool_name") or ""
    if payload.get("hook_event_name") == "PostToolUse":
        if not BROWSER_MCP.match(tool_name):
            try:
                record_objects(payload)
            except Exception as error:  # the write already happened: nothing left to block
                print(f"guard_mcp: recording {tool_name}: {type(error).__name__}: {error}", file=sys.stderr)
        return 0
    if BROWSER_MCP.match(tool_name):
        return 0
    try:
        if LOAD_ERROR:
            raise RuntimeError(f"couldn't load {LOAD_ERROR}")
        tool_input = payload.get("tool_input") or {}
        hit = classify(tool_name, tool_input)
        if not hit:
            return 0
        service, operation, objects = hit
        if approved(service, payload.get("session_id")):
            if objects:
                mark_approved_call(payload, service, operation)
            return 0
        if object_approved(service, operation, objects, tool_input, payload.get("session_id")):
            return 0
    except Exception as error:  # Claude Code and Codex both let a call through when its hook crashes
        detail = f"{type(error).__name__}: {error}"
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"Blocked by ~/.agents/hooks/guard_mcp.py: the guard failed ({detail}), so it can't tell whether "
                f"`{tool_name}` writes to a shared system. Tell the user."),
        }}))
        return 0
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"Blocked by ~/.agents/hooks/guard_mcp.py: `{operation}` writes to {service}. "
                f"The user's message didn't ask for {service}"
                + (f", and this write isn't to objects they approved writing to earlier in this session (in the last "
                   f"{OBJECT_APPROVAL_HOURS} h): a create always needs their approval" if objects else "")
                + f". Show them exactly what you would write and ask them to approve it. Their next message approves "
                f"it if it asks for it, or says yes to your question offering this {service} write by name; so does "
                f"their running `touch ~/.agents/approvals/{service}` (valid {APPROVAL_MINUTES} minutes). Retry after "
                f"they confirm. Never create that file yourself."
            ),
        }
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
