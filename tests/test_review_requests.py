#!/usr/bin/env python3
"""bin/review-requests against a GitHub, a Claude Code and a launchd that are stand-ins, and a real git repository."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import time

import kit_home

SCRIPT = os.path.join(kit_home.CHECKOUT, "bin", "review-requests")
loader = importlib.machinery.SourceFileLoader("review_requests", SCRIPT)
requests = importlib.util.module_from_spec(importlib.util.spec_from_loader("review_requests", loader))
loader.exec_module(requests)
URL = "https://github.com/acme/shop/pull/7"
SINCE, ASKED, LATER = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", "2099-01-03T00:00:00Z"
AFTER = "2099-01-04T00:00:00Z"  # after everything the request has from the start

GH = """#!/usr/bin/env python3
import json, os, socket, subprocess, sys
fake, args, host = os.environ["FAKE"], sys.argv[1:], os.environ["GH_HOST"]
github = json.load(open(f"{fake}/github.json"))
if host == "github.com" and (os.path.exists(f"{fake}/down") or "HTTPS_PROXY" in os.environ):
    sys.exit("could not connect to github.com")
if host != "github.com":  # only through its proxy
    socket.create_connection(("127.0.0.1", int(os.environ["HTTPS_PROXY"].rsplit(":", 1)[1]))).close()
if args[:2] == ["api", "graphql"]:
    url = next((arg[4:] for arg in args if arg.startswith("url=")), None)
    if os.path.exists(f"{fake}/runs") and os.path.exists(f"{fake}/meanwhile.json"):  # what changed during the review
        github = json.load(open(f"{fake}/meanwhile.json"))
    github = [pr for pr in github if pr["url"].startswith(f"https://{host}/")]
    data = {"viewer": {"login": "me", "name": "Alex Doe"}, "search": {"nodes": github}}
    data["resource"] = next((pr for pr in github if pr["url"] == url), None)
    print(json.dumps({"data": data}))
elif args[:2] == ["repo", "clone"]:
    sys.exit(subprocess.run(["git", "clone", "--quiet", f"{fake}/origin", args[3]]).returncode)
elif args[:3] == ["api", "-X", "POST"] and args[3].endswith("/reviews") and args[4:] == ["--input", "-"]:
    review = json.load(sys.stdin)
    for refused in open(f"{fake}/refused").read().split() if os.path.exists(f"{fake}/refused") else []:
        if review.get(refused):
            if os.path.exists(f"{fake}/then.json"):  # pushed right before
                os.rename(f"{fake}/then.json", f"{fake}/meanwhile.json")
            sys.exit("gh: Unprocessable Entity (HTTP 422)")
    if os.path.exists(f"{fake}/breaks"):
        sys.exit("gh: Server Error (HTTP 502)")
    [pr] = [pr for pr in github if pr["url"].startswith(f"https://{host}/") and args[3] == f"repos/acme/shop/pulls/{pr['number']}/reviews"]
    pr["submitted"] = pr.get("submitted", []) + [review]
    pr["reviewRequests"]["nodes"] = []  # as GitHub does
    json.dump(github, open(f"{fake}/github.json", "w"))
    print(json.dumps({"html_url": f"{pr['url']}#review"}))
"""
CLAUDE = """#!/usr/bin/env python3
import json, os, signal, sys, time
fake = os.environ["FAKE"]
run = {"args": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(), "prompt": sys.stdin.read(), "files": sorted(os.listdir("."))}
with open(f"{fake}/runs", "a") as fh:
    fh.write(json.dumps(run) + "\\n")
answers = json.load(open(f"{fake}/answers.json"))
answer = answers.pop(0) if len(answers) > 1 else answers[0]
json.dump(answers, open(f"{fake}/answers.json", "w"))
if answer == "hang":
    def tidy(*_):  # as an agent that stops what it had started
        time.sleep(1)
        open(f"{fake}/tidied", "w").close()
        sys.exit(1)
    signal.signal(signal.SIGTERM, tidy)
    time.sleep(60)
if answer == "crash":
    sys.exit("You've hit your limit")
if os.path.exists(f"{fake}/tests-something"):
    open(os.path.join(os.environ["EVIDENCE_DIR"], "index.md"), "w").write("| Check |")
review = {"event": "COMMENT", "comments": [], **(answer if isinstance(answer, dict) else {"body": answer})}
print(json.dumps({"session_id": "s1", "structured_output": review}))
"""
CAFFEINATE = '#!/bin/sh\n[ "$3" = -w ] && kill -0 "$4" && exec touch "$FAKE/awake"\nshift 2\n"$@"\n'  # it doesn't wait for what it runs
OSASCRIPT = '#!/bin/sh\nfor last; do :; done\necho "$last" >> "$FAKE/notified"\n'
T3 = """#!/bin/sh
[ -e "$FAKE/t3-closed" ] && { echo "No running T3 Code server uses ~/.t3. Start T3 Code, then retry." >&2; exit 1; }
[ -e "$FAKE/t3-broken" ] && { echo "The project isn't there" >&2; exit 1; }
[ "$2" = list ] && { echo '[{"providerInstanceId": "claudeAgent", "model": "opus"}, {"providerInstanceId": "codex", "model": "gpt"}]'; exit; }
echo "$*" >> "$FAKE/sessions"; cat > "$FAKE/session-message"; echo '{"threadId": "t1"}'
"""
LAUNCHCTL = """#!/bin/sh
echo "$*" >> "$FAKE/launchctl"
case $1 in
  print) [ -e "$FAKE/loaded" ] ;;
  bootstrap) touch "$FAKE/loaded" ;;
  bootout) rm "$FAKE/loaded" ;;
