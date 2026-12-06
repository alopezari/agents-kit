#!/usr/bin/env python3
"""Whether a registered skill cut made the flow worse: the PRs reviewed before the cut's merge against those reviewed
after it, for the monthly job.

Usage: cut-effect.py OUTCOMES.json QUALITY.jsonl CUTS.txt
       cut-effect.py --window-start CUTS.txt OUTCOMES.json...

CUTS.txt (review-mining/skill-cuts.txt) holds one cut per line, `<head branch> <skill>[,<skill>...]`, and # comments.
The cut's merge is its branch's one merged PR in OUTCOMES.json (outcomes.py's prs and earlier_prs); a branch with more
than one is unavailable rather than a guess.

Cohorts go by exposure, not merge date, over a window W on each side of the cut's merge: the time from the merge to
OUTCOMES.json's generated, at most COMPARISON_DAYS. A PR is after when every kit-review lens line on its branch
(QUALITY.jsonl, renames followed, kit-spec's spec lens left out, from the previous merge of the same branch to the PR's
own) was logged in the W after the merge, and before when every one was logged in the W before it. Lines on both sides
make it transition, none unobserved, lines past either end older or later; those are left out. Once the window has
closed and the follow-ups of every PR in its cohorts have settled, the cut's status is final.

Per cohort and PR: confirmed escapes and fix or revert candidates (unjudged) over the PRs with settled follow-ups,
output tokens and active minutes in the self-review and validate phases over the PRs with phases, and confirmed
findings per lens; each with its numerator, denominator and the PRs left out. The verdict is too early, regression,
reconsider or no regression (see verdict()); candidates never decide it. An unreadable or malformed input, or an
OUTCOMES.json whose errors name a failed read, prints "unavailable: <file and reason>" for the cuts it affects and
exits 2.

--window-start prints "START UNTIL", the days the monthly job's second outcomes.py run reads: COMPARISON_DAYS before
the earliest registered cut's merge found in any OUTCOMES.json given, and the end of the latest one's window plus its
follow-ups, never past tomorrow, and tomorrow while a registered cut has no merge found; nothing when no registered
cut has merged. An outcome file it can't read exits 2.
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import outcomes  # noqa: E402

MIN_PRS = 10
REGRESSION_RATIO = Fraction(3, 2)
REGRESSION_EXCESS = 2
MINUTES_RISE = Fraction(5, 4)
FINDINGS_FALL = Fraction(1, 2)
COMPARISON_DAYS = 45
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
        text = re.split(r"(?:^|\s)#", line, maxsplit=1)[0].strip()  # git allows a # inside a branch name
        if not text:
            continue
        fields = text.split()
        if len(fields) != 2 or not SKILLS.fullmatch(fields[1]):
            cuts.append((number, f"{path} line {number}: expected '<head branch> <skill>[,<skill>...]', got {text!r}"))
        else:
            cuts.append((number, (fields[0], fields[1])))
    return cuts


def zoned_time(value):
    try:
        return isinstance(value, str) and outcomes.parse_time(value).tzinfo is not None
    except ValueError:
        return False


def amount(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


PR_FIELDS = {"number": lambda v: type(v) is int, "host": lambda v: isinstance(v, str),
             "repo": lambda v: isinstance(v, str) and v.count("/") == 1, "branch": lambda v: isinstance(v, str),
             "merged": zoned_time, "follow_ups": lambda v: isinstance(v, list) or v in ("pending", "unknown"),
             "escapes": lambda v: isinstance(v, list) and all(isinstance(e, dict) for e in v)}


def invalid_field(pr):
    """The first field of a PR that is missing or of the wrong type, or None."""
    for field, valid in PR_FIELDS.items():
        if field not in pr or not valid(pr[field]):
            return field
    sessions = pr.get("sessions")
    if sessions is None:
        return None
    if not isinstance(sessions, dict) or not isinstance(sessions.get("phases"), dict):
        return "sessions.phases"
    for phase, spent in sessions["phases"].items():
        if not isinstance(spent, dict):
            return f"sessions.phases.{phase}"
        for key in ("out", "minutes"):
            if key in spent and not amount(spent[key]):
                return f"sessions.phases.{phase}.{key}"
    return None


def read_outcomes(path):
    try:
        data = json.load(open(path))
        prs = data["prs"] + data.get("earlier_prs", [])
        errors = data.get("errors", [])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise Unavailable(f"{path}: {type(error).__name__}: {error}") from None
    if not zoned_time(data.get("generated")):
        raise Unavailable(f"{path}: generated: expected a time with its timezone, got {data.get('generated')!r}")
    if not isinstance(errors, list):
        raise Unavailable(f"{path}: errors: expected a list")
    # A merge-shadow read feeds the monthly job's other summary; any other error is a read of these PRs that failed.
    failed = [str(e) for e in errors if "merge shadow:" not in str(e)]
    if failed:
        raise Unavailable(f"{path}: outcomes.py could not read everything: {'; '.join(failed)}")
    for pr in prs:
        if not isinstance(pr, dict):
            raise Unavailable(f"{path}: a PR that is not an object: {pr!r}")
        field = invalid_field(pr)
        if field:
            raise Unavailable(f"{path}: PR {pr.get('repo')}#{pr.get('number')}: {field} is missing or of the wrong type")
    unique = {(pr["host"], pr["repo"], pr["number"]): pr for pr in prs}
    return list(unique.values()), outcomes.parse_time(data["generated"])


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
    and its branch's names, after the previous merge of the same branch and up to its own: PRs can reuse a name."""
    local = {}
    for e in entries:
        if e["kind"] == "pr" and isinstance(e.get("remote"), str) and isinstance(e.get("repo"), str):
            local.setdefault(e["remote"].lower(), set()).add(e["repo"])
    renamed_from = outcomes.renames(entries)
    lenses = {}
    for e in entries:
        if e["kind"] == "lens" and e["name"] != "spec":
            lenses.setdefault((e["repo"], e["branch"]), []).append(e)
    merges = {}
    for pr in prs:
        merges.setdefault((pr["host"], pr["repo"], pr["branch"]), []).append(outcomes.parse_time(pr["merged"]))
    lines = {}
    for pr in prs:
        repos, names = outcomes.repo_names(pr, local), outcomes.pr_branch_names(pr, local, renamed_from)
        merged = outcomes.parse_time(pr["merged"])
        previous = max((t for name in names for t in merges.get((pr["host"], pr["repo"], name), []) if t < merged),
                       default=None)
        lines[id(pr)] = [e for repo in repos for name in names for e in lenses.get((repo, name), [])
                         if e["logged"] <= merged and (previous is None or e["logged"] > previous)]
    return lines


