---
name: kit-validate
description: Validate a change end to end before it goes to review. Runs the full unit suite (in Docker if the repo needs it), exercises every acceptance criterion against the local environment with scripts covering positive and negative cases, kept with the evidence, and writes a step-by-step checks guide for whatever it couldn't run: optional steps the user can run before the merge, and the steps after it. Use for behavior changes before opening a PR, or when asked to test a change.
effort: high
---

# Validate

Unit tests prove the pieces. This skill proves the behavior: the change does what the spec says in a running system, and fails safely when it should fail. It ends with evidence, not with "should work".

When `~/.agents/bin/phase switches` lists `validate`, the user switched this phase off: say so in a line and skip it, unless they asked for it by name. With `verify` listed, skip step 0's verify check (still wait for the review it names, unless that is off too). With `review` listed, don't wait for it or re-run it (step 0 and step 5). With `audit` listed, leave out the Impeccable audit in the design checks.

You plan the checks and judge them; in Claude Code with the kit plugin, `kit:validate-runner` runs them, on Sonnet: step 0's related tests, step 3's suite and step 4's checks. Give it each run's id and command with the row's Check, Case and Expected, marking the long ones for `--replay` (step 4), with `$EV/checks/` (step 4) for its scripts. It reports what each printed, with no verdict; you judge each one against what you expected, from its evidence file. In Codex, or with the plugin off, you run them yourself, and so does "yourself" below.

Before the first code fix this skill leads to, at any step (a red verify, a suite failure, a failed check), commit what is there: step 5's re-check reads every fix made while validating from that commit.

When a check fails on a defect the review's first pass read and didn't report, it escaped that review: record it as an escape once that pass has finished, every lens and the cross-model pass, at the commit that pass reviewed (the one kit-review step 2 commits before the first reviewer) against the base that pass used, only when that commit holds the defect and the base doesn't, so the change brought it in (`git show <commit>:<file>` and `git show <base>:<file>`; give the file and line as they are in the commit).
```bash
~/.agents/review-mining/eval.py add --source escape --checkout . --sha <commit that pass reviewed> --base <base that pass used> \
  --lens <lens that should have caught it> --goal "<the goal the reviewers got>" --file <path> --line <n> --summary "<the defect in one sentence>"
```
It counts as recorded only when the command prints `eval.py: added a bug case` or `that case is already in`. When that commit isn't known, or doesn't hold the defect (it came in later, through a fix), or the base already had it (a pre-existing bug), record nothing; a case not recorded goes on the review report's `Not run:` line as `Not run: eval case for <bug>: <why>`. A defect the review reported is no escape.

## 0. Start from a green verify

`verify` must be green before anything here; there's no point exercising a running system with a unit failure already known. The stop hook runs it after every edit and stamps the change it passed on. So check `python3 ~/.agents/hooks/review_stamp.py check --kind verify` first. If only `check --kind verify-empty` passes, verify was green without checking anything (its tools are missing or it found nothing it knows how to check): don't run it again; run the tests related to the change yourself and treat their output as this step's evidence, naming them. If only `check --kind verify-partial` passes, verify was green but left test runs without a verdict (they timed out, didn't start or their runner is missing; its report's `not run:` lines name them): don't run it again; run those test runs yourself, or the full suite, and treat their output as this step's evidence, naming it, never as "verify passed". When none passes, run `python3 ~/.agents/hooks/stop_checks.py verify`: it runs the repo's verify as the stop hook does, saves its report and stamps a pass. A verify stamp can't be written by hand. If it's red, fix it and stop there. The stop hook saves each verify run, with what ran, to `$(~/.agents/bin/reports path verify)`; it is the evidence for this step. The review's cross-model pass may still be running: run checks meanwhile, but write this skill's stamp and save the checks guide (step 6) only after it has finished, its fixes are in and the review's re-checks (its step 4, as many rounds as `~/.agents/bin/phase review-rounds` says) are stamped; re-run the checks those fixes touch, every PASS/FAIL check when they change files other than tests: the stamp refuses evidence recorded before such a change (step 5).

## 1. Plan the checks

