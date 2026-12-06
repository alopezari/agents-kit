#!/usr/bin/env python3
"""review-mining/cut-effect.py: PRs reviewed before a registered skill cut against those reviewed after it, and the
monthly job's lines that run it."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
SCRIPT = os.path.join(KIT, "review-mining", "cut-effect.py")
MERGED = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
GENERATED = MERGED + timedelta(days=30)
CUT = "change/cut kit-review,kit-validate\n"
RESULTS = []


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def pr(number, branch, merged, follow_ups=(), escapes=(), phases=None, repo="o/shop"):
    return {"host": "github.com", "repo": repo, "number": number, "url": f"https://github.com/{repo}/pull/{number}",
            "branch": branch, "merged": iso(merged), "follow_ups": follow_ups if isinstance(follow_ups, str) else list(follow_ups),
            "escapes": [{"source": "review", "category": "C.bug", "verdict": verdict, "lens": "correctness",
                         "lens_ran": True, "pr": number if on is None else on, "ts": "2026-10-01T10:00:00+0000"}
                        for verdict, on in escapes],
            "sessions": None if phases is None else {"phases": phases}}


def lens(branch, t, name="correctness", confirmed=0, repo="shop"):
    return {"ts": t.strftime("%Y-%m-%dT%H:%M:%S+0000"), "kind": "lens", "name": name, "findings": confirmed,
            "confirmed": confirmed, "repo": repo, "branch": branch}


def cut_pr():
    return pr(1, "change/cut", MERGED, repo="o/kit")


def write(base, prs, lines, cuts=CUT, earlier=(), generated=GENERATED, errors=()):
    paths = [os.path.join(base, name) for name in ("outcomes.json", "quality.jsonl", "cuts.txt")]
    json.dump({"generated": generated.isoformat(timespec="seconds"), "errors": list(errors), "prs": prs,
               "earlier_prs": list(earlier)}, open(paths[0], "w"))
    open(paths[1], "w").write("".join(json.dumps(line) + "\n" for line in lines))
    open(paths[2], "w").write(cuts)
    return paths


def run(*paths):
    return subprocess.run(["python3", SCRIPT, *paths], capture_output=True, text=True)


def verdicts(out):
    return re.findall(r"^\s*verdict: (.*)$", out.stdout, re.M)


def metric(out, label):
    found = [line.strip() for line in out.stdout.splitlines() if line.strip().startswith(label + ":")]
    assert len(found) == 1, (label, out.stdout)
    return found[0]


def cohorts_follow_lens_time_not_merge_date(base):
    after, before = MERGED + timedelta(days=5), MERGED - timedelta(days=10)
    prs = [cut_pr(),
           pr(10, "feature/a", after + timedelta(days=1)),
           pr(11, "feature/b", MERGED + timedelta(days=2)),  # merged after the cut, reviewed before it
           pr(12, "feature/c", after + timedelta(days=1)),
           pr(13, "feature/d", after),
           pr(14, "feature/e", after + timedelta(days=1)),
           pr(15, "feature/f", MERGED - timedelta(days=39)),
           pr(16, "feature/g", MERGED - timedelta(days=5)),
           pr(17, "feature/i", after + timedelta(days=1), repo="o/kit-on-github"),
           pr(18, "feature/g", after + timedelta(days=2))]  # reuses feature/g's name: only its own lines count
    lines = [lens("feature/a", after), lens("feature/a", before, repo="other-repo"),
             lens("feature/a", before, name="spec"),  # kit-spec's reading, not kit-review's
             lens("feature/b", before),
             lens("feature/c", before), lens("feature/c", after),
             lens("session-e", after), {"kind": "rename", "repo": "shop", "name": "session-e", "to": "feature/e", "ts": iso(after)},
             lens("feature/f", MERGED - timedelta(days=40)),
             lens("feature/g", before), lens("feature/g", after),  # logged after its merge: the later PR's
             {"kind": "pr", "name": 17, "host": "github.com", "remote": "o/kit-on-github", "repo": "kit-local", "ts": iso(after)},
             lens("feature/i", after, repo="kit-local")]
    out = run(*write(base, prs, lines))
    assert out.returncode == 0, out
    assert metric(out, "cohorts") == ("cohorts: after 4, before 2, transition 1 (lens lines on both sides), unobserved 2 "
                                      "(no lens lines), older 1 (lens lines before the window), later 0 (lens lines after "
                                      "the window)"), out.stdout
    assert "the 30 days before it" in out.stdout and "the 30 days after it" in out.stdout, out.stdout
    assert "install lag after the merge is not seen" in out.stdout, out.stdout


def cohort_edges_and_the_window_cap(base):
    """W is the time since the cut's merge, at most 45 days: a line exactly at an edge is inside, a second past it is not."""
    second = timedelta(seconds=1)
    for days, inside in ((30, 30), (100, 45)):
        edge = timedelta(days=inside)
        cases = [("at-merge", MERGED, "before"), ("before-edge", MERGED - edge, "before"),
                 ("past-before-edge", MERGED - edge - second, "older"), ("just-after", MERGED + second, "after"),
                 ("after-edge", MERGED + edge, "after")]
        if days > inside:
            cases.append(("past-after-edge", MERGED + edge + second, "later"))
        prs = [cut_pr()] + [pr(10 + i, name, t) for i, (name, t, _) in enumerate(cases)]
        out = run(*write(base, prs, [lens(name, t) for name, t, _ in cases], generated=MERGED + timedelta(days=days)))
        assert out.returncode == 0, out
        sides = [side for _, _, side in cases]
        assert metric(out, "cohorts") == (
            f"cohorts: after {sides.count('after')}, before {sides.count('before')}, transition 0 (lens lines on both "
            f"sides), unobserved 1 (no lens lines), older {sides.count('older')} (lens lines before the window), later "
            f"{sides.count('later')} (lens lines after the window)"), (days, out.stdout)
        assert f"the {inside} days before it" in out.stdout, (days, out.stdout)
        status = metric(out, "status")
        assert status.startswith("status: final") if days >= 59 else status.startswith("status: open until 2026-12-30"), \
            (days, status)


