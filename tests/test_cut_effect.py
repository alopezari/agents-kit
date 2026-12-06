#!/usr/bin/env python3
"""review-mining/cut-effect.py: PRs reviewed before a registered skill cut against those reviewed after it, and the
monthly job's lines that run it."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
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


def write(base, prs, lines, cuts=CUT, earlier=()):
    paths = [os.path.join(base, name) for name in ("outcomes.json", "quality.jsonl", "cuts.txt")]
    json.dump({"generated": GENERATED.isoformat(timespec="seconds"), "prs": prs, "earlier_prs": list(earlier)}, open(paths[0], "w"))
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
           pr(17, "feature/i", after + timedelta(days=1), repo="o/kit-on-github")]
    lines = [lens("feature/a", after), lens("feature/a", before, repo="other-repo"),
             lens("feature/a", before, name="spec"),  # kit-spec's reading, not kit-review's
             lens("feature/b", before),
             lens("feature/c", before), lens("feature/c", after),
             lens("session-e", after), {"kind": "rename", "repo": "shop", "name": "session-e", "to": "feature/e", "ts": iso(after)},
             lens("feature/f", MERGED - timedelta(days=40)),
             lens("feature/g", before), lens("feature/g", after),  # logged after its merge: a later PR reusing the name
             {"kind": "pr", "name": 17, "host": "github.com", "remote": "o/kit-on-github", "repo": "kit-local", "ts": iso(after)},
             lens("feature/i", after, repo="kit-local")]
    out = run(*write(base, prs, lines))
    assert out.returncode == 0, out
    assert metric(out, "cohorts") == ("cohorts: after 3, before 2, transition 1 (lens lines on both sides), unobserved 2 "
                                      "(no lens lines), older 1 (lens lines before the 30-day before window)"), out.stdout
    assert "install lag after the merge is not seen" in out.stdout, out.stdout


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
           pr(22, "none", after)]
    lines = [lens("b1", before, confirmed=2), lens("b1", before, name="tests", confirmed=1), lens("b2", before),
             lens("b3", before, confirmed=1), lens("a1", after, name="tests", confirmed=3),
             lens("a2", after), lens("a2", before, name="spec", confirmed=5)]
    out = run(*write(base, prs, lines))
    assert out.returncode == 0, out
    expected = [
        "confirmed escapes per PR: before 1/2 = 0.50, not observed 1; after 2/1 = 2.00, not observed 1",
        "fix or revert candidates per PR (unjudged): before 2/2 = 1.00, not observed 1; after 1/1 = 1.00, not observed 1",
        "self-review output tokens per PR: before 1500/2 = 750.00, not observed 1; after 0/1 = 0.00, not observed 1",
        "self-review active minutes per PR: before 13.5/2 = 6.75, not observed 1; after 0/1 = 0.00, not observed 1",
        "validate output tokens per PR: before 400/2 = 200.00, not observed 1; after 300/1 = 300.00, not observed 1",
        "validate active minutes per PR: before 4/2 = 2.00, not observed 1; after 6/1 = 6.00, not observed 1",
        "confirmed findings per PR, all lenses: before 4/3 = 1.33; after 3/2 = 1.50; not observed: 2 PRs with no lens lines, in neither cohort",
        "confirmed findings per PR, correctness: before 3/3 = 1.00; after 0/2 = 0.00",
        "confirmed findings per PR, tests: before 1/3 = 0.33; after 3/2 = 1.50",
    ]
    for line in expected:
        assert metric(out, line.split(":")[0]) == line, (line, out.stdout)
    assert "spec" not in re.findall(r"confirmed findings per PR, (\S+):", out.stdout), "kit-spec's lens is not kit-review's"


def side(name, count, first, escapes=0, pending=0, candidates=0, minutes=(6.0, 4.0), confirmed=1):
    """`count` settled PRs on one side of the cut (plus `pending` ones), one escape each on the first `escapes`."""
    reviewed = MERGED + timedelta(days=5) if name == "after" else MERGED - timedelta(days=10)
    prs, lines = [], []
    for i in range(count + pending):
        number, branch = first + i, f"{name}-{first + i}"
        prs.append(pr(number, branch, reviewed + timedelta(hours=1), follow_ups="pending" if i >= count else
                      [{"kind": "fix"}] * (i < candidates), escapes=[("confirmed", None)] * (i < escapes),
                      phases={"self-review": {"out": 100, "minutes": minutes[0]}, "validate": {"out": 50, "minutes": minutes[1]}}))
        lines.append(lens(branch, reviewed, confirmed=confirmed))
    return prs, lines


def verdict_of(base, before, after):
    out = run(*write(base, [cut_pr(), *before[0], *after[0]], before[1] + after[1]))
    assert out.returncode == 0, out
    [found] = verdicts(out)
    return found


def too_early_under_ten_prs_a_side(base):
    assert verdict_of(base, side("before", 10, 100), side("after", 9, 500, pending=3)).startswith("too early"), \
        "9 after-cohort PRs with settled follow-ups: pending ones don't count"
    assert verdict_of(base, side("before", 9, 100), side("after", 10, 500)).startswith("too early"), "9 before-cohort PRs"
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500)).startswith("no regression")


def regression_needs_the_ratio_and_two_escapes_over_the_expected(base):
    found = verdict_of(base, side("before", 100, 100, escapes=10), side("after", 10, 500, escapes=3))
    assert found.startswith("regression: propose reverting kit-review,kit-validate"), found
    assert "3/10" in found and "10/100" in found, f"the numbers behind it: {found}"
    found = verdict_of(base, side("before", 10, 100, escapes=1), side("after", 10, 500, escapes=2))
    assert found.startswith("no regression"), f"2 is twice the rate but only 1 over the expected 1: {found}"


def a_zero_baseline_needs_two_escapes_after(base):
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500, escapes=1)).startswith("no regression")
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500, escapes=2)).startswith("regression: ")


def reconsider_on_minutes_up_over_a_quarter_or_findings_halved(base):
    found = verdict_of(base, side("before", 10, 100), side("after", 10, 500, minutes=(6.0, 6.6)))
    assert found.startswith("reconsider"), f"10 minutes to 12.6 is up 26%: {found}"
    assert verdict_of(base, side("before", 10, 100), side("after", 10, 500, minutes=(6.0, 6.5))).startswith("no regression"), \
        "up exactly 25% is not more than 25%"
    assert verdict_of(base, side("before", 10, 100, confirmed=2), side("after", 10, 500, confirmed=0)).startswith("reconsider")
    assert verdict_of(base, side("before", 10, 100, confirmed=2), side("after", 10, 500, confirmed=1)).startswith("no regression"), \
        "exactly half is not more than half"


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
    for paths, names in [((missing, good[1], good[2]), missing), ((bad_json, good[1], good[2]), bad_json),
                         ((bad_pr, good[1], good[2]), bad_pr), ((good[0], missing, good[2]), missing),
                         ((good[0], bad_line, good[2]), f"{bad_line} line 2"), ((good[0], good[1], missing), missing)]:
        out = run(*paths)
        assert out.returncode == 2 and f"unavailable: {names}" in out.stdout, (names, out)
        assert not verdicts(out) and "Traceback" not in out.stderr, (names, out)
    open(good[2], "w").write("change/cut\n" + CUT)
    out = run(*good)
    assert out.returncode == 2 and f"unavailable: {good[2]} line 1" in out.stdout, out
    assert len(verdicts(out)) == 1, f"a malformed line affects only its own cut: {out.stdout}"


def an_empty_list_has_no_cuts(base):
    out = run(os.path.join(base, "missing.json"), os.path.join(base, "missing.jsonl"),
              write(base, [], [], cuts="# a comment\n\n   \n  # indented\n")[2])
    assert (out.returncode, out.stdout) == (0, "no cuts registered\n"), out
    out = run(os.path.join(base, "missing.json"), os.path.join(base, "missing.jsonl"),
              os.path.join(KIT, "review-mining", "skill-cuts.txt"))
    assert (out.returncode, out.stdout) == (0, "no cuts registered\n"), f"the shipped list parses to no cuts: {out}"


def an_unmerged_cut_says_so(base):
    out = run(*write(base, [cut_pr()], [], cuts="change/later kit-review\n"))
    assert out.returncode == 0 and "not merged yet" in out.stdout and not verdicts(out), out


def run_sh_block(script):
    start = script.index('rm -f "$RUN/outcomes-cuts.json"')
    return script[start:script.index("\n", script.index('> "$RUN/cut-effect.txt"', start))]


def the_monthly_run_reads_from_sixty_days_before_the_earliest_cut(base):
    script = open(os.path.join(KIT, "review-mining", "run.sh")).read()
    assert script.index('"$RUN/outcomes.json"') < script.index('rm -f "$RUN/outcomes-cuts.json"') < script.index('cat > "$RUN/prompt.md"')
    block = "set -euo pipefail\n" + run_sh_block(script) + "\n"
    home, mining = os.path.join(base, "home"), os.path.join(base, "review-mining")
    run_dir, last_month = os.path.join(mining, "runs", "2026-12"), os.path.join(mining, "runs", "2026-11")
    os.makedirs(os.path.join(home, ".agents", "logs"))
    os.makedirs(run_dir)
    os.makedirs(last_month)
    os.symlink(SCRIPT, os.path.join(mining, "cut-effect.py"))
    open(os.path.join(mining, "outcomes.py"), "w").write(
        "import os, shutil, sys\nopen(os.environ['STUB_ARGS'], 'a').write(sys.argv[1] + '\\n')\n"
        "sys.exit(1) if not os.environ.get('STUB_OUTCOMES') else shutil.copy(os.environ['STUB_OUTCOMES'], sys.argv[3])\n")
    before, after = side("before", 10, 100), side("after", 10, 500)
    second_cut = pr(2, "change/second-cut", MERGED + timedelta(days=19), repo="o/kit")
    feed = write(base, [cut_pr(), second_cut, *before[0], *after[0]], before[1] + after[1])
    shutil.copy(feed[1], os.path.join(home, ".agents", "logs", "quality.jsonl"))
    json.dump({"prs": [cut_pr()]}, open(os.path.join(last_month, "outcomes-cuts.json"), "w"))
    json.dump({"prs": [second_cut]}, open(os.path.join(run_dir, "outcomes.json"), "w"))
    args = os.path.join(base, "stub-args")
    env = {**os.environ, "HOME": home, "BASE": mining, "RUN": run_dir, "SINCE": "2026-11-30T09:00:00Z",
           "STUB_ARGS": args, "STUB_OUTCOMES": feed[0]}

    def monthly(cuts, **overrides):
        open(os.path.join(mining, "skill-cuts.txt"), "w").write(cuts)
        if os.path.exists(args):
            os.remove(args)
        out = subprocess.run(["bash", "-c", block], env={**env, **overrides}, capture_output=True, text=True)
        assert out.returncode == 0, ("run.sh keeps going", out)
        calls = open(args).read().split() if os.path.exists(args) else []
        return calls, open(os.path.join(run_dir, "cut-effect.txt")).read()

    calls, report = monthly("# cuts\n" + CUT + "change/second-cut kit-validate\n")
    assert calls == ["2026-09-02"], f"the earliest cut, found in last month's file, merged 2026-11-01, minus 60 days: {calls}"
    assert report.count("verdict: no regression") == 1 and "not merged yet" not in report, report
    calls, report = monthly("# no cuts yet\n")
    assert calls == [] and report == "no cuts registered\n", "an empty list skips the second outcomes run"
    assert not os.path.exists(os.path.join(run_dir, "outcomes-cuts.json"))
    calls, report = monthly("change/unknown kit-review\n")
    assert calls == ["2026-11-30T09:00:00Z"], f"no registered cut merged yet: the monthly cursor: {calls}"
    calls, report = monthly(CUT, STUB_OUTCOMES="")
    assert calls == ["2026-09-02"] and "unavailable: " in report and "verdict:" not in report, report


def the_prompt_reads_skill_cuts_by_its_rules(base):
    script = open(os.path.join(KIT, "review-mining", "run.sh")).read()
    prompt = script[script.index('cat > "$RUN/prompt.md"'):]
    assert "$RUN/cut-effect.txt" in prompt.split("Steps:")[0], "the inputs list the cut report"
    start = prompt.index('Add a "Skill cuts" section')
    section = prompt[start:prompt.index("\n   Add a", start)]
    for rule in ("$RUN/cut-effect.txt", "verdict line", "not-observed counts", "only on a regression verdict",
                 "never decide", "unavailable", "restores the cut skills' files from the cut's base",
                 "$BASE/cut-effect.py", "$BASE/skill-cuts.txt", "in place", "unjudged"):
        assert rule in section, f"the Skill cuts section never says {rule!r}: {section}"


for test in kit_home.selected((cohorts_follow_lens_time_not_merge_date, each_metric_with_its_coverage, too_early_under_ten_prs_a_side,
                               regression_needs_the_ratio_and_two_escapes_over_the_expected, a_zero_baseline_needs_two_escapes_after,
                               reconsider_on_minutes_up_over_a_quarter_or_findings_halved, candidates_never_decide_the_verdict,
                               bad_inputs_are_unavailable_never_a_verdict, an_empty_list_has_no_cuts, an_unmerged_cut_says_so,
                               the_monthly_run_reads_from_sixty_days_before_the_earliest_cut, the_prompt_reads_skill_cuts_by_its_rules)):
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
