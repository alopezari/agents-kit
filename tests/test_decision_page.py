#!/usr/bin/env python3
"""bin/decision-page: the verdict it draws from the evidence, the pull request and the agent's notes, and what it shows."""
import kit_home  # first: sets HOME
import html.parser
import json
import os
import re
import subprocess
import time

BIN = os.path.join(kit_home.CHECKOUT, "bin")
GOOD = "# Coupons work\n\nIt works.\n\n## Your decisions\nNone\n\n## Not tested\n- None.\n\n## Review\nTwo passes.\n- Fixed: a crash.\n"
GREEN = [{"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}, {"context": "lint", "state": "SUCCESS"}]
VOID = {"meta", "img", "path", "br"}


def git(base, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=os.path.join(base, "repo"),
                          capture_output=True, text=True, check=True).stdout.strip()


def write(base, path, text):
    path = os.path.join(base, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def branch(base, notes=GOOD, checks=GREEN, **pull):
    """A branch with one commit, one passed check, its notes and a pull request whose checks are these."""
    os.makedirs(os.path.join(base, "repo"))
    git(base, "init", "-q", "-b", "main"), git(base, "remote", "add", "origin", "https://example.com/repo.git")
    write(base, "repo/a.py", "1\n")
    git(base, "add", "."), git(base, "commit", "-qm", "one"), git(base, "checkout", "-qb", "coupons")
    write(base, "repo/a.py", "1\n2\n")
    git(base, "commit", "-qam", "two")
    set_time(base, "repo/a.py", time.time() - 60)
    write(base, "gh", '#!/bin/sh\n[ -z "$GH_SAYS" ] || { echo "$GH_SAYS" >&2; exit 1; }\ncat "$(dirname "$0")/pull.json"\n')
    os.chmod(os.path.join(base, "gh"), 0o755)
    write(base, "pull.json", json.dumps({"number": 7, "url": "https://example.com/pull/7", "state": "OPEN", "isDraft": True,
                                         "headRefOid": git(base, "rev-parse", "HEAD"), "statusCheckRollup": checks, **pull}))
    evidence(base, "Coupon refused", "echo", "HTTP 422")
    write(base, "ev/decision.md", notes)


def set_time(base, path, when):
    os.utime(os.path.join(base, path), (when, when))


def run(base, command, *args, **env):
    env = {**os.environ, "EVIDENCE_DIR": os.path.join(base, "ev"), "PATH": f"{base}:{os.environ['PATH']}", **env}
    return subprocess.run([os.path.join(BIN, command), *args], cwd=os.path.join(base, "repo"), env=env, capture_output=True, text=True, timeout=120)


def evidence(base, *args):
    return run(base, "evidence", *args)


def page(base, **env):
    done = run(base, "decision-page", **env)
    assert done.returncode == 0, done.stderr
    with open(done.stdout.strip(), encoding="utf-8") as fh:
        return fh.read()


def verdict(text):
    """(the verdict, its reasons) as the reader sees them."""
    box = re.search(r'<div class="verdict.*?</div>', text, re.S)[0]
    return re.search(r"<strong>(.*?)</strong>", box)[1], [re.sub(r"<.*?>", "", chip) for chip in re.findall(r"<li>(.*?)</li>", box)]


def with_everything_done_it_says_ready(base):
    branch(base)
    text = page(base)
    assert verdict(text) == ("Ready to merge", []), verdict(text)
    for shown in ("<h1>Coupons work</h1>", "draft pull request #7", "HTTP 422", "echo &#x27;HTTP 422&#x27;", "a.py", "+1 −0", "Nothing to decide", "1 fixed"):
        assert shown in text, shown


def a_failure_wins_over_what_the_notes_say(base):
    branch(base, checks=[{"name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}])
    evidence(base, "Suite", "false")
    assert verdict(page(base)) == ("Not ready to merge", ["Blocks 1 check failed", "Blocks CI failed: tests"]), verdict(page(base))
    evidence(base, "Suite", "true")
    write(base, "ev/decision.md", GOOD.replace("It works.", "It works.\n\nNot ready: the migration is missing."))
    assert verdict(page(base))[1] == ["Blocks the migration is missing.", "Blocks CI failed: tests"]


def the_log_has_the_last_word_on_a_check(base):
    branch(base)
    log = os.path.join(base, "ev", "coupon-refused.txt")
    with open(log, encoding="utf-8") as fh:
        text = fh.read()
    for left, said in ((text.replace("# exit 0", "# exit 1"), "exit 1"), (text[:text.index("\n# exit")], "cut short"), ("", "no log"), (None, "no log")):
        write(base, "ev/coupon-refused.txt", left or "")
        if left is None:
            os.remove(log)
        shown = page(base)
        assert verdict(shown) == ("Not ready to merge", ["Blocks 1 check failed"]) and said in shown, said
    write(base, "ev/coupon-refused.txt", text)
    write(base, "api.txt", text.replace("# exit 0", "# exit 7"))
    evidence(base, "--add", "The API", f"{base}/api.txt")
    assert verdict(page(base)) == ("Not ready to merge", ["Blocks 1 check failed"]), "a failed log kept with --add"


def what_is_missing_is_said_and_never_read_as_fine(base):
    branch(base, notes="# Coupons work\n")
    os.remove(os.path.join(base, "ev", "index.md"))
    reasons = ["decisions not recorded", "gaps in the tests not recorded", "no check has a result", "no review recorded"]
    assert verdict(page(base, GH_SAYS="no pull requests found for branch")) == ("Your call", [*reasons, "CI: no pull request"])
    assert verdict(page(base, GH_SAYS="HTTP 401: Bad credentials")) == ("Your call", [*reasons, "CI: unknown"])
    write(base, "ev/decision.md", "# Coupons work\n\n## Your decisions\n\n## Not tested\nNothing was tested.\n\n## Review\n")
    assert verdict(page(base))[1] == ["decisions not recorded", "1 thing not tested", *reasons[2:]]
    assert "Bad credentials" in page(base, GH_SAYS="HTTP 401: Bad credentials")


def decisions_gaps_and_open_findings_are_counted(base):
    notes = GOOD.replace("decisions\nNone", "decisions\n- **Recalculate?** No.\n- **Notify?**\n\n  Costs money.").replace(
        "- None.", "### Automated\n- None\n\n### By hand\nNone of the email clients were tried, a second list too.").replace("- Fixed: a crash.", "- Fixed: a crash.\n- **Open:** slow lists.")
    branch(base, notes=notes)
    text = page(base)
    assert "a second list" in text and verdict(text) == ("Your call", ["2 decisions for you", "1 thing not tested", "1 finding open"]), verdict(text)
    assert text.index("Notify?") < text.index('class="rail"') and text.index("None of the email") < text.index('class="rail"'), "on the first screen"


def an_open_finding_counts_however_it_is_written(base):
    branch(base)
    for review in ("- open — slow", "Text.\n\n- Fixed: a\n\nMore.\n\n- **Still open**: slow", "### Fixed\n- a\n### Open\n- slow", "1. Open: slow",
                   "### Open\n- Dropped connections are never retried.", "### Open\n- Fixed-width table overflows", "### Open\nSlow past 50 items.\n### Fixed\n- a",
                   "- Open (since May): slow", "### Open\n- None\n\n### Fixed\n- **Open** slow"):
        write(base, "ev/decision.md", GOOD.partition("Two passes")[0] + review)
        assert verdict(page(base))[1] == ["1 finding open"], review
    for review in ("### Fixed\n- Open redirect on /login", "### Open\nNone\n### Fixed\n- a", "### Fixed\n- a\n\nNobody looked at:\n- the open tab"):
        write(base, "ev/decision.md", GOOD.partition("Two passes")[0] + review)
        shown = page(base)
        assert verdict(shown) == ("Ready to merge", []) and ">1 fixed<" in shown, review
    write(base, "ev/decision.md", GOOD + "- Not real: the opening\n- Nobody looked at translations\n")
    assert verdict(page(base)) == ("Ready to merge", []) and "Nobody looked" in page(base)


def ci_counts_only_for_the_code_that_is_here(base):
    branch(base, checks=[*GREEN, {"name": "e2e", "status": "IN_PROGRESS", "conclusion": ""}])
    assert verdict(page(base))[1] == ["CI: running"]
    with open(os.path.join(base, "pull.json"), encoding="utf-8") as fh:
        branch_pull = json.load(fh)
    write(base, "pull.json", json.dumps({**branch_pull, "statusCheckRollup": [{**GREEN[0], "conclusion": "CANCELLED"}, *GREEN]}))
    assert verdict(page(base)) == ("Ready to merge", []), "a newer run took the place of the cancelled one"
    assert ">2 checks<" in page(base), "and it isn't counted"
    for other in ({"conclusion": "SKIPPED"}, {"workflowName": "nightly"}):
        write(base, "pull.json", json.dumps({**branch_pull, "statusCheckRollup": [{**GREEN[0], "conclusion": "CANCELLED"}, {**GREEN[0], **other}]}))
        assert verdict(page(base))[1] == ["Blocks CI failed: tests"], other
    write(base, "pull.json", json.dumps({**branch_pull, "statusCheckRollup": []}))
    assert verdict(page(base))[1] == ["CI: no checks"]
    write(base, "pull.json", json.dumps({**branch_pull, "statusCheckRollup": [{**GREEN[0], "conclusion": "CANCELLED"}] * 2}))
    assert verdict(page(base))[1] == ["Blocks CI failed: tests, tests"]
    branch_pull["statusCheckRollup"] = GREEN
    for state in ("MERGED", "CLOSED"):
        write(base, "pull.json", json.dumps({**branch_pull, "state": state}))
        assert verdict(page(base)) == (state.capitalize(), []), state
        write(base, "pull.json", json.dumps({**branch_pull, "state": state, "headRefOid": "0" * 40}))
        assert verdict(page(base))[1] == ["CI: no pull request"], "it belongs to earlier work under the same branch name"
    write(base, "pull.json", json.dumps(branch_pull))
    write(base, "repo/new.md", "not committed")
    assert verdict(page(base))[1] == ["CI: ran on older code"]
    os.remove(os.path.join(base, "repo", "new.md"))
    write(base, "pull.json", json.dumps({**branch_pull, "headRefOid": "0" * 40}))
    assert verdict(page(base))[1] == ["CI: ran on older code"]


def a_check_older_than_the_code_is_said(base):
    branch(base)
    set_time(base, "repo/a.py", time.time() + 5)
    set_time(base, "ev/decision.md", time.time() + 9)
    text = page(base)
    assert verdict(text) == ("Your call", ["1 check older than the code"]) and "ran before <code>a.py</code>" in text, verdict(text)
    evidence(base, "Before the fix: it applies", "true")
    assert verdict(page(base))[1] == ["1 check older than the code"], "the proof of the bug is older than the fix by nature"
    set_time(base, "ev/decision.md", time.time())
    assert "these notes are older than the code" in verdict(page(base))[1]


def screenshots_and_videos_play_inside_the_page(base):
    branch(base, notes=GOOD + "\n## How it looks\n![the form](the-form.png)\n")
    write(base, "shot.png", "png bytes"), write(base, "clip.webm", "webm bytes")
    evidence(base, "The form", "true"), evidence(base, "--add", "The form", f"{base}/shot.png", f"{base}/clip.webm")
    text = page(base)
    assert text.count('src="data:image/png;base64,cG5nIGJ5dGVz"') == 2 and 'src="data:video/webm;base64,' in text
    assert not re.search(r'(src|href)="(?!data:|#|file:///|https://example\.com/)', text), "nothing comes from elsewhere"


def notes_and_logs_cannot_run_anything_in_the_page(base):
    attack = '<script>alert(1)</script> [x](javascript:alert(1)) [y](https://e.com/"onclick="a) `<b>`'
    branch(base, notes=GOOD.replace("It works.", attack).replace("# Coupons work", "# <img src=x>"))
    evidence(base, "<script>name", "echo", "</pre><script>log")
    text = page(base)
    assert "<script" not in text and 'href="javascript' not in text and "<img src=x" not in text and '"onclick=' not in text, text


def markdown_keeps_its_shape(base):
    branch(base, notes=GOOD + "\n## Before and after\n1. one\n   - inner `a*b*c`\n\n   more\n2. two\n\nText *it* **b [l](https://e.com/x)**.\n\n"
           "| A | B |\n|---|:-:|\n| `x \\| y` | 2 |\n\n```a``` starts a line\n\n~~~\n```\n## not a heading\n<i>\n```\n~~~\n\nAfter.\n")
    text = page(base)
    for shown in ('<ol start="1"><li>one\n<ul><li>inner <code>a*b*c</code></li></ul>\n<p>more</p></li><li>two</li></ol>',
                  '<p>Text <em>it</em> <strong>b <a href="https://e.com/x">l</a></strong>.</p>',
                  "<td><code>x | y</code></td><td>2</td>", "<p><code>a</code> starts a line</p>",
                  "```\n## not a heading\n&lt;i&gt;\n```</pre>", "<p>After.</p>"):
        assert shown in text, shown
    stack = []

    class Tags(html.parser.HTMLParser):
        def handle_starttag(self, tag, attrs):
            stack.extend([tag] * (tag not in VOID))

        def handle_endtag(self, tag):
            assert tag in VOID or stack.pop() == tag, (tag, self.getpos())
    Tags().feed(text)
    assert not stack, stack


def notes_it_cannot_use_say_what_to_do(base):
    branch(base, notes="no title")
    done = run(base, "decision-page")
    assert done.returncode == 1 and "# title" in done.stderr and not os.path.exists(os.path.join(base, "ev", "decision.html")), done
    os.remove(os.path.join(base, "ev", "decision.md"))
    done = run(base, "decision-page")
    assert done.returncode == 1 and "decision-page.md" in done.stderr and "Traceback" not in done.stderr, done
    assert run(base, "decision-page", "--help").returncode == 1


def work_outside_a_repository_gets_a_page_too(base):
    os.makedirs(os.path.join(base, "repo"))
    write(base, "ev/decision.md", GOOD.replace("Coupons work", "The report is written"))
    evidence(base, "Numbers add up", "true")
    text = page(base)
    assert verdict(text) == ("Done", []) and "Files changed" not in text, verdict(text)


kit_home.run([with_everything_done_it_says_ready, a_failure_wins_over_what_the_notes_say, the_log_has_the_last_word_on_a_check,
              what_is_missing_is_said_and_never_read_as_fine, decisions_gaps_and_open_findings_are_counted,
              an_open_finding_counts_however_it_is_written,
              ci_counts_only_for_the_code_that_is_here, a_check_older_than_the_code_is_said, screenshots_and_videos_play_inside_the_page,
              notes_and_logs_cannot_run_anything_in_the_page, markdown_keeps_its_shape, notes_it_cannot_use_say_what_to_do,
              work_outside_a_repository_gets_a_page_too], "decision-page")
