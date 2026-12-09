// The kit inside Claude Code. Everything here shows or runs the kit's own tools: the state stays with them
// and the decisions in the Python hooks, so Codex and a session without this mod get the same flow.
import { FEATURES } from './features.js'

const PANE = 'flow'
const PROCESS_TIMEOUT_MS = 30_000
// phase_switches.py's exit for a switch it refused; 1 is Python's own for a crash.
const SWITCH_REFUSED = 3
// ci-wait --once makes one GitHub round trip per check source, and one more for the no-CI probe when there are none,
// each bounded at 30 s; a GitHub slower than this reads as couldn't read.
const CI_TIMEOUT_MS = 90_000
const STAMPS = [['verify', 'verify'], ['review', 'review'], ['validate', 'validate']]
const CI_OUTCOMES = { 0: 'passed', 1: 'failed', 2: 'running', 3: 'no checks', 4: 'unreadable', 5: 'none in this repo' }
const REPORT_LINE = /^(ran|not run|skipped|warning|error):/
const VERIFY_TAIL_LINES = 8
// Claude Code refuses a Text string over 10,000 characters; a verify line can be any length.
const LINE_CHARS = 500
// stop_checks.py bounds the repo's verify at 600 s, but not its own git reads and stamp writes around it.
const VERIFY_DEADLINE_MS = 660_000
// What `stop_checks.py verify` prints when the run passed without checking anything.
const CHECKED_NOTHING = 'verify passed, but it checked nothing'
// What it prints when the run passed but left a test run without a verdict.
const LEFT_OUT = 'verify passed, but not every check ran'
// A gathering whose branch or HEAD moved while it ran is gathered again, this many times in all.
const GATHER_ATTEMPTS = 2
const NEEDS_ATTENTION = /couldn't read|^Couldn't|^CI: failed|^Run verify.* failed/

// Each review lens becomes the agent type `kit:review-<key>`, briefed from what `bin/triage --lens-briefs` cuts
// out of lenses.md. No edit tools is a convenience for the reviewer, not a guard (Bash can still write): the hooks
// run for subagents too.
const REVIEWER_TOOLS = ['Read', 'Grep', 'Glob', 'Bash']
// The build runs on the model and effort of the spec's risk tier; the session plans, delegates and fixes.
const BUILDERS = [
  { tier: 'low', model: 'sonnet', effort: 'medium' },
  { tier: 'standard', model: 'sonnet', effort: 'high' },
  { tier: 'high', model: 'opus', effort: 'high' },
]
// Registering takes tens of milliseconds and must land before the first turn (`claude -p` starts one at once), so the
// session start waits for it, but never longer than this.
const AGENTS_WAIT_MS = 2_000

// What the pane draws. One gathering runs at a time: a request during one gathers again once it ends.
let shown = null
let gathering = false
let gatherAgain = false
let verifyRun = { state: 'idle' }
// A verify stopped at its deadline holds the button until its child is gone, so two never write one report.
let verifyStopping = false

async function run($, argv, cwd, timeoutMs = PROCESS_TIMEOUT_MS) {
  try {
    return await $.process.run(argv, { cwd, timeoutMs })
  } catch (error) {
    return { failure: messageOf(error) }
  }
}

function messageOf(error) {
  return String(error?.message ?? error)
}

function failureOf(result) {
  if (result.failure) return result.failure
  return 'exit ' + result.exitCode + (result.stderr?.trim() ? ': ' + result.stderr.trim().split('\n')[0] : '')
}

async function kitDir($) {
  return (await $.env.get('HOME')) + '/.agents'
}

async function stampLine($, kit, root, label, kind) {
  const check = (stampKind) => run($, ['python3', kit + '/hooks/review_stamp.py', 'check', '--kind', stampKind], root)
  const result = await check(kind)
  if (result.exitCode === 0) return label + ': current'
  if (result.exitCode !== 1) return label + ": couldn't read: " + failureOf(result)
  if (kind === 'verify') {
    const empty = await check('verify-empty')
    if (empty.exitCode === 0) return label + ': current, but it checked nothing'
    if (empty.exitCode !== 1) return label + ": couldn't read: " + failureOf(empty)
    const partial = await check('verify-partial')
    if (partial.exitCode === 0) return label + ': current, but not every check ran'
    if (partial.exitCode !== 1) return label + ": couldn't read: " + failureOf(partial)
  }
  return label + ': not current'
}

