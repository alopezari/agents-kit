---
name: kit-write-pr-description
description: Write a short, friendly and professional pull request title and description for coworkers - Description, Changes added and Testing instructions, or the repository's own template with the empty sections removed. Use whenever opening or updating a pull request.
---

# Pull request description

A coworker should know in under a minute what the change does and how to try it. Read the actual diff and the goal first, and write only what's true of the final code.

**Title:** what changes for whoever uses it, in the repository's own style (look at the last merged ones).

**Body,** unless the repository has a template:

```markdown
## Description
Two or three sentences: the problem, and what happens now. Link the issue (`Fixes #123`).

## Changes added
- What was added or changed, in terms of behavior. Not a list of files.

## Testing instructions
1. A step someone can follow, with real values.
2. What they should see.
```

**With a template** (`.github/PULL_REQUEST_TEMPLATE.md`, `.github/PULL_REQUEST_TEMPLATE/`, or the same in the root or `docs/`), use its sections and its order, and fit the content above into them. Remove its comments and placeholders, and the sections that are optional or would stay empty. Keep the ones that automation reads (a changelog entry, a checkbox a bot looks for) and what the template says is required. Tick a box only when it's true.

**Add a line or a short section only when the reviewer needs it:** a risk, a migration, something that breaks, how to turn it off, a choice they'd question, what wasn't tested. For a visual change, a screenshot; `gh` can't upload one, so name the files for the user to drop in.

**Tone:** "Writing to coworkers" in `~/.agents/instructions.md`: a colleague explaining their work, with no selling and nothing the diff already shows. Write it in English unless the repository uses another language.

**Leave out** local paths, the evidence folder, notes about the process (rounds, angles, models), AI attribution, and anything private in a public repository.

Write the body to a file outside the repository and open the pull request with it:

```bash
gh pr create --title "<title>" --body-file <file>
```

Add `--draft` only when the change isn't finished, reviewed and tested yet, and say in the description what's missing.

Read it once more as someone who has never seen the change, and cut what they don't need. When updating one, change only what's no longer true, and keep what other people wrote.
