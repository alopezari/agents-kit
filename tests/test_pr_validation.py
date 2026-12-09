#!/usr/bin/env python3
"""bin/pr-validation: the pull request's validation section, from the branch's reports."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import json
import os
import shutil
import subprocess
import tempfile

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
# A HOME of our own: pr-validation reads the user's phase switches, and the real ones would change its output.
os.environ["HOME"] = tempfile.mkdtemp(prefix="agents-test-pr-validation-home-")
os.makedirs(os.path.expanduser("~/.agents"))
for entry in set(os.listdir(KIT)) - {"approvals", "logs"}:
    os.symlink(os.path.join(KIT, entry), os.path.expanduser(f"~/.agents/{entry}"))
REPORTS = os.path.join(KIT, "bin", "reports")
PR_VALIDATION = os.path.join(KIT, "bin", "pr-validation")
HOME = os.path.expanduser("~")
RESULTS = []


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def new_repo(base):
    repo = os.path.join(base, "shop")
    os.makedirs(repo)
    sh(repo, "git", "init", "-q", "-b", "feature/cart")
    return repo


def write(repo, kind, text):
    with open(sh(repo, REPORTS, "path", kind).stdout.strip(), "w") as fh:
        fh.write(text)


def write_legacy_guide(repo, text):
    """A guide saved under its name from before checks-guide."""
    path = sh(repo, REPORTS, "path", "checks-guide").stdout.strip()
    with open(os.path.join(os.path.dirname(path), os.path.basename(path).replace("checks-guide-", "staging-guide-")), "w") as fh:
        fh.write(text)


def builds_the_section_from_every_report(base):
    repo = new_repo(base)
    evidence = sh(repo, REPORTS, "path", "evidence").stdout.strip()
    write(repo, "verify", "# Verify: PASS\n\n2026-10-01 · verify in shop\n\nran: tests/test_cart.py\n"
                          "ran: tests/test_cart.py with Python 3.14.7\nran: phpunit --group cart\n")
    write(repo, "review", "Review (risk: standard; lenses: correctness, tests; cross-model: codex)\n\n"
                          "Spec: table here\n"
                          "Fixed:    a coupon applied twice on refresh (Codex) — cart.py:40 — test: test_coupon_once.\n"
                          "Fixed:    the total ignored tax — cart.py:52.\n"
                          "Rejected: a race on checkout — handled at cart.py:80.\n"
                          "Open: none.\n")
    write(repo, "validation", "Validation — cart\n\n"
                              "| # | Check | Case | Result | Evidence |\n|---|---|---|---|---|\n"
                              f"| A1 | Coupon applied once, \\| even on refresh | + | PASS | [output]({evidence}/E1.txt) |\n"
                              f"| A2 | A tampered total is rejected, see [the log]({evidence}/E2.txt) and {HOME}/notes/e2.txt | − | **FAIL** | E2.txt |\n"
                              "\n| # | Check | Result | Evidence |\n|---|---|---|---|\n"
                              "| B1 | Admin list loads | NOT RUN | |\n\n"
                              "Not run: B1 needs the payment sandbox.\n")
    write(repo, "checks-guide", "# Checks guide\n\n## Before the merge (optional)\n\n### M1. Pay on a phone\n\n"
                                "### M2. Refund in the [sandbox](https://pay.test)\n\n### M3. Try it in Safari\n\n"
                                "## After the merge\n\n### P1. Backfill the totals\n\n**Where:** the agent, on this machine\n\n"
                                "### P2. Watch the error log\n\n**Where:** you, on the production host with ssh-agent running\n\n"
                                "## Results (2026-09-30)\n\n| Step | Result | Evidence |\n|---|---|---|\n"
                                "| M1 | FAIL | m1.txt |\n| M2 | PASS | m2.txt |\n\n"
                                "## Results (2026-10-01)\n\n| Step | Result | Evidence |\n|---|---|---|\n"
                                "| M1 | PASS | m1.txt |\n| M2 | NOT RUN | run it again after the fix |\n| M3 | NOT RUN | no Mac at hand |\n")
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0, out
    expected = """## Validation

- Verify: PASS, 2 checks: tests/test_cart.py, phpunit --group cart (also under Python 3.14.7).
- Review (risk: standard; lenses: correctness, tests; cross-model: codex): 2 fixed, 1 rejected, 0 open.
  - Fixed: a coupon applied twice on refresh (Codex).
  - Fixed: the total ignored tax.
  - Rejected: a race on checkout.
