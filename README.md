# agents-kit

One setup for every coding agent: the same instructions, the same few skills, and hooks that stop what can't be undone. Hand an agent a requirement, and come back to a pull request that was tested, reviewed from several angles and is ready to read, with one page that tells you what was done and what you have to decide.

## Install

```bash
git clone https://github.com/alopezari/agents-kit.git ~/.agents && ~/.agents/install.sh
```

If `~/.agents` already exists because another tool writes there, turn it into the kit's checkout in place:

```bash
git -C ~/.agents init &&
  git -C ~/.agents remote add origin https://github.com/alopezari/agents-kit.git &&
  git -C ~/.agents fetch origin main &&
  git -C ~/.agents checkout -t origin/main &&
  ~/.agents/install.sh
```

The installer links the instructions and skills into each agent it finds (Claude Code, Antigravity, Codex), registers the hooks next to the ones already there, fetches the third-party skills in `skills.external`, and offers to install missing programs with Homebrew. It is safe to re-run, and what it replaces goes to `~/.agents-backups`. The kit must live at `~/.agents`, and is only tested on macOS.

```bash
~/.agents/install.sh --doctor   # say what is missing, change nothing
~/.agents/uninstall.sh          # take the kit out of the agents
```

Codex runs no hook you haven't approved: open it once after installing and approve them.

## From a requirement to a pull request

Ask for a task end to end ("take this issue to a pull request", "work through these tonight") and `kit-loop` runs these steps without stopping to ask. Each skill also works alone.

| Step | Skill | What it leaves |
| --- | --- | --- |
| Understand | `kit-spec` | The goal, how to know it's done, the assumptions |
| Build | | The change on its own branch, with tests |
| Validate | `kit-validate` | Evidence of every test: a log, a screenshot or a video |
| Review | `kit-review` | A review from several angles and by another provider's model, with every finding checked |
| Deliver | `kit-write-pr-description` | A pull request ready for review, with green CI: description, changes added, testing instructions |
| Decide | `kit-loop` | The decision page: the verdict, your decisions, what wasn't tested, and every test with its evidence |

The skills say what a good result looks like and leave the rest to the agent. Nothing is stamped or numbered, and no step blocks the next one.

These commands do the parts a model can't:

- `bin/evidence "<what it proves>" <command>` runs a check and keeps its log, and with `--video` a recording. Everything lands in `~/.agents/evidence/<repository>/<branch>/`, listed in its `index.md`.
- `bin/decision-page` turns the agent's notes (`decision.md`), that evidence, the files changed and the pull request's CI into `decision.html`, one local file. The verdict comes from the results, not from the notes.
- `bin/second-opinion < prompt` asks another provider's model: Antigravity, Codex or Claude, whichever is installed. `$SECOND_OPINION` names the one you want.
- `bin/prune-merged` removes the worktrees and branches whose work is merged. A session start runs it for the worktrees once a day.

## When someone asks you for a review

```bash
~/.agents/bin/review-requests on      # from now on
~/.agents/bin/review-requests status  # what it did
~/.agents/bin/review-requests off
```

While it's on, your Mac looks on GitHub every two minutes. When someone asks you to review a pull request, Claude Code reviews and tests it in a clone of its own and submits a GitHub review, signed as your agent's, with its findings and suggestions on the lines they're about. The [`kit-review-pr`](skills/kit-review-pr/SKILL.md) skill says how: it uses `kit-review` and `kit-validate`, and decides the verdict. It also works in a session, where you see the review before it's submitted.

