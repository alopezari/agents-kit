---
name: kit-review
description: Adversarial multi-lens review of your own diff before it goes to a human, using focused reviewers and a second model family, then verifying every finding before acting on it. Use before opening or updating a pull request, before declaring a non-trivial change done, or when asked to review the current branch.
effort: high
---

# Review

When `~/.agents/bin/phase switches` lists `review`, say so and skip, unless the user asked for it by name. When it lists `second-model`, or `codex-review` or `claude-review` without `(inactive: …)` after it, run only same-model lenses: the report's first line says `cross-model: switched off`, and `Not run: cross-model, <that phase> switched off by the user`.

## 1. Scope the diff

- Base: `python3 ~/.agents/hooks/review_stamp.py base`. Review the diff from `git merge-base HEAD <base>`, plus untracked files.
- When the build report has no handoff-check lines, or says the builder couldn't read the file, run `handoff-check.md` next to this file on the change and fix what it finds first, unless this session built the change and ran it. A `not checked` line is a gap: name it in the goal.
- Goal: the spec's goal and acceptance criteria (`~/.agents/skills/kit-spec/path.sh`), else one or two sentences. For a check that stops something, say whom: an honest mistake, a careless model or user, or a deliberate attacker.
- Run `~/.agents/bin/triage` and do what it selects (tier, lenses, cross-model share, time budget). Add a lens only for a risk you can name, and say so in the report.

## 2. Run the lenses

Lens texts are in `lenses.md` next to this file. Low tier: you, one pass, with the review guide. Standard: a subagent per selected lens, in parallel, and a cross-model pass on Correctness. High: a subagent and a cross-model pass per lens. Past triage's time budget, review the riskiest part and say what you left out.