def cohorts(prs, lines, merged, window):
    found = {"after": [], "before": [], "transition": [], "unobserved": [], "older": [], "later": []}
    for pr in prs:
        times = [e["logged"] for e in lines[id(pr)]]
        if not times:
            found["unobserved"].append(pr)
        elif min(times) > merged:
            found["after" if max(times) <= merged + window else "later"].append(pr)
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
    # Rounded to a tenth: minutes are floats, and the verdict compares exact fractions of what the report prints.
    return Fraction(str(round(sum(value(pr) for pr in seen), 1))), len(seen), len(group) - len(seen)


def fmt(value):
    return str(int(value)) if value == int(value) else f"{float(value):.1f}"


def ratio(numerator, denominator):
    return f"{fmt(numerator)}/{denominator} = " + (f"{float(numerator / denominator):.2f}" if denominator else "n/a")


def metric_line(label, before, after):
    return f"{label}: before {ratio(*before[:2])}, not observed {before[2]}; after {ratio(*after[:2])}, not observed {after[2]}"


def verdict(skills, groups, escapes, minutes, findings):
    """One of four lines with the numbers behind it. Only confirmed escapes decide a revert; cost and yield only flag
    reconsider. Each argument pair is (numerator, denominator, not observed) before and after."""
    (eb, nb, _), (ea, na, _) = escapes
    # nb is 0 when the before PRs are there but none has settled follow-ups: no rate to compare against yet.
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
    if pb >= MIN_PRS and pa >= MIN_PRS and ma / pa > MINUTES_RISE * (mb / pb):
        rise = (ma / pa) / (mb / pb) - 1 if mb else None  # from zero minutes any rise counts, with no percentage
        reasons.append(f"self-review plus validate active minutes per PR: after {ratio(ma, pa)}, before {ratio(mb, pb)}"
                       + (f", up {float(rise) * 100:.0f}%" if rise is not None else ""))
    if fa / da < FINDINGS_FALL * (fb / db):
        reasons.append(f"confirmed findings per PR: after {ratio(fa, da)}, before {ratio(fb, db)}")
    if reasons:
        return f"reconsider ({'; '.join(reasons)}; {numbers})"
    return f"no regression ({numbers})"


def link(pr):
    return pr.get("url") or f"{pr['repo']}#{pr['number']}"