Start from the spec (`~/.agents/skills/kit-spec/path.sh`) or, without one, from the stated goal. When there is a spec, run `~/.agents/skills/kit-spec/lint.py` first: a criterion with no real `verify:` leaves nothing to derive checks from, so fix the spec before planning. The bar is the coverage you'd need to ship with confidence, not a number of cases. For each acceptance criterion, derive checks from these sources until each one is covered:

- **Every way in:** each entry point that reaches the behavior (UI, REST, CLI, cron, webhook), taken from the review paths table.
- **Every input class and boundary:** valid, empty, missing, zero, maximum, just past the limit, duplicates, unusual dates.
- **Every failure mode:** bad or tampered input, missing permission, wrong secret, a dependency down or slow, partial failure ("nothing persisted when it fails").
- **Every derived value:** caches and stored data that should change, or stay, when the input changes, taken from the derived-data table.
- **What must not change:** neighbouring behavior the change could break (regression checks).

A simple criterion may need two checks; a risky one may need fifteen. Say what you deliberately left uncovered and why; that residual risk is part of the report.

Run `~/.agents/bin/triage` too: its **Tests** list says which test types this change needs beyond e2e (query budget, accessibility, property-based, mutation, migration round-trip, visual check for style-only changes, design check for UI changes), each with the signal behind it; step 5's `## Test types` table accounts for each. Stay within its time budget.

Place each check where it can really run:

| Where | Use for |
|---|---|
| Unit | Logic already covered by tests; list it, don't re-test it |
| Local | Anything the local stack can reproduce: endpoints, CLI, cron, admin UI, data changes |
| Local, after the merge | What needs the merged code installed on this machine (a scheduled job or a tool installed from the default branch). Run it from the branch first when that touches nothing shared (a temporary install, a copy of the state); what really needs the merge goes in the guide as your steps after the merge (step 6), run when the user asks for `ship` |
| Only the user | Staging, production, shared infrastructure, third-party integrations, scale, accounts or devices you don't have |

Group the checks into blocks (A. endpoint, B. engine, C. public page, D. wp-admin, E. CLI…) and number them. Show the plan to the user before running it when it's large.

## 2. Bring up the local environment

1. Read `~/.agents/repos/<repo>/notes.md`. If it already has a local-environment recipe, follow it.
2. If it doesn't, work it out from the Makefile, the docker-compose files, the README and the repo's AGENTS.md. Bring the stack up and confirm it answers (e.g. `curl -s -o /dev/null -w "%{http_code}" <url>`). **Then write the recipe into the notes:** start command, URL and port, container names, how to run WP-CLI and PHPUnit inside. The next run skips the discovery.
3. Know what the stack is serving. A bind-mounted stack serves the checkout it was started from, not your worktree. To serve a worktree, add a temporary `docker-compose.override.yml` remounting it, only if no override exists already. Start it with the line `# agents: temporary override` and recreate the containers (`docker compose up -d`). Reverting is part of the cleanup in step 5: delete the file and run `docker compose up -d` again, so the stack serves the primary checkout. Deleting the file alone leaves the old mounts in place. The stop hook blocks while a marked override is still there.
4. **If the repo has no `~/.agents/repos/<repo>/verify` yet,** create one from `~/.agents/repos/_shared/verify_changed.py` with the commands you found. Use `--requires-container` and `--related-tests` for Docker suites. Then run it with `--refresh-baseline` on a clean tree.

5. **Record the environment, once the stack answers:** `~/.agents/bin/evidence environment ~/.agents/bin/evidence-env`. It saves `$EV/environment.txt` with the branch, commit and OS, the running services when the repo has a compose file, and the output of each command in `~/.agents/repos/<repo>/environment` (one per line, e.g. `php --version`; see `repos/README.md`). List no command that prints secrets or environment variables. A command that fails, hangs or prints too much is cut and named on the record's last line, `incomplete: …`. Record it again after any change to the code, as a check's output is.

Never run deploys, `sync_db`, SSH to shared hosts, or commands that reset the local database without asking. The guard blocks most of them anyway.

## 3. Run the full unit suite