esac
"""


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main", *args],
                   cwd=folder, check=True, capture_output=True)


def request(asked=ASKED, number=7, association="MEMBER", **fields):
    me = {"requestedReviewer": {"login": "me"}}
    return {"url": f"https://github.com/acme/shop/pull/{number}", "number": number, "title": "Expire coupons", "body": "They expire now.",
            "state": "OPEN", "isDraft": False, "authorAssociation": association, "baseRefName": "main", "headRefOid": "0" * 40, "author": {"login": "sam"},
            "repository": {"name": "shop", "nameWithOwner": "acme/shop", "visibility": "PRIVATE"},
            "reviewRequests": {"nodes": [me]}, "asked": {"nodes": [{"createdAt": asked, **me}]}, 
            "comments": {"nodes": [{"createdAt": LATER, "body": "Any news?", "viewerDidAuthor": False,
                                    "authorAssociation": "MEMBER", "author": {"login": "sam"}}]},
            "reviews": {"nodes": [{"createdAt": ASKED, "body": "", "state": "COMMENTED", "viewerDidAuthor": False, "authorAssociation": "NONE", "author": {"login": "kim"},
                                   "comments": {"nodes": [{"createdAt": ASKED, "path": "coupon.txt", "line": 1, "body": "UTC?", "authorAssociation": "NONE", "author": None}]}}]}, **fields}


def write(path, value):
    with open(path, "w") as fh:
        fh.write(value if isinstance(value, str) else json.dumps(value))


def new_world(base, *prs, answers=("Nothing blocking. The tests pass.",)):
    """The stand-ins first in PATH, and a repository whose pull request changes coupon.txt."""
    for path in (requests.STATE, requests.PLIST, requests.HOSTS):
        if os.path.exists(path):
            os.remove(path)
    for path in (requests.CLONES, f"{requests.KIT}/evidence", os.path.dirname(requests.T3)):
        shutil.rmtree(path, ignore_errors=True)
    os.makedirs(f"{base}/bin")
    for name, text in (("gh", GH), ("claude", CLAUDE), ("caffeinate", CAFFEINATE), ("osascript", OSASCRIPT), ("launchctl", LAUNCHCTL)):
        write(f"{base}/bin/{name}", text)
        os.chmod(f"{base}/bin/{name}", 0o755)
    os.environ.update(FAKE=base, PATH=f"{base}/bin:{PATH}")
    os.makedirs(f"{base}/origin")
    git(f"{base}/origin", "init", "-q")
    write(f"{base}/origin/coupon.txt", "never expires\n")
    git(f"{base}/origin", "add", ".")
    git(f"{base}/origin", "commit", "-qm", "start")
    git(f"{base}/origin", "checkout", "-q", "-b", "change")
    write(f"{base}/origin/coupon.txt", "expires\n")
    git(f"{base}/origin", "commit", "-qam", "expire")
    head = subprocess.run(["git", "-C", f"{base}/origin", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    for pr in prs:
        git(f"{base}/origin", "update-ref", f"refs/pull/{pr['number']}/head", "HEAD")
        pr["headRefOid"] = head
    git(f"{base}/origin", "checkout", "-q", "main")
    write(f"{base}/github.json", list(prs))
    write(f"{base}/answers.json", list(answers))


PATH = os.environ["PATH"]


def check():
    with contextlib.redirect_stdout(io.StringIO()):
        requests.check(SINCE)
    return {url: entry["outcome"] for url, entry in requests.load()["reviews"].items()}


def submitted(base):
    return [review for pr in json.load(open(f"{base}/github.json")) for review in pr.get("submitted", [])]


def runs(base):
    return [json.loads(line) for line in open(f"{base}/runs")] if os.path.exists(f"{base}/runs") else []


def try_again_now():
    state = requests.load()
    for entry in state["reviews"].values():
        entry["retry"] = 0
    requests.save(state)


def a_request_gets_one_signed_review(base):
    new_world(base, request())
    write(f"{base}/tests-something", "")
    os.environ["CLAUDE_CODE_SESSION_ID"] = "another session"
    assert check() == {URL: f"commented: {URL}#review"}
    [review] = submitted(base)
    said, signed = review["body"].split("\n\n")
    assert said == "Nothing blocking. The tests pass." and signed.startswith("_Reviewed and tested by Alex's agent, on Alex's behalf, at "), review
    [run] = runs(base)
    commit = subprocess.run(["git", "-C", f"{base}/origin", "rev-parse", "change"], capture_output=True, text=True).stdout
    assert f" {commit[:7]}. " in signed and signed.endswith("\"Re-request review\"._") and review["commit_id"] == commit.strip(), review
    assert open(f"{run['cwd']}/coupon.txt").read() == "expires\n"
    assert run["args"][run["args"].index("--setting-sources") + 1] == "user" and "--strict-mcp-config" in run["args"], run["args"]
    assert "CLAUDE_CODE_SESSION_ID" not in run["env"] and run["env"]["AGENTS_READ_ONLY_GITHUB"], "the guard reads it"
    evidence = run["env"]["EVIDENCE_DIR"]
    assert evidence.endswith(f"/evidence/shop/pr-7-{commit[:7]}") and "+expires" in open(f"{evidence}/change.diff").read()
    told = open(f"{evidence}/pull-request.md").read()
    assert "They expire now." in told and told.index("someone on coupon.txt:1, 2026-01-02T00:00: UTC?") < told.index("sam, 2099-01-03T00:00: Any news?"), told
    assert review["body"] in open(f"{evidence}/review.md").read()

    check()
    assert len(runs(base)) == 1, "once"
    os.remove(requests.STATE)  # as when the machine stops right after submitting
    assert check() == {} and len(runs(base)) == 1 and len(submitted(base)) == 1

    [pr] = json.load(open(f"{base}/github.json"))
    pr.update(asked=request(asked=LATER)["asked"], reviewRequests=request()["reviewRequests"])
    write(f"{base}/github.json", [pr])
    check()
    assert len(runs(base)) == 2 and len(submitted(base)) == 2, "asked again, so reviewed again"


def mine(body, at=LATER, **fields):
    """Something written with the user's account: a comment, or a review when it has a state."""
    return {"createdAt": at, "body": body, "viewerDidAuthor": True, "authorAssociation": "MEMBER", "author": {"login": "me"},
            **({"comments": {"nodes": []}} if "state" in fields else {}), **fields}


def signed(at, state="COMMENTED"):
    return mine("Two things.\n\n_Reviewed and tested by Alex's agent, on Alex's behalf, at abc1234. For another look after changes, "
                "use \"Re-request review\"._", at, state=state)


def on_github(base, **fields):
    """GitHub from now on: the pull request as it was, with these changes."""
    [pr] = json.load(open(f"{base}/github.json"))
    write(f"{base}/github.json", [{**pr, **fields}])


def with_t3():
    os.makedirs(os.path.dirname(requests.T3))
    write(requests.T3, T3)
    os.chmod(requests.T3, 0o755)


def status():
    os.makedirs(os.path.dirname(requests.PLIST), exist_ok=True)
    write(requests.PLIST, "")
    write(f"{os.environ['FAKE']}/loaded", "")
    return subprocess.run([SCRIPT, "status"], capture_output=True, text=True).stdout


def lines(path):
    return open(path).read().splitlines() if os.path.exists(path) else []


def question(how, **fields):
    return {"body": "I'd keep the old files.", "for_user": {"how": how, "question": "Do we keep\n the old files?\x1b[2J",
                                                          "context": "Nobody reads them. I'd keep them."}, **fields}


