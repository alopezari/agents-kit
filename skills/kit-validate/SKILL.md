---
name: kit-validate
description: Validate a change end to end before it goes to review. Runs the full unit suite (in Docker if the repo needs it), exercises every acceptance criterion against the local environment with scripts covering positive and negative cases, kept with the evidence, and writes a step-by-step checks guide for whatever it couldn't run: optional steps the user can run before the merge, and the steps after it. Use for behavior changes before opening a PR, or when asked to test a change.
effort: high
---

# Validate

Prove the behavior in a running system, with evidence, not "should work".

When `~/.agents/bin/phase switches` lists `validate`, say so in a line and skip this skill, unless the user asked for it by name. With `verify` listed, skip step 0's verify check; how step 0 meets the review still holds, unless that is off too. With `review` listed, don't wait for it or re-run it (step 0 and step 5).

You plan the checks and judge them. In Claude Code with the kit plugin, `kit:validate-runner` (Sonnet) runs step 0's related tests, step 3's suite and step 4's checks: give it each run's id and command with the row's Check, Case and Expected, marking the long ones for `--replay`, and `$EV/checks/` for its scripts. It reports what each printed, with no verdict; judge each against what you expected, from its evidence file. In Codex, or with the plugin off, you run them yourself, and so does "yourself" below.

Before the first code fix this skill leads to, at any step (a red verify, a suite failure, a failed check), commit what is there: step 5's re-check reads every fix made while validating from that commit. A failed check of a first round run beside the review (step 0) is fixed in the review's batch instead, on top of the commit its reviewers read.

When a check fails on a defect the review's first pass read and didn't report, it escaped that review: record it as an escape once that pass has finished, every lens and the cross-model pass, at the commit that pass reviewed (the one kit-review step 2 commits before the first reviewer) against the base that pass used, only when that commit holds the defect and the base doesn't (`git show <commit>:<file>` and `git show <base>:<file>`; give the file and line as they are in the commit).
```bash
~/.agents/review-mining/eval.py add --source escape --checkout . --sha <commit that pass reviewed> --base <base that pass used> \
  --lens <lens that should have caught it> --goal "<the goal the reviewers got>" --file <path> --line <n> --summary "<the defect in one sentence>"
```
It counts as recorded only when the command prints `eval.py: added a bug case` or `that case is already in`. When that commit isn't known, or doesn't hold the defect (it came in later, through a fix), or the base already had it (a pre-existing bug), record nothing; a case not recorded goes on the review report's `Not run:` line as `Not run: eval case for <bug>: <why>`. A defect the review reported is no escape.

## 0. Start from a green verify

Check `python3 ~/.agents/hooks/review_stamp.py check --kind verify` first (the stop hook stamps each passing verify). If only `check --kind verify-empty` passes (it checked nothing), run the tests related to the change yourself; if only `check --kind verify-partial` passes, run the runs its report's `not run:` lines name, or the full suite. Either way don't re-run verify, and name that output as this step's evidence, never as "verify passed". When none passes, run `python3 ~/.agents/hooks/stop_checks.py verify` (a verify stamp can't be written by hand); if it's red, fix it and stop there. Its report, `$(~/.agents/bin/reports path verify)`, is this step's evidence.

With `review` on, this run meets the review by its state:
- A current review stamp (`python3 ~/.agents/hooks/review_stamp.py check` passes), run alone; your fixes take step 5's re-check.
- With a review whose first pass is still running, join it: run steps 1 to 4 as its first round, on the commit its reviewers read, and your fixes go into its batch.
- A review past its first pass (fixing its batch or in its re-check rounds): let it finish and stamp, then run alone.
- With no current review (none yet, or a stamp a later edit made stale), run kit-review, saying kit-validate sent you: its step 2 commits the change and starts steps 1 to 4 here as the first round, beside its lenses.

