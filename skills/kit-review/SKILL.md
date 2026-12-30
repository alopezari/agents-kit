---
name: kit-review
description: Review a change from several angles before a person reads it - solution fit, correctness, code quality, architecture, tests, and integration, security, performance or UX when they apply - plus an adversarial pass by another model, checking every finding before acting on it. Use before opening a pull request, before calling a non-trivial change done, or when asked to review a branch. For a pull request that isn't the user's, start from kit-review-pr.
---

# Review

Find what a demanding colleague would find, before they have to.

**Read** the goal (`goal.md` in `~/.agents/bin/evidence --dir`, or the request), your notes on the repository (`~/.agents/repos/<repo>/review.md` or `notes.md`, when there are any), and the whole diff from where the branch left its base, uncommitted and new files included (`python3 ~/.agents/hooks/git_base.py` prints that commit).

## The angles

Always:

- **Solution fit.** Does it solve the problem that was asked about, all of it and no more? Is there a simpler way to the same result? Would the person who asked recognize it as what they wanted?
- **Correctness.** Trace the real paths. A rule added on one path and missing on another (other callers, CLI, cron, API, preview); a cache or stored value that ignores a new input; empty, zero, duplicate or huge input; a failure read as "nothing found"; two runs at once, a late response, a timezone.
- **Code quality.** Can someone new follow it? Clear names, no needless layers or options, no copy of something the repository already has, no leftovers, and comments and docs that are true of the code as it is now.
- **Architecture.** Is each piece in the right place, with the dependencies pointing the right way? Does it follow the design that's there, or have a good reason not to? What will the next change here cost? Is anything hard to undo?
- **Tests.** Would each test fail if the code were wrong? Do they check what was asked, through what a caller sees? Were any removed or loosened?

When the change touches them:

- **Integration.** Everything on the other side: APIs, webhooks, queues, plugins, other services and repositories, existing data. Contracts kept, versions that run side by side, what happens when the other system is slow, down or answers something odd. Read the other side's code or docs instead of assuming.
- **Security and privacy.** Outside input checked on the way in and escaped on the way out, permission and intent checked on every action, no secrets or personal data in logs, errors or URLs.
- **Performance and operations.** Behavior with 100 times the data: queries in loops, work without a limit, work on every request. Whether someone could tell it's broken in production, and turn it off.
- **UX, accessibility and design.** Loading, empty and error states, keyboard and screen reader, small screens, copy, and whether it looks like part of the product.

## Who reviews

For a small change, go through the angles yourself, one at a time. For a larger one, give them to subagents that didn't write the code, in parallel, grouped as makes sense; without subagents, take them one after another. Tell each reviewer the goal, where the diff is and its angles, to edit nothing, and to report only what it traced: the place, what goes wrong, and for whom.

Then have another model attack the whole change. It runs no commands, so give it everything, and skip this only for something trivial:

```bash
{ echo "Review this change as an adversary: find where it breaks, what it misses and where the approach itself is wrong. For each finding give the file and line, what goes wrong and how to reproduce it. No praise, no style notes."
  echo "## Goal"; cat "$(~/.agents/bin/evidence --dir)/goal.md"
  echo "## Diff"; git diff "$(python3 ~/.agents/hooks/git_base.py)"
  echo "## Files around it"; cat path/to/what/the/diff/relies/on; } | ~/.agents/bin/second-opinion
```

A plain `git diff` leaves out new files that aren't committed: commit or add them first. It can take several minutes, so run it in the background while you go through the angles. If it fails or no other model is installed, go on and say so.

## What to do with the findings

Check each one yourself before acting on it: reproduce it, or follow the code to where it fails. Reviewers are often wrong, and so is the second model.

- **Real and worth fixing:** fix it, with a test that fails without the fix when it's a bug, and look for the same mistake elsewhere in the change.
- **Not real:** drop it.
- **Real but not from this change, or you can't tell:** tell the user, with what would settle it.

After the fixes, review the fixes and run the checks they affect again. Two rounds are enough.

**Report** in a few lines: what was fixed, what stays open and why it can or can't wait, and anything you didn't review. When the change is someone else's, list the findings, the most serious first, and fix nothing.