def an_approval_asks_for_nothing(base):
    asks, applies = on(1, body="This could be shorter."), on(1)
    new_world(base, request(), answers=({"event": "APPROVE", "body": "Works.", "comments": [applies, asks]},
                                        {"event": "APPROVE", "body": "Works.", "comments": [applies]}))
    assert check()[URL].startswith("approved: ")
    assert "asks for nothing" in runs(base)[1]["prompt"] and [len(one["comments"]) for one in submitted(base)] == [1]


def a_question_the_agent_answered_says_how_to_get_the_users_answer(base):
    new_world(base, request(), answers=(question("offered", event="APPROVE"),))
    assert check()[URL].startswith("approved: ")
    [review] = submitted(base)
    answer, offer, _ = review["body"].split("\n\n")
    assert answer == "I'd keep the old files." and offer.startswith("My answer to your question is my take as Alex's agent.") \
        and "re-request the review" in offer, review
    assert not lines(f"{base}/notified") and "Waiting" not in status(), "nothing for the user to do"


def a_question_passed_on_holds_the_approval_until_the_user_answers(base):
    new_world(base, request(), answers=(question("passed_on", event="APPROVE"), "They are kept, so all good."))
    with_t3()
    assert check()[URL].startswith("commented: "), "not approved"
    assert "Alex has the last word" in submitted(base)[0]["body"]
    entry = requests.load()["reviews"][URL]["question"]
    assert "I'd keep the old files." in open(entry["file"]).read() and "Nobody reads them." in open(entry["file"]).read()
    said = status()
    assert f"Waiting for your answer: {URL}" in said and "Do we keep the old files?" in said and "in T3 Code" in said and "\x1b" not in said, said

    # The agent's own review isn't an answer, and neither is what the author does meanwhile.
    on_github(base, reviews={"nodes": [signed(AFTER)]}, asked=request(asked="2026-01-03T00:00:00Z")["asked"],
              reviewRequests=request()["reviewRequests"])
    check()
    assert len(runs(base)) == 1 and len(lines(f"{base}/notified")) == 1 and len(lines(f"{base}/sessions")) == 1, "said once"

    # GitHub has no request left after the agent's review, and the user's comment is enough.
    on_github(base, comments={"nodes": [mine("Yes, keep them.")]}, reviewRequests={"nodes": []})
    check()
    assert len(submitted(base)) == 2 and "Waiting" not in status()
    assert "The question: Do we keep the old files?" in runs(base)[1]["prompt"]
    assert "Yes, keep them." in open(f"{runs(base)[1]['env']['EVIDENCE_DIR']}/pull-request.md").read()
    check()
    assert len(runs(base)) == 2, "once"
    on_github(base, asked=request(asked="2099-02-01T00:00:00Z")["asked"], reviewRequests=request()["reviewRequests"])
    check()
    assert len(runs(base)) == 3, "asked again, so reviewed again"


def the_users_own_answer_is_left_to_them(base):
    for at, (then, outcome, submits) in enumerate((
            ({"comments": {"nodes": [mine("Yes.")]}}, "commented", 1),
            ({"reviews": {"nodes": [mine("", state="COMMENTED", comments={"nodes": [
                {**mine("Yes."), "path": "coupon.txt", "line": 1, "replyTo": {"id": "c1"}}]})]}}, "commented", 1),
            ({"reviews": {"nodes": [mine("", state="APPROVED")]}, "reviewRequests": {"nodes": []}}, "closed: you reviewed it", 0),
            ({"reviews": {"nodes": [mine("Yes.", state="COMMENTED")]}}, "closed: you reviewed it", 0),
            ({"reviews": {"nodes": [mine("", state="PENDING")]}, "comments": {"nodes": [mine("Looking.")]}}, "waiting for your answer", 0),
            ({"reviewRequests": {"nodes": []}}, "closed: your answer wasn't needed", 0),
            ({"state": "MERGED"}, "closed: your answer wasn't needed", 0))):
        world = f"{base}/{at}"
        new_world(world, request(), answers=(question("left", body=""), "All good."))
        assert check() == {URL: "waiting for your answer"} and submitted(world) == [], then
        assert "Nothing: they are waiting." in open(requests.load()["reviews"][URL]["question"]["file"]).read()
        pushed = json.load(open(f"{world}/github.json"))[0]["headRefOid"]  # the stand-in has only this commit
        on_github(world, asked=request(asked="2026-01-05T00:00:00Z")["asked"], headRefOid="1" * 40)
        assert check() == {URL: "waiting for your answer"} and len(runs(world)) == 1, "a push or a new request doesn't answer it"
        on_github(world, **{"headRefOid": pushed, **then})
        came = check()
        assert came[URL].startswith(outcome) and len(submitted(world)) == submits, (then, came)


def a_question_waits_on_when_the_request_had_already_ended(base):
    """The user answered, the agent went on with no request pending, and what was left is the user's again."""
    new_world(base, request(), answers=(question("passed_on"), question("left", body=""), "All good."))
    check()
    asks = mine("Which ones?", "2099-01-05T00:00:00Z")
    on_github(base, reviews={"nodes": [signed(AFTER)]}, comments={"nodes": [asks]})
    assert check() == {URL: "waiting for your answer"} and check() == {URL: "waiting for your answer"}
    on_github(base, comments={"nodes": [asks, mine("Keep them.", "2099-01-06T00:00:00Z")]})
    assert check()[URL].startswith("commented: ") and len(submitted(base)) == 2


def a_review_the_user_submits_with_an_agent_ends_the_wait(base):
    for at, (how, looked) in enumerate((("left", True), ("passed_on", True), ("passed_on", False))):
        world = f"{base}/{at}"
        new_world(world, request(), answers=(question(how, body="" if how == "left" else "Keep them."),))
        check()
        ours = [signed("2026-01-01T01:00:00Z")] + ([] if how == "left" else [signed(AFTER)])
        on_github(world, reviews={"nodes": ours})
        if looked:  # not when they review it before the job looks again
            check()
            assert requests.load()["reviews"][URL].get("question"), "the agent's own isn't the user's"
        on_github(world, reviews={"nodes": [*ours, signed("2099-01-05T00:00:00Z", "APPROVED")]})
        assert check() == {URL: "closed: you reviewed it yourself"}, how