def report(branch, skills, prs, lines, generated):
    cut = [pr for pr in prs if pr["branch"] == branch]
    if not cut:
        return ["  not merged yet"]
    if len(cut) > 1:
        raise Unavailable(f"{branch} names more than one merged PR: {', '.join(sorted(link(pr) for pr in cut))}")
    merged = outcomes.parse_time(cut[0]["merged"])
    window = min(generated - merged, timedelta(days=COMPARISON_DAYS))
    days = fmt(round(Fraction(window.total_seconds() / 86400), 1))
    settles = merged + timedelta(days=COMPARISON_DAYS + outcomes.FOLLOW_UP_DAYS)
    groups = cohorts(prs, lines, merged, window)
    # Each PR's follow-ups settle from its own merge, which can come well after its review in the window.
    unsettled = sum(not settled(pr) for side in ("before", "after") for pr in groups[side])
    if generated < settles:
        status = f"open until {settles:%Y-%m-%d}"
    elif unsettled:
        status = (f"open: {unsettled} PR{'s' * (unsettled != 1)} in its cohorts "
                  f"{'have' if unsettled != 1 else 'has'} follow-ups that have not settled")
    else:
        status = f"final (the {COMPARISON_DAYS}-day window has closed and its cohorts' follow-ups have settled)"
    out = [f"  merged {cut[0]['merged']} ({link(cut[0])})", f"  status: {status}",
           f"  a PR is after when every kit-review lens line on its branch (renames followed) was logged in the {days} "
           f"days after it, and before when every one was logged in the {days} days before it; the install lag after "
           "the merge is not seen, so a PR reviewed on the old skills just after it counts as after",
           f"  cohorts: after {len(groups['after'])}, before {len(groups['before'])}, transition {len(groups['transition'])} "
           f"(lens lines on both sides), unobserved {len(groups['unobserved'])} (no lens lines), older {len(groups['older'])} "
           f"(lens lines before the window), later {len(groups['later'])} (lens lines after the window)"]

    def both(observed, value):
        return [measure(groups[side], observed, value) for side in ("before", "after")]

    escapes = both(settled, confirmed_escapes)
    out.append("  " + metric_line("confirmed escapes per PR", *escapes))
    out.append("  " + metric_line("fix or revert candidates per PR (unjudged)", *both(settled, lambda pr: len(pr["follow_ups"]))))
    for phase in PHASES:
        out.append("  " + metric_line(f"{phase} output tokens per PR", *both(with_phases, lambda pr: spent(pr, phase, "out"))))
        out.append("  " + metric_line(f"{phase} active minutes per PR", *both(with_phases, lambda pr: spent(pr, phase, "minutes"))))
    minutes = both(with_phases, lambda pr: sum(spent(pr, phase, "minutes") for phase in PHASES))

    def confirmed_findings(pr, name=None):
        return sum(e["confirmed"] for e in lines[id(pr)] if name in (None, e["name"]))

    findings = both(lambda pr: True, confirmed_findings)
    unobserved = len(groups["unobserved"])
    out.append(f"  confirmed findings per PR, all lenses: before {ratio(*findings[0][:2])}; after {ratio(*findings[1][:2])}; "
               f"not observed: {unobserved} PR{'s' * (unobserved != 1)} with no lens lines, in neither cohort")
    for name in sorted({e["name"] for side in ("before", "after") for pr in groups[side] for e in lines[id(pr)]}):
        per_lens = both(lambda pr: True, lambda pr: confirmed_findings(pr, name))
        out.append(f"  confirmed findings per PR, {name}: before {ratio(*per_lens[0][:2])}; after {ratio(*per_lens[1][:2])}")
    out.append(f"  verdict: {verdict(skills, groups, escapes, minutes, findings)}")
    return out


def window_start(cuts_path, outcome_paths):
    """The days the cuts' outcomes are read over (see the docstring); exits 2, printing nothing, when an outcome file
    can't be read, since a merge missed there would read as a cut not merged yet."""
    try:
        branches = {cut[0] for _, cut in read_cuts(cuts_path) if isinstance(cut, tuple)}
    except Unavailable as error:
        print(f"unavailable: {error}", file=sys.stderr)
        return 0
    merges = {}
    for path in outcome_paths:
        try:
            data = json.load(open(path))
            for pr in data.get("prs", []) + data.get("earlier_prs", []):
                if pr.get("branch") in branches and pr.get("merged"):
                    if not zoned_time(pr["merged"]):
                        raise ValueError(f"PR {pr.get('repo')}#{pr.get('number')}: merged has no timezone")
                    merges.setdefault(pr["branch"], []).append(outcomes.parse_time(pr["merged"]))
        except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError) as error:
            print(f"unavailable: {path}: {type(error).__name__}: {error}", file=sys.stderr)
            return 2
    if merges:
        times = [t for found in merges.values() for t in found]
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        # A day past the settle time, since outcomes.py reads whole days in UTC up to its end day.
        until = min(max(times) + timedelta(days=COMPARISON_DAYS + outcomes.FOLLOW_UP_DAYS + 1), tomorrow)
        if branches - merges.keys():  # a cut merged since the last run is found only by reading up to now
            until = tomorrow
        print(f"{min(times) - timedelta(days=COMPARISON_DAYS):%Y-%m-%d} {until:%Y-%m-%d}")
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
        lines = review_lines(prs, read_quality(quality_path))
        input_error = None
    except Unavailable as error:
        input_error = str(error)
    status = 0
    for number, cut in cuts:
        if isinstance(cut, str):
            print(f"cut list line {number}: unavailable: {cut}")
            status = 2
            continue
        print(f"cut {cut[0]} {cut[1]}:")
        try:
            if input_error:
                raise Unavailable(input_error)
            print("\n".join(report(*cut, prs, lines, generated)))
        except Unavailable as error:
            print(f"  unavailable: {error}")
            status = 2
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
