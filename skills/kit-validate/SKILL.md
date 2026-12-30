---
name: kit-validate
description: Prove a change works by running it, and keep evidence of every test - a log, a screenshot or a video. Use for any behavior change before opening a pull request, or when asked to test something.
---

# Validate

Prove the change does what was asked, and leave proof someone can open without running anything.

**What to check.** Everything the goal says should work (`goal.md` in the evidence folder, or the request), used the way its user would: the command, the request, the page. Add the ways it can go wrong: bad input, nothing to show, no permission, a dependency that's down, running twice. Then the repository's own tests, lint and type checks. `python3 ~/.agents/hooks/stop_checks.py verify` runs the quick ones on the changed files; the full suite goes at the end, on the final code.

**A bug fix** is shown twice: the check failing without the fix, for the reason the report gives, and passing with it. Record the first one before the fix, turned around so it counts as passed: `evidence "Before the fix: an expired coupon applies" bash -c '! npm test -- coupon'`.

**Evidence of every test.** Whatever shows it best:

```bash
~/.agents/bin/evidence "an expired coupon is rejected" npm test -- coupon    # the log
~/.agents/bin/evidence --video "the full test suite" npm test                # and a video of the run
~/.agents/bin/evidence --add "the error under the field" error.png           # a screenshot or a video made elsewhere
```

It all lands in one folder per branch, with an `index.md` that lists it (`~/.agents/bin/evidence --dir`). Name each one after what it proves, in a few words. For anything on a screen, record a video and take a screenshot of each state you check: `browser-checks.md`, next to this file, has the how. Look at the screenshots and frames before calling it a pass.

Keep secrets and personal data out of what you record.

**When a check fails,** find the cause before changing anything. Fix the code, not the test, and run the check again under the same name, so the evidence is the final code's. `--add` keeps what the name already had, for a log and a screenshot of the same thing.

**What you can't run** (no access, no environment, production only) is not a pass. Say so, and write the steps for the user: the command or the clicks, with real values, and what they should see.

**Report** what you ran and what it showed, what failed, and what you didn't test.