Run the whole suite once, including what `verify` skips (Docker suites, slow groups when the change touches them), as a replay (step 4): `~/.agents/bin/evidence-video --replay --check 'the full unit suite' --case + --expected '<what a green run prints>' suite <command>`, and link `suite.txt` and `suite.webm` in its row. Even where `verify` already runs the whole suite, run it this way: the verify report has no video, and the validate stamp refuses a PASS or FAIL row without one. Compare against `~/.agents/repos/<repo>/phpunit-baseline.txt`: only new failures count. Where `~/.agents/repos/<repo>/suite` exists, the command is one of its lines, run from the repo root once the code is final: the validate stamp refuses without a green run of a line on the code as it is now.

## 4. Run the local checks with scripts kept as evidence

Every check leaves evidence the user can open instead of re-running it, in the branch's evidence directory: `EV="$(~/.agents/bin/reports path evidence)"`, which needs the branch checked out (on a detached HEAD it prints nothing and exits 2). Each check's log comes from `~/.agents/bin/evidence <id> <command> [args...]`, which the recorder below runs for you: it prints the output and keeps the exit code, and saves `$EV/<id>.txt` with the command, directory, time, exit code and full output. Its first line, `# in <dir>, <date>, exit <n>, …`, also names the state the check started from, taken before the command runs: `commit <sha>` (HEAD), `, uncommitted changes` when `git status` printed anything, untracked files included, and `tree <id>`, the working tree's content written through a copy of the index (yours is untouched). Outside a repository or before the first commit it says `commit none` and no tree; when git fails, `tree unknown`. A `# fingerprint <hex>` line follows when the kit can compute the code's fingerprint, which step 3's suite gate matches; the `$` command comes after. It takes argv, so a pipe or a script piped to a container goes in `bash -c '...'`. For a UI state, save a screenshot as `$EV/<id>-<state>.png`. A unit-test run behind a PASS is evidence too.

Run every check through `~/.agents/bin/evidence-video <id> <command> [args...]`, unless it is a browser check recorded as below, so the page can show each one running: it runs `bin/evidence` in a terminal VHS records and leaves `$EV/<id>.webm` beside the same `$EV/<id>.txt`, from one run, and exits with the check's code. The log decides the result; the video only shows it. Give it the row's Check, Case and Expected before the id (`--check <text> --case <+|−> --expected <text>`): the video opens on them. Its `precondition:`, `step:` and `note:` lines, and `PASS` and `FAIL` ones, are highlighted in the video; the page lists the first three under Steps and the last two under Actual; use `note:` for what a viewer can't see from the output. Pause a beat where a viewer needs to read a result before the next step (a `sleep 1` in the check). Its input is `/dev/null`, so a check that prompts gets no answer. Past 90 seconds (`EVIDENCE_VIDEO_MAX`) it stops the check, saves nothing and exits 124. Starting the terminal takes a few seconds more, so give the command a timeout of at least `EVIDENCE_VIDEO_MAX` plus 90 seconds. Use `--replay` for the full suite, mutation runs and any check past the cap: it runs the check through `bin/evidence` in full, with no cap and no terminal, keeps its exit code, then records a video of at most 60 seconds replaying the saved log, labeled as a replay: the header, at most 40 highlighted lines in the log's order (a `FAIL` keeps its place before any other line), the log's last 20 lines, and a last frame with the check's exit code and its first `FAIL`. Give a replay the time the check takes plus 270 seconds. Without vhs it says so and runs `bin/evidence` alone, and the validate stamp then refuses those rows for their missing video: install it with `~/.agents/install.sh` and run them again. The checks guide's steps the user runs by hand keep their `bin/evidence` logs and screenshots.

In Claude Code with the kit plugin, these runs go to `kit:validate-runner`, as the top of this skill says.

The hooks a check runs log into a directory of that run's own, which `bin/evidence` removes when the check ends, so the denies a check provokes never reach `~/.agents/logs/hooks.jsonl`: a check that reads the hook log reads `$AGENTS_LOG_DIR/hooks.jsonl`, and one whose log must outlive it sets `AGENTS_LOG_DIR` to a place of its own before the command.

