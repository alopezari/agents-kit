---
name: kit-review
description: Adversarial multi-lens review of your own diff before it goes to a human, using focused reviewers and a second model family, then verifying every finding before acting on it. Use before opening or updating a pull request, before declaring a non-trivial change done, or when asked to review the current branch.
effort: high
---

# Review

Review your own change the way a skeptical senior reviewer would, before a human spends time on it. The goal is to find real defects; step 3 separates them from false alarms.

When `~/.agents/bin/phase switches` lists `review`, the user switched this phase off: say so in a line and skip it, unless they asked for it by name. With `second-model` listed, or the phase of the reviewer you'd call (`codex-review` when you run on a Claude model, `claude-review` on an OpenAI model), run no cross-model reviewer, whatever the tier (triage then says `cross-model: none (<that phase> switched off)`): the same-model lenses only, `cross-model: switched off` in the report's first line and `Not run: cross-model, <that phase> switched off by the user` in the report. When triage can't tell which harness runs it, it adds `(unless the reviewer is off: <phases>)`: check the phase of the reviewer you'd call yourself.

Two things make review work:

1. **Focus.** One reviewer checking everything finds the obvious. Several reviewers, each with one lens, find more.
2. **Independence.** The author's model shares the author's blind spots. A reviewer from another model family, and evidence from running the code, catch what the author can't.

## 1. Scope the diff

- Base: `python3 ~/.agents/hooks/review_stamp.py base` prints it: the branch recorded in `branch.<name>.agentsBase`, else the nearest pushed branch this one is stacked on, else the default branch. It is the base the stamps and triage measure against, so the review covers the same change the PR gate checks. Use `git merge-base HEAD <base>`.
- Review committed and uncommitted changes together: `git diff <merge-base>` plus untracked files.
- When the build report has no handoff-check lines, run `handoff-check.md` next to this file on the change first, and fix what it finds before the lenses run: a session that built the change itself and already ran it doesn't run it again, and a builder that says it could not read the file has not run it. A `not checked` line for one check is a gap, not a pass: name it in the reviewers' goal.
- Goal: if `~/.agents/skills/kit-spec/path.sh` points at an existing file, that spec's goal and acceptance criteria are the goal every reviewer gets. Otherwise, state the goal in one or two sentences.
- For a check that stops something (a guard, validation, permission, rate limit), the goal says who it stops: an honest mistake, a careless model or user, or a deliberate attacker. Without it, reviewers report bypasses the check was never meant to stop, and each round goes to rejecting them.
- Run `~/.agents/bin/triage` in the checkout. It prints the risk tier, the lenses to run with the signal behind each, how much to send cross-model, and a time budget. The tier is the higher of the spec's Risk line and the diff's own, and its `Spec:` line says which decided; a spec never lowers the diff's. Run what it selects. Add a lens it missed only when you can name the risk, and say so in the report.

## 2. Run the lenses

Lens definitions are in `lenses.md` next to this file. Triage picks the lenses; the tier decides who runs them:

| Tier | Reviewer |
|---|---|
| Low | Yourself, one pass, with the review guide below |
| Standard | One subagent per selected lens, in parallel, plus one cross-model pass on Correctness |
| High | One subagent per selected lens, plus a cross-model pass per lens |

Stay within triage's time budget. If a lens would need much longer, review the riskiest part and say what you left out.

On every tier, get verify green first, as kit-validate step 0's verify check says (skipped with `verify` switched off). Commit the change before the first reviewer runs, with or without a cross-model pass: step 4's re-checks use that commit as their base. When the change needs validation (`python3 ~/.agents/hooks/review_stamp.py needs-validate` exits 0) and `validate` isn't switched off, or kit-validate sent you here (its step 0), start kit-validate's first round on that commit at the same time as the lenses: its steps 1 to 4 (plan, environment, full suite, local checks). In that case, until every lens, the cross-model pass and that round's checks have finished, nobody edits the change's files (its code and tests), you included: a check records the tree it started on, so an edit mid-run leaves evidence of content it didn't fully test. Write a reproduction test for a finding outside the working tree until the fix batch (step 3). kit-validate step 2's environment setup (a marked temporary override, a seeded copy of the state) is not an edit to the change: it stays allowed, and kit-validate step 5's cleanup reverts it.