def final_waits_for_the_cohorts_follow_ups(base):
    """Follow-ups settle 14 days after each PR's own merge, so a PR reviewed late in the window can still be pending."""
    before, after = side("before", 10, 100), side("after", 10, 500, pending=2)
    out = run(*write(base, [cut_pr(), *before[0], *after[0]], before[1] + after[1], generated=MERGED + timedelta(days=60)))
    assert out.returncode == 0, out
    assert metric(out, "status") == "status: open: 2 PRs in its cohorts have follow-ups that have not settled", out.stdout


def a_renamed_branch_starts_after_the_previous_merge_of_any_of_its_names(base):
    prs = [cut_pr(), pr(20, "feature/x", MERGED + timedelta(days=3)), pr(21, "feature/y", MERGED + timedelta(days=10))]
    lines = [lens("feature/x", MERGED + timedelta(days=1), confirmed=1), lens("feature/x", MERGED + timedelta(days=5)),
             {"kind": "rename", "repo": "shop", "name": "feature/x", "to": "feature/y", "ts": iso(MERGED + timedelta(days=5))}]
    out = run(*write(base, prs, lines))
    assert out.returncode == 0, out
    assert "confirmed findings per PR, all lenses: before 0/0 = n/a; after 1/2 = 0.50;" in out.stdout, \
        f"PR 21 reuses feature/x after PR 20's merge, so PR 20's finding is PR 20's alone: {out.stdout}"


