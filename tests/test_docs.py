#!/usr/bin/env python3
"""bin/docs renders docs/framework.md whole: every table in it stays one table, and only the files in bin/ are tools.
It also pins the skill text the reference and the build rely on: the verify verdicts, the handoff check and the
commands that record review eval cases."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import importlib.machinery
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True  # loading bin/docs would leave bin/__pycache__ behind
_loader = importlib.machinery.SourceFileLoader("docs", os.path.expanduser("~/.agents/bin/docs"))
docs = importlib.util.module_from_spec(importlib.util.spec_from_loader("docs", _loader))
_loader.exec_module(docs)

lines = docs.render().splitlines()
SEPARATOR = re.compile(r"^\|[-:| ]+\|$")
# A blank line ends a markdown table: a row after it, with no header separator below it, renders as a paragraph.
split = [f"line {n + 3}: {lines[n + 2][:60]}" for n in range(len(lines) - 2)
         if lines[n].startswith("|") and lines[n + 1] == "" and lines[n + 2].startswith("|")
         and not (n + 3 < len(lines) and SEPARATOR.match(lines[n + 3]))]
print(("FAIL a blank line splits a table in docs/framework.md:\n     " + "\n     ".join(split)) if split
      else "ok   no blank line splits a table in docs/framework.md")

# A header line that starts like a usage line (`~/…`, `name <arg>`) ends the summary there: bin/evidence lost its end.
cut = [f"{name}: …{summary[-50:]}" for name, summary, _ in docs.tools() if not summary.endswith((".", ")", "`", ":"))]
print(("FAIL a tool's summary stops mid-sentence in docs/framework.md:\n     " + "\n     ".join(cut)) if cut
      else "ok   every tool's summary ends where a sentence does")

# A stray bin/__pycache__ (a test that imported a tool) crashed the tools table with IsADirectoryError.
kit, docs.KIT = docs.KIT, tempfile.mkdtemp(prefix="agents-test-docs-")
os.makedirs(os.path.join(docs.KIT, "bin", "__pycache__"))
with open(os.path.join(docs.KIT, "bin", "a-script"), "w") as fh:
    fh.write("#!/bin/bash\n# Does one thing.\n")
try:
    listed = [row[0] for row in docs.tools()]
    stray = None if listed == ["a-script"] else f"listed {listed}"
except OSError as error:
    stray = f"{type(error).__name__}: {error}"
finally:
    shutil.rmtree(docs.KIT)
    docs.KIT = kit
print(f"FAIL a folder in bin/ breaks the tools table: {stray}" if stray else "ok   a folder in bin/ is not a tool")

# A green verify leaves one of three stamps. A skill line that asks only for `--kind verify` runs verify again on a change
# that already has its verdict, and never says which test runs the agent still owes.
one_kind = []
for skill in sorted(os.listdir(os.path.join(docs.KIT, "skills"))):
    path = os.path.join(docs.KIT, "skills", skill, "SKILL.md")
    if os.path.isfile(path):
        with open(path) as fh:
            one_kind += [f"skills/{skill}/SKILL.md:{n}" for n, line in enumerate(fh, 1) if "--kind verify`" in line
                         and not ("--kind verify-empty`" in line and "--kind verify-partial`" in line and "`not run:`" in line)]
print(("FAIL a skill checks the verify stamp without the stamps of a pass that checked nothing or didn't run every check, "
       "or without naming the `not run:` lines:\n     " + "\n     ".join(one_kind)) if one_kind
      else "ok   every skill that checks the verify stamp knows its three kinds")
described = "\n".join(lines)
unnamed = [said for said in ("`not run:` for a related test run that gave no verdict", "\"verify didn't run every check\"",
                             "a missing test runner with related tests to run is reported as `not run:`") if said not in described]
print(("FAIL docs/framework.md doesn't say:\n     " + "\n     ".join(unnamed)) if unnamed
      else "ok   docs/framework.md names the `not run:` line and the pass that didn't run every check")

# The builder and a session building itself run one checklist before the review; a command or kit path in it that
# doesn't exist sends every build to a dead step.
def read(path):
    with open(os.path.join(docs.KIT, path)) as fh:
        return fh.read()


def section(text, heading):
    start = text.find(heading)
    if start < 0:
        return f"(no heading {heading!r})"
    end = text.find("\n## ", start + len(heading))
    return text[start:end if end >= 0 else None]


handoff = read("skills/kit-review/handoff-check.md")
must_say = ["## Text that lies", "## Every path and every reader", "## Edge inputs", "## Logic against the criteria",
            "## Tests that can fail", "## Tests that are missing", "## Failures not read as empty",
            "`done`", "`does not apply`", "`not checked`",
            "python3 ~/.agents/hooks/review_stamp.py base", "git merge-base HEAD", "git ls-files --others --exclude-standard",
            "run the related tests again", "never replaces the review"]
gaps = [f"doesn't say {said!r}" for said in must_say if said not in handoff]
if "- Edge inputs:" not in read("skills/kit-review/lenses.md"):
    gaps.append("points at the Correctness lens's `Edge inputs` line, which lenses.md no longer has")
gaps += [f"names {path}, which isn't in the kit" for path in sorted(set(re.findall(r"~/\.agents/([\w./-]*\w)", handoff)))
         if not os.path.exists(os.path.join(docs.KIT, path))]
print(("FAIL skills/kit-review/handoff-check.md:\n     " + "\n     ".join(gaps)) if gaps
      else "ok   the handoff check names its seven checks, three report states, whole change, re-run and existing paths")

asked = [f"{where} doesn't say {said!r}" for where, text, said in (
    ("kit-review step 1", section(read("skills/kit-review/SKILL.md"), "## 1. Scope the diff"),
     "When the build report has no handoff-check lines"),
    ("kit-spec Afterwards", section(read("skills/kit-spec/SKILL.md"), "## Afterwards"),
     "`~/.agents/skills/kit-review/handoff-check.md`"),
) if said not in text]
print(("FAIL a session building itself isn't sent to the handoff check:\n     " + "\n     ".join(asked)) if asked
      else "ok   kit-review step 1 and kit-spec's Afterwards send a session building itself to the handoff check")

# kit-review records the bugs it fixes as review eval cases, and follow-pr, kit-review, kit-validate and kit-ship the ones
# that escaped a review. A flag eval.py doesn't take fails every recording, a line from the fixed tree scores a reviewer
# that found the bug as missing, and an escape recorded at a commit that didn't bring the bug in scores a miss forever.
review_skill = read("skills/kit-review/SKILL.md")
review_step3, review_step4 = section(review_skill, "## 3. Verify every finding"), section(review_skill, "## 4. Re-check")
follow_pr, monthly = read("skills/kit-follow-pr/SKILL.md"), read("review-mining/run.sh")
ship_skill, validate_skill = read("skills/kit-ship/SKILL.md"), read("skills/kit-validate/SKILL.md")
feeders = [f"{where} doesn't say {said!r}" for where, text, said in (
    ("kit-review step 3", review_step3, "--source review"),
    ("kit-review step 3", review_step3, "at every tier"),
    ("kit-review step 3", review_step3, "Before committing the fixes"),
    ("kit-review step 3", review_step3, "the commit the reviewers read: the one step 2 commits before the first reviewer"),
    ("kit-review step 3", review_step3, "`git merge-base <sha> <base>`"),
    ("kit-review step 3", review_step3, "the commit the previous pass reviewed, the base its re-check bundle used"),
    ("kit-review step 3", review_step3, "`git show <sha>:<file>`, not in the fixed tree"),
    ("kit-review step 3", review_step3, "A finding reported as a class is one case, at the first location it lists"),
    ("kit-review step 3", review_step3, "the report's `Not run:` line names each finding not recorded and why"),
    ("kit-review step 3", review_step3, "`eval.py: added a bug case`"),
    ("kit-review step 4", review_step4, "record it as a review eval case as step 3 says"),
    ("kit-follow-pr", follow_pr, "--source escape"),
    ("review-mining/run.sh", monthly, "escape recall is how often the reviewer rediscovers known escapes"),
    ("review-mining/run.sh", monthly, "review-caught recall is a regression check on a set biased toward what the "
                                      "reviewers already find"),
    ("review-mining/run.sh", monthly, "neither is the review's overall miss rate"),
    ("docs/framework.md", described, "kit-review records from the bugs it fixes"),
    ("docs/framework.md", described, "follow-pr records from the bugs that escaped it"),
    ("docs/framework.md", described, "kit-validate records for a defect the review read without reporting"),
    ("docs/framework.md", described, "kit-ship records after a failed post-merge check"),
    ("docs/framework.md", described, "kit-review records for a bug a merged change introduced"),
    ("review-mining/run.sh", monthly, "by kit-validate for a defect the review read without reporting"),
    ("review-mining/run.sh", monthly, "by kit-review for a bug a merged change introduced"),
    ("review-mining/run.sh", monthly, "by kit-ship after a failed post-merge check"),
    ("kit-review step 3", review_step3, "Check that this commit introduced the defect or made it reachable, then run the "
                                        "same command again with `--record`"),
    ("kit-review step 3", review_step3, "When one of the cases it lists is this bug, it's already in: record nothing"),
    ("kit-review step 3", review_step3, "with its first parent as the base and the file and line from "
                                        "`git show <that commit>:<file>`"),
    ("kit-validate", validate_skill, "once that pass has finished, every lens and the cross-model pass"),
    ("kit-review step 2", review_skill, "In that case, until every lens, the cross-model pass and that round's checks have finished, nobody edits the change's files"),
    ("kit-review step 3", review_step3, "Then fix the confirmed findings and the failed checks in one batch"),
    ("kit-review step 4", review_step4, "a batch that holds the validation's fixes still gets item 1 once"),
    ("kit-validate", validate_skill, "With a review whose first pass is still running, join it"),
    ("kit-validate", validate_skill, "With no current review (none yet, or a stamp a later edit made stale), run kit-review"),
    ("kit-validate", validate_skill, "If validating led to code changes after the review's fix batch, or in a run alone"),
    ("docs/framework.md", described, "V --> FX"),
    ("kit-validate", validate_skill, "only when that commit holds the defect and the base doesn't"),
    ("kit-validate", validate_skill, "or the base already had it (a pre-existing bug), record nothing"),
    ("kit-validate", validate_skill, "A defect the review reported is no escape"),
    ("kit-validate", validate_skill, "It counts as recorded only when the command prints `eval.py: added a bug case`"),
    ("kit-review step 3", review_step3, "and that change's review didn't report it"),
    ("kit-ship", ship_skill, "a defect of the merged change (not the environment, a flaky step or another change, nor "
                             "one its review reported)"),
    ("kit-ship", ship_skill, "Fetch first (`git fetch origin`)"),
    ("kit-ship", ship_skill, "A rebase merge's merge commit is only the PR's last commit"),
    ("kit-ship", ship_skill, "name a case you couldn't record, with why, in a line under the results table"),
) if said not in " ".join(text.split())]  # run.sh's prompt wraps its lines
add_help = subprocess.run([sys.executable, os.path.join(docs.KIT, "review-mining", "eval.py"), "add", "--help"],
                          capture_output=True, text=True).stdout
bug_case_flags = {"--checkout", "--sha", "--base", "--lens", "--goal", "--file", "--line", "--summary"}
if ship_skill.find("eval.py add --source escape") > ship_skill.find("run `~/.agents/bin/prune-merged`"):
    feeders.append("kit-ship records a post-merge escape after prune-merged, which can remove the worktree it runs in")
for where, text, source in (("kit-review", review_skill, "review"), ("kit-follow-pr", follow_pr, "escape"),
                            ("kit-ship", ship_skill, "escape"), ("kit-validate", validate_skill, "escape")):
    commands = re.findall(r"review-mining/eval\.py add .*?(?=\n\s*```)", text, re.S)
    if not commands:
        feeders.append(f"{where} has no `eval.py add` command")
    for command in commands:
        flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", command))
        feeders += [f"{where} gives eval.py add {flag}, which it doesn't take" for flag in sorted(flags)
                    if not re.search(rf"(?<![\w-]){flag}(?![\w-])", add_help)]
        feeders += [f"{where}'s eval.py add leaves out {flag}" for flag in sorted(bug_case_flags - flags)]
        if re.findall(r"--source\s+(\S+)", command) != [source]:
            feeders.append(f"{where}'s eval.py add doesn't pass --source {source}")
escape_help = subprocess.run([sys.executable, os.path.join(docs.KIT, "review-mining", "eval.py"), "escape", "--help"],
                             capture_output=True, text=True).stdout
escape_commands = re.findall(r"review-mining/eval\.py escape .*?(?=\n\s*```)", review_skill, re.S)
if not escape_commands:
    feeders.append("kit-review has no `eval.py escape` command")
for command in escape_commands:
    flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", command))
    feeders += [f"kit-review gives eval.py escape {flag}, which it doesn't take" for flag in sorted(flags)
                if not re.search(rf"(?<![\w-]){flag}(?![\w-])", escape_help)]
    feeders += [f"kit-review's eval.py escape leaves out {flag}"
                for flag in sorted({"--checkout", "--at", "--lens", "--file", "--line", "--summary"} - flags)]
print(("FAIL the review eval feeders:\n     " + "\n     ".join(feeders)) if feeders
      else "ok   kit-review records the bugs it fixes, and follow-pr, kit-review, kit-validate and kit-ship the escapes, "
           "with flags eval.py takes and the checks that keep a wrong case out, and the monthly job and "
           "docs/framework.md read the two sources apart")
SIBLING = re.compile(r"`([\w-]+\.md)` (?:next to this file|in this skill's directory)")
dangling = []
for skill in sorted(os.listdir(os.path.join(docs.KIT, "skills"))):
    folder = os.path.join(os.path.join(docs.KIT, "skills"), skill)
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if name.endswith(".md"):
            dangling += [f"skills/{skill}/{name} sends the agent to {ref}, which isn't next to it"
                         for ref in SIBLING.findall(read(f"skills/{skill}/{name}"))
                         if not os.path.isfile(os.path.join(folder, ref))]
print(("FAIL a skill names a reference file it doesn't have:\n     " + "\n     ".join(dangling)) if dangling
      else "ok   every reference file a skill sends the agent to is next to it")
sys.exit(1 if split or cut or stray or one_kind or unnamed or gaps or asked or feeders or dangling else 0)