Make every check repeatable in one command, because a fix sends you back to re-run it. A check that needs setup (a throwaway worktree or clone, seeded data, a fake HOME) is a script that sets up, runs and cleans up after itself, and is passed whole to `bin/evidence-video`. Write it in `$EV/checks/` (`mkdir -p "$EV/checks"`) from the start and run it by its path from the working tree (`bin/evidence-video --check <text> --case <+|−> --expected <text> A1 "$EV/checks/A1.sh"`), never from a scratch directory, and never with `cd` into `$EV`: it is inside `.git`, where the header records no content. The script stays with the evidence, outside the working tree, so anyone can re-run the check from the report. A check leaves no untracked file behind (a log, a cache, a coverage file): the working tree's content includes it, so every check run before it, or after its removal, would be out of date. A repository file the check runs needs no copy: the header's commit and tree pin it. One that only works while a setup from an earlier command is still around fails, or saves the wrong output, once that setup is gone.

Each script establishes its own starting state (seeded data, settings, the user and role) and prints it before acting, as lines starting `precondition: ` (`precondition: user ana, role editor, 3 draft posts`), so they land in its evidence and the reader sees what the check assumed, not only what its code did. Before each action it prints a `step:` line naming it (`step: apply coupon ONE to the cart`), so the decision page lists the steps the check took, in order, above its result. A `note:` line (`note: the second load reads the cache`) is listed with them, for what the reader can't see from the output. A check that needs a different starting state from the shared environment sets it up in its own script.

- **PHP inside WordPress:** write the script as `$EV/checks/<id>.php` and pipe it to `wp eval-file -` inside the container, so nothing lands in the working tree (the script must start with `<?php`). Give it a small helper and one line per check:
  ```php
  function check( $id, $ok, $detail = '' ) { echo ( $ok ? 'PASS ' : 'FAIL ' ) . "$id $detail\n"; }
  ```
  Call REST routes with `rest_do_request()` and read secrets with the app's own accessors, never by echoing them.
- **HTTP and auth:** bash with `curl` and a `chk` helper that prints `PASS`/`FAIL` with expected vs actual. Pipe to `jq` to project only the fields you assert on.
- **CLI:** run both from source and the built artifact when both ship, and diff their output. Check exit codes, including the error ones.
- **UI:** drive the browser with agent-browser, called directly (`agent-browser --help` and `agent-browser skills get core` for the syntax). Log in where a check needs it, assert on the DOM with explicit selectors and expected values, and take a screenshot of every state a check asserts on, saved to `$EV/<id>-<state>.png`. What earlier validations had to learn:
  - Give the run its own session, `--session <name>` on every command, and end it with `agent-browser --session <name> close`.
  - Use CSS selectors: `text=` selectors aren't supported.
  - `eval` prints its result JSON-encoded (a string comes back quoted): decode it (`jq -r .`, `json.loads`) before comparing.
  - After `open`, or a `click` that navigates, `wait` for what the next assertion reads (`wait <selector>`, `wait --url <pattern>`): the click returns before the new page has loaded.
  - Set sizes with `set viewport <w> <h>`.
  - For an SVG or content revealed on scroll, `scrollintoview <selector>` and then take a viewport screenshot (`screenshot <path>`): an element screenshot of it comes out blank.
  - When a reload must see an edit, `open` the URL with a new query string (`?v=2`): `reload` can serve the cached page.

  Record every UI check, so the report shows what happened instead of stating it. Once the page the check starts from is open:
  1. Start the recording and put the check's id and case on the page, where the video and the screenshots show it:
     ```bash
     agent-browser --session <name> record start "$EV/<id>.webm" --cursor --contact-sheet-threshold 0.01
     agent-browser --session <name> eval --stdin <<'JS'
     (t => { const c = document.getElementById('kit-caption') || document.documentElement.appendChild(Object.assign(document.createElement('div'), { id: 'kit-caption' })); c.setAttribute('aria-hidden', 'true'); c.style.cssText = 'position:fixed;left:16px;bottom:16px;z-index:2147483647;pointer-events:none;background:rgba(17,24,39,.88);color:#fff;font:600 16px/1.3 system-ui,sans-serif;padding:8px 14px;border-radius:6px'; c.textContent = t })('C2 · Pay without a card (−)')
     JS
     ```
     A navigation clears the caption: run the `eval` again after it. `--contact-sheet-threshold 0.01` matters: the default, 0.05, skips a filled-in field.
  2. Run the check's actions, assertions and screenshots.
  3. Stop the recording with `agent-browser --session <name> record stop` before the next check starts and before `close`. A browser that closes first leaves a 0-byte video, and the validate stamp refuses one. The stop also saves `$EV/<id>.contact-sheet.png`: the frames that changed, with the changes boxed and timed.
  4. Record a failed check again once its cause is known, as `$EV/<id>-paced.webm`, with `--input-mode human` on each action and `wait 400` after it: the default pace makes a video of a second or two, too fast to follow, and this is the one someone will watch. A fix makes it stale: the passing re-run is the evidence then.

  Recording needs ffmpeg, which `~/.agents/install.sh` installs. Without it `record start` fails, and the validate stamp refuses a PASS or FAIL row with no video: run `~/.agents/install.sh`, then the checks.

  With agent-browser missing, the UI checks are NOT RUN, with `~/.agents/install.sh` as the step to run them (it installs agent-browser, its Chrome and ffmpeg). Use playwright-cli only for a check agent-browser can't do, with `PLAYWRIGHT_MCP_OUTPUT_DIR="$EV/playwright-cli"` set (it writes `.playwright-cli/` into the current directory otherwise), and name that check and why in the report. Don't drive a browser through an MCP or add an AI layer on top (`agent-browser chat`, Stagehand and the like): you choose the selectors and judge the results, and a check has to be a reproducible script whose evidence lands in `$EV`.