- It requests changes only for something real, that happens in normal use and has consequences because of the pull request. It comments when it can't tell yet, and approves everything else. An approval asks for nothing: smaller findings stay in the review's evidence, for you. GitHub counts it as yours. Where one approval is enough to merge, nobody else may look at the change.
- After two reviews in a row that didn't approve, it submits a third only if it finds nothing to hold the merge for. Otherwise it asks you.
- It only comments when the author is from outside the repository, when the pull request is yours or a draft it would approve, and instead of approving when the branch changed meanwhile.
- After changes, the author gets a new review with GitHub's "Re-request review". A pull request where you commented after being asked, or have a review started, gets none.
- A question that is yours to decide gets the agent's take, and the review says so and how to ask for your own answer. When they ask for it, or when deciding wrong would be hard to undo, the question waits for you.
- Only requests made to you count, not those to your teams.
- It looks on github.com, and on the GitHub Enterprise servers you write in `local/github-hosts.json`, each with the proxy it needs and the command that opens it (`review-requests --help` shows how). When it can't reach one, `status` says so, and its requests are answered once it can.
- The agent is kept from writing to GitHub, and has no access to your Slack or mail. When the author is from outside the repository, it reads the code and never runs it. In a public repository, it gets only the comments of people who belong to it.
- A review that fails is tried three times. Then you get a notification, and `status` says why. Each review's evidence is in `~/.agents/evidence/<repository>/pr-<number>-<commit>/`.

### When a question waits for you

You get a notification, and `status` lists it until it's answered. With T3 Code installed and `~/.agents` as one of its projects, a session there also tells you what they ask and shows you a draft of the reply, and publishes nothing until you say so. If T3 Code is closed, the session appears once you open it. A question from someone outside the repository gets no session, because agents there can do anything.

Meanwhile that pull request gets no other review, whatever its author does. Answer with a comment, from the session or on GitHub, and the review goes on by itself, counting on what you said. Submit a review yourself, and it's closed until somebody asks again.

### By hand

To review one now, `~/.agents/bin/review-requests review <url>` prints the review, and `--post` submits it, unless it leaves a question for you.

## What the hooks do

| Hook | What it does |
| --- | --- |
| `guard_bash.py` | Stops commands that can't be undone or that reach other people: recursive deletes outside the working directory, discarded work, force pushes, pushes to a protected branch, merges, publishing, dropped databases, deploys, `sudo`, and what you haven't approved on a pull request that waits for your answer |
| `guard_mcp.py` | Stops writes to Linear, Slack, Gmail and Google Calendar, and to the services you add |
| `guard_files.py` | Asks before the design skill's own files (`PRODUCT.md`, `DESIGN.md`, `.impeccable/`) go into a repository other people work in |
| `prompt_approvals.py` | Lets one through when your message asks for it ("merge it", "create the issue in Linear") |
| `post_edit.py` | Checks each edited file's syntax |
| `stop_checks.py` | At the end of a turn, looks for secrets and leftovers in the change, and runs the linters and tests related to it |
| `prune_daily.py` | Starts the daily clean-up of merged worktrees |

They stop a careless agent, not a determined one.

## Make it yours

- **Instructions:** `instructions.md`, plain Markdown that every agent reads.
- **A repository:** `repos/<name>/notes.md`, and a `verify` script when the automatic checks aren't enough. See [repos/README.md](repos/README.md).
- **This machine:** `local/notes.md` is for what every agent should know about it in any repository, such as how to reach a server behind a VPN. `local/voice.md` has messages you wrote yourself, so that what goes out in your name sounds like you. `local/github-hosts.json` is described above, `local/personal-repos.txt` lists the `host/owner` pairs that are yours alone, and `local/mcp-writes.json` adds services to guard (the format is at the top of `hooks/guard_mcp.py`).

Git ignores all of that but the instructions, so nothing about an employer or a client ends up in this repository.

## Add another agent

A hook reads a JSON event on stdin and prints a JSON decision, in the format Claude Code and Codex share. An agent with that format needs its function in `adapters/install.py`, an entry in `HARNESSES`, `EDITS` and `SHELLS`, and its paths in `uninstall()`. One with another format also needs an adapter that translates its events, as `adapters/antigravity/hook.py` does.

## Tests

```bash
tests/run.sh                                # everything
tests/run.sh install evidence               # some files
python3 tests/test_evidence.py <test name>  # one test
```

They run in a temporary home, from any checkout, and never touch your setup.

## License

[MIT](LICENSE). The third-party skills keep their own.