Give each reviewer: the lens text, the base ref, the task or PR goal in one or two sentences, the spec's path when there is one (its Change map is where the Correctness tables start), and this instruction: *Report only findings you traced. Trace each one through the code to where it fails, and report it with its file:line, the failing scenario, the trace that reaches it and a severity. Severity is one of: Important, Nit or Pre-existing. Important is a defect the change introduces, or makes reachable, whose consequence someone would have to act on in this change: a wrong result, lost or exposed data, a crash or hang, a check or test that passes when it should fail, or text that states something false about the behavior. A consequence that is only style, naming, a wording preference or an input no caller sends is a Nit; list at most three Nits, after the findings. Pre-existing is a defect already on the base branch, neither introduced nor newly reached by the change. A suspicion you could not trace is not a finding. List at most three, only those that would be Important if true, one line each with what would settle it, under a last heading, Suspected, not traced. Report a defect as a class: search the change for every other place with the same pattern and list each file:line under that one finding.* Reviewers are read-only and never edit files.

A repository can have a review guide, `~/.agents/repos/$(~/.agents/bin/repo-name)/review.md`, in the user's overlay next to `notes.md`: what failure looks like there, what to skip, a different nit cap. Every reviewer applies it, and it wins over these instructions where they conflict. `bundle.sh` includes it and the `kit:review-*` agents read it themselves; give a general subagent its path, and read it yourself on the Low tier.

In Claude Code with the kit plugin, each lens is an agent type, on Opus at high effort: spawn `kit:review-<lens>`, with triage's name for the lens (`kit:review-correctness`, `kit:review-ux-a11y-i18n`). It already holds the lens text, has no edit tools and leaves out CLAUDE.md, so give it the rest of the list above. `bundle.sh` below takes the lens's heading instead (`Correctness`, `"Performance and scale"`). Where that type isn't listed (Codex, or the plugin off), give a general subagent the lens text too.

When Maintainability is selected, run `~/.agents/bin/structure-facts <base>` once and give its whole output to that reviewer, `not measured` lines included, so it knows which facts are missing: the cognitive complexity and NLOC of each function the change touches at both ends, and the clones it adds. `bundle.sh <base> Maintainability` appends it itself.

The Correctness lens always runs, at every risk level, and its tables go into the saved report. Also run the repo's personal checks when they exist, with `python3 ~/.agents/hooks/stop_checks.py verify`, which runs `~/.agents/repos/<repo>/verify` and stamps a pass. Run it whenever the change edits tests, even without personal checks: it also prints a `warning:` line for each assertion the change removes, loosens or gives a new expected value, and each is a Tests-lens finding to verify.

### Cross-model reviewer

Skipped when `second-model`, or the reviewer's own phase, is switched off (see the top). Otherwise, use the other model family from the model you're running on, with the model and effort the commands below pin, so every reading runs on one known setup.

- **Running on a Claude model →** Codex. Pass the whole change in the prompt; Codex's own command runner can fail in non-interactive runs, and a reviewer that can't read the code returns nothing. A pass takes about ten minutes, so start it as a background command (in Claude Code, `run_in_background`) as soon as the change is committed, and run the same-model lenses meanwhile. When it finishes, read only its `## Found` section (its tables, findings, Nits and suspicions); the rest is its working, and every line read stays in context. No section means the pass failed: read the error file and report it as a failed reviewer, not as no findings:
  ```bash
  out=$(mktemp "${TMPDIR:-/tmp}/codex-review.XXXXXX")   # background command:
  ~/.agents/skills/kit-review/bundle.sh <base> Correctness "<goal>" \
    | codex exec --ephemeral --skip-git-repo-check -s read-only -m gpt-6.1-sol -c model_reasoning_effort=high - > "$out" 2> "$out.err"
  awk '/^## Found$/ { section = "" } { section = section $0 "\n" } END { if (section ~ /^## Found/) printf "%s", section }' "$out"
  ```
  Run it once per lens you send cross-model. For a very large diff, split it by directory and review the riskiest parts.
- **Running on an OpenAI model (Codex) →** Claude, from the same bundle, so it gets the same instructions:
  ```bash
  ~/.agents/skills/kit-review/bundle.sh <base> Correctness "<goal>" \
    | claude -p --model opus --effort high --allowedTools "Read,Grep,Glob,Bash(git diff:*),Bash(git log:*),Bash(git show:*)" \
      --disallowedTools "Edit,Write"
  ```