def after_two_reviews_that_did_not_approve_the_rest_is_the_users_to_settle(base):
    first, second = signed("2026-01-01T01:00:00Z", "CHANGES_REQUESTED"), signed("2026-01-01T02:00:00Z")
    left, approved = ({"event": "REQUEST_CHANGES", "body": "Another thing."}, "waiting for your answer"), ({"event": "APPROVE", "body": "Fixed."}, "approved")
    asks_again = ({"event": "REQUEST_CHANGES", "body": "Another thing."}, "changes requested")
    word = mine("Leave the timezones.", "2026-01-01T03:00:00Z")
    for at, (reviews, comments, (answer, outcome)) in enumerate((
            ([first, second], [], left), ([first, second], [], approved), ([first], [], asks_again),
            ([first, signed("2026-01-01T01:30:00Z", "APPROVED"), second], [], asks_again), ([first, second], [word], asks_again))):
        world = f"{base}/{at}"
        new_world(world, request(reviews={"nodes": reviews}, comments={"nodes": comments}), answers=(answer,))
        assert check()[URL].startswith(outcome), (at, check())
        if outcome == "waiting for your answer":
            assert submitted(world) == [] and "Another thing." in open(requests.load()["reviews"][URL]["question"]["file"]).read()

    # What says that nothing is left is submitted, also when it can't be an approval.
    passed_on = question("passed_on", event="APPROVE")
    for at, (answer, fields, waits) in enumerate((({"event": "APPROVE", "body": "Fixed."}, {"association": "CONTRIBUTOR"}, False),
                                                  ({"event": "APPROVE", "body": "Fixed."}, {"isDraft": True}, False), (passed_on, {}, True))):
        world = f"{base}/clean{at}"
        new_world(world, request(reviews={"nodes": [first, second]}, comments={"nodes": []}, **fields), answers=(answer,))
        assert check()[URL].startswith("commented") and len(submitted(world)) == 1, answer
        assert "`COMMENT`" not in runs(world)[0]["prompt"], "the agent gives its own verdict, and the script demotes it"
        assert bool(requests.load()["reviews"][URL].get("question")) == waits

    world = f"{base}/dismissed"
    new_world(world, request(reviews={"nodes": [first, signed("2026-01-01T01:30:00Z", "DISMISSED"), second]}, comments={"nodes": []}),
              answers=(left[0],))
    assert check() == {URL: "waiting for your answer"}, "a dismissed review doesn't start the count again"


def a_question_is_not_lost_nor_passed_on_when_the_review_is_not_submitted(base):
    new_world(base, request(), answers=(question("passed_on"),))
    write(f"{base}/breaks", "")
    assert check()[URL].startswith("failed: ") and "question" not in requests.load()["reviews"][URL]
    check()
    assert "question" not in requests.load()["reviews"][URL] and not lines(f"{base}/notified"), "nobody was told about a question"
    os.remove(f"{base}/breaks")
    try_again_now()
    assert check()[URL].startswith("commented: ") and requests.load()["reviews"][URL]["question"]
    assert len(submitted(base)) == 1 and len(lines(f"{base}/notified")) == 1

    # GitHub took it, but the answer was lost and GitHub couldn't be asked for a while.
    world = f"{base}/taken"
    new_world(world, request(), answers=(question("passed_on"),))
    write(f"{world}/breaks", "")
    assert check()[URL].startswith("failed: ")
    write(f"{world}/down", "")
    try_again_now()
    check()
    os.remove(f"{world}/down")
    # Until that's known, nothing is reviewed, though the request is still there.
    follow, requests.follow = requests.follow, lambda url, entry: (_ for _ in ()).throw(requests.Problem("GitHub said no"))
    try:
        check()
    finally:
        requests.follow = follow
    assert len(runs(world)) == 1 and requests.load()["reviews"][URL]["unsent"]
    on_github(world, reviews={"nodes": [signed(AFTER)]}, reviewRequests={"nodes": []})
    assert check() == {URL: "submitted"}
    assert len(runs(world)) == 1 and len(lines(f"{world}/notified")) == 1 and "Waiting for your answer" in status()


def a_session_opens_when_t3_code_does_and_only_for_who_belongs_there(base):
    new_world(base, request(), answers=(question("left"),))
    with_t3()
    write(f"{base}/t3-closed", "")
    check()
    check()
    assert len(lines(f"{base}/notified")) == 1 and "it is not running" in status() and not lines(f"{base}/sessions")
    os.remove(f"{base}/t3-closed")
    check()
    check()
    [session] = lines(f"{base}/sessions")
    assert session == f"thread start {requests.KIT} - --title acme/shop#7: a question for you --provider claudeAgent --model opus --json", session
    message = open(f"{base}/session-message").read()
    assert URL in message and requests.load()["reviews"][URL]["question"]["file"] in message
    assert "old files" not in message and "coupons" not in message, "the kit takes it for the user's: nothing of the pull request goes in"
    sys.path.insert(0, os.path.join(kit_home.CHECKOUT, "hooks"))
    import prompt_approvals
    assert not prompt_approvals.accepts(message), "and it approves nothing"
    assert not prompt_approvals.named_services(message, ["github", "linear", "slack"]), "it names no service that needs approval"
    assert "leave its comments unread" not in message

    public = f"{base}/public"
    new_world(public, request(repository={"name": "shop", "nameWithOwner": "acme/shop", "visibility": "PUBLIC"}), answers=(question("left"),))
    with_t3()
    check()
    message = open(f"{public}/session-message").read()
    assert "leave its comments unread" in message and not prompt_approvals.named_services(message, ["github", "linear", "slack"])

    for at, (association, broken, said) in enumerate((("CONTRIBUTOR", False, "from outside the repository"), ("MEMBER", True, "The project isn't there"))):
        world = f"{base}/{at}"
        new_world(world, request(association=association), answers=(question("left"),))
        with_t3()
        if broken:
            write(f"{world}/t3-broken", "")
        check()
        assert said in status() and not lines(f"{world}/sessions") and len(lines(f"{world}/notified")) == 1, said


def on(line, path="coupon.txt", side="RIGHT", **fields):
    return {"path": path, "line": line, "side": side, "body": "```suggestion\nexpires today\n```", **fields}


def what_it_found_goes_on_the_lines_and_the_rest_in_the_text(base):
    here, removed, wide, wider = on(1), on(1, side="LEFT"), on(1, start_line=1), on(1, start_line=0)
    new_world(base, request(), answers=({"event": "REQUEST_CHANGES", "body": "One thing.", "comments": [
        here, removed, wide, wider, on(40), on(3, path="other.txt")]},))
    assert check()[URL].startswith("changes requested: ")
    [review] = submitted(base)
    assert review["event"] == "REQUEST_CHANGES" and review["comments"] == [here, removed, here], review
    _, several, line, other, signature = review["body"].split("\n\n")
    assert several.startswith("`coupon.txt:0-1`: ") and line == "`coupon.txt:40`: ```\nexpires today\n```" and other.startswith("`other.txt:3`: ") and signature.startswith("_Reviewed"), review


