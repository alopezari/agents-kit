#!/usr/bin/env python3
"""Whether a registered skill cut made the flow worse: the PRs reviewed before the cut's merge against those reviewed
after it, for the monthly job.

Usage: cut-effect.py OUTCOMES.json QUALITY.jsonl CUTS.txt
       cut-effect.py --window-start CUTS.txt OUTCOMES.json...

CUTS.txt (review-mining/skill-cuts.txt) holds one cut per line, `<head branch> <skill>[,<skill>...]`, and # comments.
The cut's merge is its branch's merged PR in OUTCOMES.json (outcomes.py's prs and earlier_prs).

Cohorts go by exposure, not merge date: a PR is after when every kit-review lens line on its branch (QUALITY.jsonl,
renames followed, kit-spec's spec lens left out, up to the PR's merge) was logged after the cut's merge, and before
when every one was logged in as many days before it as the after window has (the merge to OUTCOMES.json's
generated). Lines on both sides make it transition, none unobserved, older lines older; those are left out.

Per cohort and PR: confirmed escapes and fix or revert candidates (unjudged) over the PRs with settled follow-ups,
output tokens and active minutes in the self-review and validate phases over the PRs with phases, and confirmed
findings per lens; each with its numerator, denominator and the PRs left out. The verdict is too early, regression,
reconsider or no regression (see verdict()); candidates never decide it. An unreadable or malformed input prints
"unavailable: <file and reason>" for the cuts it affects and exits 2.

--window-start prints the day 60 days before the earliest registered cut's merge found in any OUTCOMES.json given,
nothing when none is found: the monthly job's second outcomes.py run starts there so the before cohort is fetched.
"""
import json
import os
import re
import sys
from datetime import timedelta
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import outcomes  # noqa: E402

MIN_PRS = 10
REGRESSION_RATIO = Fraction(3, 2)
REGRESSION_EXCESS = 2
MINUTES_RISE = Fraction(5, 4)
FINDINGS_FALL = Fraction(1, 2)
BEFORE_WINDOW_DAYS = 60
PHASES = ("self-review", "validate")
SKILLS = re.compile(r"[a-z0-9][a-z0-9-]*(,[a-z0-9][a-z0-9-]*)*")


class Unavailable(Exception):
    pass


def read_cuts(path):
    """[(line number, (branch, skills) or the reason the line is malformed)]."""
    try:
        lines = open(path).read().splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise Unavailable(f"{path}: {error}") from None
    cuts = []
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) != 2 or not SKILLS.fullmatch(fields[1]):
            cuts.append((number, f"{path} line {number}: expected '<head branch> <skill>[,<skill>...]', got {line.strip()!r}"))
        else:
            cuts.append((number, (fields[0], fields[1])))
    return cuts


def read_outcomes(path):
    try:
        data = json.load(open(path))
        prs = data["prs"] + data.get("earlier_prs", [])
        generated = outcomes.parse_time(data["generated"])
        for pr in prs:
            outcomes.parse_time(pr["merged"])
            if not (isinstance(pr["number"], int) and isinstance(pr["branch"], str) and isinstance(pr["host"], str)
                    and isinstance(pr["repo"], str) and pr["repo"].count("/") == 1 and isinstance(pr["escapes"], list)
                    and (isinstance(pr["follow_ups"], list) or pr["follow_ups"] in ("pending", "unknown"))
                    and all(isinstance(e, dict) for e in pr["escapes"])
                    and (pr.get("sessions") is None or isinstance(pr["sessions"].get("phases"), dict)
                         and all(isinstance(spent, dict) for spent in pr["sessions"]["phases"].values()))):
                raise ValueError(f"PR {pr.get('repo')}#{pr.get('number')} has a field of the wrong type")
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Unavailable(f"{path}: {type(error).__name__}: {error}") from None
    unique = {(pr["host"], pr["repo"], pr["number"]): pr for pr in prs}
    return list(unique.values()), generated


def read_quality(path):
    """The log's lens, rename and pr lines; a line that isn't JSON, or a lens or rename line without its fields, fails."""
    try:
        text = open(path).read().splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise Unavailable(f"{path}: {error}") from None
    entries = []
    for number, line in enumerate(text, 1):
        try:
            entry = json.loads(line)
            kind = entry.get("kind")
            if kind == "lens":
                entry["logged"] = outcomes.log_time(entry["ts"])
                valid = all(isinstance(entry.get(k), str) for k in ("name", "repo", "branch")) \
                    and type(entry.get("confirmed")) is int and entry["confirmed"] >= 0
            else:
                valid = kind != "rename" or all(isinstance(entry.get(k), str) for k in ("name", "repo", "to"))
            if not valid:
                raise ValueError(f"a {kind} line without its fields")
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise Unavailable(f"{path} line {number}: {type(error).__name__}: {error}") from None
        if kind in ("lens", "rename", "pr"):
            entries.append(entry)
    return entries