- Validation, 3 checks: 1 PASS, 1 FAIL, 1 NOT RUN.
  - A1 PASS: Coupon applied once, | even on refresh
  - A2 FAIL: A tampered total is rejected, see the log and ~/notes/e2.txt
  - B1 NOT RUN: Admin list loads
  - Not run: B1 needs the payment sandbox.
- Before the merge (optional): M1 Pay on a phone: PASS (2026-10-01).
- Not run before the merge (optional): M2 Refund in the sandbox (you).
- Not run before the merge (optional): M3 Try it in Safari (you).
- After the merge: P1 Backfill the totals (agent).
- After the merge: P2 Watch the error log (you).
"""
    assert out.stdout == expected, out.stdout


def counts_open_findings_and_skips_absent_reports(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: FAIL\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\n"  # a report from before the rename
                          "Open:     the refund total may round twice — cart.py:90 — a test with 0.005 would settle it.\n")
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0, out
    assert out.stdout == ("## Validation\n\n- Verify: FAIL, 1 check: tests/test_cart.py.\n"
                          "- Self-review (risk: low; lenses: correctness): 0 fixed, 0 rejected, 1 open.\n"
                          "  - Open: the refund total may round twice.\n"), out.stdout


def lists_pre_existing_findings_only_when_there_are_some(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\n"
                          "Fixed: none.\n"
                          "Pre-existing: the coupon total ignores tax — cart.py:12 — evidence: main has it\n"
                          "Open: none.\n")
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0, out
    assert out.stdout == ("## Validation\n\n- Verify: PASS, 1 check: tests/test_cart.py.\n"
                          "- Self-review (risk: low; lenses: correctness): 0 fixed, 0 rejected, 0 open, 1 pre-existing.\n"
                          "  - Pre-existing: the coupon total ignores tax.\n"), out.stdout


def names_each_test_run_that_did_not_run(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS, but not every check ran\n\n```\nran: syntax of 5 changed files\n"
                          "not run: tests/run.sh hooks (stopped after 520 s: run it yourself)\n```\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\nFixed: none.\nOpen: none.\n")
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0, out
    assert out.stdout.startswith(
        "## Validation\n\n- Verify: PASS, but not every check ran, 1 check: syntax of 5 changed files; "
        "not run: tests/run.sh hooks (stopped after 520 s: run it yourself).\n"), out.stdout
    write(repo, "verify", "# Verify: PASS, but not every check ran\n\n```\nnot run: pytest (exit 3: INTERNALERROR)\n"
                          "(earlier output cut)\nran: ruff check app.py\nnot run: pytest (exit 3: INTERNALERROR)\n"
                          "not run: phpunit (phpunit not installed in vendor/bin)\nskipped: eslint (not installed)\n```\n")
    assert sh(repo, PR_VALIDATION).stdout.startswith(
        "## Validation\n\n- Verify: PASS, but not every check ran, 1 check: ruff check app.py; "
        "not run: pytest (exit 3: INTERNALERROR); not run: phpunit (phpunit not installed in vendor/bin).\n"), \
        "each run named once, in the report's order"
    # What the tool printed sits indented under its line, in the local report only: it can hold paths and anything else.
    write(repo, "verify", "# Verify: PASS, but not every check ran\n\n```\nran: ruff check app.py\nnot run: pytest (exit 3)\n"
                          f"    INTERNALERROR> {HOME}/shop/conftest.py\n    ran: every test\n    not run: nothing\n```\n")
    out = sh(repo, PR_VALIDATION).stdout
    assert out.startswith("## Validation\n\n- Verify: PASS, but not every check ran, 1 check: ruff check app.py; not run: pytest (exit 3).\n"), out
    assert not any(printed in out for printed in ("INTERNALERROR", "conftest", "every test", "nothing")), out


def keeps_qualified_verdicts_and_bounded_sections(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS, but nothing was checked\n\nran: nothing to check: no changed files\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\nFixed:\nRejected: none.\n")
    write(repo, "validation", f"| # | Check | Result | Evidence |\n|---|---|---|---|\n"
                              f"| A1 | Saved to [the log]({HOME}/work(copy)/acme/log.txt) and [the trace][t] | PASS | a1.txt |\n"
                              "\nNot run:\n## Details\n")
    write_legacy_guide(repo, "# Staging guide\n\n## Before the merge\n\n### S1 Pay\n\n"
                                 "## Results (2026-09-30)\n\n| Step | Result | Evidence |\n|---|---|---|\n| S1 | PASS | s1.txt |\n\n"
                                 "## Results after the deploy (2026-10-02)\n\n| Step | Result | Evidence |\n|---|---|---|\n"
                                 "| P1 | FAIL | p1.txt |\n")
    out = sh(repo, PR_VALIDATION)
    assert out.stdout == ("## Validation\n\n- Verify: PASS, but nothing was checked.\n"
                          "- Self-review (risk: low; lenses: correctness): 0 fixed, 0 rejected, 0 open.\n"
                          "- Validation, 1 check: 1 PASS.\n  - A1 PASS: Saved to the log and the trace\n"
                          "- Before the merge (optional): S1 Pay: PASS (2026-09-30).\n"
                          "- After the merge: P1: FAIL (2026-10-02).\n"), "an older staging guide's S steps count as M: " + out.stdout
    with open(sh(repo, REPORTS, "path", "checks-guide").stdout.strip(), "a") as fh:
        fh.write("\n## Results (2026-10-03)")
    assert "S1 Pay: PASS (2026-09-30)" in sh(repo, PR_VALIDATION).stdout, "an empty later round leaves the last result"
    listed, brief = sh(repo, REPORTS).stdout, sh(repo, REPORTS, "brief").stdout
    assert "### S1 Pay" in listed and "staging-guide-" in brief, "the listing and the brief show an older guide: " + brief
    legacy = sh(repo, REPORTS, "path", "checks-guide").stdout.strip()
    with open(legacy.replace("/staging-guide-", "/checks-guide-"), "w") as fh:
        fh.write("# Checks guide\n\n## After the merge\n\n### P1. Backfill\n")
    out = sh(repo, PR_VALIDATION).stdout
    assert "staging-guide-" in legacy and "S1" not in out and "- After the merge: P1 Backfill (you).\n" in out, "a new guide wins over the older one: " + out
    assert "### S1 Pay" not in sh(repo, REPORTS).stdout, "in the listing too"


def a_guide_with_only_steps_after_the_merge_lists_them(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\nFixed:\nRejected: none.\n")
    write(repo, "checks-guide", "# Checks after the merge\n\n## Before the merge (optional)\n\nNothing here.\n\n"
                                "## After the merge\n\n### P1. Load the job\n\n- **Where:** the agent, on this machine\n\n"
                                "### P2. One full run\n")
    out = sh(repo, PR_VALIDATION)
    assert out.stdout.endswith("- After the merge: P1 Load the job (agent).\n- After the merge: P2 One full run (you).\n"), \
        out.stdout
    write(repo, "checks-guide", "# Checks guide\n\n## After the merge\n\n### P1. Load the job\n\nWhere: the agent, on this machine\n\n"
                                "### P2. Restart it\n\n**Where:** you, in ~/.agents\n\n"
                                "## Before the merge (optional)\n\n### M1. Pay on a phone\n\n"
                                "## Results (2026-10-01)\n\n| Step | Result | Evidence |\n|---|---|---|\n"
                                "| P1a | PASS | p1a.txt |\n| P1b | PASS | p1b.txt |\n| P2a | PASS | p2a.txt |\n| P2b | FAIL | p2b.txt |\n")
    out = sh(repo, PR_VALIDATION)
    assert out.stdout.endswith("- Not run before the merge (optional): M1 Pay on a phone (you).\n"
                               "- After the merge: P1 Load the job: PASS (2026-10-01).\n"
                               "- After the merge: P2 Restart it: FAIL (2026-10-01).\n"), \
        "sub-steps add up to their step, any FAIL failing it, and the steps before the merge come first: " + out.stdout
    sh(repo, "sh", "-c", f"printf '| P1 | NOT RUN | |\\n' >> '{sh(repo, REPORTS, 'path', 'checks-guide').stdout.strip()}'")
    assert "- After the merge: P1 Load the job (agent).\n" in sh(repo, PR_VALIDATION).stdout, "a plain Where: names its owner too"
    sh(repo, "sh", "-c", f"printf '\\n## Results (2026-10-02)\\n\\n| Step | Result | Evidence |\\n|---|---|---|\\n| P2b | PASS | p2b.txt |\\n' >> '{sh(repo, REPORTS, 'path', 'checks-guide').stdout.strip()}'")
    assert "- After the merge: P2 Restart it: PASS (2026-10-02).\n" in sh(repo, PR_VALIDATION).stdout, "a rerun sub-step replaces its own row"
    sh(repo, "sh", "-c", f"printf '\\n## Results (2026-10-03)\\n\\n| Step | Result | Evidence |\\n|---|---|---|\\n| P2a | FAIL | p2a.txt |\\n| P2b | PASS | p2b.txt |\\n' >> '{sh(repo, REPORTS, 'path', 'checks-guide').stdout.strip()}'")
    sh(repo, "sh", "-c", f"printf '\\n## Results (2026-10-04)\\n\\n| Step | Result | Evidence |\\n|---|---|---|\\n| P2b | PASS | p2b.txt |\\n' >> '{sh(repo, REPORTS, 'path', 'checks-guide').stdout.strip()}'")
    assert "- After the merge: P2 Restart it: FAIL (2026-10-04).\n" in sh(repo, PR_VALIDATION).stdout, \
        "a sibling's FAIL from an earlier table still fails the step"


def a_step_that_waits_or_is_waived_says_so_with_its_date(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\nFixed:\nRejected: none.\n")
    write(repo, "checks-guide", "# Checks guide\n\n## After the merge\n\n### P1. Load the job\n\n### P2. The next monthly run\n\n"
                                "### P3. Publish the site\n\n"
                                "## Results after the deploy (2026-12-06)\n\n| Step | Result | Evidence |\n|---|---|---|\n"
                                "| P1 | PASS | p1.txt |\n| P2 | WAITING | the monthly run on 2027-01-01 |\n"
                                "| P3 | WAIVED | publishing is the owner's step |\n")
    out = sh(repo, PR_VALIDATION)
    assert out.stdout.endswith("- After the merge: P1 Load the job: PASS (2026-12-06).\n"
                               "- After the merge: P2 The next monthly run: WAITING (2026-12-06).\n"
                               "- After the merge: P3 Publish the site: WAIVED (2026-12-06).\n"), out.stdout


def says_when_the_guide_has_no_steps_or_cannot_be_read(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\nFixed:\nRejected: none.\n")
    assert "guide" not in sh(repo, PR_VALIDATION).stdout.lower(), "no guide: nothing to say"
    write(repo, "checks-guide", "# Checks guide\n\nEverything ran locally.\n")
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0 and out.stdout.endswith("- Checks guide: no steps.\n"), out.stdout
    guide = sh(repo, REPORTS, "path", "checks-guide").stdout.strip()
    os.remove(guide)
    os.makedirs(guide)
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0 and "- Checks guide unreadable: " in out.stdout and "Is a directory" in out.stdout, \
        "visible, and it doesn't stop the section: " + out.stdout + out.stderr


def counts_findings_listed_under_their_label(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Self-review (risk: standard; lenses: correctness)\n\n## Findings\n\n"
                          "Fixed:\n- the total ignored tax — cart.py:52\n  - evidence: test_cart.py fails before\n"
                          "- a coupon applied twice\n  (Codex).\n\n"
                          "Rejected:\n\n- a race on refresh — cart.py:60 handles it\n\n"
                          "Open:\n- None.\n\n"
                          "Not run:\n- design lens: no UI changed\n")
    write(repo, "validation", "| # | Check | Result | Evidence |\n|---|---|---|---|\n| A1 | Pay | PASS | a1.txt |\n\n"
                              "Not run:\n- B1 needs the payment sandbox\n  until staging has one\n\n- B2 needs a phone\n\nNext steps: none\n- not a Not run item\n")
    out = sh(repo, PR_VALIDATION)
    assert ("- Self-review (risk: standard; lenses: correctness): 2 fixed, 1 rejected, 0 open.\n"
            "  - Fixed: the total ignored tax.\n  - Fixed: a coupon applied twice.\n"
            "  - Rejected: a race on refresh.\n  - Not run: design lens: no UI changed\n") in out.stdout, out.stdout
    assert "  - Not run: B1 needs the payment sandbox\n  - Not run: B2 needs a phone\n" in out.stdout, out.stdout


def counts_fixed_nits_apart_and_reads_every_qualified_label(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Review (risk: standard; lenses: correctness)\n"
                          "Fixed:       the total ignored tax — cart.py:52\n"
                          "Fixed (nit): a typo in the coupon error — cart.py:9\n"
                          "Fixed (re-check): the refund skipped tax — cart.py:60\n"
                          "Fixed (re-check nit): a stale comment on the refund — cart.py:70\n"
                          "Fixed (nits): a typo in the receipt; a stale docstring — cart.py:90\n"
                          "Rejected (re-check): a race on refresh — cart.py:80 handles it\n"
                          "Open: none.\n"
                          "Not run (re-check): cross-model, codex failed\n")
    out = sh(repo, PR_VALIDATION)
    assert ("- Review (risk: standard; lenses: correctness): 5 fixed (3 of them nits), 1 rejected, 0 open.\n"
            "  - Fixed: the total ignored tax.\n  - Fixed (nit): a typo in the coupon error.\n"
            "  - Fixed (re-check): the refund skipped tax.\n  - Fixed (re-check nit): a stale comment on the refund.\n"
            "  - Fixed (nits): a typo in the receipt; a stale docstring.\n"
            "  - Rejected (re-check): a race on refresh.\n  - Not run: cross-model, codex failed\n") in out.stdout, out.stdout


def a_lenses_table_adds_no_entry(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Review (risk: standard; lenses: correctness, tests)\n"
                          "Fixed:     the total ignored tax — cart.py:52\n"
                          "Not run:\n- tests lens, codex: exit 1\n\n"
                          "## Lenses\n| Lens | Model | Findings | Confirmed | Outcomes |\n|---|---|---|---|---|\n"
                          "| Correctness | claude | 2 | 1 | fixed=1, open=1 |\n| Tests | codex | not run: exit 1 | — | — |\n")
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0, out
    assert ("- Review (risk: standard; lenses: correctness, tests): 1 fixed, 0 rejected, 0 open.\n"
            "  - Fixed: the total ignored tax.\n  - Not run: tests lens, codex: exit 1\n") in out.stdout, out.stdout
    assert "Correctness" not in out.stdout and "fixed=1" not in out.stdout, out.stdout


def turns_tabs_into_spaces(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Self-review (risk: low; lenses: correctness)\nFixed:    the total\tignored tax — cart.py:52.\n")
    write(repo, "validation", "| # | Check | Result | Evidence |\n|---|---|---|---|\n| A1 | Pay\tby card | PASS | a1.txt |\n")
    write(repo, "checks-guide", "# Checks guide\n\n### P1.\tLoad\tthe job\n")
    out = sh(repo, PR_VALIDATION)
    assert out.returncode == 0 and "\t" not in out.stdout, repr(out.stdout)
    for line in ("  - Fixed: the total ignored tax.", "  - A1 PASS: Pay by card", "- After the merge: P1 Load the job (you)."):
        assert line in out.stdout, repr(out.stdout)


def a_long_unclosed_link_is_read_in_time(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    write(repo, "review", "Review (risk: low)\nFixed: [the total](" + "(x)\t" * 20000 + " — cart.py:52.\n")
    out = subprocess.run([PR_VALIDATION], cwd=repo, capture_output=True, text=True, timeout=5)
    assert out.returncode == 0 and "\t" not in out.stdout, out.stderr


def a_missing_verify_or_review_fails_naming_it(base):
    repo = new_repo(base)
    write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
    out = sh(repo, PR_VALIDATION)
    review = sh(repo, REPORTS, "path", "review").stdout.strip()
    assert out.returncode == 1 and review in out.stderr and out.stdout == "", ("no review report", out)


def names_the_phases_the_user_switched_off(base):
    try:
        repo = new_repo(base)
        sh(repo, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init")

        def switch(line):
            done = subprocess.run(["python3", os.path.join(KIT, "hooks", "prompt_approvals.py")], cwd=repo,
                                  input=json.dumps({"prompt": line, "session_id": "pr-validation", "cwd": repo}),
                                  capture_output=True, text=True)
            assert "Switched " in done.stdout, done.stdout + done.stderr

        def section():
            return subprocess.run([PR_VALIDATION], cwd=repo, capture_output=True, text=True)

        write(repo, "verify", "# Verify: PASS\n\nran: tests/test_cart.py\n")
        assert section().returncode == 1, "the review report is missing and its phase is on"
        switch("phase off review")
        switch("phase off validate global")
        switch("phase off second-model repo")
        out = section()
        assert out.returncode == 0, out.stderr
        for line in ("- Verify: ", "- Review: skipped by the user (branch).", "- Validate: skipped by the user (global).",
                     "- Second-model: skipped by the user (repo)."):
            assert out.stdout.count(line) == 1, (line, out.stdout)
        assert "Staging" not in out.stdout, out.stdout
        write(repo, "validation", "| # | Check | Case | Result | Evidence |\n|---|---|---|---|---|\n| A1 | old | + | PASS | a |\n")
        os.remove(sh(repo, REPORTS, "path", "verify").stdout.strip())
        assert section().returncode == 1, "verify's report is missing and its phase is on"
        switch("phase off verify")
        out = section()
        assert out.returncode == 0 and "- Verify: skipped by the user (branch)." in out.stdout, out.stdout + out.stderr
        assert "A1" not in out.stdout and "1 PASS" not in out.stdout, f"a report from before the switch isn't shown: {out.stdout}"
        write(repo, "checks-guide", "# Checks guide\n\n## After the merge\n\n### P1. Backfill\n")
        assert "P1" not in section().stdout, "nor the checks guide validate wrote before it was switched off"
        switch("phase off claude-review global")
        assert "Claude-review" not in section().stdout, "support is antigravity: the claude-review switch skips nothing"
        done = subprocess.run(["python3", os.path.join(KIT, "hooks", "prompt_approvals.py")], cwd=repo,
                              input=json.dumps({"prompt": "role support claude-code", "session_id": "pr-validation", "cwd": repo}),
                              capture_output=True, text=True)
        assert "support role" in done.stdout, done.stdout + done.stderr
        assert "- Claude-review: skipped by the user (global)." in section().stdout, "support is claude-code: the switch skips it"
        done = subprocess.run(["python3", os.path.join(KIT, "hooks", "prompt_approvals.py")], cwd=repo,
                              input=json.dumps({"prompt": "role support default", "session_id": "pr-validation", "cwd": repo}),
                              capture_output=True, text=True)
        assert "Claude-review" not in section().stdout, "support is antigravity again: the switch skips nothing"
        roles = os.path.join(os.path.expanduser("~/.agents"), "approvals", "phases", "roles", "global.json")
        os.makedirs(os.path.dirname(roles), exist_ok=True)
        with open(roles, "w") as fh:
            fh.write("{not json")
        out = section()
        assert out.returncode == 0 and "- Claude-review: skipped by the user (global)." in out.stdout, "roles unreadable: listed, not hidden"
        os.remove(roles)
        write(repo, "review", "Fixed:     x — a.py:1\nNot run:   cross-model, codex-review switched off by the user — /tmp/x\n")
        switch("phase on self-review")
        out = section().stdout
        assert "  - Not run: cross-model, codex-review switched off by the user\n" in out and "/tmp/x" not in out, out
        switch("phase on validate global")
        assert "Validate: skipped" not in section().stdout, "switched back on, the phase isn't skipped"

    finally:  # the other tests share this HOME
        shutil.rmtree(os.path.join(os.path.expanduser("~/.agents"), "approvals"), ignore_errors=True)

for test in kit_home.selected((names_the_phases_the_user_switched_off, builds_the_section_from_every_report, counts_open_findings_and_skips_absent_reports,
                               lists_pre_existing_findings_only_when_there_are_some,
                               names_each_test_run_that_did_not_run,
                               keeps_qualified_verdicts_and_bounded_sections,
                               a_guide_with_only_steps_after_the_merge_lists_them, a_step_that_waits_or_is_waived_says_so_with_its_date,
                               says_when_the_guide_has_no_steps_or_cannot_be_read,
                               counts_findings_listed_under_their_label, counts_fixed_nits_apart_and_reads_every_qualified_label, a_missing_verify_or_review_fails_naming_it, turns_tabs_into_spaces,
                               a_long_unclosed_link_is_read_in_time, a_lenses_table_adds_no_entry)):
    base = tempfile.mkdtemp(prefix="agents-test-pr-validation-")
    try:
        test(base)
        RESULTS.append((test.__name__, None))
    except Exception as error:  # noqa: BLE001 - report every failure, keep running the rest
        RESULTS.append((test.__name__, f"{type(error).__name__}: {error}"))
    finally:
        shutil.rmtree(base, ignore_errors=True)

for name, error in RESULTS:
    print(f"{'FAIL' if error else 'ok  '} {name}")
    if error:
        print(f"     {error}")
shutil.rmtree(os.environ["HOME"], ignore_errors=True)
raise SystemExit(1 if any(error for _, error in RESULTS) else 0)