def the_lines_are_those_github_shows(base):
    lines = ["\n" if n == 8 else f"{n}\n" for n in range(1, 41)]
    write(f"{base}/before", "".join(lines))
    git(base, "init", "-q")
    for name in ("old name.txt", "ñ.txt"):
        shutil.copy(f"{base}/before", f"{base}/{name}")
    write(f"{base}/gone.txt", "a\nb\n")
    git(base, "add", ".")
    git(base, "commit", "-qm", "before")
    git(base, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(base, "mv", "old name.txt", "new name.txt")
    git(base, "rm", "-q", "gone.txt")
    lines[9:10] = ["-- a\n", "++ b\n"]
    lines[30] = "changed\n"
    write(f"{base}/new name.txt", "".join(lines))
    write(f"{base}/ñ.txt", "".join(lines[1:]))
    git(base, "add", ".")
    git(base, "commit", "-qm", "after")
    git(base, "config", "diff.noprefix", "true")
    git(base, "config", "diff.context", "0")
    git(base, "config", "diff.suppressBlankEmpty", "true")
    parts = requests.shown(requests.write_inputs(request(), base, f"{base}/evidence"))
    by_path = {}
    for part in parts:
        for path, side, line in part:
            by_path.setdefault((path, side), []).append(line)
    assert sorted(by_path[("gone.txt", "LEFT")]) == [1, 2] and ("gone.txt", "RIGHT") not in by_path, by_path
    assert sorted(by_path[("new name.txt", "RIGHT")]) == [*range(7, 15), *range(28, 35)], by_path
    assert sorted(by_path[("new name.txt", "LEFT")]) == [*range(7, 14), *range(27, 34)], by_path
    assert ("ñ.txt", "RIGHT") in by_path and not any(path == "old name.txt" for path, _ in by_path), by_path
    pr = {**request(), "viewer": {"login": "me"}}
    across = requests.settle({"event": "COMMENT", "body": "", "for_user": None, "comments": [on(30, path="new name.txt", start_line=10)]}, pr,
                             open(f"{base}/evidence/change.diff").read())
    inside = requests.settle({"event": "COMMENT", "body": "", "for_user": None, "comments": [on(12, path="new name.txt", start_line=10)]}, pr,
                             open(f"{base}/evidence/change.diff").read())
    assert across["comments"] == [] and inside["comments"][0]["start_line"] == 10 and inside["comments"][0]["start_side"] == "RIGHT"


def it_approves_only_what_it_reviewed_and_could_run(base):
    approve = {"event": "APPROVE", "body": "All good.", "comments": []}
    for at, (pr, meanwhile, event) in enumerate(((request(), None, "APPROVE"), (request(association="NONE"), None, "COMMENT"),
                                                 (request(author={"login": "me"}), None, "COMMENT"),
                                                 (request(), {"headRefOid": "f" * 40}, "COMMENT"), (request(), {"baseRefName": "next"}, "COMMENT"))):
        folder = f"{base}/{at}"
        os.makedirs(folder)
        new_world(folder, pr, answers=(approve,))
        if meanwhile:
            write(f"{folder}/meanwhile.json", [{**pr, **meanwhile}])
        assert check()[URL].startswith(requests.DONE[event]), check()
        [review] = submitted(folder)
        assert review["event"] == event and ("only covers it up to" in review["body"]) == bool(meanwhile), review
    folder = f"{base}/blocks"
    os.makedirs(folder)
    new_world(folder, request(association="NONE"), answers=({**approve, "event": "REQUEST_CHANGES"},))
    check()
    assert submitted(folder)[0]["event"] == "COMMENT", "nobody would lift it"


def what_github_does_not_take_on_the_lines_goes_in_the_text(base):
    answer = {"event": "REQUEST_CHANGES", "body": "One thing.", "comments": [on(1)]}
    for at, (refused, moved, changed) in enumerate((("comments", False, None), ("commit_id", True, "meanwhile"), ("commit_id", True, "then"))):
        folder = f"{base}/{at}"
        os.makedirs(folder)
        pr = request()
        new_world(folder, pr, answers=(answer,))
        write(f"{folder}/refused", refused)
        if moved:
            write(f"{folder}/{changed}.json", [{**pr, "headRefOid": "f" * 40}])
        check()
        [review] = submitted(folder)
        assert "comments" not in review and "`coupon.txt:1`: " in review["body"] and ("commit_id" in review) != moved, review
        assert ("only covers it up to" in review["body"]) == moved and review["event"] == "REQUEST_CHANGES" and review["body"].endswith("\"Re-request review\"._"), review
    os.makedirs(f"{base}/breaks-it")
    new_world(f"{base}/breaks-it", request(), answers=(answer,))
    write(f"{base}/breaks-it/breaks", "")
    assert "HTTP 502" in check()[URL]


def what_happened_while_another_review_ran_counts(base):
    new_world(base, request(), request(number=8, asked="2026-01-02T00:00:01Z"))
    write(f"{base}/meanwhile.json", [request(), request(number=8, state="CLOSED")])
    assert check()[f"{URL[:-1]}8"].startswith("not submitted") and len(runs(base)) == 1


def without_a_test_it_does_not_say_tested(base):
    new_world(base, request())
    check()
    assert "_Reviewed by Alex's agent, on Alex's behalf, at " in submitted(base)[0]["body"], submitted(base)
    index = os.path.join(runs(base)[0]["env"]["EVIDENCE_DIR"], "index.md")
    write(index, "| Check |")
    os.utime(index, (1, 1))  # from an earlier review of the same commit
    assert "_Reviewed by" in subprocess.run([SCRIPT, "review", URL], capture_output=True, text=True).stdout


def only_new_requests_made_to_the_user_count(base):
    team = {"nodes": [{"createdAt": ASKED, "requestedReviewer": {}}]}
    new_world(base, request(asked="2025-12-31T00:00:00Z"), {**request(number=8), "asked": team}, request(number=9, reviewRequests={"nodes": []}),
              request(number=10, reviewRequests={"nodes": [{"requestedReviewer": None}]}))
    assert check() == {} and runs(base) == []


def the_code_of_an_outsider_is_only_read(base):
    for association, trusted in (("MEMBER", True), ("OWNER", True), ("COLLABORATOR", True), ("CONTRIBUTOR", False), ("NONE", False),
                                 ("FIRST_TIME_CONTRIBUTOR", False)):
        folder = f"{base}/{association}"
        os.makedirs(folder)
        new_world(folder, request(association=association))
        check()
        [run] = runs(folder)
        tools = run["args"][run["args"].index("--tools") + 1] if "--tools" in run["args"] else None
        assert tools == (None if trusted else "Read,Grep,Glob"), (association, tools)
        assert ("didn't run it" in run["prompt"]) != trusted and run["args"][run["args"].index("--permission-mode") + 1] == (
            "auto" if trusted else "dontAsk"), association


def an_agent_that_can_run_commands_gets_no_comment_of_an_outsider(base):
    for visibility, association, told in (("PUBLIC", "MEMBER", False), ("PRIVATE", "MEMBER", True), ("PUBLIC", "NONE", True)):
        folder = f"{base}/{visibility}-{association}"
        os.makedirs(folder)
        new_world(folder, request(association=association, repository={"name": "shop", "nameWithOwner": "acme/shop", "visibility": visibility}))
        check()
        discussion = open(os.path.join(runs(folder)[0]["env"]["EVIDENCE_DIR"], "pull-request.md")).read()
        assert ("UTC?" in discussion) == told and ("1 comments of" in discussion) != told and "Any news?" in discussion, discussion
        assert ("a linked issue only when" in runs(folder)[0]["prompt"]) != told, (visibility, association)


def a_review_that_cannot_be_submitted_is_written_again_once(base):
    token = "ghp_" + "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW3xY5"
    for at, (bad, why) in enumerate((("Nice \U0001F389", "an emoji"), ("Nice :tada: work", "an emoji"), ("x" * 3000, "characters long"),
                                     (f"See {kit_home.HOME}/notes.md", "a path of this machine"), ("", "the text is empty"),
                                     (f"I used token = '{token}'", "a secret"),
                                     ({"body": "One.", "comments": [on(1), on(1, body="Nice \U0001F389")]}, "coupon.txt:1 has an emoji"),
                                     ({"body": "One.", "comments": [on(1, path=f"{kit_home.HOME}/shop/coupon.txt")]}, "a path of this machine"),
                                     ({"body": "One.", "comments": [on(1)] * 16}, "16 comments on lines"),
                                     ({"body": "Nice \U0001F389", "comments": [on(1, body="")]}, "an emoji (\U0001F389); the comment on coupon.txt:1 is empty"))):
        folder = f"{base}/{at}"
        os.makedirs(folder)
        new_world(folder, request(), answers=(bad, "Nothing blocking."))
        check()
        first, second = runs(folder)
        assert why in second["prompt"] and second["args"][-2:] == ["--resume", "s1"], (bad, second["prompt"])
        assert submitted(folder)[0]["body"].startswith("Nothing blocking.") and len(submitted(folder)) == 1, bad

        os.makedirs(f"{folder}/still")
        new_world(f"{folder}/still", request(), answers=(bad, bad))
        assert why in check()[URL] and "review.md" in check()[URL] and submitted(f"{folder}/still") == [], bad
    for fine in ("`Session::fetch:` in a:b: is wrong", "see `~/.config/app` at 10:30:15", "run `~/.agents/bin/evidence` in .agents/hooks/x.py:9: no `:param:`",
                 "```suggestion\ndone = '\u2713'\n```", "it costs 5 € → fine"):
        said = {"event": "COMMENT", "body": fine, "comments": [on(1, body=fine)], "for_user": None}
        assert requests.unfit(said) is None, (fine, requests.unfit(said))


def nothing_is_submitted_where_the_review_is_not_wanted_any_more(base):
    answered = {"nodes": [{"createdAt": LATER, "body": "Looks good, one question.", "viewerDidAuthor": True,
                           "author": {"login": "me"}}]}
    started = {"nodes": [{"createdAt": SINCE, "body": "", "state": "PENDING", "viewerDidAuthor": True, "authorAssociation": "MEMBER", "author": {"login": "me"},
                          "comments": {"nodes": []}}]}
    on_a_line = {"nodes": [{**started["nodes"][0], "createdAt": LATER, "state": "COMMENTED"}]}
    for at, (meanwhile, outcome) in enumerate(((request(state="MERGED"), "not submitted: the review wasn't"), (request(asked=LATER), "not submitted: they asked again"),
                                               (request(reviewRequests={"nodes": []}), "not submitted: the review wasn't"),
                                               (request(comments=answered), "not submitted: you were already on it"),
                                               (request(reviews=started), "not submitted: you were already on it"),
                                               (request(reviews=on_a_line), "not submitted: you were already on it"))):
        folder = f"{base}/{at}"
        os.makedirs(folder)
        new_world(folder, request())
        write(f"{folder}/meanwhile.json", [meanwhile])
        assert check()[URL].startswith(outcome), (outcome, check())
        assert submitted(folder) == [] and len(runs(folder)) == 1


def a_failed_review_is_tried_again_later_and_said(base):
    new_world(base, request(), request(number=8, asked="2026-01-02T00:00:01Z"), answers=("crash", "Fine."))
    outcomes = check()
    assert "hit your limit" in outcomes[URL] and outcomes[f"{URL[:-1]}8"].startswith("commented"), "one doesn't keep the other waiting"
    check()
    assert len(runs(base)) == 2, "not before a while"
    write(f"{base}/answers.json", ["crash"])
    for tries in (3, 4, 4):
        try_again_now()
        check()
        assert len(runs(base)) == tries
    assert URL in open(f"{base}/notified").read() and len(open(f"{base}/notified").readlines()) == 1
    state = requests.load()
    state["reviews"][URL]["outcome"] = requests.CUT_SHORT  # the third time the machine went off
    requests.save(state)
    check()
    assert "cut short" in check()[URL] and len(open(f"{base}/notified").readlines()) == 2, "said once"
    state["reviews"][URL]["outcome"] = "failed: You've hit your limit"
    requests.save(state)
    os.makedirs(os.path.dirname(requests.PLIST), exist_ok=True)
    write(requests.PLIST, "")
    write(f"{base}/loaded", "")
    done = subprocess.run([SCRIPT, "status"], capture_output=True, text=True)
    assert done.returncode == 0 and "hit your limit" in done.stdout, "said, and not a broken job for ever after"


def an_agent_that_takes_too_long_is_stopped(base):
    new_world(base, request(), answers=("hang",))
    allowed, requests.AGENT_TIMEOUT = requests.AGENT_TIMEOUT, 1
    try:
        started = time.monotonic()
        assert "didn't finish" in check()[URL] and time.monotonic() - started < 30
    finally:
        requests.AGENT_TIMEOUT = allowed


def each_review_starts_from_a_clean_checkout(base):
    new_world(base, request())
    check()
    clone = runs(base)[0]["cwd"]
    write(f"{clone}/coupon.txt", "left by the last review")
    write(f"{clone}/left.txt", "")
    write(f"{clone}/.git/index.lock", "")
    write(f"{clone}/.git/info/exclude", "vendor/\n")
    os.makedirs(f"{clone}/vendor")
    write(f"{clone}/vendor/dependency", "")
    write(f"{clone}/.git/hooks/post-checkout", f"#!/bin/sh\ntouch {base}/hook-ran\n")
    os.chmod(f"{clone}/.git/hooks/post-checkout", 0o755)
    os.remove(requests.STATE)
    write(f"{base}/github.json", [request()])
    check()
    assert runs(base)[1]["files"] == [".git", "coupon.txt", "vendor"], runs(base)[1]["files"]
    write(f"{base}/github.json", [request(asked=LATER, association="NONE")])
    check()
    assert runs(base)[2]["files"] == [".git", "coupon.txt"], "an outsider's text could ask for what is left there"
    assert open(f"{clone}/coupon.txt").read() == "expires\n" and not os.path.exists(f"{base}/hook-ran")


THERE = "https://github.example.com/acme/shop/pull/7"


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


@contextlib.contextmanager
def another_server(base, tunnel):
    """github.example.com behind a proxy that `tunnel(port)` opens. Yields what listens on that port."""
    port = free_port()
    listen = f"import os, socket, time; s = socket.create_server(('127.0.0.1', {port})); open('{base}/tunnels', 'a').write(f'{{os.getpid()}}\\n'); time.sleep(60)"
    os.makedirs(os.path.dirname(requests.HOSTS), exist_ok=True)
    write(requests.HOSTS, {"github.example.com": {"proxy": f"socks5h://127.0.0.1:{port}", "tunnel": tunnel or [sys.executable, "-c", listen]}})
    try:
        yield port, [sys.executable, "-c", listen]
    finally:
        for pid in open(f"{base}/tunnels").read().split() if os.path.exists(f"{base}/tunnels") else []:
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid), signal.SIGKILL)


