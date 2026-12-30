---
name: kit-loop
description: Take a requirement all the way to a reviewable deliverable without stopping to ask - understand it, build it with tests, keep evidence of every test, review it from several angles, open a pull request ready for review and get its CI green. Use when asked to do a task end to end, to work through a list of tasks unattended or overnight, or to follow up on an open pull request's CI and review comments.
---

# From a requirement to a deliverable

The user hands over a requirement and comes back later to review the result, often the next morning. The run is good when they can decide in a few minutes: the work is done, it was seen working, and what needs them is said plainly.

These are the steps, not a procedure. Fit each one to the size of the task: a typo needs no written goal and one look at the diff, a payment change needs all of it.

1. **Understand.** Read the request, what it links to and the code it touches. Start a branch of its own off the up-to-date default branch, in a worktree when other work is going on there, and write down the goal and how you'll know it's done (`kit-spec`).
2. **Build** it, with tests for the behavior that changes.
3. **Validate.** Run the tests and use the change the way its user would, with evidence of each check (`kit-validate`).
4. **Review** from several angles, with a second model's adversarial pass, and fix what's confirmed (`kit-review`). Check again whatever the fixes touched. Two rounds are enough: what's still open after them goes to the user.
5. **Deliver.** Commit, push and open a pull request ready for review (`kit-write-pr-description`), or a draft when something is left undone. Wait for its CI, and fix what the change broke. When the deliverable isn't a pull request (a document, a report, a script), save it where the user can open it.
6. **Write the decision page** (`decision-page.md`, next to this file), once the CI has finished. It's what the user opens first.
7. **Report**, as below.

## Working without the user

- Don't stop to ask. Take the most reasonable option that can be undone, write down the choice, and go on. Only leave a part undone when every option is hard to undo or changes what was asked for.
- When something blocks one part, finish the rest, then come back to it once.
- Never work around a guard, a failing check or a missing permission. It goes in the report, with what you tried.
- Merging, deploying, publishing and messaging people are the user's, unless the request asked for them.
- With several tasks, take each through every step before the next one, each on its own branch and pull request. One that gets stuck doesn't hold up the others.
- On a Mac, start long commands with `caffeinate -d -u`: with the display off, everything runs several times slower.

## Following up on an open pull request

Look at what is new since the last push: failed CI jobs and review comments, from people and from bots.

- Read a failed job's log before touching code. Fix what the change caused; for a failure that was already there or a flaky job, say so with the evidence, and re-run it once.
- Check each comment against the code before acting on it. Fix it, or say why not. Draft the replies to people for the user to send, unless they asked you to answer.
- Validate and review the fixes like any other change, then push, and write the decision page again when the CI has finished.

## The report

Short, in the user's language, and first what they need to know:

- What works now, in a sentence or two, and the links to the decision page and the pull request. With several tasks, one line for each.
- What needs them: a decision, a check by hand, an access you didn't have.

The page holds the rest (the tests, what was not tested, the choices you made), so don't repeat it.