def review_lines(prs, entries):
    """Each PR's kit-review lens lines, by its repo's checkout names (from the log's pr lines, else the GitHub name)
    and its branch's names, up to its merge: a later PR can reuse the branch name."""
    local = {}
    for e in entries:
        if e["kind"] == "pr" and isinstance(e.get("remote"), str) and isinstance(e.get("repo"), str):
            local.setdefault(e["remote"].lower(), set()).add(e["repo"])
    renamed_from = outcomes.renames(entries)
    lenses = {}
    for e in entries:
        if e["kind"] == "lens" and e["name"] != "spec":
            lenses.setdefault((e["repo"], e["branch"]), []).append(e)
    lines = {}
    for pr in prs:
        repos, names = outcomes.repo_names(pr, local), outcomes.pr_branch_names(pr, local, renamed_from)
        merged = outcomes.parse_time(pr["merged"])
        lines[id(pr)] = [e for repo in repos for name in names for e in lenses.get((repo, name), [])
                         if e["logged"] <= merged]
    return lines


def cohorts(prs, lines, merged, window):
    found = {"after": [], "before": [], "transition": [], "unobserved": [], "older": []}
    for pr in prs:
        times = [e["logged"] for e in lines[id(pr)]]
        if not times:
            found["unobserved"].append(pr)
        elif min(times) > merged:
            found["after"].append(pr)
        elif max(times) > merged:
            found["transition"].append(pr)
        else:
            found["before" if min(times) >= merged - window else "older"].append(pr)
    return found


def settled(pr):
    return isinstance(pr["follow_ups"], list)


def with_phases(pr):
    return bool(pr.get("sessions")) and any(spent.get("out") for spent in pr["sessions"]["phases"].values())


def confirmed_escapes(pr):
    return sum(e.get("verdict") == "confirmed" and e.get("pr") == pr["number"] for e in pr["escapes"])


def spent(pr, phase, key):
    return pr["sessions"]["phases"].get(phase, {}).get(key, 0)


def measure(group, observed, value):
    """(numerator, denominator, not observed) over the PRs of one cohort."""
    seen = [pr for pr in group if observed(pr)]
    return Fraction(str(round(sum(value(pr) for pr in seen), 1))), len(seen), len(group) - len(seen)


def number(value):
    return str(int(value)) if value == int(value) else f"{float(value):.1f}"


def ratio(numerator, denominator):
    return f"{number(numerator)}/{denominator} = " + (f"{float(numerator / denominator):.2f}" if denominator else "n/a")


def metric_line(label, before, after):
    return f"{label}: before {ratio(*before[:2])}, not observed {before[2]}; after {ratio(*after[:2])}, not observed {after[2]}"


def verdict(skills, groups, escapes, minutes, findings):
    """One of four lines with the numbers behind it. Only confirmed escapes decide a revert; cost and yield only flag
    reconsider. Each argument pair is (numerator, denominator, not observed) before and after."""
    (eb, nb, _), (ea, na, _) = escapes
    if na < MIN_PRS or len(groups["before"]) < MIN_PRS or nb == 0:
        return (f"too early (after: {na} PRs with settled follow-ups, before: {len(groups['before'])} PRs, {nb} settled; "
                f"each side needs {MIN_PRS})")
    expected = Fraction(eb, nb) * na
    numbers = (f"confirmed escapes per PR: after {ratio(ea, na)}, before {ratio(eb, nb)}, {ea} after against "
               f"{float(expected):.1f} expected from the before rate")
    if Fraction(ea, na) >= REGRESSION_RATIO * Fraction(eb, nb) and ea - expected >= REGRESSION_EXCESS:
        return f"regression: propose reverting {skills} ({numbers})"
    (mb, pb, _), (ma, pa, _) = minutes
    (fb, db, _), (fa, da, _) = findings
    reasons = []
    if pb and pa and ma / pa > MINUTES_RISE * (mb / pb):
        rise = (ma / pa) / (mb / pb) - 1 if mb else None
        reasons.append(f"self-review plus validate active minutes per PR: after {ratio(ma, pa)}, before {ratio(mb, pb)}"
                       + (f", up {float(rise) * 100:.0f}%" if rise is not None else ""))
    if fa / da < FINDINGS_FALL * (fb / db):
        reasons.append(f"confirmed findings per PR: after {ratio(fa, da)}, before {ratio(fb, db)}")
    if reasons:
        return f"reconsider ({'; '.join(reasons)}; {numbers})"
    return f"no regression ({numbers})"