def each_metric_with_its_coverage(base):
    before, after = MERGED - timedelta(days=10), MERGED + timedelta(days=5)
    prs = [cut_pr(),
           pr(10, "b1", before, escapes=[("confirmed", None), ("rejected", None), ("confirmed", 99)],
              phases={"self-review": {"out": 1000, "minutes": 10.5}, "validate": {"out": 400, "minutes": 4.0}, "build": {"out": 9000, "minutes": 50}}),
           pr(11, "b2", before, follow_ups=[{"kind": "fix"}, {"kind": "revert"}]),
           pr(12, "b3", before, follow_ups="pending", escapes=[("confirmed", None)],
              phases={"self-review": {"out": 500, "minutes": 3.0}}),
           pr(20, "a1", after + timedelta(days=1), follow_ups="unknown", phases={}),
           pr(21, "a2", after + timedelta(days=1), follow_ups=[{"kind": "fix"}], escapes=[("confirmed", None)] * 2,
              phases={"validate": {"out": 300, "minutes": 6.0}}),
           pr(22, "none", after),
           pr(23, "a3", after + timedelta(days=1), phases={"validate": {"out": 0, "minutes": 0}})]  # phases, no output
    lines = [lens("b1", before, confirmed=2), lens("b1", before, name="tests", confirmed=1), lens("b2", before),
             lens("b3", before, confirmed=1), lens("a1", after, name="tests", confirmed=3),
             lens("a2", after), lens("a2", before, name="spec", confirmed=5), lens("a3", after)]
    out = run(*write(base, prs, lines))
    assert out.returncode == 0, out
    expected = [
        "confirmed escapes per PR: before 1/2 = 0.50, not observed 1; after 2/2 = 1.00, not observed 1",
        "fix or revert candidates per PR (unjudged): before 2/2 = 1.00, not observed 1; after 1/2 = 0.50, not observed 1",
        "self-review output tokens per PR: before 1500/2 = 750.00, not observed 1; after 0/1 = 0.00, not observed 2",
        "self-review active minutes per PR: before 13.5/2 = 6.75, not observed 1; after 0/1 = 0.00, not observed 2",
        "validate output tokens per PR: before 400/2 = 200.00, not observed 1; after 300/1 = 300.00, not observed 2",
        "validate active minutes per PR: before 4/2 = 2.00, not observed 1; after 6/1 = 6.00, not observed 2",
        "confirmed findings per PR, all lenses: before 4/3 = 1.33; after 3/3 = 1.00; not observed: 2 PRs with no lens lines, in neither cohort",
        "confirmed findings per PR, correctness: before 3/3 = 1.00; after 0/3 = 0.00",
        "confirmed findings per PR, tests: before 1/3 = 0.33; after 3/3 = 1.00",
    ]
    for line in expected:
        assert metric(out, line.split(":")[0]) == line, (line, out.stdout)
    assert "spec" not in re.findall(r"confirmed findings per PR, (\S+):", out.stdout), "kit-spec's lens is not kit-review's"


def side(name, count, first, escapes=0, pending=0, candidates=0, minutes=(6.0, 4.0), confirmed=1, unphased=0):
    """`count` settled PRs on one side of the cut (plus `pending` ones), one escape each on the first `escapes`, and no
    phases on the last `unphased`."""
    reviewed = MERGED + timedelta(days=5) if name == "after" else MERGED - timedelta(days=10)
    prs, lines = [], []
    for i in range(count + pending):
        number, branch = first + i, f"{name}-{first + i}"
        prs.append(pr(number, branch, reviewed + timedelta(hours=1), follow_ups="pending" if i >= count else
                      [{"kind": "fix"}] * (i < candidates), escapes=[("confirmed", None)] * (i < escapes),
                      phases=None if i >= count + pending - unphased else
                      {"self-review": {"out": 100, "minutes": minutes[0]}, "validate": {"out": 50, "minutes": minutes[1]}}))
        lines.append(lens(branch, reviewed, confirmed=confirmed))
    return prs, lines


def verdict_of(base, before, after):
    out = run(*write(base, [cut_pr(), *before[0], *after[0]], before[1] + after[1]))
    assert out.returncode == 0, out
    [found] = verdicts(out)
    return found


def too_early_under_ten_prs_a_side(base):
    assert verdict_of(base, side("before", 10, 100), side("after", 9, 500, pending=3)) == \
        "too early (after: 9 PRs with settled follow-ups, before: 10 PRs, 10 settled; each side needs 10)", \
        "9 after-cohort PRs with settled follow-ups: pending ones don't count"
    assert verdict_of(base, side("before", 9, 100), side("after", 10, 500)) == \
        "too early (after: 10 PRs with settled follow-ups, before: 9 PRs, 9 settled; each side needs 10)"
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500)) == \
        ("no regression (confirmed escapes per PR: after 0/10 = 0.00, before 0/10 = 0.00, 0 after against 0.0 expected "
         "from the before rate)")


