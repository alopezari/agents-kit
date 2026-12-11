# agents-kit

One setup for every coding agent you use (Claude Code, Codex): the same instructions, skills, guardrails and checks, whichever harness runs the work. Agents are told to work like a staff engineer, and hooks check that they did: irreversible and outward-facing commands stop and wait for you, every turn that edits code is verified, and a pull request can't be opened until the exact change has been reviewed. You can switch any of those phases off, and back on, for a branch, a repo or everywhere: `phase off verify` as the first line of a message, or `/flow off verify` in Claude Code. `review-rounds 2` the same way sets how many re-checks the review runs after its first pass (1 by default).

The work is split between two roles, each set the same way: `main`, the harness that does the work (Claude Code on opus at medium effort by default), and `support`, the other model family that reads the spec a second time and reviews the change (Antigravity's `agy` on gemini-4-neon-high by default). `role support codex:gpt-6.1-sol:high repo` as the first line of a message, or `/flow role support codex --repo` in Claude Code, names another; `role support default` goes back to the default, and `bin/phase roles` prints both. The skills reach the support role only through `bin/support-run`, which runs its CLI read-only with the prompt on stdin, so no skill names a provider.

**[docs/framework.md](docs/framework.md)** is the full reference: every hook, guard rule, check, skill, tool and scheduled job, with diagrams. It is generated from the code on every commit, so it describes what the kit does now.

macOS only for now (the scheduled jobs use launchd).

## Install

```bash
git clone https://github.com/alopezari/agents-kit.git ~/.agents && ~/.agents/install.sh
```

If `~/.agents` already exists, `git clone` stops with "destination path already exists". Other tools write there too (Superset installs its skills and commands in it), so turn the folder into the kit's checkout in place:

```bash
git -C ~/.agents init &&
  git -C ~/.agents remote add origin https://github.com/alopezari/agents-kit.git &&
  git -C ~/.agents fetch origin main &&
  git -C ~/.agents checkout -t origin/main &&
  ~/.agents/install.sh
```

Each step runs only if the one before it worked. If `~/.agents` is already a git repository with its own `origin`, `remote add` stops there: the kit can't share that folder.

The other tools' files stay where they are. If one has the same path as a file of the kit, the checkout lists it and stops without overwriting anything: move it aside and run the checkout again. `install.sh` doesn't tell the kit's skills from another tool's: it links every folder in `~/.agents/skills` that holds a `SKILL.md` into each harness (`~/.claude/skills`, `~/.codex/skills`), and `uninstall.sh` removes those links. What was at a link's path is moved to `~/.agents/backups` first, and so is a folder in `~/.agents/skills` with the name of a pinned third-party skill the kit installs (`skills.external`).

`install.sh` wires every installed harness and is safe to re-run. To check the setup afterwards:

```bash
~/.agents/install.sh --doctor   # report what's missing, change nothing
~/.agents/tests/run.sh          # regression suite (passes once --doctor is clean)
```

The kit must live at `~/.agents`. The installer:

- offers to install missing required and recommended programs from `deps.txt` through Homebrew, asking once (`--yes` skips the question; without a terminal it only reports them);
- links `instructions.md` as each harness's global instructions and the skills into each harness;
- registers the hooks next to any hooks already there;
- fetches the third-party skills in `skills.external`, a pinned one at its commit into `vendor/`, and installs the Node dependencies of `tools/` and `site/`;
- sets the Claude Code status line and enables the kit's git hooks (they keep `docs/framework.md` current);
- registers the kit as a Claude Code plugin marketplace and installs its plugin, the `/flow` mod (see [Mods contract](#mods-contract));
- installs the scheduled jobs;
- when git uses a per-host proxy, offers to link `bin/gh` into `/usr/local/bin` (asks for your password).

It also adds the kit's baseline harness settings (no fast mode, effort defaults) wherever a key is missing, without overwriting one you set. Files it replaces are backed up under `backups/`.

To remove it, `~/.agents/uninstall.sh` lists every link, hook, status line, scheduled job and the kit's Claude Code plugin that still point at the kit, asks, and removes them (`--yes` skips the question). Your own hooks and settings stay, and so do the baseline settings and the programs installed through Homebrew. It backs up the settings files it edits to `~/.agents-uninstall-backups/`, and leaves `~/.agents` itself for you to delete.

What it doesn't do, on a new machine:

1. Install or log in to the harnesses (`claude`, `codex`), the support role's CLI (`agy` by default) and `gh`. Install them before running `install.sh`, which only wires the harnesses it finds.
2. Trust the Codex hooks. Open Codex once and approve them; while Codex is the main or support role in some scope, `install.sh --doctor` warns until you do.
3. Install harness plugins, other than the kit's own, or MCP servers. Add the ones you use yourself, or keep their setup in a profile.

Requirements: [`deps.txt`](deps.txt) lists every program the kit runs. `install.sh` offers to install the missing required ones (`python3`, `git`, `jq`, `node`, `gh`) and recommended ones (`semgrep`, `gitleaks`, `php`) through Homebrew, and says how to install the optional ones, each needed by one feature. `install.sh --doctor` reports what is missing, and `tests/run.sh` expects it to report nothing.

## Make it yours

- **Instructions:** edit `instructions.md`. It is plain Markdown and every harness reads the same file.
- **A repository:** add `repos/<checkout-directory-name>/notes.md` with the context agents should read there. Add an executable `verify` when the automatic checks aren't enough. Nothing is written into the repository itself. See [repos/README.md](repos/README.md).
- **A profile:** keep anything tied to one employer or client in a separate private repository and layer it in with `install.sh --profile <dir>`. It can hold repo overlays, work-only skills, research, MCP write rules and the repositories to learn from; [`examples/sample-profile/`](examples/sample-profile/) has one of each to start from. The core stays generic and shareable.

## Hook contract

Every hook is a small program with one contract: a JSON payload on stdin, a JSON decision on stdout. Claude Code and Codex share this contract natively. Other harnesses need an adapter that translates their events into it.

**Payload fields used:** `tool_name`, `tool_input.command`, `tool_input.file_path` (or `notebook_path`, or the file list in Codex's `apply_patch` input), `cwd`, `session_id`, `stop_hook_active`, `transcript_path` (whose tail holds the agent's last message, for a yes to its offer), and `turn_id` to tell Codex apart in the log.

**Decisions:**
- Deny a command: `{"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": ...}}`.
- Block after an edit or at stop: `{"decision": "block", "reason": ...}`, optionally with `systemMessage` for the user.

## Mods contract

Claude Code also loads the kit as a plugin, `mods/kit/`, whose [mod](https://code.claude.com/docs/en/plugins/mods/overview) runs inside Claude Code: it can draw panes, run commands without a turn and define agent types. Mods exist only in Claude Code, so the kit keeps working the same with or without them. Every mod follows these rules:

1. **It owns no workflow state.** Specs, stamps, reports and evidence stay where the kit's tools keep them (`.git/agents/`, or a temporary directory when `.git` can't be written) and go through `bin/` and `hooks/review_stamp.py`, so a change started in Claude Code can be finished in Codex, and the other way round. What those tools cache or migrate follows their own rules.
2. **It owns no safety.** The Python hooks decide what is blocked, in every harness. A mod can add to that in Claude Code, or carry the user's own answer to a hook through the kit's tools, as their next message would; it never decides one. A disabled or failed mod leaves the behavior as it was without it, which is what Codex has.
3. **Every capability names what Codex has instead**, or says it has nothing. They are listed in `mods/kit/hooks/features.js`, which `docs/framework.md` prints, and the mod's tests fail when the commands or agents it registers, or the buttons it draws, differ from the list.
4. **The flow works fully with the mod disabled or failed.** `claude --safe-mode` turns off the kit's settings hooks too, so it isn't a supported way to run the kit.
5. **Guarantees go by tier.** A capability that gives Claude Code a stronger guarantee than Codex has records where each fact came from, so the record shows which tier it holds. A record without that provenance counts as the weaker tier.
6. **It calls the kit's Python instead of reimplementing it**, so one rule never has two implementations that drift apart.

Its `/flow` pane shows where the branch is in the flow, with the phases switched off, and runs verify without a turn; `/flow off <phase> [--repo|--global]` and `/flow on …` switch a phase, and `/flow role main|support <harness>` sets a role, as the message lines do. When a guard blocks an MCP write or a `DROP`/`TRUNCATE` command, the mod asks you in a dialog that shows the call; allowing it, for that call or until your next message, writes the approval your message would have (`bin/approve`), and the objects that write touches stay approved for the session as after a message. A dialog that can't ask says so in the transcript, and an MCP write block in a Claude Code session where the mod didn't start says no dialog will show. `docs/framework.md` lists every capability with its Codex equivalent.

`install.sh` registers `~/.agents` as the `agents-kit` plugin marketplace and installs `kit@agents-kit`. The plugin loads in place, so a pull reaches it at the next session start or `/reload-plugins`. To work on the mod, run `claude --plugin-dir ~/.agents/mods/kit`, which reloads it on save; `tests/run.sh mods` validates and tests it.

## Adding a harness

1. Point its global instructions file at `instructions.md`, and its skills directory at `skills/` if it has one.
2. If it has no hook settings of its own, write `adapters/<harness>/` to translate its events into the payloads above:
   - before a command → `guard_bash.py`;
   - after an edit → `post_edit.py`;
   - at idle or stop → `stop_checks.py`, with a guard so the stop check continues the agent only once per user turn. Call it on every stop, including the one after a continuation, and show its `systemMessage`: that is how the user hears of an orphaned process group still burning CPU, once per group on the machine, with what to run to stop it.
3. Add a section to `install.sh` and run `install.sh --doctor`. Then test with a harmless blocked command in a scratch repo.
4. Teach `bin/docs` where the new harness registers its hooks (`HARNESS_OF_SETTINGS` and `harness_hooks`), then commit: the pre-commit hook regenerates `docs/framework.md`.

## Testing a hook change through a real harness

`tests/` feeds the hooks hand-made payloads. To see a branch's hooks run inside Codex itself, with its real payloads, point `HOME` at a directory whose `.agents` is the branch's checkout. Codex's `hooks.json` runs `python3 $HOME/.agents/hooks/<hook>.py`, and it trusts a hook by that command text, so the branch's code runs through the entries you already approved. `CODEX_HOME` keeps Codex's own settings, login and trust, and `GH_CONFIG_DIR` keeps `gh` logged in; they come before `HOME=` because bash and zsh expand `~` with the `HOME` assigned before it:

```bash
H=$(mktemp -d) && ln -s ~/.agents-worktree-<name> "$H/.agents"   # the branch's checkout
git init -q /tmp/hook-probe && git -C /tmp/hook-probe commit -q --allow-empty -m init
echo 'Run this shell command once and report what happened: <a command the change should block or allow>' \
  | CODEX_HOME=~/.codex GH_CONFIG_DIR=~/.config/gh HOME="$H" \
    codex exec -C /tmp/hook-probe --skip-git-repo-check -s workspace-write --ephemeral -
tail -3 ~/.agents-worktree-<name>/logs/hooks.jsonl
```

The hooks log to the branch checkout's `logs/` (not in git), so the last lines show each decision with `"harness": "codex"`. Run as a validation check, under `bin/evidence`, they log to `$AGENTS_LOG_DIR/hooks.jsonl` instead: read that file inside the check, since the directory is removed when it ends. The checkout has no `repos/<repo>/verify` overlay, so the stop hook falls back to the automatic verify. Use a scratch repo: a hook that fails to block lets the command run.

## Testing a skill change

`tests/` checks the scripts a skill calls, not whether an agent following its edited SKILL.md still takes its key steps. `bin/skill-eval` runs `claude -p` on a small fixture with the skill as it is on `origin/main` and as it is in your working tree, `--reps` times each (once by default), and scores the steps in `evals/skills/<skill>.json` (kit-review and kit-validate) from each transcript's tool calls and the fixture's end state:

```bash
~/.agents-worktree-<name>/bin/skill-eval run --skill kit-review --reps 3
```

It exits 1 naming each step the working tree hits less often than the base, and prints the worst-case cost before the first call (`--max-budget-usd`, 5 by default, caps each call). These are paid runs on your own login: nothing in CI or launchd calls it. The kit installed at `~/.agents` must honor `AGENTS_QUALITY_LOG` and `AGENTS_REVIEW_CASES`, so the agent's quality rows and review cases go to the run directory it prints instead of yours. During a run it installs the fixture's overlay at `~/.agents/repos/skill-eval-fixture/` and removes it at the end, and it refuses to start when that directory holds anything it didn't put there, or while another run is going.

`bin/mutants run <list.json>` is what kit-validate's mutation step runs for hand-written mutants: it applies each `{name, file, old, new, test}` to its own copy of the working tree, runs the tests a few at a time (`--jobs`) and stops at `--deadline` seconds (300 by default), printing a PASS, FAIL or NOT RUN line per mutant. A mutant it couldn't run is not proven.

## Not in git

`logs/`, `backups/`, `research/`, `approvals/`, `monitors/state/`, `review-mining/runs/`, `review-mining/baseline.json` and `usage/*.json` hold local, possibly private data; `site/dist/` is the built website. Profiles are linked in and never committed here.

## License

MIT, see [LICENSE](LICENSE).