def a_request_on_another_server_is_answered_there(base):
    new_world(base, request(), request(url=THERE))
    with another_server(base, None) as (port, _):
        assert check() == {URL: f"commented: {URL}#review", THERE: f"commented: {THERE}#review"}
        assert [len(pr["submitted"]) for pr in json.load(open(f"{base}/github.json"))] == [1, 1], "each on its own"
        assert len(open(f"{base}/tunnels").readlines()) == 1, "opened once and left open"
        here, there = runs(base)
        assert here["cwd"] != there["cwd"], "the same name on two servers is two repositories"
        way = f"`GH_HOST=github.example.com HTTPS_PROXY=socks5h://127.0.0.1:{port} gh ...`"
        assert way in there["prompt"] and "GH_HOST" not in here["prompt"], there["prompt"]
        assert "HTTPS_PROXY" not in there["env"], "Claude Code would talk to its own servers through it"
        config = lambda run, *args: subprocess.run(["git", "-C", run["cwd"], "config", *args], capture_output=True, text=True).stdout
        assert config(there, "--get-urlmatch", "http.proxy", THERE) == f"socks5h://127.0.0.1:{port}\n"
        assert config(there, "--local", "--get-all", "credential.https://github.example.com.helper") == "\n!gh auth git-credential\n"
        assert "github.example.com" not in config(here, "--local", "--list") and "credential" not in config(here, "--local", "--list")