Get verify green (kit-validate step 0's verify check, unless `verify` is off). Commit the change before the first reviewer runs. When `python3 ~/.agents/hooks/review_stamp.py needs-validate` exits 0 and `validate` isn't off, or kit-validate sent you, run its steps 1 to 4 on that commit beside the lenses. In that case, until every lens, the cross-model pass and that round's checks have finished, nobody edits the change's files (code and tests), you included; kit-validate's step 2 setup isn't an edit.

Brief each reviewer with the lens text, base ref, goal, spec path (its Change map starts the Correctness tables) and: *Report only findings you traced. Trace each one through the code to where it fails, and report it with its file:line, the failing scenario, the trace that reaches it and a severity. Severity is one of: Important, Nit or Pre-existing. Important is a defect the change introduces, or makes reachable, whose consequence someone would have to act on in this change: a wrong result, lost or exposed data, a crash or hang, a check or test that passes when it should fail, or text that states something false about the behavior. A consequence that is only style, naming, a wording preference or an input no caller sends is a Nit; list at most three Nits, after the findings. Pre-existing is a defect already on the base branch, neither introduced nor newly reached by the change. A suspicion you could not trace is not a finding. List at most three, only those that would be Important if true, one line each with what would settle it, under a last heading, Suspected, not traced. Report a defect as a class: search the change for every other place with the same pattern and list each file:line under that one finding.* Reviewers never edit files.

The repo's review guide, `~/.agents/repos/$(~/.agents/bin/repo-name)/review.md`, binds every reviewer and wins over this skill: `bundle.sh` and the `kit:review-*` agents read it; give a general subagent its path.

Spawn each lens as `kit:review-<lens>` (`kit:review-correctness`, `kit:review-ux-a11y-i18n`), else a general subagent given the lens text; `bundle.sh` takes the heading (`Correctness`, `"Performance and scale"`). Give Maintainability the whole output of `~/.agents/bin/structure-facts <base>`, `not measured` lines included (`bundle.sh <base> Maintainability` appends it).

Correctness runs at every tier; its tables go into the report. Run `python3 ~/.agents/hooks/stop_checks.py verify` when `~/.agents/repos/<repo>/verify` exists or the change edits tests: each `warning:` line is a Tests finding to verify.

### Cross-model reviewer

Unless switched off, have the support role read each lens triage sends it, through `~/.agents/bin/support-run`, which runs the reviewer the user set (`~/.agents/bin/phase roles` prints it) read-only. Exit 3 means the reading is switched off: skip it as above. Any other non-zero exit is a failed reviewer: report what it said and go on; a `warning: support is …` line means support is your own harness, so the pass isn't from another model family: say so under `Not run:`. For a very large diff, split it by directory and review the riskiest parts.

Start it in the background (`run_in_background`) once committed; it can take ten minutes. Read only `## Found` (its tables, findings, Nits and suspicions) and the error file's `warning:` lines, which a pass that answered still prints (a same-harness support, a reviewer conversation left holding the prompt: tell the user); no `## Found` means the pass failed: read the error file and report a failed reviewer.
```bash
out=$(mktemp "${TMPDIR:-/tmp}/support-review.XXXXXX")   # background command:
~/.agents/skills/kit-review/bundle.sh <base> Correctness "<goal>" | ~/.agents/bin/support-run > "$out" 2> "$out.err"
# once it has ended:
awk '/^## Found$/ { section = "" } { section = section $0 "\n" } END { if (section ~ /^## Found/) printf "%s", section }' "$out"
grep '^warning:' "$out.err" || true
```

## 3. Verify every finding

1. Reproduce it: trace the path, or better, run a failing test (outside the tree while a first round runs).
2. One verdict, on evidence you observed: **Confirmed** (failing test, output, or file:line trace), **Rejected** (where it's handled, or proof it can't happen, including a bypass only an actor outside the check's threat model would write) or **Uncertain** (the concern, and what would settle it). A line under `Suspected, not traced` is verified the same way: confirmed, it's a finding rated Important, Nit or Pre-existing by the evidence; rejected, it goes on the `Rejected:` line; else it's an uncertain finding, since a possible Important defect is not dropped in silence. A verdict without evidence is Uncertain. Each counts as a finding in step 4's log. Findings reported by two reviewers need evidence too. Pre-existing needs `git show <merge-base>:<file>` to have it and the change not to make it reachable.
3. With kit-validate's first round alongside, stay read-only until every lens, the cross-model pass and its checks have finished. Then fix the confirmed findings and the failed checks in one batch and commit it; otherwise fix each once verified. Fix confirmed Important findings minimally, with the failing test when there is one, and at most five confirmed Nits (or the guide's cap), dropping the rest from the report. A fixed Nit goes on a `Fixed (nit):` line (`Fixed (re-check nit):` when a re-check found it), so the PR and the decision page count it apart from the defects. Don't fix a confirmed Pre-existing finding: it goes on `Pre-existing:` and to the user at the end of your reply, and stays Pre-existing in later rounds.

   Before committing the fixes, record each confirmed Important finding you fix as a review eval case, at every tier:
   ```bash
   ~/.agents/review-mining/eval.py add --source review --checkout . --sha <sha> --base <reviewed base> \
     --lens <the finding's lens> --goal "<the goal the reviewers got>" --file <path> --line <n> --summary "<the defect in one sentence>"
   ```
   `<sha>` is the commit the reviewers read: the one step 2 commits before the first reviewer, or step 4's pre-fix commit. `<reviewed base>`: `git merge-base <sha> <base>` on the first pass; on a re-check, the commit the previous pass reviewed, the base its re-check bundle used. The lens is its `lenses.md` heading (`Correctness` on a re-check); file and line from `git show <sha>:<file>`, not in the fixed tree. A finding reported as a class is one case, at the first location it lists. Recorded means `eval.py: added a bug case` or `that case is already in`; otherwise (no commit reviewed, or `eval.py add` failed) the report's `Not run:` line names each finding not recorded and why: `Not run: eval case for <finding>: <why>`.

   When the change fixes or reverts a bug a merged change introduced, and that change's review didn't report it, run once, with the file and line as they are at `git merge-base HEAD <base>`:
   ```bash
   ~/.agents/review-mining/eval.py escape --checkout . --at <merge-base> --file <path> --line <n> \
     --lens <lens that should have caught it> --summary "<the defect in one sentence>"
   ```
   It prints the commit that last wrote the line and its recorded cases. Check that this commit introduced the defect or made it reachable, then run the same command again with `--record`. When one of the cases it lists is this bug, it's already in: record nothing, with no `Not run:` line. If that commit only wrote a nearby line, or a later change broke it, use `eval.py add --source escape` at the commit that did, with its first parent as the base and the file and line from `git show <that commit>:<file>`, or leave it. A case not recorded goes on `Not run: eval case for <bug>: <why>`.
4. Put uncertain findings in front of the human; never silently fix or drop them.

## 4. Re-check and report

After the fixes, run the user's number of re-check rounds, then stop, clean or not: `~/.agents/bin/phase review-rounds` (`1 (default)` when unset; on exit 1, say the store is unreadable and run 1). At `0`, skip items 1 and 2, though a batch that holds the validation's fixes still gets item 1 once.

Each round runs items 1 and 2 at the same time, then item 3; the last round's fixes go to no reviewer. Before each round, rewrite a decided-findings file in your scratch directory: the Fixed, Rejected, Open and Pre-existing lines so far with evidence, and the dropped Nits.

A re-check reads only the fixes, from the last commit before them. Round 1's base is the commit the first pass read; commit what each round reviewed before fixing it. A fix after the last round (while validating, or on an open PR, where the pushed head serves) is re-checked from a commit made before it, and a later re-check does not read the last round's own fixes again. With no such commit, re-check the whole change and say so in the report.

1. **Same model, the fixes only.** A Correctness reviewer with fresh context: `kit:review-correctness`, or a general subagent given the lens text; on the Low tier, yourself. Brief it as step 2 does, with the PR's base branch, the fixes named in the goal, and: *Review only the fixes: `git diff <the round's base>` plus the untracked files, whether or not the fixes are committed. Report a defect the fixes introduce or expose, wherever it shows (an unchanged caller counts). Fill the lens's tables only for what the fixes touch. The findings in `<decided-findings file>` were already decided: report only a new instance at another location or a regression a fix introduced. Say so when you have no findings.* Reviewed with no findings: the re-check's row in `## Lenses`, with 0 findings. Skipped, because nothing was fixed since the previous pass: the round runs neither re-check, no row and no log line, and `Not run:` reads `re-check round <n>: skipped, nothing was fixed since the previous pass`. Failed (no answer, or one with neither findings nor a statement that there are none): you re-check the fixes, the row holds what it found, and `Not run:` reads `re-check round <n>, <reviewer>: failed, <why>`.
2. **Cross-model, the fixes only**, when step 2 ran one: one Correctness re-check, never the whole change, even on High. Skipped with item 1 when nothing was fixed. Name the findings addressed and the PR's base branch in the goal, and pipe this bundle into `~/.agents/bin/support-run`, as step 2 does:
   ```bash
   ~/.agents/skills/kit-review/bundle.sh <the round's base> Correctness "<goal; fixes for: …>" <decided-findings file>
   ```
3. **No round past the cap.** Verify as in step 3. Fix only confirmed, Important, cheap findings, each with a test, and before committing, record it as a review eval case as step 3 says, with the round's commit and base. A confirmed Pre-existing finding goes on its line and a confirmed Nit is dropped; everything else goes under Open, where one that needs another round asks for a different design.

The stop hook re-runs `verify`. Then record the review:

```bash
python3 ~/.agents/hooks/review_stamp.py write
```

Log every lens that ran, cross-model included, one outcome per finding by what became of it: `fixed`, `wrong` (rejected: can't happen), `intentional` (rejected: deliberate or outside the threat model), `minor` (confirmed Nit dropped), `pre-existing`, `open` (confirmed, left Open), `uncertain`. They sum to the findings, and fixed, minor, pre-existing and open to the confirmed; omit zeros; with none, `--outcomes fixed=0`:

```bash
~/.agents/bin/quality-log lens <name> --findings <N> --confirmed <M> --secs <S> --model <claude-code|codex|antigravity> [--shared <K>] \
  --outcomes fixed=<N>,wrong=<N>,intentional=<N>,minor=<N>,pre-existing=<N>,open=<N>,uncertain=<N>
```

A lens both families ran in step 2 gets `--shared` on both rows: how many confirmed findings the other also reported; omit it if the other pass failed or was skipped. Log re-check rounds as `correctness-recheck`, without `--shared`.

Save the report with `~/.agents/bin/reports save review <file>` (with `<file>` a draft kept outside the working tree, where a file counts as part of the change, or left out to pipe the text in) and tell the user as AGENTS.md → Communication asks. Its shape:

```
Review (risk: standard; lenses: correctness, tests; cross-model: antigravity; re-check rounds: 1 (default))
Correctness lens tables: spec, paths, derived data
Fixed:     <finding> — <file:line> — evidence: <failing test or output before the fix> — <test that now covers it>
Fixed (nit): <finding> — <file:line>
Rejected:  <finding> — evidence: <where it's handled, or what disproves it>
Pre-existing: <finding> — <file:line> — evidence: <the line on the base branch>
Open:      <finding> — <uncertain | unfixed after the last re-check: why | needs another round: the design question> — <what would settle it> — If it goes wrong: <what the user would see> — Worst case: <the worst it can do> — Can wait because: <why the merge needn't wait>
Not run:   <lens or reviewer skipped, and why>
Worst catch: <the worst thing this review stopped, as the user would feel it>

## Lenses
| Lens | Model | Findings | Confirmed | Outcomes |
|---|---|---|---|---|
| Correctness | claude-code | 3 | 2 | fixed=2, wrong=1 |
| Correctness | antigravity | 2 | 1 | fixed=1, wrong=1 |
```

One row per lens and family, with the logged counts; a first-pass reviewer that failed or was skipped keeps its row (`not run: <why>`, then `—`), and a re-check is recorded as step 4's item 1 says. ` — Blocking: yes` marks only a finding the merge must wait for (verdict: Not ready).
