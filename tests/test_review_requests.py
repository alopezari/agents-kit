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

GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
fake, args = os.environ["FAKE"], sys.argv[1:]
github = json.load(open(f"{fake}/github.json"))
if os.path.exists(f"{fake}/down"):
    sys.exit("could not connect to github.com")
if args[:2] == ["api", "graphql"]:
    url = next((arg[4:] for arg in args if arg.startswith("url=")), None)
    if os.path.exists(f"{fake}/runs") and os.path.exists(f"{fake}/meanwhile.json"):  # what changed during the review
        github = json.load(open(f"{fake}/meanwhile.json"))
    data = {"viewer": {"login": "me", "name": "Alex Doe"}, "search": {"nodes": github}}
    data["resource"] = next((pr for pr in github if pr["url"] == url), None)
    print(json.dumps({"data": data}))
elif args[:2] == ["repo", "clone"]:
    sys.exit(subprocess.run(["git", "clone", "--quiet", f"{fake}/origin", args[3]]).returncode)
elif args[:2] == ["pr", "comment"]:
    body = sys.stdin.read()
    for pr in github:
        if pr["url"] == args[2]:
            pr["comments"]["nodes"].append({"createdAt": "2026-06-01T00:00:00Z", "body": body, "viewerDidAuthor": True, "author": {"login": "me"}})
    json.dump(github, open(f"{fake}/github.json", "w"))
    print(f"{args[2]}#comment")
"""
CLAUDE = """#!/usr/bin/env python3
import json, os, sys, time
fake = os.environ["FAKE"]
run = {"args": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(), "prompt": sys.stdin.read(), "files": sorted(os.listdir("."))}
with open(f"{fake}/runs", "a") as fh:
    fh.write(json.dumps(run) + "\\n")
answers = json.load(open(f"{fake}/answers.json"))
answer = answers.pop(0) if len(answers) > 1 else answers[0]
json.dump(answers, open(f"{fake}/answers.json", "w"))
if answer == "hang":
    time.sleep(60)
if answer == "crash":
    sys.exit("You've hit your limit")
if os.path.exists(f"{fake}/tests-something"):
    open(os.path.join(os.environ["EVIDENCE_DIR"], "index.md"), "w").write("| Check |")