def a_server_that_cannot_be_reached_does_not_stop_the_others(base):
    new_world(base, request(), request(url=THERE))
    write(requests.PLIST, "")
    write(f"{base}/loaded", "")
    with another_server(base, ["/bin/sh", "-c", f"echo x >> {base}/knocks; echo 'Permission denied' >&2; exit 255"]) as (_, listen):
        for _ in range(2):
            assert check() == {URL: f"commented: {URL}#review"}
        assert len(open(f"{base}/knocks").readlines()) == 1, "not every two minutes"
        done = subprocess.run([SCRIPT, "status"], capture_output=True, text=True)
        assert done.returncode == 1 and "can't ask github.example.com: its tunnel didn't open: Permission denied. It last could at no time yet" in done.stdout, done
        assert "It last looked at github.com at 2" in done.stdout, done
        with subprocess.Popen(listen) as opened:  # by the user
            deadline = time.monotonic() + 20
            while not os.path.exists(f"{base}/tunnels") and time.monotonic() < deadline:
                time.sleep(0.1)
            assert check()[THERE] == f"commented: {THERE}#review", "at the next look, and with its tries left"
            assert subprocess.run([SCRIPT, "status"], capture_output=True, text=True).returncode == 0
            opened.kill()


def a_server_lost_while_another_review_ran_costs_no_try(base):
    new_world(base, request(), request(url=THERE, asked="2026-01-02T00:00:01Z"))
    with another_server(base, None) as (port, _):
        answer, requests.answer = requests.answer, lambda url, entry, keep: (write(requests.HOSTS, {"github.example.com": {
            "proxy": f"socks5h://127.0.0.1:{free_port()}", "tunnel": ["/bin/sh", "-c", "echo Offline >&2; exit 255"]}}), "commented")[1]
        try:
            assert check() == {URL: "commented", THERE: None}, "the first one took the tunnel with it"
        finally:
            requests.answer = answer
        state = requests.load()
        assert state["reviews"][THERE]["tries"] == 0 and "Offline" in state["hosts"]["github.example.com"]["problem"], state


def only_the_servers_the_user_wrote_down_are_asked(base):
    new_world(base, request(), request(url=THERE))
    done = subprocess.run([SCRIPT, "review", THERE], capture_output=True, text=True)
    assert done.returncode == 1 and "github.example.com isn't in" in done.stderr and runs(base) == [], done
    write(requests.PLIST, "")
    write(f"{base}/loaded", "")
    for wrong in ("{", "[]", {"../up": {}}, {"github.example.com": {"prxy": "socks5h://127.0.0.1:1"}}, {"github.example.com": {"proxy": "127.0.0.1"}},
                  {"github.example.com": {"proxy": "socks5h://127.0.0.1:1", "tunnel": "ssh -N"}}, {"github.example.com": {"tunnel": ["ssh"]}},
                  {"github.example.com": {"proxy": "http://me:secret@127.0.0.1:1"}}, {"github.com": {"proxy": "socks5h://127.0.0.1:1"}}):
        write(requests.HOSTS, wrong)
        done = subprocess.run([SCRIPT, "status"], capture_output=True, text=True)
        assert done.returncode == 1 and "github-hosts.json can't be used" in done.stdout and "secret" not in done.stdout, (wrong, done)