In the first round, until every lens, the cross-model pass and these checks have finished, nobody edits the change's files (code and tests), you included. Diagnose failures read-only (reproductions outside the working tree); step 2's setup is not an edit. The failed checks are fixed in the review's one batch with its confirmed findings (kit-review step 3). Once its re-check rounds (`~/.agents/bin/phase review-rounds`) are stamped, re-run once, on the final code, every PASS/FAIL check when the batch or the rounds changed files other than tests, otherwise those the fixes touch. Only then write this skill's stamp and save the checks guide (step 6).

## 1. Plan the checks

Start from the spec (`~/.agents/skills/kit-spec/path.sh`) or the stated goal. With a spec, run `~/.agents/skills/kit-spec/lint.py` first, and fix a criterion with no real `verify:` before planning, saving the spec with `~/.agents/bin/reports save spec <file>` as kit-spec step 2 does. For each acceptance criterion, derive checks until you could ship with confidence:

- **Every way in** (UI, REST, CLI, cron, webhook), from the review paths table.
- **Every input class and boundary:** valid, empty, missing, zero, maximum, just past the limit, duplicates, unusual dates.
- **Every failure mode:** bad or tampered input, missing permission, wrong secret, a dependency down or slow, partial failure ("nothing persisted when it fails").
- **Every derived value** (caches, stored data) that should change or stay, from the derived-data table.
- **What must not change:** neighbouring behavior (regression checks).

In a first round beside the review, plan from the spec's Change map or the goal, and add checks for what those tables later name before the fix batch starts. Say what you left uncovered and why: that residual risk goes in the report.

Run `~/.agents/bin/triage`: its **Tests** list names the test types this change needs beyond e2e, and step 5's `## Test types` table accounts for each. Stay within its time budget.

| Where | Use for |
|---|---|
| Unit | Logic already covered by tests; list it, don't re-test it |
| Local | Anything the local stack can reproduce: endpoints, CLI, cron, admin UI, data changes |
| Local, after the merge | What needs the merged code installed here. Run it from the branch first when that touches nothing shared (a temporary install, a copy of the state); the rest is your guide step after the merge (step 6), run on `ship` |
| Only the user | Staging, production, shared infrastructure, third-party integrations, scale, accounts or devices you don't have |

Group the checks into lettered blocks (A. endpoint…), numbered; show a large plan to the user first.

## 2. Bring up the local environment

1. Follow the local-environment recipe in `~/.agents/repos/<repo>/notes.md`. Without one, work it out from the Makefile, the docker-compose files, the README and AGENTS.md, confirm the stack answers (`curl -s -o /dev/null -w "%{http_code}" <url>`), **then write the recipe into the notes:** start command, URL and port, container names, how to run WP-CLI and PHPUnit inside.
2. A bind-mounted stack serves the checkout it was started from. To serve your worktree, add a temporary `docker-compose.override.yml` remounting it, only if no override exists, starting with the line `# agents: temporary override`, then `docker compose up -d`. Step 5 reverts it; the stop hook blocks while it is there.
3. **If the repo has no `~/.agents/repos/<repo>/verify` yet,** create one from `~/.agents/repos/_shared/verify_changed.py` (`--requires-container` and `--related-tests` for Docker suites) and run it with `--refresh-baseline` on a clean tree.
4. **Once the stack answers, record it:** `~/.agents/bin/evidence environment ~/.agents/bin/evidence-env` saves `$EV/environment.txt` (branch, commit, OS, running services, and the output of each command in `~/.agents/repos/<repo>/environment`, e.g. `php --version`; see `repos/README.md`). List no command that prints secrets or environment variables. A command that failed or hung is named on its last line, `incomplete: …`. Record it again after any change to the code.

Never run deploys, `sync_db`, SSH to shared hosts, or commands that reset the local database without asking.

## 3. Run the full unit suite

Run the whole suite once, including what `verify` skips (Docker suites, slow groups the change touches), as a replay (step 4), even where `verify` runs all of it, since the stamp needs its video: `~/.agents/bin/evidence-video --replay --check 'the full unit suite' --case + --expected '<what a green run prints>' suite <command>`; link `suite.txt` and `suite.webm` in its row. Compare against `~/.agents/repos/<repo>/phpunit-baseline.txt`: only new failures count. Where `~/.agents/repos/<repo>/suite` exists, the command is one of its lines, run from the repo root, in a first round too, and again once a fix changed the code: the stamp refuses without a green run of a line on the code as it is now.