def regression_needs_the_ratio_and_two_escapes_over_the_expected(base):
    found = verdict_of(base, side("before", 100, 100, escapes=10), side("after", 10, 500, escapes=3))
    assert found == ("regression: propose reverting kit-review,kit-validate (confirmed escapes per PR: after 3/10 = 0.30, "
                     "before 10/100 = 0.10, 3 after against 1.0 expected from the before rate)"), found
    found = verdict_of(base, side("before", 10, 100, escapes=1), side("after", 10, 500, escapes=2))
    assert found == ("no regression (confirmed escapes per PR: after 2/10 = 0.20, before 1/10 = 0.10, 2 after against 1.0 "
                     "expected from the before rate)"), f"2 is twice the rate but only 1 over the expected 1: {found}"
    found = verdict_of(base, side("before", 10, 100, escapes=5), side("after", 10, 500, escapes=7))
    assert found == ("no regression (confirmed escapes per PR: after 7/10 = 0.70, before 5/10 = 0.50, 7 after against 5.0 "
                     "expected from the before rate)"), f"2 over the expected but a ratio of 1.4: {found}"
    found = verdict_of(base, side("before", 100, 100, escapes=10), side("after", 40, 500, escapes=6))
    assert found.startswith("regression: "), f"exactly 1.5 times the rate and 2 over the expected 4: {found}"
    found = verdict_of(base, side("before", 100, 100, escapes=10), side("after", 40, 500, escapes=5))
    assert found.startswith("no regression"), f"1.25 times the rate: {found}"


def a_zero_baseline_needs_two_escapes_after(base):
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500, escapes=1)).startswith("no regression")
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500, escapes=2)) == \
        ("regression: propose reverting kit-review,kit-validate (confirmed escapes per PR: after 2/10 = 0.20, before "
         "0/10 = 0.00, 2 after against 0.0 expected from the before rate)")


def reconsider_on_minutes_up_over_a_quarter_or_findings_halved(base):
    found = verdict_of(base, side("before", 10, 100), side("after", 10, 500, minutes=(6.0, 6.6)))
    assert found == ("reconsider (self-review plus validate active minutes per PR: after 126/10 = 12.60, before 100/10 = "
                     "10.00, up 26%; confirmed escapes per PR: after 0/10 = 0.00, before 0/10 = 0.00, 0 after against 0.0 "
                     "expected from the before rate)"), f"10 minutes to 12.6 is up 26%: {found}"
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500, minutes=(6.0, 6.5))).startswith("no regression"), \
        "up exactly 25% is not more than 25%"
    assert verdict_of(base, side("before", 10, 100), side("after", 11, 500, minutes=(6.0, 6.6), unphased=2)) \
        .startswith("no regression"), "9 PRs with phases after: too few to judge the minutes"
    found = verdict_of(base, side("before", 10, 100, confirmed=2), side("after", 10, 500, confirmed=0))
    assert found.startswith("reconsider (confirmed findings per PR: after 0/10 = 0.00, before 20/10 = 2.00; "), found
    assert verdict_of(base, side("before", 10, 100, confirmed=2), side("after", 10, 500, confirmed=1)).startswith("no regression"), \
        "exactly half is not more than half"
    assert verdict_of(base, side("before", 20, 100, confirmed=2), side("after", 10, 500, confirmed=1)).startswith("no regression"), \
        "a rate per PR, not a total: 10 against 40 findings is still exactly half per PR"


def candidates_never_decide_the_verdict(base):
    found = verdict_of(base, side("before", 10, 100), side("after", 10, 500, candidates=10))
    assert found.startswith("no regression"), found