**Advanced tests, only when triage selects them:**
- **Query budget:** `~/.agents/bin/wp-query-profile` runs a REST route or PHP snippet inside the local WordPress and reports the query count and repeated query patterns (N+1). Run it on the affected endpoint or code path with a realistic number of items. Repeated patterns that grow with the item count are findings.
- **Accessibility:** `~/.agents/bin/a11y-check <url>...` runs axe on the pages the change touches and lists serious and critical violations. Compare with the same pages before the change when a violation looks pre-existing.
- **Design:** for each page the change touches, in the state it touches (logged in, after the interaction), numbered D1, D2… so each keeps its own evidence:
  1. Screenshot it at 1280×800 and 390×844 (`$EV/D1-desktop.png`, `$EV/D1-phone.png` for the first page).
  2. Scan its URL with Impeccable's detector at both sizes. It writes nothing in the repository; read every finding whatever the exit code (0 can still list advisories), and any code other than 0 or 2 means the page wasn't scanned, a NOT RUN:
     ```bash
     ~/.agents/bin/evidence-video --check 'D1 scanned at 1280x800' --case + --expected '<the findings you expect>' D1a ~/.agents/skills/impeccable/scripts/impeccable detect --json --viewport 1280x800 <url>
     ~/.agents/bin/evidence-video --check 'D1 scanned at 390x844' --case + --expected '<the findings you expect>' D1b ~/.agents/skills/impeccable/scripts/impeccable detect --json --viewport 390x844 <url>
     ```
     The scan opens the URL fresh and scans whatever answers: a login page, a 404 or the state before an interaction pass for the page itself. Check its findings are about the page you meant, say which states it couldn't reach, and judge those from the screenshots.
  3. Run the `impeccable` skill's `audit` on what changed (a workflow the skill describes, not a CLI command), with both screenshots and both scans as input, and save its report as `$EV/D1-audit.md`.

  Confirmed findings get fixed in this change or listed in the report with why they stay.
