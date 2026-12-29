# Notes per repository

What agents should know about a repository without writing it there, where other people work. Each one is a folder here, named as `~/.agents/bin/repo-name` prints it: the main checkout's directory name, the same from any worktree. Git ignores them all.

- `notes.md`: what cost time to find out. How to run it and its tests, its conventions, its traps, who depends on it.
- `review.md` (optional): what a review should look for there, and what to skip.
- `verify` (optional, executable): the checks to run at the end of a turn that changed code, in place of `_shared/verify_auto.py`. Write one when a repository needs a Docker stack or rules of its own.

## What runs without a `verify`

`_shared/verify_auto.py` finds the stack from the changed files, and runs the project's own linters and the tests related to the change (JavaScript, PHP, Python, Go, Rust, shell).

## Writing a `verify`

It runs from the repository's root and has under ten minutes. Exiting with anything but 0 sends its output back to the agent, which keeps working; a run that passes says nothing. `python3 ~/.agents/hooks/stop_checks.py verify` runs it by hand and prints it all. Print one line per check:

- `ran: <check>`
- `not run: <check> (<reason>)`: a check that should have run and couldn't.
- `skipped: <check> (<reason>)`: one that doesn't apply.

`_shared/verify_changed.py` keeps to the changed lines, so problems that were already there don't stop anyone. Its docstring has the options. `python3 ~/.agents/hooks/git_base.py` prints the commit the branch started from, a stacked one too.