def bad_inputs_are_unavailable_never_a_verdict(base):
    good = write(base, [cut_pr(), *side("before", 10, 100)[0]], side("before", 10, 100)[1])
    missing = os.path.join(base, "missing")
    bad_json, bad_pr, bad_line = (os.path.join(base, name) for name in ("bad.json", "bad-pr.json", "bad.jsonl"))
    open(bad_json, "w").write("{not json")
    json.dump({"generated": iso(GENERATED), "prs": [{**cut_pr(), "follow_ups": 3}]}, open(bad_pr, "w"))
    open(bad_line, "w").write(json.dumps(lens("x", MERGED)) + "\n{cut by a crash\n")
    cases = [((missing, good[1], good[2]), missing), ((bad_json, good[1], good[2]), bad_json),
             ((bad_pr, good[1], good[2]), f"{bad_pr}: PR o/kit#1: follow_ups"), ((good[0], missing, good[2]), missing),
             ((good[0], bad_line, good[2]), f"{bad_line} line 2"), ((good[0], good[1], missing), missing)]
    for name, broken, field in [("bool-out", {"sessions": {"phases": {"validate": {"out": True}}}}, "sessions.phases.validate.out"),
                                ("text-minutes", {"sessions": {"phases": {"validate": {"out": 1, "minutes": "5"}}}},
                                 "sessions.phases.validate.minutes"),
                                ("no-zone", {"merged": "2026-11-01T12:00:00"}, "merged"),
                                ("escape", {"escapes": ["confirmed"]}, "escapes")]:
        path = os.path.join(base, name + ".json")
        json.dump({"generated": iso(GENERATED), "prs": [{**cut_pr(), **broken}]}, open(path, "w"))
        cases.append(((path, good[1], good[2]), f"{path}: PR o/kit#1: {field}"))
    no_zone = os.path.join(base, "no-zone-generated.json")
    json.dump({"generated": "2026-12-01T12:00:00", "prs": []}, open(no_zone, "w"))
    cases.append(((no_zone, good[1], good[2]), f"{no_zone}: generated"))
    failed_read = os.path.join(base, "failed-read.json")
    json.dump({"generated": iso(GENERATED), "errors": ["github.com merge shadow: o/x#1 unread",
                                                       "github.com 2026-09-17..2026-12-02: gh search failed"], "prs": []},
              open(failed_read, "w"))
    cases.append(((failed_read, good[1], good[2]), f"{failed_read}: outcomes.py could not read everything: "
                                                    "github.com 2026-09-17..2026-12-02: gh search failed"))
    for name, line in (("text-confirmed", {**lens("x", MERGED), "confirmed": "2"}), ("no-branch", {**lens("x", MERGED), "branch": None})):
        path = os.path.join(base, name + ".jsonl")
        open(path, "w").write(json.dumps(line) + "\n")
        cases.append(((good[0], path, good[2]), f"{path} line 1"))
    for paths, names in cases:
        out = run(*paths)
        assert out.returncode == 2 and f"unavailable: {names}" in out.stdout, (names, out)
        assert not verdicts(out) and "Traceback" not in out.stderr, (names, out)
    open(good[2], "w").write(CUT + "change/second kit-validate\n")
    out = run(bad_json, good[1], good[2])
    assert out.stdout.count("unavailable: ") == 2, f"every cut the bad input affects says so: {out.stdout}"
    open(good[2], "w").write("change/cut\n" + CUT)
    out = run(*good)
    assert out.returncode == 2 and f"unavailable: {good[2]} line 1" in out.stdout, out
    assert len(verdicts(out)) == 1, f"a malformed line affects only its own cut: {out.stdout}"
    shadow_only = write(base, [cut_pr()], [], errors=["github.com merge shadow: o/x#1 unread"])
    assert run(*shadow_only).returncode == 0, "a merge-shadow error is not a failed read of the PRs"


def an_empty_list_has_no_cuts(base):
    out = run(os.path.join(base, "missing.json"), os.path.join(base, "missing.jsonl"),
              write(base, [], [], cuts="# a comment\n\n   \n  # indented\n")[2])
    assert (out.returncode, out.stdout) == (0, "no cuts registered\n"), out
    spec = importlib.util.spec_from_file_location("cut_effect", SCRIPT)
    cut_effect = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cut_effect)
    shipped = cut_effect.read_cuts(os.path.join(KIT, "review-mining", "skill-cuts.txt"))
    malformed = [cut for _, cut in shipped if isinstance(cut, str)]
    unknown = [skill for _, cut in shipped if not isinstance(cut, str) for skill in cut[1].split(",")
               if not os.path.isfile(os.path.join(KIT, "skills", skill, "SKILL.md"))]
    assert not malformed and not unknown, f"the shipped list has a line that doesn't parse: {malformed or unknown}"


def an_unmerged_cut_says_so(base):
    out = run(*write(base, [cut_pr()], [], cuts="change/later kit-review\n"))
    assert out.returncode == 0 and "not merged yet" in out.stdout and not verdicts(out), out
    out = run(*write(base, [cut_pr()], [], cuts="fix/#12-x kit-review  # a branch name with a hash\n"))
    assert out.returncode == 0 and "cut fix/#12-x kit-review:" in out.stdout and "not merged yet" in out.stdout, out