- **Property-based:** for the parser, calculation or comparison functions triage names, write a few properties (round-trip, ordering, idempotence, bounds) and check them over generated inputs with a loop in a script in `$EV/checks/` or the repo's PBT library. Keep a property as a real test only if it found something or pins an important invariant.
- **Mutation (high risk; light at standard):** mutate the changed lines (flip conditions, off-by-one bounds, remove calls) and check the tests catch each one. High (`mutation (changed lines)`): with Infection `--git-diff-lines` when the repo has a coverage driver, otherwise by hand for the 5–10 riskiest lines; time-box it to 10 minutes. Standard (`mutation, light (changed lines)`): by hand, 3–5 mutants where they bite (conditions, bounds, removed calls); time-box it to 5 minutes. Treat surviving mutants as missing tests, not as noise. The quality-log type is `mutation` for both.
- **Regex worst-case timing:** for each line triage names, time the whole regex through the call that uses it (anchors, flags and the rest of the pattern included; a fragment can be fast where the whole is exponential) on a long input that almost matches (many repetitions of the repeated part, then a character that fails the match), growing the input until the time is clear: linear is fine, doubling per few characters is a finding. Run each attempt in a subprocess with a timeout, since a match can't be interrupted from inside; hitting the timeout is a finding. Keep the timing as a test with a bound well under the caller's timeout.
- **Migration round-trip:** run the migration up, down and up again on a copy of local data, and check the data and schema match.

**Data rules:**
- Seed synthetic records with obviously fake IDs (e.g. 999999). Never run a bulk operation over real local data to set up a case. A "replace list" seed once marked 1,686 real extensions inactive.
- Record any option, flag or user you change, and restore or delete it at the end.

**Secrets:**
- Export them without printing them.
- Never request response headers (`curl -D-`, `-v`) on a URL that carries a secret.
- If a secret reaches the transcript anyway, say so and ask the user to rotate it.

## 5. Report and clean up