def report(branch, skills, prs, entries, generated):
    cut = sorted((pr for pr in prs if pr["branch"] == branch), key=lambda pr: outcomes.parse_time(pr["merged"]))
    if not cut:
        return ["  not merged yet"]
    merged = outcomes.parse_time(cut[0]["merged"])
    window = generated - merged
    days = number(round(Fraction(window.total_seconds() / 86400), 1))
    lines = review_lines(prs, entries)
    groups = cohorts(prs, lines, merged, window)
    out = [f"  merged {cut[0]['merged']} ({cut[0]['url'] if 'url' in cut[0] else cut[0]['repo']})",
           f"  a PR is after when every kit-review lens line on its branch (renames followed) was logged after the merge, "
           f"and before when every one was logged in the {days} days before it; the install lag after the merge is not "
           "seen, so a PR reviewed on the old skills just after it counts as after",
           f"  cohorts: after {len(groups['after'])}, before {len(groups['before'])}, transition {len(groups['transition'])} "
           f"(lens lines on both sides), unobserved {len(groups['unobserved'])} (no lens lines), older {len(groups['older'])} "
           f"(lens lines before the {days}-day before window)"]

    def both(observed, value):
        return [measure(groups[side], observed, value) for side in ("before", "after")]

    escapes = both(settled, confirmed_escapes)
    out.append("  " + metric_line("confirmed escapes per PR", *escapes))
    out.append("  " + metric_line("fix or revert candidates per PR (unjudged)", *both(settled, lambda pr: len(pr["follow_ups"]))))
    for phase in PHASES:
        out.append("  " + metric_line(f"{phase} output tokens per PR", *both(with_phases, lambda pr: spent(pr, phase, "out"))))
        out.append("  " + metric_line(f"{phase} active minutes per PR", *both(with_phases, lambda pr: spent(pr, phase, "minutes"))))
    minutes = both(with_phases, lambda pr: sum(spent(pr, phase, "minutes") for phase in PHASES))

    def found(pr, name=None):
        return sum(e["confirmed"] for e in lines[id(pr)] if name in (None, e["name"]))

    findings = both(lambda pr: True, found)
    unobserved = len(groups["unobserved"])
    out.append(f"  confirmed findings per PR, all lenses: before {ratio(*findings[0][:2])}; after {ratio(*findings[1][:2])}; "
               f"not observed: {unobserved} PR{'s' * (unobserved != 1)} with no lens lines, in neither cohort")
    for name in sorted({e["name"] for side in ("before", "after") for pr in groups[side] for e in lines[id(pr)]}):
        per_lens = both(lambda pr: True, lambda pr: found(pr, name))
        out.append(f"  confirmed findings per PR, {name}: before {ratio(*per_lens[0][:2])}; after {ratio(*per_lens[1][:2])}")
    out.append(f"  verdict: {verdict(skills, groups, escapes, minutes, findings)}")
    return out


def window_start(cuts_path, outcome_paths):
    """60 days before the earliest registered cut's merge found in any of the outcome files; unreadable ones are skipped."""
    try:
        branches = {cut[0] for _, cut in read_cuts(cuts_path) if isinstance(cut, tuple)}
    except Unavailable as error:
        print(f"unavailable: {error}", file=sys.stderr)
        return 0
    merges = []
    for path in outcome_paths:
        try:
            data = json.load(open(path))
            merges += [outcomes.parse_time(pr["merged"]) for pr in data.get("prs", []) + data.get("earlier_prs", [])
                       if pr.get("branch") in branches and pr.get("merged")]
        except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError) as error:
            print(f"skipped {path}: {type(error).__name__}: {error}", file=sys.stderr)
    if merges:
        print(f"{min(merges) - timedelta(days=BEFORE_WINDOW_DAYS):%Y-%m-%d}")
    return 0


def main(argv):
    if len(argv) >= 2 and argv[0] == "--window-start":
        return window_start(argv[1], argv[2:])
    if len(argv) != 3:
        print(__doc__)
        return 1
    outcomes_path, quality_path, cuts_path = argv
    try:
        cuts = read_cuts(cuts_path)
    except Unavailable as error:
        print(f"unavailable: {error}")
        return 2
    if not cuts:
        print("no cuts registered")
        return 0
    try:
        prs, generated = read_outcomes(outcomes_path)
        entries = read_quality(quality_path)
        shared = None
    except Unavailable as error:
        shared = str(error)
    status = 0
    for number, cut in cuts:
        if isinstance(cut, str):
            print(f"cut list line {number}: unavailable: {cut}")
            status = 2
            continue
        print(f"cut {cut[0]} {cut[1]}:")
        if shared:
            print(f"  unavailable: {shared}")
            status = 2
            continue
        print("\n".join(report(*cut, prs, entries, generated)))
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