async function verifyReportLines($, kit, root) {
  const path = await run($, [kit + '/bin/reports', 'path', 'verify'], root)
  if (path.failure || path.exitCode !== 0) return ["couldn't read: " + failureOf(path)]
  const file = path.stdout.trim()
  try {
    if (!(await $.fs.exists(file))) return ['no verify run yet']
    const { mtimeMs } = await $.fs.stat(file)
    const lines = (await $.fs.read(file)).split('\n')
    return [lines[0].replace(/^# /, '') + ' · ' + dateTimeOf(mtimeMs), ...lines.filter((line) => REPORT_LINE.test(line))]
  } catch (error) {
    return ["couldn't read: " + messageOf(error)]
  }
}

async function ciLine($, kit, root, head) {
  const upstream = await run($, ['git', 'rev-parse', '--verify', '--quiet', '@{u}'], root)
  if (upstream.exitCode === 1) return 'CI: HEAD not pushed (no upstream)'
  if (upstream.failure || upstream.exitCode !== 0) return "CI: couldn't read: " + failureOf(upstream)
  const pushed = await run($, ['git', 'merge-base', '--is-ancestor', head, '@{u}'], root)
  if (pushed.failure || pushed.exitCode > 1) return "CI: couldn't read: " + failureOf(pushed)
  if (pushed.exitCode === 1) return 'CI: HEAD not pushed'
  const ci = await run($, [kit + '/bin/ci-wait', '--sha', head, '--once', '--no-log'], root, CI_TIMEOUT_MS)
  const outcome = ci.failure ? undefined : CI_OUTCOMES[ci.exitCode]
  if (!outcome) return "CI: couldn't read: " + failureOf(ci)
  const reason = ci.exitCode === 4 ? (ci.stderr.trim() || ci.stdout.trim()).split('\n')[0] : ''
  const line = 'CI: ' + outcome + (reason ? ': ' + reason : '')
  const status = await run($, ['git', 'status', '--porcelain'], root)
  if (status.failure || status.exitCode !== 0) {
    return line + ", for " + head.slice(0, 7) + "; couldn't tell whether there are uncommitted changes: " + failureOf(status)
  }
  return line + (status.stdout.trim() !== '' ? ', for ' + head.slice(0, 7) + ' without the uncommitted changes' : '')
}

async function contextLine($) {
  try {
    const { context } = await $.session.usage()
    return 'context: ' + (context?.percent === undefined ? '–' : Math.round(context.percent) + '%')
  } catch {
    return 'context: –'
  }
}

function timeOf(ms) {
  return new Date(ms).toTimeString().slice(0, 8)
}

function dateTimeOf(ms) {
  const date = new Date(ms)
  const pad = (n) => String(n).padStart(2, '0')
  return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate()) + ' ' + timeOf(ms)
}

// The checkout at `cwd`: { root, branch, head, inMain? }, or { none } saying why there is no change to follow.
async function checkout($, cwd) {
  const top = await run($, ['git', 'rev-parse', '--show-toplevel'], cwd)
  if (top.failure) return { none: "Couldn't read the repository: " + top.failure }
  // git exits 128 for "not a git repository", and for a refused or broken one too.
  if (top.exitCode !== 0 && /not a git repository/.test(top.stderr)) return { none: 'Not in a git repository: no change to follow.' }
  if (top.exitCode !== 0) return { none: "Couldn't read the repository: " + failureOf(top) }
  const at = await branchAt($, top.stdout.trim())
  if (at.none || at.branch) return at
  return (await mainCheckout($, at.root)) ?? { none: 'Detached HEAD: no change to follow.' }
}

async function branchAt($, root) {
  const [branch, head] = await Promise.all([
    run($, ['git', 'branch', '--show-current'], root),
    run($, ['git', 'rev-parse', 'HEAD'], root),
  ])
  if (head.failure || head.exitCode !== 0) return { none: "Couldn't read HEAD: " + failureOf(head) }
  if (branch.failure || branch.exitCode !== 0) return { none: "Couldn't read the branch: " + failureOf(branch) }
  return { root, branch: branch.stdout.trim(), head: head.stdout.trim() }
}

// kit-ship frees the branch by detaching the session's worktree (bin/free-branch), and the user checks it out in the main one.
async function mainCheckout($, root) {
  const listed = await run($, ['git', 'worktree', 'list', '--porcelain'], root)
  if (listed.failure || listed.exitCode !== 0) return { none: "Detached HEAD, and couldn't find the main checkout: " + failureOf(listed) }
  const first = listed.stdout.split('\n\n')[0]
  const main = /^worktree (.+)$/m.exec(first)?.[1]
  if (!main || main === root || /^bare$/m.test(first)) return null
  const at = await branchAt($, main)
  return at.none || at.branch ? { ...at, inMain: !at.none } : null
}

function clip(text) {
  return text.length > LINE_CHARS ? text.slice(0, LINE_CHARS - 1) + '…' : text
}

function nameOf(at) {
  return at.branch + ' @ ' + at.head.slice(0, 7) + (at.inMain ? ' in the main checkout' : '')
}

function sameCheckout(a, b) {
  return !a.none && !b.none && a.root === b.root && a.branch === b.branch && a.head === b.head
}

// The facts for the change the session is on: { none } when there is no change to follow, otherwise a
// heading naming the branch and HEAD they describe, and one list of lines per section.
async function collect($) {
  const kit = await kitDir($)
  for (let attempt = 1; ; attempt++) {
    const at = await checkout($, await $.session.cwd())
    if (at.none) return at
    // The brief comes first: on the default branch it is the only answer, and CI can take ninety seconds.
    const brief = await run($, [kit + '/bin/reports', 'brief'], at.root)
    let flow
    if (brief.failure || brief.exitCode !== 0) flow = ["couldn't read: " + failureOf(brief)]
    else {
      flow = brief.stdout.split('\n').filter((line) => line && !/^\s/.test(line) && !line.startsWith('Read one in full'))
      if (flow[0] === 'phase: ') {
        return { none: at.inMain ? 'Detached HEAD, and the main checkout is on the default branch: no change to follow.' : 'On the default branch: no change to follow.' }
      }
    }
    const [stamps, report, ci, context, gatheredAt] = await Promise.all([
      Promise.all(STAMPS.map(([label, kind]) => stampLine($, kit, at.root, label, kind))),
      verifyReportLines($, kit, at.root),
      ciLine($, kit, at.root, at.head),
      contextLine($),
      $.clock.now(),
    ])
    // Read again from the session's directory: Claude Code's /cd can move it while this gathers.
    const after = await checkout($, await $.session.cwd())
    if (after.none) return after
    const moved = !sameCheckout(at, after)
    if (moved && attempt < GATHER_ATTEMPTS) continue
    return {
      root: at.root,
      branch: at.branch,
      heading: nameOf(at) + ' · gathered ' + timeOf(gatheredAt) + (moved ? ' · the checkout moved while gathering: Refresh' : ''),
      sections: [['Flow', flow], ['Stamps', stamps], ['Last verify report', report], ['CI and context', [ci, context]]],
    }
  }
}

async function collectOrSayWhy($) {
  try {
    return await withSwitches($, await collect($))
  } catch (error) {
    return { none: "Couldn't gather the flow: " + messageOf(error) }
  }
}

async function gather($) {
  if (gathering) {
    gatherAgain = true
    return
  }
  gathering = true
  try {
    $.ui.invalidate('ui.render')
    do {
      gatherAgain = false
      shown = await collectOrSayWhy($)
      $.ui.invalidate('ui.render')
    } while (gatherAgain)
  } finally {
    gathering = false
  }
  $.ui.invalidate('ui.render')
}

// With no change to follow, the repo's and every repo's switches still apply.
async function withSwitches($, facts) {
  if (!facts.none) return facts
  const listed = await run($, [(await kitDir($)) + '/bin/phase', 'switches'], await $.session.cwd())
  if (listed.failure || listed.exitCode !== 0) return { none: facts.none + "\nPhases off: couldn't read: " + failureOf(listed) }
  const off = listed.stdout.trim().split('\n').filter(Boolean).map((line) => line.replace(': off (', ' ('))
  return off.length ? { none: facts.none + '\nPhases off: ' + off.join(', ') } : facts
}

function asText(facts) {
  if (facts.none) return clip(facts.none)
  return [clip(facts.heading), ...facts.sections.flatMap(([title, lines]) => ['', title + ':', ...lines.map((l) => '  ' + clip(l))])].join('\n')
}

function verifyLines() {
  if (verifyRun.state === 'idle') return []
  if (verifyRun.state === 'running') return ['Run verify: running…']
  return ['Run verify ' + verifyRun.verdict, ...(verifyStopping ? ['stopping it: the button works again once it has ended'] : []), ...verifyRun.tail]
}

// One verify on the checkout the pane follows now: its verdict and the last lines of its own output.
async function verifyHere($) {
  const at = await checkout($, await $.session.cwd())
  if (at.none) return { verdict: 'did not run: ' + at.none, tail: [] }
  const kit = await kitDir($)
  const startedAt = await $.clock.now()
  const named = (verdict) => ({ verdict: 'on ' + nameOf(at) + ' at ' + timeOf(startedAt) + ': ' + verdict, tail })
  const tail = []
  const partial = { stdout: '', stderr: '' }
  let checkedNothing = false
  let leftOut = false
  // The marker is stop_checks.py's own, on stderr; the repo's verify output reaches stdout.
  const keep = (line, stream) => {
    if (stream === 'stderr' && line.startsWith(CHECKED_NOTHING)) checkedNothing = true
    if (stream === 'stderr' && line.startsWith(LEFT_OUT)) leftOut = true
    if (!line.trim()) return
    tail.push(line)
    if (tail.length > VERIFY_TAIL_LINES) tail.shift()
  }
  const child = $.process.spawn({ argv: ['python3', kit + '/hooks/stop_checks.py', 'verify'], cwd: at.root })
  const timer = new AbortController()
  const deadline = $.clock.sleep(VERIFY_DEADLINE_MS, { signal: timer.signal }).then(() => 'deadline', () => 'cancelled')
  try {
    for (;;) {
      const step = await Promise.race([child.next(), deadline])
      if (step === 'deadline') {
        // Not awaited: a child stuck mid-step finishes its return only after that step.
        verifyStopping = true
        child.return()
          .catch((error) => $.ui.log('flow: stopping verify: ' + messageOf(error), { to: 'debug' }))
          .finally(() => {
            verifyStopping = false
            $.ui.invalidate('ui.render')
          })
        return named('failed (no result after ' + VERIFY_DEADLINE_MS / 1000 + ' s)')
      }
      if (step.done) {
        keep(partial.stdout, 'stdout')
        keep(partial.stderr, 'stderr')
        const { code, signal } = step.value
        if (code !== 0) return named('failed (' + (signal ? 'killed by ' + signal : 'exit ' + code) + ')')
        return named(checkedNothing ? 'passed, but it checked nothing' : leftOut ? 'passed, but not every check ran' : 'passed')
      }
      const stream = step.value.stream === 'stderr' ? 'stderr' : 'stdout'
      const lines = (partial[stream] + step.value.text).split('\n')
      partial[stream] = lines.pop().slice(0, LINE_CHARS + 1)
      lines.forEach((line) => keep(line, stream))
    }
  } finally {
    timer.abort()
  }
}

async function runVerify($) {
  if (verifyRun.state === 'running' || verifyStopping) return
  verifyRun = { state: 'running' }
  $.ui.invalidate('ui.render')
  try {
    verifyRun = { state: 'done', ...(await verifyHere($)) }
  } catch (error) {
    verifyRun = { state: 'done', verdict: "failed: couldn't run: " + messageOf(error), tail: [] }
  }
  await gather($)
}

function reviewerPrompt(lens) {
  return [
    `You are one reviewer in the kit's review, with one lens: ${lens.title}. You read files and run read-only`,
    'commands; you never edit files. The spawn prompt gives the base ref, the goal, the spec when there is one, and how',
    "to report. The repository's own AGENTS.md or CLAUDE.md, when it has one, holds its conventions: read it when a",
    'finding depends on them. When `~/.agents/repos/$(~/.agents/bin/repo-name)/review.md` exists (run `repo-name` in the',
    'checkout you review), it is the review guide for that repository: what failure looks like there and what to skip. Read it',
    "first and apply it; where it conflicts with the spawn prompt's instructions (a nit cap, say), the guide wins.",
    '',
    lens.brief,
  ].join('\n')
}

const BUILDER_PROMPT = [
  "You build one change in the kit's flow, as the session that delegated it would: you have its tools and its",
  'CLAUDE.md, and its hooks run for you. You do not see its conversation: the spawn prompt gives the goal, the spec',
  "path when there is one, and any correction the user made. Read the spec, the code it touches and the repository's",
  'AGENTS.md or CLAUDE.md first. Build test first: for each acceptance criterion whose verify: can be an automated',
  'test, write the test, run it and see it fail for the reason the criterion names, then implement until it passes.',
  'Keep to the spec; when the work needs something it does not say, stop and report that instead of widening the',
  'change. Commit nothing. Once your tests pass, run the checks in `~/.agents/skills/kit-review/handoff-check.md` on',
  'your whole change and fix what they find; when you cannot read that file, say the handoff check was not checked',
  'and why. Report the files you changed, each test you ran with the failing output before the code and the passing',
  'output after, one line per check of the handoff check, and every departure from the spec, with why.',
].join('\n')

const RUNNER_PROMPT = [
  "You run the local checks of the kit's validation that the spawn prompt lists, each with its id and command.",
  'Run every check through',
  '`~/.agents/bin/evidence-video [--replay] --check <text> --case <+|−> --expected <text> <id> <command>` with the',
  'Check, Case and Expected it gives, adding `--replay` when the spawn prompt marks the check as long, so its output',
  'and its video are saved. Give a live run a command timeout of at least',
  'EVIDENCE_VIDEO_MAX (90 by default) plus 90 seconds. A replay has no cap: it runs the check in full before',
  'recording, so give it the time the check takes plus 270 seconds, or run it in the background when that is longer',
  'than the tool allows. A check that needs setup is a script that sets up, runs and cleans up, which you',
  'save in `$EV/checks/` with `~/.agents/bin/reports save check <id>.sh <file>` (`<id>.php` for PHP), its draft',
  'kept outside the working tree or piped in, and run by its path from the working tree (EV is',
  '`~/.agents/bin/reports path evidence`; inside `.git` the evidence records no content): it stays with the',
  'evidence, so anyone can re-run the check. A check leaves no untracked files behind.',
  'Never edit the repository, and never print a secret. For each check, report its id, exit code, log and video',
  'and the output line that bears on what it checks, never a PASS or FAIL verdict: the session judges each one',
  'against what it expected. A check that could not run is reported as such, with the error.',
].join('\n')

const DESCRIBER_PROMPT = [
  "You write the title and description of the kit's pull request for the change the spawn prompt names. Read",
  '`~/.agents/skills/kit-write-pr-description/SKILL.md` and follow it, with the evidence it asks for: the reports',
  '`~/.agents/bin/reports` prints, the validation section `~/.agents/bin/pr-validation` builds, and the spec the spawn',
  'prompt names. Save the description with `~/.agents/bin/reports save pr-body <file>`, its draft kept outside',
  'the working tree or piped in (the kit\'s reports sit where your Write tool may be refused), and report the',
  'title and the path it prints, the body file.',
  'You never open, edit or comment on a pull request, and never push: the session does.',
].join('\n')

// Registered whatever triage does: a build, a validation run or a description needs no lens briefs.
async function registerWorkers($) {
  const workers = [
    ...BUILDERS.map(({ tier, model, effort }) => ({
      name: 'build-' + tier,
      description: `Builds a change whose spec's tier, on triage's Spec: line, is ${tier}` + (tier === 'standard' ? ', or that has none' : '') +
        `, on ${model} at ${effort} effort: the first build only, fixes after it are the session's. Give it the goal, the ` +
        'spec path and any correction the user made.',
      prompt: BUILDER_PROMPT,
      model,
      effort,
    })),
    {
      name: 'validate-runner',
      description: "Runs the validation's local checks through bin/evidence-video, as a replay of the log for a long one, and reports what each printed, without a " +
        'verdict. Give it each check id with its command, and `$EV/checks/` for its scripts.',
      prompt: RUNNER_PROMPT,
      tools: ['Read', 'Grep', 'Glob', 'Bash', 'Write'],
      model: 'sonnet',
      effort: 'medium',
    },
    {
      name: 'pr-description',
      description: "Writes the pull request's title and description into a file, from the kit's reports and the spec. Give " +
        'it the spec path and the base branch; it reports the path of the body file it saved.',
      prompt: DESCRIBER_PROMPT,
      tools: ['Read', 'Grep', 'Glob', 'Bash', 'Write'],
      model: 'sonnet',
      effort: 'medium',
    },
  ]
  for (const spec of workers) {
    await $.agent.register(spec).catch((error) => $.ui.log(`kit: ${spec.name} not registered: ` + messageOf(error), { to: 'debug' }))
  }
}

async function registerReviewers($) {
  const kit = await kitDir($)
  const briefs = await run($, [kit + '/bin/triage', '--lens-briefs'], kit)
  if (briefs.failure || briefs.exitCode !== 0) {
    return $.ui.log('kit: no review agents: bin/triage --lens-briefs: ' + failureOf(briefs), { to: 'debug' })
  }
  let lenses
  try {
    lenses = JSON.parse(briefs.stdout)
  } catch (error) {
    return $.ui.log('kit: no review agents: bin/triage --lens-briefs printed something not JSON: ' + messageOf(error), { to: 'debug' })
  }
  if (!Array.isArray(lenses)) {
    return $.ui.log('kit: no review agents: bin/triage --lens-briefs printed JSON that is not a list of lenses', { to: 'debug' })
  }
  for (const lens of lenses) {
    await $.agent
      .register({
        name: 'review-' + lens.key,
        description: `The review's ${lens.title} lens: a read-only reviewer of a change. Give it the base ref, ` +
          'the goal, the spec path and the evidence instruction.',
        prompt: reviewerPrompt(lens),
        tools: REVIEWER_TOOLS,
        omitClaudeMd: true,
        model: 'opus',
        effort: 'high',
      })
      .catch((error) => $.ui.log(`kit: review-${lens.key} not registered: ` + messageOf(error), { to: 'debug' }))
  }
}

// A kit hook's PreToolUse deny as Claude Code words it when next(e) hands it back: the call never ran. Only the
// start counts, so a tool's own error that quotes a deny is never run again.
const KIT_BLOCK = /^PreToolUse:\S+ hook error: Blocked by ~\/\.agents\/hooks\//
const ALLOW_ONCE = 'Allow once'
const KEEP_BLOCKED = 'Keep it blocked'
// The user approves what they read: a cut preview says how much it leaves out.
const PREVIEW_CHARS = 2_000

async function approveHelper($, kit, args, stdin = '') {
  try {
    const done = await $.process.run([kit + '/bin/approve', ...args], { stdin, timeoutMs: PROCESS_TIMEOUT_MS })
    return done.exitCode === 0 ? done : { failure: failureOf(done) }
  } catch (error) {
    return { failure: messageOf(error) }
  }
}

// `/flow off|on <phase>`, `/flow review-rounds <0-9>` and `/flow role main|support <harness>`, each with [--repo|--global]:
// phase_switches.py decides and records, in the session's own directory, as for the message lines `phase off …`,
// `review-rounds …` and `role …`, which the prompt hook reads from the same directory.
async function switchPhase($, e) {
  const args = e.args.trim().split(/\s+/)
  const action = args[0].toLowerCase()
  const rounds = action === 'review-rounds'
  const role = action === 'role'
  if (e.origin?.kind !== 'composer') {
    const line = [...(rounds || role ? [] : ['phase']), action, ...args.slice(1).map((word) => word.replace(/^--/, ''))].join(' ')
    const does = role ? 'sets a role' : rounds ? 'sets the re-check rounds' : 'switches a phase'
    return { text: `/flow ${action} ${does} only when typed at this terminal's prompt: nothing was ${role ? 'set' : 'switched'}. A message opening with \`${line}\` does it from anywhere.` }
  }
  const kit = await kitDir($)
  const done = await run($, ['python3', kit + '/hooks/phase_switches.py', 'set', action, ...args.slice(1)], await $.session.cwd())
  // After a failure too: a run that died or timed out may have written the switch first.
  refreshIfOpen($, 'a switch')
  const said = done.stdout?.trim()
  if (done.exitCode === 0 && role) return { text: said, context: [`The user set a role with /flow: ${said}`] }
  if (done.exitCode === 0 && rounds) return { text: said, context: [`The user set the review re-check rounds with /flow: ${said}`] }
  if (done.exitCode === 0) return { text: said, context: [`The user switched a phase with /flow: ${said} Skip the steps of the phases off.`] }
  if (done.exitCode === SWITCH_REFUSED) return { text: said }
  if (role) {
    return {
      text: `Couldn't tell whether the ${args[1] ?? 'main or support'} role was set: ${failureOf(done)}. Run \`~/.agents/bin/phase roles\` to see the roles.`,
      context: ['A /flow role setting may or may not have been recorded: read `~/.agents/bin/phase roles` before a second reading.'],
    }
  }
  if (rounds) {
    return {
      text: `Couldn't tell whether review-rounds was set to ${args[1] ?? 'a number'}: ${failureOf(done)}. Run \`~/.agents/bin/phase review-rounds\` to see the value.`,
      context: ['A /flow review-rounds setting may or may not have been recorded: read `~/.agents/bin/phase review-rounds` before the review.'],
    }
  }
  return {
    text: `Couldn't tell whether ${args[1] ?? 'the phase'} was switched ${action}: ${failureOf(done)}. Run /flow to see what is off.`,
    context: ['A /flow switch may or may not have been recorded: check `~/.agents/bin/phase switches` before a step of the flow.'],
  }
}

function refreshIfOpen($, after) {
  // Asked each time: a pane whose drawing threw is dropped without a ui.close this mod hears.
  $.ui.panes()
    .then((panes) => panes.some((pane) => pane.id === PANE) && gather($))
    .catch((error) => $.ui.log(`flow: refresh after ${after}: ` + messageOf(error), { to: 'debug' }))
}

function previewOf(tool, input) {
  const call = tool === 'Bash' ? String(input.command) : tool + ' ' + JSON.stringify(input, null, 2)
  if (call.length <= PREVIEW_CHARS) return call
  return call.slice(0, PREVIEW_CHARS) + `… (${call.length - PREVIEW_CHARS} more characters not shown)`
}

// The guards decide; this only carries the user's answer to them, as their next message would.
async function askToLiftBlock($, e, next) {
  const blocked = await next(e)
  if (!blocked.isError || !KIT_BLOCK.test(String(blocked.text ?? ''))) return blocked
  const { tool, tool_use_id, agentId, ...input } = e
  const kit = await kitDir($)
  const session = await $.session.id()
  const asked = await approveHelper($, kit, ['needed'],
    JSON.stringify({ tool_name: tool, tool_input: input, session_id: session, cwd: await $.session.cwd(), deny: blocked.text }))
  let needed = null
  try {
    needed = asked.failure ? null : JSON.parse(asked.stdout)
  } catch (error) {
    asked.failure = 'printed something not JSON: ' + messageOf(error)
  }
  if (asked.failure) {
    $.ui.log(`kit: approval dialog unavailable: bin/approve needed ${asked.failure}, so the call stays blocked`)
    return blocked
  }
  if (!needed?.names?.length) return blocked
  const allowTurn = `Allow ${needed.scope} until my next message`
  let unanswered = ''
  const answer = await $.ui
    .ask(`A kit guard blocked this call: ${needed.what}.\n\n${previewOf(tool, input)}\n\nAllow it?`,
      { header: 'Approval', options: [ALLOW_ONCE, allowTurn, KEEP_BLOCKED] })
    .then((given) => given || null, (error) => {
      unanswered = messageOf(error)
      return null
    })  // dismissed, interrupted, or a -p run with no one to ask: the block stands, as without the mod
  if (answer === null) {
    // The engine rejects a dismissal and a dialog it couldn't show alike: the line says what is known, not which.
    $.ui.log(`kit: the approval dialog for ${needed.names.join(', ')} closed without an answer${unanswered && ` (${unanswered})`}, so the call stays blocked`)
    return blocked
  }
  const outcome = [ALLOW_ONCE, allowTurn, KEEP_BLOCKED].includes(answer) ? answer : 'answered in their own words'
  $.ui.log(`kit: approval dialog for ${needed.names.join(', ')}: ${outcome}`, { to: 'debug' })
  if (answer !== ALLOW_ONCE && answer !== allowTurn) {
    const said = answer === KEEP_BLOCKED ? '' : ` They answered: ${JSON.stringify(answer)}.`
    return { deny: `${blocked.text}\nThe user was asked in a dialog and kept it blocked.${said} Don't ask them to approve it again this turn.` }
  }
  const granted = await approveHelper($, kit, [answer === ALLOW_ONCE ? 'once' : 'grant', session, ...needed.names])
  if (granted.failure) {
    $.ui.log("kit: couldn't record your approval, so the call stays blocked: " + granted.failure)
    return blocked
  }
  try {
    return await next(e)
  } finally {
    if (answer === ALLOW_ONCE) {
      const revoked = await approveHelper($, kit, ['revoke', session, ...needed.names])
      if (revoked.failure) $.ui.log(`kit: couldn't take back the one-time approval of ${needed.scope}, so it lasts until your next message: ` + revoked.failure)
    }
  }
}

export function register(on) {
  on('tool.call', { tool: ['Bash', /^mcp__/] }, askToLiftBlock)

  on('session.start', async ($, e, next) => {
    // First: guard_mcp tells the user no dialog can ask when a Claude Code hook runs without it (KIT_MOD_MARKER).
    await $.env.set('AGENTS_KIT_MOD', '1').catch((error) => $.ui.log('kit: AGENTS_KIT_MOD not set: ' + messageOf(error), { to: 'debug' }))
    const flow = FEATURES.find((feature) => feature.command === 'flow')
    await $.command.register({ name: 'flow', description: flow.description, argumentHint: '[off|on <phase> | review-rounds <0-9> | role main|support <harness>[:<model>[:<effort>]]|default [--repo|--global]]', immediate: true })
    const waited = new AbortController()
    const registering = registerWorkers($)
      .then(() => registerReviewers($))
      .catch((error) => $.ui.log('kit: agents: ' + messageOf(error), { to: 'debug' }))
      .finally(() => waited.abort())
    const timer = $.clock.sleep(AGENTS_WAIT_MS, { signal: waited.signal }).then(() => 'timed out', () => 'registered')
    if ((await Promise.race([registering.then(() => 'registered'), timer])) === 'timed out') {
      await $.ui.log('kit: agents: still registering after 2 s, so the session started without the ones not registered yet', { to: 'debug' })
    }
    return next(e)
  })

  on('command.run', { command: 'flow' }, async ($, e) => {
    if (/^(off|on|review-rounds|role)(\s|$)/i.test(e.args.trim())) return switchPhase($, e)
    if ((await $.session.surfaces()).length === 0) return { text: asText(await collectOrSayWhy($)) }
    // Without closeOnEscape: Escape hands the keys back to the prompt and the pane stays, refreshing after each turn.
    await $.ui.open({ id: PANE, title: 'flow', focus: true })
    void gather($)
    return {}
  })

  on('turn.complete', async ($, e, next) => {
    if (!e.agentId) refreshIfOpen($, 'the turn')
    return next(e)
  })

  on('ui.render', { component: 'Pane' }, async ($, e, next) => {
    if (e.requestId !== PANE) return next(e)
    const { Box, Text, Button } = $.ui.resolve(e)
    const line = (text) => Text({ bold: NEEDS_ATTENTION.test(text), wrap: 'wrap', children: [clip(text)] })
    const refreshing = shown && gathering ? ' · refreshing…' : ''
    const top = !shown
      ? [Text({ children: ['Gathering…'] })]
      : shown.none
        ? [line(shown.none + refreshing)]
        : [Text({ bold: true, children: [clip(shown.heading + refreshing)] })]
    const sections = (shown?.sections ?? []).flatMap(([title, lines]) => [
      Text({ children: [' '] }),
      Text({ dimColor: true, children: [title] }),
      ...lines.map((text, i) => (title === 'Flow' && i === 0 ? Text({ bold: true, children: [clip(text)] }) : line(text))),
    ])
    // A press starts the work and returns: Claude Code skips a hook still running after 10 s.
    // Run verify only where there is a change: elsewhere a press would do nothing.
    const buttons = [
      ...(shown?.root ? [Button({ key: 'run-verify', label: 'Run verify', hotkey: 'v', plain: true, onPress: () => void runVerify($) })] : []),
      Button({ key: 'refresh', label: 'Refresh', hotkey: 'r', plain: true, onPress: () => void gather($) }),
    ]
    // The buttons and the run they started come first: a long report scrolls the bottom of the pane away.
    return Box({
      flexDirection: 'column',
      children: [
        ...top,
        Box({ flexDirection: 'row', columnGap: 2, children: buttons }),
        ...verifyLines().map(line),
        ...sections,
      ],
    })
  })
}