Report a table per block, `# | AC | Level | Check | Case (+/−) | Expected | Result | Evidence`. AC names the criteria the row checks (`AC2`, `AC1, AC3`; empty for a regression check). Level is the kind of test the row is, one of `unit`, `integration`, `e2e`, `mutation`, `property`, `regex`, `design`, `a11y`, `query budget`, `migration` or `manual`: the decision page groups the checks by it and builds its coverage matrix from it, and a row without one falls back to the Test types row whose Evidence names its id. The page reads a level by its first word (`accessibility` as `a11y`, `visual` as `design`), and shows any other word under `other`, so use these names. Expected is what the check asserts on, written before you read the result: the exact output, status, UI text or count (`HTTP 403`, `exit 2 and "unknown pack"`, `3 queries`), so the reader sees it next to what happened. Result is PASS, FAIL or NOT RUN. The validate stamp refuses a PASS or FAIL row whose table has no Expected column or whose Expected cell is blank (empty, or only `-`, `—`, `*`, `_`, `` ` ``), naming each such row; a NOT RUN row needs none. The checks guide's tables don't take the column: its steps have **Expected:** already. Evidence is what you observed, in a few words (the status code, the output line, the query count), plus a link to its file by its absolute path, `$EV` written out: `[output](/Users/me/repo/.git/agents/evidence-repo-feat~x/A1.txt)`, next to it the script the check ran, `[script](/Users/me/repo/.git/agents/evidence-repo-feat~x/checks/A1.sh)`, and `![login page](/Users/me/repo/.git/agents/evidence-repo-feat~x/C2-login.png)` for a screenshot, so it shows in the report. A UI check also shows its contact sheet the same way and links its video: `![C2 frames](/Users/me/repo/.git/agents/evidence-repo-feat~x/C2.contact-sheet.png) [video](/Users/me/repo/.git/agents/evidence-repo-feat~x/C2.webm)`, plus the paced video when it failed. A check run through `bin/evidence-video` links both its files: `[output](/Users/me/repo/.git/agents/evidence-repo-feat~x/A1.txt) [video](/Users/me/repo/.git/agents/evidence-repo-feat~x/A1.webm)`, which the page shows as Video and Log tabs, the Video tab saying so when it is a replay. Every PASS or FAIL row names its video in its own Evidence cell, not below the table, with its screenshots in addition, never instead. Absolute, so the link opens with a click from the terminal as well as from the report. "Works" is not evidence, and a check without evidence counts as NOT RUN: the validate stamp refuses a PASS or FAIL row whose Evidence cell names no usable video (a non-empty `.webm` or `.mp4` in `$EV`), naming each one, and an empty video in `$EV`; the decision page shows such a check as "no video" and makes the verdict Your call at best. It compares the tree in each PASS/FAIL row's `.txt` with the working tree's content and refuses, naming the file and the paths, when a path other than a test changed since (`test/`, `tests/`, `__tests__/`, `spec/`, a name ending `_test`, `-test`, `.test`, `_spec`, `-spec` or `.spec` before its extension, `*Test.php`; docs and skills count as code; a rename counts both its sides), so a change to the code after a check means running the check again. When only tests changed it writes the stamp with a warning naming the file, and a changelog entry doesn't count as a change; output with no tree (saved before `bin/evidence` recorded one, `commit none`, `tree unknown`) isn't compared, and a tree this repository doesn't have (a check run in a throwaway clone) is written with a warning that it can't be compared. It holds `$EV/environment.txt` (step 2) to the same rule, and refuses a report with a PASS or FAIL row when it is missing or empty; when the record ends with `incomplete:` it only warns, since a service being down can be what the change is about, so say in the report what it means for the checks. It also refuses unless every criterion of the spec has a PASS row and a row that ran (PASS or FAIL) whose Case holds `−`, `±` or a lone `-`: a NOT RUN row covers neither. A criterion whose `verify:` begins with `manual` or `by hand`, or says it can't be automated, is covered instead by one NOT RUN row naming it with the reason in Evidence. A row naming an AC the spec doesn't have is refused, and a table with no AC column counts toward no criterion. With no spec the per-criterion check is skipped and the stamp says so.

Add a `## Test types` section with a table `| Type | Ran | Evidence |` and one row per type in triage's **Tests** list: the stamp reruns `bin/triage --json` and refuses a type with no row. Type is the label or its first words (`unit` for `unit (verify)`, `regex` for `regex worst-case timing`); Ran `yes` needs Evidence naming a saved file, Ran `no` needs the reason. Then list what failed and was fixed in the same change.

Add a `## Not proven` section with one bullet per gap, meaning what was only unit-tested and what couldn't run locally and why: `- <gap> — If it goes wrong: <what the user would see if the code is wrong there> — Worst case: <the worst it can do> — Checked by: <the guide step, and when, or nothing>`. The decision page lists each one under Not proven; a report without these fields, or with the older `## Only unit-tested` and `## Couldn't run locally` prose, still shows, marked "Impact not recorded", and leaves the verdict to the owner. Add ` — Blocking: yes` only to a gap the merge must wait for, which makes the verdict Not ready. Write "None" when nothing is left unproven.

Save the report to `$(~/.agents/bin/reports path validation)`.

Log every test type that ran, so the monthly job can drop the ones that never find anything. `<type>` is one of `unit`, `e2e`, `integration`, `browser`, `query-budget`, `accessibility`, `property-based`, `mutation`, `migration-round-trip`, `visual`, `design` or `regex-worst-case`, not triage's longer label; any other name is refused. `--issues` counts real issues only: when a test failed, then passed on a rerun without a code change (a flake, of any type, mostly unit), add `--flake` and leave the flake out of `--issues`:

```bash
~/.agents/bin/quality-log test <type> --issues <N> [--flake] --secs <S> --notes "<what it found>"
```

Record the validation. Opening a PR is blocked for behavior changes until this stamp matches the current change. If validating led to code changes, run the kit-review skill's same-model re-check (its step 4, item 1) of the fixes again first, from the last commit before the fix (the one made before the first of them, as the top of this skill asks), with no new cross-model round, so both stamps cover the final code:

```bash
python3 ~/.agents/hooks/review_stamp.py write --kind validate
```

Then clean up in one go: `/tmp` files and whatever else the checks left outside `$EV`. Keep the evidence directory, its `checks/` scripts with it: it is the report's proof, and the scripts re-run it. Revert the override (delete it, then `docker compose up -d`), restore the state you recorded, and confirm with `git status --short` that the working tree only holds the change itself.

## 6. Checks guide for what you couldn't run

The guide holds the checks that couldn't run in step 4. What needs an environment, an account or access you don't have is the user's; what runs on this machine after the merge is yours, when the user asks for `ship`. Nothing waits for it: the PR lists these steps as not run, and the user decides whether to run some before merging or to merge as is. When nothing was left out there is no guide. Give the user a step-by-step guide they can follow without you and without guessing:

- **Two parts, split at the merge.** `## Before the merge (optional)` holds what only the user can reach before the merge (another device, an account, a third-party service, an environment a profile's skill sets up), as steps `### M1.`, `### M2.`…, ending with "Put the environment back as it was" when a step changed one. `## After the merge` holds what needs the production deploy (a production dry run, a backfill, a scoring run), as steps `### P1.`…, and the local checks that need the merged code installed on this machine; the `kit-ship` skill runs them when the user asks for it. Each P step's **Where** says who runs it: `you`, or `the agent, on this machine`; a step that runs `reports html`, or anything else that reads the checked-out branch, also names that checkout: the PR's head branch, never the default branch. Leave out a part with no steps.
- **Step 0 lists everything needed up front:** access and accounts (by name, never secret values), VPN, proxy or tunnel, tools and versions, the branch or build to deploy, what the deploy overwrites, how long the whole guide takes, and a `export VAR=...` block that sets every value later steps reuse (site URL, IDs, branch). It includes `export EVIDENCE_DIR="$(cd <the user's checkout> && ~/.agents/bin/reports path evidence)" && echo "$EVIDENCE_DIR"`, with the checkout's real path, whose Expected is a directory ending in `evidence-<repo>-<branch key>` (an empty value makes `bin/evidence` refuse to run), so every step saves its evidence next to the reports from whichever directory it runs in. Computed there, not pasted as a path: the reports move out of `$TMPDIR` once `.git` is writable.
- **Every step has four parts:**
  - **Why:** one line on what it proves.
  - **Where:** which machine, terminal, directory or browser page, logged in as whom.
  - **Run:** a fenced block that works when pasted as is. Fill in real values (URLs, IDs, branch and file names). When a value can only be known at run time, give the command that prints it and store it in a variable. No `<placeholders>`, no "adjust as needed". Each command whose output proves the step runs as `~/.agents/bin/evidence M3 <command>` (the step's id; `M3a`, `M3b` when a step has several, since each id is one file; `bash -c '...'` for a pipe), so its output is saved without the user copying anything. A browser step names the screenshot to save, `"$EVIDENCE_DIR/M4-<state>.png"`.
  - **Expected:** the exact output, status code, UI text or log line, and **If not:** what it means and what to do next (retry, collect this output, stop and tell whom).
- **Check every command you can** before handing it over: run it locally, or with a dry-run or `--help` for its flags, so a typo can't waste the user's time on a shared environment.
- **Negative steps too,** including one that proves a positive result isn't a false positive: remove the new behavior's trigger and confirm the result changes.
- **Warnings where they bite.** For example, a deploy that includes uncommitted work or overwrites a shared environment, or commands that would launch real runs. Use fake inputs (e.g. version `99.0.0-rc.1`) to exercise guards without real side effects.
- **Anything that changes shared configuration** (repo variables, feature flags, production settings) is marked as the user's step, never run by you.
- **Cleanup keeps the evidence.** "Put the environment back" undoes deploys and data, never `$EVIDENCE_DIR`: it is the results' proof.

Save the guide in English to `$(~/.agents/bin/reports path checks-guide)`. Until a decision page covers the current change, give it in chat in the user's language; once one does, the page holds its steps, as AGENTS.md → Communication asks, and the reply links the page.

**When the user runs steps and says so,** read each step's evidence in `$EVIDENCE_DIR` and judge it against the step's Expected yourself; the user's word settles only what left no file. Append a `## Results (<date>)` table to the guide, one row per step run (`| Step | Result | Evidence |`), with the observation that decided it and a link to each evidence file by its absolute path. A failure is a finding: commit what is there, then fix it (verify, the kit-review skill's same-model re-check of the fix from that commit, with no new cross-model round, and this skill's stamp again), update the guide, and tell the user which steps to run again.
