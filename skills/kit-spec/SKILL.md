---
name: kit-spec
description: Turn an issue or request into a short spec with checkable acceptance criteria before building, so the work and the review are judged against what was actually asked. Use when starting work on a Linear or GitHub issue, or on any request bigger than a small, unambiguous change.
---

# Spec

Most expensive agent mistakes come from building the wrong thing well: a requirement read too literally, an edge case nobody named, an "obvious" scope that wasn't. A spec pins down *what* done means before any code exists. It is not an implementation plan; the approach is yours to choose while building.

When `~/.agents/bin/phase switches` lists `spec`, the user switched this phase off: say so in a line and skip it, unless they asked for it by name.

## 1. Gather

- **The issue:** title, description, comments, linked PRs and discussion threads.
  - GitHub: `gh issue view <n> --comments`.
  - Other trackers (Linear, Jira…): the configured MCP server's read tools, e.g. `mcp__linear__get_issue` and `list_comments`.
- **Read-only:** never comment on or update the issue while writing a spec.
- **The code it touches:** enough to know which surfaces are involved (callers, CLI and cron entry points, caches, public hooks), not to design the change.
- **The repo notes:** `~/.agents/repos/<repo>/notes.md` often names the traps this kind of change hits.

## 2. Write the spec

Work on a branch of its own: create it first, since `reports save` refuses on the default branch, where every change would share one spec. Save it where the review will find it, outside the working tree, with `~/.agents/bin/reports save spec <file>` (with `<file>` a draft kept outside the working tree, where a file counts as part of the change, or left out to pipe the text in), and save each later edit the same way, starting from the saved spec: a harness that isolates the session in a worktree refuses its own file tools there. The command prints the spec's path, the one this script gives, which handles sandboxes where `.git` is read-only; read the spec from there:

```bash
spec="$(~/.agents/skills/kit-spec/path.sh)"
```

Use this shape and keep it under a page:

```markdown
# <issue id>: <title>

Goal: <one or two sentences on the user-visible outcome, in the issue's terms>

Risk: <low|standard|high> — <the signal or Change map item that decides it>

## Acceptance criteria
1. <observable behavior> — verify: <test, command, or manual check>
2. ...

## Out of scope
- <things a reader might expect but this change won't do>

## Assumptions
- <routine calls you made, stated so they can be corrected>
- <for a check that stops something (a guard, validation, permission, rate limit): who it stops — an honest mistake, a careless model or user, or a deliberate attacker>

## Open questions
- <only questions whose answer would change the work>
```

What makes criteria useful:

- **Each one is checkable by a test, a command or a named manual step.** "Works correctly" is not a criterion; "a standalone Compose v2 binary is accepted, v1 is rejected with install steps" is.
- **They cover the edges the issue implies but doesn't spell out:** other entry points (CLI, cron, REST), existing data and settings, empty and failure states, backwards compatibility.
- **Three to six of them.** More usually means the issue should be split; say so.

Write the Risk line as a first estimate for now: section 3 settles it, once the Change map is written.

Check the shape, and fix what it reports before going on:

```bash
~/.agents/skills/kit-spec/lint.py
```

## 3. Map the change

The defects reviewers catch most are a rule enforced on one path and not another, and a cache that doesn't vary with a new input. Written rules don't prevent them; a table built before the code does. Add this section to the spec, each item found with a code search, not from memory:

```markdown
## Change map
- Ways in: <every entry point that reaches the behavior: callers, CLI, cron, REST, admin UI, retries, preview vs real run> — <file:line>
- Derived data: <every cache, transient, index or stored value that reads a new or changed input> — <file:line>, or "none: searched <what>"
- Failures: <each external call, query or write the change adds, and what the user sees when it fails> — <file:line>
```

Build so that every item is handled, and add a criterion when an item needs its own check. The review starts its tables from this map. Name every file the change touches by its path: the stop hook asks about a changed code file the map doesn't name, so the spec is updated, or the change split, while building. Run the lint again: it fails on a map left empty or unfilled.

When the change goes through a one-way door (a schema or migration, a public contract, a new dependency), add the decisions a reviewer would otherwise ask about, one line each:

```markdown
## Decisions
- <chosen option> over <rejected alternative>, because <reason>
```

The PR description reuses them, and the review asks for them: its Maintainability lens for a new dependency, its Compatibility lens for a contract, schema or migration. The section sets no tier: the Risk line does. The lint fails the section when it is empty or unfilled.

The Risk line predicts the change's risk before any code exists; settle it now, from the Change map and any Decisions:

- **High:** a one-way door (a schema or migration, a public contract, a new dependency) or a high-risk signal triage looks for (auth or permissions, payments, schema or migration, public API or hooks, caching, scheduled jobs), named in the Risk reason; or more than 400 expected changed lines outside tests.
- **Low:** a behavior change under 50 lines, with none of those, in files that already have tests.
- **Standard:** everything else.

You may raise the tier with a reason; never lower it below what these rules give. After the build, triage compares it with the diff's tier and the review runs the higher of the two, so a "low" spec still gets a standard review when the diff says standard; a diff that turns out riskier than the spec predicted is what the monthly job counts. Run the lint again: it fails a Risk line without a tier or a reason.

## 4. Get a second reading

Skipped when `~/.agents/bin/phase switches` lists `second-model`, or `codex-review` or `claude-review` without `(inactive: …)` after it. When you show the spec, say `Second reading: skipped, <that phase> switched off by the user`.

The model that wrote the spec shares its blind spots, and a misread requirement is built well and then passes a review judged against the same spec. Have the support role, the reviewer the user set (`~/.agents/bin/phase roles` prints it), read it against the request. Pipe in the request as you gathered it: the issue, its comments and the linked PRs and discussion threads that shaped it, not the issue alone.

```bash
prompt="$({ gh issue view <n> --comments && cat <notes on linked PRs and threads>; } | ~/.agents/skills/kit-spec/review-prompt.sh)"
```

For a Linear issue, or a request that only exists in the conversation, write all of it to a file in your scratch directory and redirect that in instead. If the script fails, fix what it says (usually no spec yet) rather than sending the reviewer an empty prompt. Then:

```bash
~/.agents/bin/support-run <<<"$prompt"
```

It runs the support role read-only and prints its answer, in up to 15 minutes: where a command's run time is capped below that (Claude Code's is 10), run it in the background or pass `--timeout` under the cap. On a non-zero exit it names the fix: exit 3 means the reading is switched off, so skip it as above; otherwise show the spec with `Second reading: failed, <what it said>` and go on without it. A `warning: support is …` line means support is your own harness, so the reading isn't from another model family: say so when you show the spec.

Verify each finding as the review does: **confirmed** (the request says so, quoted) → fix the spec; **rejected** → one line on why; **uncertain** → an open question for the user. Then run the lint again, and log the reading so the monthly job can weigh it:

```bash
~/.agents/bin/quality-log lens spec --findings <N> --confirmed <M> --secs <S> --model <the support harness> --criteria <number of acceptance criteria> --map-items <items under Change map, 0 without one>
```

## 5. Resolve before building

- **Open questions that change the work:** ask the user, or the issue author through the user, before building. Everything else becomes an assumption in the spec, and you proceed.
- **The request looks wrong or costlier than its author realized:** say so in a sentence, then follow the user's decision.
- **Show the user the goal and the criteria** in a few lines, so a misread requirement gets caught now, not in review.

## Afterwards

Build test first: for each criterion whose `verify:` can be an automated test, write that test before the code and run it. It must fail for the reason the criterion names, not on a missing symbol or a setup error; then implement until it passes. Keep the failing output: the review's Tests lens asks for it. In Claude Code with the kit plugin, the build goes to `kit:build-<tier>` for the spec's tier (AGENTS.md → Pull requests), which follows the same rule. Once the tests pass, the build runs `~/.agents/skills/kit-review/handoff-check.md` on the whole change and reports one line per check, whoever builds it.

The `kit-review` skill reads this spec. Its Correctness lens checks every acceptance criterion against the diff, and every change in the diff against the criteria, and the PR description can list them as what was verified. If the scope changes while building, update the spec first.