## 4. Run the local checks with scripts kept as evidence

Evidence goes in `EV="$(~/.agents/bin/reports path evidence)"`, which needs the branch checked out (on a detached HEAD it prints nothing and exits 2).

Run every check through `~/.agents/bin/evidence-video <id> <command> [args...]`, unless it is a browser check (below): it runs `~/.agents/bin/evidence` in a recorded terminal and leaves `$EV/<id>.txt` (command, exit code, output, and the commit and tree it started from) and `$EV/<id>.webm`. The log decides the result. It takes argv: a pipe goes in `bash -c '...'`. Give it the row's Check, Case and Expected before the id (`--check <text> --case <+|−> --expected <text>`). Its `precondition:`, `step:` and `note:` lines, and `PASS` and `FAIL` ones, are highlighted in the video; the page lists the first three under Steps and the last two under Actual. Pause where a viewer must read a result (a `sleep 1` in the check). Input is `/dev/null`. Past 90 seconds (`EVIDENCE_VIDEO_MAX`) it stops the check, saves nothing and exits 124: give the command a timeout of at least `EVIDENCE_VIDEO_MAX` plus 90 seconds. Use `--replay` for the full suite, mutation runs and any check past the cap: it runs the check uncapped, then records a replay of its log; allow the check's time plus 270 seconds. Without vhs the stamp refuses those rows: run `~/.agents/install.sh`, then the checks again.

The hooks a check runs log to a directory of its own, removed when it ends: a check that reads the hook log reads `$AGENTS_LOG_DIR/hooks.jsonl`, and one whose log must outlive it sets `AGENTS_LOG_DIR` to a place of its own before the command.

Make every check repeatable in one command. A check that needs setup (a throwaway clone, seeded data, a fake HOME) is a script that sets up, runs and cleans up, saved in `$EV/checks/` with `~/.agents/bin/reports save check <id>.sh <file>` (with `<file>` a draft kept outside the working tree, where a file counts as part of the change, or left out to pipe the text in; it makes it executable and prints its path), run by its path from the working tree (`bin/evidence-video --check <text> --case <+|−> --expected <text> A1 "$EV/checks/A1.sh"`), never from a scratch directory or after `cd` into `$EV` (inside `.git`, where the header records no content). A check leaves no untracked file (a log, a cache): it would make earlier checks stale. `evidence-video` runs the check with `EVIDENCE_DIR` set to this branch's evidence, so a check that runs `bin/evidence`, `evidence-video` or `reports save` for a throwaway repository unsets it first (`env -u EVIDENCE_DIR …`), or it writes into this branch's evidence. Each script sets up its own starting state (data, settings, user and role) and prints `precondition: ` lines first (`precondition: user ana, role editor, 3 draft posts`), a `step:` line before each action (`step: apply coupon ONE to the cart`), and `note:` lines for what the output doesn't show.

- **HTTP and auth:** bash with `curl` and a `chk` helper printing `PASS`/`FAIL` with expected vs actual; `jq` to project the fields you assert on.
- **CLI:** run from source and the built artifact when both ship, and diff their output. Check exit codes, the error ones too.
- **PHP inside WordPress:** read `wordpress-checks.md` in this skill's directory first.
- **UI:** read `browser-checks.md` in this skill's directory before the first browser check, for a design check's screenshots too.
- **Query budget, accessibility, design, property-based, mutation, regex worst-case timing, migration round-trip:** only when triage's **Tests** list names them; read `advanced-tests.md` in this skill's directory for each one named.

**Data:** seed synthetic records with obviously fake IDs (999999); never set up a case with a bulk operation over real local data. Record any option, flag or user you change, and restore or delete it at the end.

**Secrets:** export them without printing them; never request response headers (`curl -D-`, `-v`) on a URL that carries one. If one reaches the transcript, say so and ask the user to rotate it.

## 5. Report and clean up