def a_cut_line_names_one_merged_pr(base):
    out = run(*write(base, [cut_pr(), *side("before", 10, 100)[0]], side("before", 10, 100)[1],
                     cuts="change/cut kit-review,kit-validate  # the first cut\n"))
    assert out.returncode == 0 and "cut change/cut kit-review,kit-validate:" in out.stdout and verdicts(out), \
        f"a comment after the cut: {out}"
    for twin in (pr(2, "change/cut", MERGED + timedelta(days=3), repo="o/other"),
                 pr(2, "change/cut", MERGED - timedelta(days=50), repo="o/kit")):
        out = run(*write(base, [cut_pr(), twin], []))
        assert out.returncode == 2 and not verdicts(out), out
        assert "unavailable: change/cut names more than one merged PR" in out.stdout, out.stdout
        assert twin["url"] in out.stdout and cut_pr()["url"] in out.stdout, out.stdout


def run_sh_block(script):
    start = script.index('rm -f "$RUN/outcomes-cuts.json"')
    return script[start:script.index("\n", script.index('> "$RUN/cut-effect.txt"', start))]


def the_monthly_run_reads_the_window_around_the_cuts(base):
    script = open(os.path.join(KIT, "review-mining", "run.sh")).read()
    assert script.index('"$RUN/outcomes.json"') < script.index('rm -f "$RUN/outcomes-cuts.json"') < script.index('cat > "$RUN/prompt.md"')
    block = "set -euo pipefail\n" + run_sh_block(script) + "\n"
    home, mining = os.path.join(base, "home"), os.path.join(base, "review-mining")
    run_dir, last_month = os.path.join(mining, "runs", "2026-12"), os.path.join(mining, "runs", "2026-11")
    os.makedirs(os.path.join(home, ".agents", "logs"))
    os.makedirs(run_dir)
    os.makedirs(last_month)
    os.symlink(SCRIPT, os.path.join(mining, "cut-effect.py"))
    os.symlink(os.path.join(KIT, "hooks"), os.path.join(base, "hooks"))
    open(os.path.join(mining, "outcomes.py"), "w").write(
        "import os, shutil, sys\nopen(os.environ['STUB_ARGS'], 'a').write(' '.join(sys.argv[1:2] + sys.argv[4:]) + '\\n')\n"
        "sys.exit(1) if not os.environ.get('STUB_OUTCOMES') else shutil.copy(os.environ['STUB_OUTCOMES'], sys.argv[3])\n")
    before, after = side("before", 10, 100), side("after", 10, 500)
    second_cut = pr(2, "change/second-cut", MERGED + timedelta(days=19), repo="o/kit")
    feed = write(base, [cut_pr(), second_cut, *before[0], *after[0]], before[1] + after[1])
    quality = os.path.join(base, "elsewhere.jsonl")  # where review_stamp.quality_log() points, not $HOME's copy
    shutil.copy(feed[1], quality)
    json.dump({"prs": [cut_pr()]}, open(os.path.join(last_month, "outcomes-cuts.json"), "w"))
    json.dump({"generated": iso(GENERATED), "prs": [second_cut]}, open(os.path.join(run_dir, "outcomes.json"), "w"))
    args = os.path.join(base, "stub-args")
    env = {**os.environ, "HOME": home, "BASE": mining, "RUN": run_dir, "SINCE": "2026-11-30T09:00:00Z",
           "STUB_ARGS": args, "STUB_OUTCOMES": feed[0], "AGENTS_QUALITY_LOG": quality}
    until = min(datetime(2027, 1, 19).date(), datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()

    def monthly(cuts, **overrides):
        open(os.path.join(mining, "skill-cuts.txt"), "w").write(cuts)
        if os.path.exists(args):
            os.remove(args)
        out = subprocess.run(["bash", "-c", block], env={**env, **overrides}, capture_output=True, text=True)
        assert out.returncode == 0, ("run.sh keeps going", out)
        calls = open(args).read().splitlines() if os.path.exists(args) else []
        return calls, open(os.path.join(run_dir, "cut-effect.txt")).read()

    calls, report = monthly("# cuts\n" + CUT + "change/second-cut kit-validate\n")
    assert calls == [f"2026-09-17 {until}"], \
        f"from the earliest cut (last month's file, 2026-11-01) minus 45 days to the latest (2026-11-20) plus 60: {calls}"
    assert "cut change/cut kit-review,kit-validate:" in report and "cut change/second-cut kit-validate:" in report, report
    assert report.count("verdict: ") == 2 and "not merged yet" not in report and "unavailable" not in report, report
    tomorrow = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
    summer = os.path.join(mining, "runs", "2026-08")
    os.makedirs(summer)
    json.dump({"prs": [pr(3, "change/old", datetime(2026, 8, 1, 12, tzinfo=timezone.utc), repo="o/kit")]},
              open(os.path.join(summer, "outcomes.json"), "w"))
    calls, report = monthly("change/old kit-review\n")
    assert calls == ["2026-06-17 2026-09-30"], f"an old cut's read ends 60 days after its merge: {calls}"
    calls, report = monthly("change/old kit-review\nchange/unknown kit-review\n")
    assert calls == [f"2026-06-17 {tomorrow}"], \
        f"a registered cut with no merge found is read up to tomorrow, where its merge would be: {calls}"
    shutil.rmtree(summer)
    naive = os.path.join(last_month, "outcomes.json")
    json.dump({"prs": [{**cut_pr(), "merged": "2026-11-01T12:00:00"}]}, open(naive, "w"))
    calls, report = monthly(CUT)
    assert calls == [] and "unavailable: " in report and "verdict:" not in report, \
        f"a month's outcomes the planner can't read leaves the cuts unavailable, not unmeasured: {calls} {report}"
    os.remove(naive)
    calls, report = monthly("# no cuts yet\n")
    assert calls == [] and report == "no cuts registered\n", "an empty list skips the second outcomes run"
    assert not os.path.exists(os.path.join(run_dir, "outcomes-cuts.json"))
    calls, report = monthly("change/unknown kit-review\n")
    assert calls == [] and "not merged yet" in report and "unavailable" not in report, \
        f"no registered cut merged yet: no second run, the month's own outcomes: {calls} {report}"
    calls, report = monthly(CUT, STUB_OUTCOMES="")
    assert len(calls) == 1 and "unavailable: " in report and "verdict:" not in report, report


def the_prompt_reads_skill_cuts_by_its_rules(base):
    script = open(os.path.join(KIT, "review-mining", "run.sh")).read()
    prompt = script[script.index('cat > "$RUN/prompt.md"'):]
    assert "$RUN/cut-effect.txt" in prompt.split("Steps:")[0], "the inputs list the cut report"
    start = prompt.index('Add a "Skill cuts" section')
    section = prompt[start:prompt.index("\n   Add a", start)]
    for rule in ("$RUN/cut-effect.txt", "verdict line", "not-observed counts", "only on a regression verdict",
                 "never decide", "unavailable", "gh pr revert <the cut PR's number>", "$BASE/skill-cuts.txt",
                 "add its line back", "final", "removing its line", "unjudged"):
        assert rule in section, f"the Skill cuts section never says {rule!r}: {section}"


for test in kit_home.selected((cohorts_follow_lens_time_not_merge_date, cohort_edges_and_the_window_cap, final_waits_for_the_cohorts_follow_ups,
                               a_renamed_branch_starts_after_the_previous_merge_of_any_of_its_names, each_metric_with_its_coverage,
                               too_early_under_ten_prs_a_side, regression_needs_the_ratio_and_two_escapes_over_the_expected,
                               a_zero_baseline_needs_two_escapes_after, reconsider_on_minutes_up_over_a_quarter_or_findings_halved,
                               candidates_never_decide_the_verdict, bad_inputs_are_unavailable_never_a_verdict,
                               an_empty_list_has_no_cuts, an_unmerged_cut_says_so, a_cut_line_names_one_merged_pr,
                               the_monthly_run_reads_the_window_around_the_cuts, the_prompt_reads_skill_cuts_by_its_rules)):
    base = tempfile.mkdtemp(prefix="agents-test-cut-effect-")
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
sys.exit(1 if any(error for _, error in RESULTS) else 0)