If the other CLI isn't installed or fails, say so in the report and continue with same-model reviewers. Don't skip the review.

## 3. Verify every finding

Reviewers produce false positives, and a fix for a non-bug is a new bug. For each finding:

1. Reproduce it: read the code path end to end, or better, write or run a test that fails (outside the working tree while a first round runs beside the review, step 2).
2. Give it exactly one verdict, each with evidence you observed, not an argument:
   - **Confirmed**: a failing test or command output, or the file:line trace that reaches the defect.
   - **Rejected**: the file:line where it's already handled, or a test or command that shows the scenario can't happen. A bypass only an actor outside the check's stated threat model would write is rejected with that reason.
   - **Uncertain**: the concern, and the evidence that would settle it.

   A verdict without evidence is uncertain. Forcing this choice beats adding reviewers ([arXiv 2608.18167](https://arxiv.org/abs/2608.18167)).

   Check the severity the same way: a Pre-existing finding is one the base branch already has (`git show <merge-base>:<file>`) and the change doesn't make reachable; otherwise it keeps the reviewer's Important or Nit.
3. When kit-validate's first round runs beside the review (step 2), verify findings and diagnose its failed checks while the others still run, both read-only, and edit nothing until every lens, the cross-model pass and its checks have finished. Then fix the confirmed findings and the failed checks in one batch and commit it. With no first round beside it, fix each finding as soon as it is verified. Fix confirmed Important findings with the smallest change, and add the failing test when there is one. Fix at most five confirmed Nits, the ones worth a reader's time, unless the review guide sets another cap, and drop the rest from the report. A confirmed Pre-existing finding is not fixed in this change: it goes on the report's `Pre-existing:` line and in what you tell the user at the end of your reply, and stays Pre-existing in later rounds.

   Before committing the fixes, record each confirmed Important finding you fix as a review eval case, at every tier: the monthly job replays it against the reviewers, apart from the escapes.
   ```bash
   ~/.agents/review-mining/eval.py add --source review --checkout . --sha <sha> --base <reviewed base> \
     --lens <the finding's lens> --goal "<the goal the reviewers got>" --file <path> --line <n> --summary "<the defect in one sentence>"
   ```
   `<sha>` is the commit the reviewers read: the one step 2 commits before the first reviewer, or for a re-check round the one step 4 commits before fixing. `<reviewed base>` is the base that pass reviewed against: for the first pass, `git merge-base <sha> <base>` with step 1's base; for a re-check round, the commit the previous pass reviewed, the base its re-check bundle used. The lens is its heading in `lenses.md` (`Correctness`, `"Performance and scale"`); a re-check's is `Correctness`. Give the file and line as they are in that commit, from `git show <sha>:<file>`, not in the fixed tree: a fix moves lines, and a case placed off the bug scores a reviewer that found it as a miss. A finding reported as a class is one case, at the first location it lists. A case is recorded only when the command prints `eval.py: added a bug case` or `that case is already in`. When the reviewed state wasn't a commit, or `eval.py add` fails for any reason, the report's `Not run:` line names each finding not recorded and why: `Not run: eval case for <finding>: <why>`.

   When the change under review fixes or reverts a bug that a merged change introduced, and that change's review didn't report it, the bug escaped the review: record it once as an escape, from the merge-base, where the buggy line still is. First find the commit:
   ```bash
   ~/.agents/review-mining/eval.py escape --checkout . --at <merge-base> --file <path> --line <n> \
     --lens <lens that should have caught it> --summary "<the defect in one sentence>"
   ```
   `--at` is `git merge-base HEAD <base>` with step 1's base, and the file and line are as they are there. The command prints the commit that last wrote the line, its title, the place it found and the cases already recorded at that commit, and records nothing. Check that this commit introduced the defect or made it reachable, then run the same command again with `--record`. When one of the cases it lists is this bug, it's already in: record nothing, and it needs no `Not run:` line. When the commit only wrote a nearby line, or a later change broke it elsewhere, record the case at the commit that did, `eval.py add --source escape` with its first parent as the base and the file and line from `git show <that commit>:<file>`, or leave it unrecorded. As above, a case counts as recorded only when the command prints `eval.py: added a bug case` or `that case is already in`, and each one not recorded goes on the `Not run:` line as `Not run: eval case for <bug>: <why>`.
4. Put uncertain findings in front of the human; don't silently fix or drop them.

A line under `Suspected, not traced` is verified the same way. Confirmed, it is a finding from then on, rated Important, Nit or Pre-existing by the evidence. Rejected, it goes on the `Rejected:` line. One you can settle neither way is an uncertain finding, since a possible Important defect is not dropped in silence. Each counts as a finding in step 4's log, with the outcome its verdict gives.

Findings reported by two independent reviewers, or by both model families, deserve extra attention but still need verification.

## 4. Re-check and report

After fixes, run the user's number of re-check rounds, then stop. After a batch that holds the validation's fixes (step 3), the rounds re-check the whole batch, and kit-validate re-runs the checks its stamp needs once, on the final code (its step 0). Every cross-model pass finds something narrower than the last, so rounds never come back clean; the cap is a fixed number, not a clean pass. Read it with `~/.agents/bin/phase review-rounds`: it prints the number and where it's set, `1 (default)` when the user set nothing, and only the user sets it. When it exits 1, the store is unreadable: say so in the report and run 1 round. At `0`, skip items 1 and 2: the review ends with the first pass and its fixes, though a batch that holds the validation's fixes still gets item 1 once, since the validation's own re-check (its step 5) leaves them to this one. Each round runs items 1 and 2 at the same time, then verifies and fixes as in item 3; the fixes of one round are what the next round's re-checks review, and the last round's go to no reviewer. Before each round, write the report's Fixed, Rejected, Open and Pre-existing lines so far, each with its evidence, and the Nits dropped past the cap, to a file in your scratch directory, rewritten each round, so its re-checks don't raise them again.

A re-check reads only the fixes, from the last commit before them: its base. Round 1's base is the commit the first pass read (step 2). Commit what a round's re-checks reviewed before fixing their findings: that commit is the next round's base. A fix made after the last round (while validating, or on an open PR) is re-checked from the last commit before that fix: commit what is there before fixing, and on an open PR the pushed head serves. A later re-check does not read the last round's own fixes again. When no commit holds the change as it was before the fix (a session resumed with the fix already mixed into uncommitted work), re-check the whole change and say so in the report.

1. **Same model, the fixes only.** A Correctness reviewer with fresh context re-checks the fixes, so the session that wrote them doesn't judge them: `kit:review-correctness`, or a general subagent given the lens text where that type isn't listed. On the Low tier the session is the only reviewer, so it re-checks the fix diff itself, by the same rules. Brief the reviewer as step 2 does, with the PR's base branch (the one Pre-existing is judged against), the fixes named in the goal, and this scope: *Review only the fixes: `git diff <the round's base>` plus the untracked files, whether or not the fixes are committed. Report a defect the fixes introduce or expose, wherever it shows (an unchanged caller counts). Fill the lens's tables only for what the fixes touch, and don't assess the rest of the change again. The findings in `<decided-findings file>` were already decided: don't report them again, nor a known finding that is still there, only a new instance at another location or a regression a fix introduced. Say so when you have no findings.* A fix can break what the first pass cleared, and this pass is what sees it. The report tells three outcomes apart. Reviewed with no findings: the re-check's row in `## Lenses`, with 0 findings. Skipped, because nothing was fixed since the previous pass: the round runs neither re-check and gets no row and no log line, and `Not run:` reads `re-check round <n>: skipped, nothing was fixed since the previous pass`. Failed (no answer, or one with neither findings nor a statement that there are none): the session re-checks the fix diff itself, the row holds what it found, and `Not run:` reads `re-check round <n>, <reviewer>: failed, <why>`, which leaves the merge to the owner on the decision page.
2. **Cross-model, the fixes only.** When a cross-model pass ran in step 2, send one Correctness re-check to the other model family, scoped to the fixes and the code they touch: never the whole change again, even on the High tier. Skipped with item 1 when nothing was fixed. `bundle.sh` adds every untracked file whatever the base, which is why step 2 commits the change first. Run step 2's command with the round's base, naming in the goal the findings the fixes address and the PR's base branch, the one Pre-existing is judged against; its merge-base with HEAD is that commit, so the bundle holds the fixes with their surrounding lines:
   ```bash
   ~/.agents/skills/kit-review/bundle.sh <the round's base> Correctness "<goal; fixes for: …>" <decided-findings file>
   ```
   Running on an OpenAI model, pipe that same bundle into step 2's `claude -p` command.
3. **No round past the cap.** Verify the re-check's findings as in step 3. Fix only those confirmed, Important and cheap, each with a test, and before committing each fix, record it as a review eval case as step 3 says, with the round's commit and base; after the last round, don't send those fixes back to a reviewer. A confirmed Pre-existing finding goes on the `Pre-existing:` line as in step 3, and a confirmed Nit is dropped; everything else goes under Open in the report for the human to decide at PR review. A finding that would need another round to settle is a sign the change needs a different design, not another pass: say so under Open.

The stop hook re-runs `verify` when you finish; run it by hand (`python3 ~/.agents/hooks/stop_checks.py verify`) only when you need its output before continuing. Then record the review; opening a PR is blocked until the stamp matches the current change, and any later edit invalidates it:

```bash
python3 ~/.agents/hooks/review_stamp.py write
```

Log every lens that ran, the cross-model passes included, confirmed meaning a finding that survived step 3. The monthly job uses this to retire lenses that never pay off, and the outcomes to measure each reviewer's noise: give every finding exactly one, by what became of it, not by the severity the reviewer gave it. `fixed`: confirmed and fixed. `wrong`: rejected, the scenario can't happen. `intentional`: rejected, the behavior is deliberate or outside the check's threat model. `minor`: confirmed, not worth acting on (a Nit dropped, past the cap or from a re-check). `pre-existing`: confirmed Pre-existing. `open`: confirmed and not minor, left Open for the human. `uncertain`: left uncertain, even on the report's Open line. They add up to the findings, and fixed, minor, pre-existing and open to the confirmed ones; leave out the ones at 0, and with no findings give `--outcomes fixed=0`:

```bash
~/.agents/bin/quality-log lens <name> --findings <N> --confirmed <M> --secs <S> --model <claude|codex> [--shared <K>] \
  --outcomes fixed=<N>,wrong=<N>,intentional=<N>,minor=<N>,pre-existing=<N>,open=<N>,uncertain=<N>
```

When a lens ran in both model families in step 2, add `--shared` to both rows: how many of that row's confirmed findings the other family also reported, a defect both found counting once per row. Claude confirms A and B, Codex confirms B and C: `--shared 1` on both. It is what the monthly job weighs the cross-model pass by, so leave it out when the other family's pass failed or was skipped: no `--shared` means unknown, not zero. Log each re-check round from step 4 as `correctness-recheck`, without `--shared`, so its findings don't count toward the first pass's.

Save the report to `$(~/.agents/bin/reports path review)`. Tell the user about it as AGENTS.md → Communication asks: before the decision page exists, its verdict and counts in a sentence with the report's absolute path; once a page covers the current change, the link alone. The full tables stay in the file. Use this shape; it can go straight into the PR's validation notes:

```
Review (risk: standard; lenses: correctness, tests, maintainability, security; cross-model: codex; re-check rounds: 1 (default))
Spec table, paths table and derived-data table (from the Correctness lens)
Fixed:     <finding> — <file:line> — evidence: <failing test or output before the fix> — <test that now covers it>
Rejected:  <finding> — evidence: <file:line where it's handled, or the command that disproves it>
Pre-existing: <finding> — <file:line> — evidence: <the line on the base branch> (also told to the user at the end of the reply)
Open:      <finding> — <uncertain | confirmed, not fixed after the last re-check: why | needs another round: the design question> — <evidence that would settle it, or the decision for the human> — If it goes wrong: <what the user would see> — Worst case: <the worst it can do> — Can wait because: <why the merge needn't wait>
Not run:   <lens or reviewer skipped, and why>
Worst catch: <the worst thing this review stopped, in words about the user's experience>

## Lenses
| Lens | Model | Findings | Confirmed | Outcomes |
|---|---|---|---|---|
| Correctness | claude | 3 | 2 | fixed=2, wrong=1 |
| Correctness | codex | not run: exit 1 | — | — |
```

The `## Lenses` table has one row per lens and model family, with the counts you logged above; a first-pass reviewer that failed or was skipped keeps its row, `not run: <why>` in Findings and `—` in the rest, and a re-check is recorded as step 4's item 1 says. The decision page shows it lens by lens, and reads an Open finding's `If it goes wrong:`, `Worst case:` and `Can wait because:` as what it means for the owner: a missing one reads "Impact not recorded" and makes the verdict the owner's call. Add ` — Blocking: yes` only to a finding the merge must wait for, which makes the verdict Not ready.