print(json.dumps({"session_id": "s1", "structured_output": {"comment": answer}}))
"""
CAFFEINATE = '#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do shift; done\nexec "$@"\n'
OSASCRIPT = '#!/bin/sh\nfor last; do :; done\necho "$last" >> "$FAKE/notified"\n'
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
            "state": "OPEN", "authorAssociation": association, "baseRefName": "main", "author": {"login": "sam"},
            "repository": {"name": "shop", "nameWithOwner": "acme/shop", "visibility": "PRIVATE"},
            "reviewRequests": {"nodes": [me]}, "asked": {"nodes": [{"createdAt": asked, **me}]}, 
            "comments": {"nodes": [{"createdAt": LATER, "body": "Any news?", "viewerDidAuthor": False,
                                    "authorAssociation": "MEMBER", "author": {"login": "sam"}}]},
            "reviews": {"nodes": [{"body": "", "state": "COMMENTED", "authorAssociation": "NONE", "author": {"login": "kim"},
                                   "comments": {"nodes": [{"path": "coupon.txt", "line": 1, "body": "UTC?", "authorAssociation": "NONE", "author": None}]}}]}, **fields}


def write(path, value):
    with open(path, "w") as fh:
        fh.write(value if isinstance(value, str) else json.dumps(value))


def new_world(base, *prs, answers=("Nothing blocking. The tests pass.",)):
    """The stand-ins first in PATH, and a repository whose pull request changes coupon.txt."""
    for path in (requests.STATE, requests.PLIST):
        if os.path.exists(path):
            os.remove(path)
    for path in (requests.CLONES, f"{requests.KIT}/evidence"):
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
    for pr in prs:
        git(f"{base}/origin", "update-ref", f"refs/pull/{pr['number']}/head", "HEAD")
    git(f"{base}/origin", "checkout", "-q", "main")
    write(f"{base}/github.json", list(prs))
    write(f"{base}/answers.json", list(answers))


PATH = os.environ["PATH"]


def check():
    with contextlib.redirect_stdout(io.StringIO()):
        requests.check(SINCE)
    return {url: entry["outcome"] for url, entry in requests.load()["reviews"].items()}


def posted(base):
    return [comment["body"] for pr in json.load(open(f"{base}/github.json")) for comment in pr["comments"]["nodes"]
            if comment["viewerDidAuthor"]]


def runs(base):
    return [json.loads(line) for line in open(f"{base}/runs")] if os.path.exists(f"{base}/runs") else []


def try_again_now():
    state = requests.load()
    for entry in state["reviews"].values():
        entry["retry"] = 0
    requests.save(state)


def a_request_gets_one_signed_comment(base):
    new_world(base, request())
    write(f"{base}/tests-something", "")
    os.environ["CLAUDE_CODE_SESSION_ID"] = "another session"
    assert check() == {URL: f"posted {URL}#comment"}
    [comment] = posted(base)
    said, signed = comment.strip().split("\n\n")
    assert said == "Nothing blocking. The tests pass." and signed.startswith("_Reviewed and tested by Alex's agent, on Alex's behalf, at "), comment
    [run] = runs(base)
    commit = subprocess.run(["git", "-C", f"{base}/origin", "rev-parse", "change"], capture_output=True, text=True).stdout
    assert signed.endswith(f" {commit[:7]}._") and open(f"{run['cwd']}/coupon.txt").read() == "expires\n"
    assert run["args"][run["args"].index("--setting-sources") + 1] == "user" and "--strict-mcp-config" in run["args"], run["args"]
    assert "CLAUDE_CODE_SESSION_ID" not in run["env"] and run["env"]["AGENTS_READ_ONLY_GITHUB"], "the guard reads it"
    evidence = run["env"]["EVIDENCE_DIR"]
    assert evidence.endswith(f"/evidence/shop/pr-7-{commit[:7]}") and "+expires" in open(f"{evidence}/change.diff").read()
    told = open(f"{evidence}/pull-request.md").read()
    assert "They expire now." in told and "sam: Any news?" in told and "someone on coupon.txt:1: UTC?" in told, told
    assert open(f"{evidence}/comment.md").read() == comment

    check()
    assert len(runs(base)) == 1, "once"
    os.remove(requests.STATE)  # as when the machine stops right after posting
    assert check() == {URL: "not posted: you had already commented"} and len(runs(base)) == 1 and len(posted(base)) == 1

    [pr] = json.load(open(f"{base}/github.json"))
    pr["asked"] = request(asked=LATER)["asked"]
    write(f"{base}/github.json", [pr])
    check()
    assert len(runs(base)) == 2 and len(posted(base)) == 2, "asked again, so reviewed again"


def what_happened_while_another_review_ran_counts(base):
    new_world(base, request(), request(number=8, asked="2026-01-02T00:00:01Z"))
    write(f"{base}/meanwhile.json", [request(), request(number=8, state="CLOSED")])
    assert check()[f"{URL[:-1]}8"].startswith("not posted") and len(runs(base)) == 1


def without_a_test_it_does_not_say_tested(base):
    new_world(base, request())
    check()
    assert "_Reviewed by Alex's agent, on Alex's behalf, at " in posted(base)[0], posted(base)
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


def a_comment_that_cannot_be_posted_is_written_again_once(base):
    token = "ghp_" + "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW3xY5"
    for at, (bad, why) in enumerate((("Nice \U0001F389", "an emoji"), ("Nice :tada: work", "an emoji"), ("x" * 3000, "characters long"),
                                     (f"See {kit_home.HOME}/notes.md", "a path of this machine"), ("", "it is empty"),
                                     (f"I used token = '{token}'", "a secret"))):
        folder = f"{base}/{at}"
        os.makedirs(folder)
        new_world(folder, request(), answers=(bad, "Nothing blocking."))
        check()
        first, second = runs(folder)
        assert why in second["prompt"] and second["args"][-2:] == ["--resume", "s1"], (bad, second["prompt"])
        assert posted(folder)[0].startswith("Nothing blocking.") and len(posted(folder)) == 1, bad

        os.makedirs(f"{folder}/still")
        new_world(f"{folder}/still", request(), answers=(bad, bad))
        assert why in check()[URL] and "comment.md" in check()[URL] and posted(f"{folder}/still") == [], bad
    for fine in ("`Session::fetch:` in a:b: is wrong", "see `~/.config/app` at 10:30:15", ".agents/hooks/x.py:9: no `:param:`", "it costs 5 € → fine"):
        assert requests.unfit(fine) is None, (fine, requests.unfit(fine))


def nothing_is_posted_where_the_review_is_not_wanted_any_more(base):
    answered = {"nodes": [{"createdAt": LATER, "body": "Looks good, one question.", "viewerDidAuthor": True,
                           "author": {"login": "me"}}]}
    for at, (meanwhile, outcome) in enumerate(((request(state="MERGED"), "not posted: the review wasn't"), (request(asked=LATER), "not posted: they asked again"),
                                               (request(reviewRequests={"nodes": []}), "not posted: the review wasn't"),
                                               (request(comments=answered), "not posted: you had already commented"))):
        folder = f"{base}/{at}"
        os.makedirs(folder)
        new_world(folder, request())
        write(f"{folder}/meanwhile.json", [meanwhile])
        assert check()[URL].startswith(outcome), (outcome, check())
        assert posted(folder) == [] and len(runs(folder)) == 1


def a_failed_review_is_tried_again_later_and_said(base):
    new_world(base, request(), request(number=8, asked="2026-01-02T00:00:01Z"), answers=("crash", "Fine."))
    outcomes = check()
    assert "hit your limit" in outcomes[URL] and outcomes[f"{URL[:-1]}8"].startswith("posted"), "one doesn't keep the other waiting"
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


def one_review_at_a_time(base):
    new_world(base, request())
    with requests.alone() as free:
        assert free
        done = subprocess.run([SCRIPT, "check", SINCE], capture_output=True, text=True)
        assert done.returncode == 0 and runs(base) == [], done
        assert "another review is running" in subprocess.run([SCRIPT, "review", URL], capture_output=True, text=True).stderr


def by_hand_it_posts_only_when_told_to(base):
    new_world(base, request(asked="2025-01-01T00:00:00Z"))
    done = subprocess.run([SCRIPT, "review", URL], capture_output=True, text=True)
    assert "Nothing blocking." in done.stdout and posted(base) == [], done
    done = subprocess.run([SCRIPT, "review", URL, "--post"], capture_output=True, text=True)
    assert f"{URL}#comment" in done.stdout and len(posted(base)) == 1, done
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
    assert "cut short" in run("status").stdout
    assert run("off").returncode == 0 and not os.path.exists(requests.PLIST) and not os.path.exists(f"{base}/loaded")
    assert run("off").returncode == 0, "off already"


kit_home.run([a_request_gets_one_signed_comment, what_happened_while_another_review_ran_counts,
              without_a_test_it_does_not_say_tested, only_new_requests_made_to_the_user_count,
              the_code_of_an_outsider_is_only_read, an_agent_that_can_run_commands_gets_no_comment_of_an_outsider,
              a_comment_that_cannot_be_posted_is_written_again_once,
              nothing_is_posted_where_the_review_is_not_wanted_any_more, a_failed_review_is_tried_again_later_and_said,
              an_agent_that_takes_too_long_is_stopped, each_review_starts_from_a_clean_checkout, one_review_at_a_time,
              by_hand_it_posts_only_when_told_to, turned_on_it_looks_from_then_on_and_off_ends_it], "review-requests")
