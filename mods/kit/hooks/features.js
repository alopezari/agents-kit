// What each command, hook and agent type of the mod offers, and what Codex has instead: bin/docs prints it in
// docs/framework.md, and tests/flow.test.ts fails when the mod registers a command or agent, or draws a button,
// this list doesn't name.
// Kept as one JSON value after the `=`, which bin/docs reads without running JavaScript.
export const FEATURES = [
  {
    "command": "flow",
    "description": "Show where this branch is in the kit's flow, run verify without a turn, and switch a phase off or on, set the review's re-check rounds or the main and support roles",
    "capabilities": [
      {"name": "Phase and reports", "codex": "`bin/reports brief`"},
      {"name": "The phases switched off, with their scope, also on the default branch", "codex": "`bin/phase switches`"},
      {"name": "`/flow off|on <phase> [--repo|--global]`, typed at the prompt, switches a phase for the branch, the repo or every repo", "codex": "a message whose first line is `phase off|on <phase> [branch|repo|global]`"},
      {"name": "`/flow review-rounds <0-9> [--repo|--global]`, typed at the prompt, sets how many re-checks the review runs after its first pass (1 when unset)", "codex": "a message whose first line is `review-rounds <0-9> [branch|repo|global]`; `bin/phase review-rounds` reads it"},
      {"name": "`/flow role main|support <harness>[:<model>[:<effort>]]|default [--repo|--global]`, typed at the prompt, sets the harness that does the work (main) or the one that gives the second reading (support)", "codex": "a message whose first line is `role main|support <harness>[:<model>[:<effort>]]|default [branch|repo|global]`; `bin/phase roles` reads them"},
      {"name": "Follows the branch into the main checkout once kit-ship detaches the session's own", "codex": "the commands of this list, run from the main checkout"},
      {"name": "Stamps (verify, review, validate), current or not, and a verify that checked nothing or didn't run every check", "codex": "`python3 ~/.agents/hooks/review_stamp.py check --kind <kind>`"},
      {"name": "The last verify report's ran/not run/skipped/warning/error lines", "codex": "`cat \"$(~/.agents/bin/reports path verify)\"`"},
      {"name": "CI of the pushed HEAD", "codex": "`bin/ci-wait --once --no-log`"},
      {"name": "Context use", "codex": "nothing (Codex shows its own)"},
      {"name": "Run verify button, without a turn, on the checkout the pane shows", "codex": "`python3 ~/.agents/hooks/stop_checks.py verify` in a terminal"},
      {"name": "Refresh button, and a refresh after each turn while the pane is open", "codex": "running the commands above again"}
    ]
  },
  {
    "hook": "tool.call",
    "description": "Ask the user in a dialog when a kit guard blocks a call they could approve",
    "capabilities": [
      {"name": "A blocked MCP write or `DROP`/`TRUNCATE` command shown in a dialog: allowed once, until the user's next message, or kept blocked", "codex": "the user's next message naming the service, saying yes to the agent's question offering that write by name, or opening with `allow <statement>`; or `touch ~/.agents/approvals/<service>`"},
      {"name": "A dialog that can't ask (`bin/approve` failed, or it closed without an answer) said in the transcript, and an MCP write block in a session without the mod says no dialog will show", "codex": "none: Codex has no dialog, and its blocks say how to approve"}
    ]
  },
  {
    "agentPrefix": "review",
    "agent": "review-<lens>",
    "description": "One reviewer agent type per review lens",
    "capabilities": [
      {"name": "One for each lens `bin/triage --lens-briefs` prints: its brief from lenses.md, no edit tools, no CLAUDE.md block", "codex": "a subagent given the lens text from `skills/kit-review/lenses.md`"},
      {"name": "Each lens on Opus at high effort, whatever the session runs on", "codex": "the session's model"}
    ]
  },
  {
    "agentPrefix": "build",
    "agent": "build-<tier>",
    "description": "One builder agent type per risk tier",
    "capabilities": [
      {"name": "`build-low` on Sonnet at medium effort, `build-standard` (also without a spec) on Sonnet at high, `build-high` on Opus at high, each with the session's tools and CLAUDE.md; until 2026-11-13 `bin/build-ab` gives low and standard builds Sonnet or Opus in turn, at the same effort", "codex": "the session builds it, on its own model"},
      {"name": "Once its tests pass, each runs the handoff check (`skills/kit-review/handoff-check.md`) on the whole change, fixes what it finds and reports one line per check", "codex": "the session runs the same check before the review, from kit-review step 1"}
    ]
  },
  {
    "agentPrefix": "validate",
    "agent": "validate-runner",
    "description": "A runner for the validation's local checks",
    "capabilities": [
      {"name": "`validate-runner` runs the checks through `bin/evidence-video`, as a replay of the log for a long one, on Sonnet at medium effort and reports what each printed, leaving the verdict to the session", "codex": "the session runs the checks itself"}
    ]
  },
  {
    "agentPrefix": "pr",
    "agent": "pr-description",
    "description": "A writer for the pull request's description",
    "capabilities": [
      {"name": "`pr-description` writes the title and description into the body file on Sonnet at medium effort, following kit-write-pr-description; the session opens the PR", "codex": "the session writes it"}
    ]
  }
]
