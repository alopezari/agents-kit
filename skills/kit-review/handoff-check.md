# Handoff check

Run it once a build's tests pass and before it hands the change to the review: the builder agent does, and so does a session that built the change itself, with or without a spec. It covers the defects the kit's reviews fix most that an author can find by re-reading their own change. It never replaces the review: the review runs in full after it.

## Scope

The whole change, committed or not: `git diff <merge-base>`, with `<merge-base>` from `git merge-base HEAD <base>` and `<base>` from `python3 ~/.agents/hooks/review_stamp.py base`, plus the untracked files `git ls-files --others --exclude-standard` lists. Run them as separate plain commands: the worktree guard refuses `$(git …)`. The goal is the spec's acceptance criteria when `~/.agents/skills/kit-spec/path.sh` points at an existing file, else the goal the build was given. Read each changed file around the change, not only the hunks.

## Text that lies

Search for every name, flag, command, path and behavior the change touches (`git grep -n --untracked <name>`, so the files the build added are searched too): comments, docblocks, help and error text, READMEs, skills, AGENTS.md, changelog lines. Each must be true of the code as it now stands, and each command or path an instruction names must exist.

## Every path and every reader

For each guard, rule, setting or invariant the change adds or changes, search for every other path to the same outcome (other callers, CLI and hook, dry run and real run, retries) and confirm it holds there. For each new or changed input, search for every cache or stored value that reads it and confirm it varies with it or is invalidated.

## Edge inputs

For each new input or branch, run what happens with each input the Correctness lens's `Edge inputs` line in `lenses.md`, next to this file, names, and with text holding spaces, quotes, newlines or non-ASCII.

## Logic against the criteria

For each acceptance criterion, or the stated goal when there is no spec, name the code that meets it and the test that shows it. Each part of the change no criterion needs is dropped or reported as a departure.

## Tests that can fail

For each new or changed test, name the wrong implementation it would catch. When unsure, make that change, run the test, see it fail and undo it by reversing that edit: never with `git checkout` or `git restore` of the file, which also drops the build's uncommitted work. Look for loose matchers, fixtures that pass by coincidence and mocks of the unit under test. No test is deleted, skipped or loosened without a stated reason.

## Tests that are missing

List each behavior the change adds or changes, with the error and edge paths the checks above found, and name the test that covers it. Add one for each behavior without a test, where the repository has a harness for that area.

## Failures not read as empty

For each query, request, file read, subprocess or write the change adds, confirm a failure is told apart from "nothing found": its return value or exit status is checked, and no catch is empty and no fallback silent.

## Fixes and report

Fix what the checks find, then run the related tests again: the tests that cover each file a fix touched. Report one line per check, in the order above, each in one of three states:

- `done`: the `file:line` or command it rests on, and what it fixed, or that it fixed nothing.
- `does not apply`: why (no test changed, no external call).
- `not checked`: why. The review reads it as a gap, not a pass. It does not stop the handoff.

Then the last run of the related tests: its command and result line. The lines read:

```
handoff: edge inputs: done, <test file>:<line> covers an empty value; fixed <file>:<line>, which crashed on it
handoff: failures not read as empty: does not apply, the change adds no call, read or write
handoff: last run: <command>, <result line>
```