def what_an_older_version_wrote_down_still_counts(base):
    new_world(base, request())
    write(requests.STATE, {"looked": ASKED, "problem": None, "reviews": {URL: {"asked": ASKED, "tries": 1, "retry": 0, "outcome": "commented: before"}}})
    assert check() == {URL: "commented: before"} and runs(base) == []


def one_review_at_a_time(base):
    new_world(base, request())
    with requests.alone() as free:
        assert free
        done = subprocess.run([SCRIPT, "check", SINCE], capture_output=True, text=True)
        assert done.returncode == 0 and runs(base) == [], done
        assert "another review is running" in subprocess.run([SCRIPT, "review", URL], capture_output=True, text=True).stderr


def by_hand_it_submits_only_when_told_to(base):
    new_world(base, request(asked="2025-01-01T00:00:00Z", isDraft=True))
    bare = {**os.environ, "PATH": f"{base}/bin:/usr/bin:/bin"}  # with macOS's own Python, which is an old one
    done = subprocess.run([SCRIPT, "review", URL], capture_output=True, text=True, env=bare)
    assert "gitleaks isn't installed" in done.stderr and runs(base) == [], ("said before the review, not after it", done)
    done = subprocess.run([SCRIPT, "review", URL], capture_output=True, text=True)
    assert "Nothing blocking." in done.stdout and submitted(base) == [] and "a draft" in runs(base)[0]["prompt"], done
    done = subprocess.run([SCRIPT, "review", URL, "--post"], capture_output=True, text=True)
    assert f"{URL}#review" in done.stdout and len(submitted(base)) == 1, done
    write(f"{base}/answers.json", [question("left")] * 3)
    done = subprocess.run([SCRIPT, "review", URL, "--post"], capture_output=True, text=True)
    assert "A question for you: Do we keep the old files?" in done.stdout and len(submitted(base)) == 1, done
    assert requests.load()["reviews"] == {}, "nothing looks for the answer, so nothing waits for it"
    status()  # turned on from here
    done = subprocess.run([SCRIPT, "review", URL, "--post"], capture_output=True, text=True)
    assert "waiting for your answer" in done.stdout and len(submitted(base)) == 1 and "Waiting for your answer" in status(), done
    write(f"{base}/answers.json", ["Nothing blocking."])
    write(f"{base}/breaks", "")
    done = subprocess.run([SCRIPT, "review", URL, "--post"], capture_output=True, text=True)
    entry = requests.load()["reviews"][URL]
    assert done.returncode == 1 and entry["outcome"] not in (None, requests.CUT_SHORT) and entry["retry"] > time.time(), (done, entry)
    done = subprocess.run([SCRIPT, "review", URL + "9"], capture_output=True, text=True)
    assert done.returncode == 1 and "isn't a pull request you can see" in done.stderr, done


def turned_on_it_looks_from_then_on_and_off_ends_it(base):
    new_world(base, request(), answers=("hang",))
    run = lambda *args: subprocess.run([SCRIPT, *args], capture_output=True, text=True)
    assert run("status").stdout.startswith("Off.")
    assert run("on").returncode == 0
    job = plistlib.load(open(requests.PLIST, "rb"))
    look, since = job["ProgramArguments"][-2:]
    assert look == "check" and since >= "2026" and job["EnvironmentVariables"]["PATH"] == os.environ["PATH"] and job["StartInterval"] <= 300, job
    time.sleep(1.1)
    run("on")
    assert plistlib.load(open(requests.PLIST, "rb"))["ProgramArguments"][-1] == since, "turned on twice, no request is lost"
    assert run("status").returncode == 0

    os.remove(f"{base}/loaded")
    done = run("status")
    assert done.returncode == 1 and "isn't loaded" in done.stdout, done
    write(f"{base}/loaded", "")
    write(f"{base}/down", "")
    run("check", since)
    done = run("status")
    assert done.returncode == 1 and "could not connect" in done.stdout, done
    os.remove(f"{base}/down")

    looking = subprocess.Popen([SCRIPT, "check", SINCE], stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while not runs(base) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert "under way" in run("status").stdout and "cut short" not in run("status").stdout
    looking.send_signal(signal.SIGTERM)  # what launchd does to the job
    looking.wait(20)
    agent = runs(base)[0]["cwd"]
    left = subprocess.run(["pgrep", "-f", f"{base}/bin/claude"], capture_output=True, text=True).stdout
    assert not left, (agent, left)
    assert os.path.exists(f"{base}/awake") and os.path.exists(f"{base}/tidied"), "it gets the time to stop what it started"
    assert "cut short" in run("status").stdout
    assert run("off").returncode == 0 and not os.path.exists(requests.PLIST) and not os.path.exists(f"{base}/loaded")
    assert run("off").returncode == 0, "off already"


kit_home.run([a_request_gets_one_signed_review, an_approval_asks_for_nothing,
              a_question_the_agent_answered_says_how_to_get_the_users_answer,
              a_question_passed_on_holds_the_approval_until_the_user_answers, the_users_own_answer_is_left_to_them,
              a_question_waits_on_when_the_request_had_already_ended, a_review_the_user_submits_with_an_agent_ends_the_wait,
              after_two_reviews_that_did_not_approve_the_rest_is_the_users_to_settle,
              a_question_is_not_lost_nor_passed_on_when_the_review_is_not_submitted,
              a_session_opens_when_t3_code_does_and_only_for_who_belongs_there,
              what_it_found_goes_on_the_lines_and_the_rest_in_the_text, the_lines_are_those_github_shows,
              it_approves_only_what_it_reviewed_and_could_run, what_github_does_not_take_on_the_lines_goes_in_the_text,
              what_happened_while_another_review_ran_counts,
              without_a_test_it_does_not_say_tested, only_new_requests_made_to_the_user_count,
              the_code_of_an_outsider_is_only_read, an_agent_that_can_run_commands_gets_no_comment_of_an_outsider,
              a_review_that_cannot_be_submitted_is_written_again_once,
              nothing_is_submitted_where_the_review_is_not_wanted_any_more, a_failed_review_is_tried_again_later_and_said,
              an_agent_that_takes_too_long_is_stopped, each_review_starts_from_a_clean_checkout,
              a_request_on_another_server_is_answered_there, a_server_that_cannot_be_reached_does_not_stop_the_others,
              a_server_lost_while_another_review_ran_costs_no_try,
              only_the_servers_the_user_wrote_down_are_asked, what_an_older_version_wrote_down_still_counts, one_review_at_a_time,
              by_hand_it_submits_only_when_told_to, turned_on_it_looks_from_then_on_and_off_ends_it], "review-requests")
