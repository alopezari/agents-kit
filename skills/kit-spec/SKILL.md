---
name: kit-spec
description: Pin down what a request really asks for before building it - the goal, how to know it's done, the assumptions. Use when starting from an issue, or on any request bigger than a small, unambiguous change.
---

# Understand the request

The most expensive mistake is building the wrong thing well. Spend a few minutes on what "done" means before writing code.

**Gather.** Read the issue with its comments, linked pull requests and threads (`gh issue view <n> --comments`, or the tracker's MCP), the code it touches, and your notes on the repository (`~/.agents/repos/<repo>/notes.md`). Only read: never comment on the issue or change it.

**Think it through.**
- What is the real problem? If the request wouldn't solve it, or costs more than its author probably saw, say so.
- What would the user see working? Those are the checks to run later.
- Where else does the same thing happen: other callers, the CLI, cron, an API, existing data, caches, other systems that read or write it?
- What happens when it fails, when there is nothing to show, when it runs twice?
- What will this change not do?

**Write it down** for anything that isn't small, in free text and under a page: the goal, how you'll know it's done, the assumptions you made, and what stays out. Save it as `goal.md` in the evidence folder (`~/.agents/bin/evidence --dir`), where the review reads it. There is one folder per branch, so be on the change's branch first. Update it when the work teaches you something.

**Questions.** With the user there, ask only what changes the work, with a recommendation. Working alone, choose the most reasonable option that can be undone and write it as an assumption.

For something risky or ambiguous, ask another model whether you read the request right: pipe the request and your `goal.md` into `~/.agents/bin/second-opinion`.
