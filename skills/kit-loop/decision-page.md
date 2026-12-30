# The decision page

The user didn't follow the work. This page is how they see what came out of it, and decide in a few minutes. Write `decision.md` in the evidence folder and turn it into the page:

```bash
$EDITOR "$(~/.agents/bin/evidence --dir)/decision.md"   # write it with your own tools
~/.agents/bin/decision-page                             # prints the path of decision.html
```

The page adds by itself the result, log, screenshots and video of every check you ran with `bin/evidence`, the goal (`goal.md`), the files changed and the pull request's CI. Don't repeat those. A failed check or a red CI makes the verdict "Not ready to merge", whatever the notes say.

What you write is what only you know:

```markdown
# An expired coupon no longer applies at checkout

One or two sentences: what works now, and for whom.

Not ready: only when it isn't, and why.

## Your decisions
- **Should old orders be recalculated?** I left them as they are. Recalculating 1,200 orders can't be undone. I'd leave them.

## Not tested
- **The email in Outlook.** If it's wrong, the button shows without its background. To check: send yourself order 999 from Orders → Resend, and look for a blue button.

## Problem
What was wrong, who noticed it and how much it matters. The cause, if it was a bug.

## Solution
What changed and why this way, and what you discarded.

## Where it could break
The parts that could suffer, and what checked each one. How to undo it.

## Review
Who reviewed it, and what nobody looked at.
- Fixed: a coupon in capitals skipped the check.
- Open: the list is slow with 10,000 coupons. It was already slow. It can wait because no shop has more than 200.
- Not real: the date compares in UTC on both sides.
```

- `Your decisions`, `Not tested` and `Review` always go in; write "None" when there is nothing. The page says so when one is missing.
- The rest is free: add, drop or rename sections to fit the work. A table for before and after, a screenshot or a diagram often explains more than a paragraph: `![the error under the field](expired.png)` shows a file of the evidence folder, SVG included.
- Write for someone who has never seen the code: plain words, what it means for the people who use it, and names of files only where they help. For each decision, give the options, what each costs and your recommendation. For each gap, what they would see if it were wrong, and the exact steps to check it.
- Read the page before handing it over, and write it again after any later change.