Report a table per block, `# | AC | Level | Check | Case (+/−) | Expected | Result | Evidence`:
- **AC:** the criteria the row checks (`AC2`, `AC1, AC3`; empty for a regression check).
- **Level:** `unit`, `integration`, `e2e`, `mutation`, `property`, `regex`, `design`, `a11y`, `query budget`, `migration` or `manual`; the decision page groups checks and builds its coverage matrix by its first word.
- **Expected:** what the check asserts on, written before you read the result: the exact output, status, UI text or count (`HTTP 403`, `exit 2 and "unknown pack"`, `3 queries`).
- **Result:** PASS, FAIL or NOT RUN.
- **Evidence:** what you observed in a few words, and links by absolute path, `$EV` written out: `[output](/Users/me/repo/.git/agents/evidence-repo-feat~x/A1.txt) [video](/Users/me/repo/.git/agents/evidence-repo-feat~x/A1.webm)` for a check run through `bin/evidence-video`, the script it ran (`[script](/Users/me/repo/.git/agents/evidence-repo-feat~x/checks/A1.sh)`), and each screenshot embedded (`![login page](/Users/me/repo/.git/agents/evidence-repo-feat~x/C2-login.png)`); a UI check also as `browser-checks.md` says. Every PASS or FAIL row names its video in its own Evidence cell, not below the table, with screenshots in addition, never instead.

A check without evidence counts as NOT RUN. The validate stamp refuses, naming each case:
- a PASS or FAIL row with no Expected column or a blank Expected (empty, or only `-`, `—`, `*`, `_`, `` ` ``), or whose Evidence names no non-empty `.webm` or `.mp4` in `$EV`; an empty video in `$EV`;
- a PASS or FAIL row whose `.txt` tree differs from the working tree outside tests (docs and skills are code; the refusal names the paths): re-run checks after a code change. Changed tests only warn and a changelog entry doesn't count; output with no tree (`commit none`, `tree unknown`) isn't compared, and a tree this repository doesn't have (a throwaway clone) only warns;
- `$EV/environment.txt` (step 2) under the same rule, or missing or empty beside a PASS or FAIL row; ending `incomplete:` only warns: say in the report what it means for the checks;
- a spec criterion without both a PASS row and a row that ran (PASS or FAIL) whose Case holds `−`, `±` or a lone `-`; a NOT RUN row covers neither. A criterion whose `verify:` begins with `manual` or `by hand`, or says it can't be automated, is covered by one NOT RUN row naming it, the reason in Evidence. A row naming an AC the spec lacks is refused; a table with no AC column counts toward nothing.

Add `## Test types`, a table `| Type | Ran | Evidence |` with a row per type in triage's **Tests** list (the stamp reruns `bin/triage --json`): Type is the label's first words (`unit`, `regex`), Ran `yes` with Evidence naming a saved file, or `no` with the reason. Then list what failed and was fixed in the same change.

Add `## Not proven`, one bullet per gap (only unit-tested, or not runnable locally, and why): `- <gap> — If it goes wrong: <what the user would see if the code is wrong there> — Worst case: <the worst it can do> — Checked by: <the guide step, and when, or nothing>`. Add ` — Blocking: yes` only to a gap the merge must wait for. Write "None" when nothing is left.

Save the report with `~/.agents/bin/reports save validation <file>`, the same way as a check. Log each test type that ran, `<type>` one of `unit`, `e2e`, `integration`, `browser`, `query-budget`, `accessibility`, `property-based`, `mutation`, `migration-round-trip`, `visual`, `design` or `regex-worst-case`. `--issues` counts real issues; a test that failed, then passed on a rerun without a code change, is a `--flake`, left out of `--issues`:

```bash
~/.agents/bin/quality-log test <type> --issues <N> [--flake] --secs <S> --notes "<what it found>"
```

Record the validation. A PR for a behavior change is blocked until this stamp matches the current change. If validating led to code changes after the review's fix batch, or in a run alone (step 0), run the kit-review skill's same-model re-check (its step 4, item 1) of the fixes again first, from the last commit before the fix (the one made before the first of them, as the top of this skill asks), with no new cross-model round, so both stamps cover the final code:

```bash
python3 ~/.agents/hooks/review_stamp.py write --kind validate
```

Then clean up `/tmp` files and whatever else the checks left outside `$EV`, keeping the evidence directory and its `checks/` scripts. Revert the override (delete it, then `docker compose up -d`), restore the state you recorded, and confirm with `git status --short` that the working tree holds only the change.

## 6. Checks guide for what you couldn't run

The guide holds the checks step 4 couldn't run, for the user to follow without you and without guessing; what runs here after the merge is yours, on `ship`. Nothing waits for it: the PR lists them as not run. With nothing left out, there is no guide.

- **Two parts**, leaving out one with no steps. `## Before the merge (optional)`: what only the user can reach (another device, an account, a third-party service, an environment a profile's skill sets up), as `### M1.`, `### M2.`…, ending with "Put the environment back as it was" when a step changed one. `## After the merge`: what needs the production deploy (a dry run, a backfill), as `### P1.`…, and the local checks that need the merged code installed, which the `kit-ship` skill runs on request. Each P step's **Where** says `you` or `the agent, on this machine`; a step that runs `reports html`, or reads the checked-out branch, names that checkout: the PR's head branch, never the default branch.
- **Step 0 lists what's needed up front:** accounts by name (never secrets), VPN, proxy or tunnel, tools and versions, the branch or build to deploy and what it overwrites, the guide's duration, and an `export VAR=...` block for every reused value, including `export EVIDENCE_DIR="$(cd <the user's checkout> && ~/.agents/bin/reports path evidence)" && echo "$EVIDENCE_DIR"` with the real path, Expected a directory ending in `evidence-<repo>-<branch key>`.
- **Every step has** **Why** (what it proves), **Where** (machine, directory or page, logged in as whom), **Run** (a block that works pasted as is: real values, no `<placeholders>`, a run-time value stored in a variable by the command that prints it; each command that proves the step runs as `~/.agents/bin/evidence M3 <command>`, `M3a`, `M3b` for several; a browser step names its screenshot, `"$EVIDENCE_DIR/M4-<state>.png"`), **Expected** (exact output, status, UI text or log line) and **If not** (what it means, what to do).
- Run every command you can first (locally, as a dry run, or `--help`). Include negative steps, one of them removing the new behavior's trigger. Warn where it bites (uncommitted work in a deploy, a shared environment, real runs); exercise guards with fake inputs (version `99.0.0-rc.1`). Shared configuration (repo variables, feature flags, production settings) is the user's step. "Put the environment back" never removes `$EVIDENCE_DIR`.

Save the guide in English with `~/.agents/bin/reports save checks-guide <file>`, the same way as a check. Until a decision page covers the current change, give it in chat in the user's language; once one does, the reply links the page, as AGENTS.md → Communication asks.

**When the user runs steps and says so,** judge each step's evidence in `$EVIDENCE_DIR` against its Expected yourself; the user's word settles only what left no file. Add a `## Results (<date>)` table after the guide, in a draft that starts from the saved guide, `| Step | Result | Evidence |`, with the deciding observation and absolute links, and save the whole guide again with `~/.agents/bin/reports save checks-guide <file>`. A failure is a finding: commit what is there, then fix it (verify, the kit-review skill's same-model re-check of the fix from that commit, with no new cross-model round, and this skill's stamp again), update the guide, and tell the user which steps to run again.

A step after the merge that can't pass yet gets a result that says why, not a blank or PENDING: `WAITING` when it waits on a later event (the next monthly run, a release, another team's deploy), with the event and when it's due in its Evidence, or `WAIVED` when it is optional or the owner's step, with which one in its Evidence. A WAITING row with no event, or a WAIVED one that says neither, reads as not run. Neither holds the branch: `~/.agents/bin/prune-merged` deletes it and moves each WAITING step to the repository's watch list (`~/.agents/bin/reports path watch`), with a copy of the evidence's `checks/` to run it with, which the kit-ship skill reviews at every ship after a merge. A FAIL, a NOT RUN or no result keeps the branch.
