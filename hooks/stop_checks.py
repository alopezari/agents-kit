#!/usr/bin/env python3
"""Stop hook shared by every agent the installer knows.

After a turn that edited files, looks at the lines the branch adds since it left its base (git_base.branch_base;
committed or not) and asks the agent to continue, once, for a skipped or focused test, a deleted test file, a debug
leftover, a conflict marker or a possible secret. It also asks, once per session each, about every assertion the branch
removes from a test file without adding it back, swaps from a strict matcher to a loose one, or whose expected literal
it changes while also changing code. Then it runs the repo's verify: ~/.agents/repos/<repo-name>/verify when it
exists, else repos/_shared/verify_auto.py.

`stop_checks.py verify` runs that verify on the current checkout now.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import git_base  # noqa: E402
import post_edit  # noqa: E402
from git_base import TEST_FILE  # noqa: E402

MARKER_DIR = os.path.join(os.environ.get("TMPDIR", "/tmp"), "agent-hooks")
VERIFY_TIMEOUT = 600
MAX_PROBLEMS = 20
AUTO_VERIFY = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "repos", "_shared", "verify_auto.py"))
WEAKENED_TEST = re.compile(
    r"\b(it|test|describe)\.(skip|only)\(|\bx(it|describe|test)\(|markTest(Skipped|Incomplete)\("
    r"|@pytest\.mark\.skip|\bt\.Skip\(|@Disabled\b|@group\s+(skip|ignore)"
)
# Matched on an assertion's first line: PHPUnit, Jest/Vitest, pytest and unittest.
ASSERTION = re.compile(r"\bassert[A-Z_]\w*\s*\(|^\s*assert\b|\bexpect(Exception\w*)?\s*\(|\bpytest\.raises\(")
STRICT_ASSERTION = re.compile(
    r"\bassert(Same|Equals?|Count|Contains|StringContainsString)\s*\(|\bexpectException\s*\("
    r"|\.(toBe|toEqual|toStrictEqual|toHaveLength|toContain|toThrow|toHaveBeenCalledWith|toMatchObject)\("
    r"|^\s*assert\s.*[^=!<>]==[^=]|\bpytest\.raises\("
)
LOOSE_ASSERTION = re.compile(
    r"\bassert(NotNull|NotEmpty|IsArray|IsString|IsNotNone)\s*\(|\bassertTrue\(\s*true\s*\)|\bself\.assertTrue\("
    r"|\.(toBeDefined|toBeTruthy)\(|\.not\.(toBeNull|toBeUndefined)\(|\.toHaveBeenCalled\(\s*\)"
    r"|^\s*assert\s+\(?[\w.()\[\]'\"]+(\s+is\s+not\s+None)?\)?\s*(,.*)?$"
)
COMMENTED_OUT = re.compile(r"^\s*(//|#|\*(?!/)|/\*(?!.*\*/))")  # a `/* note */` before an assertion still runs it
# Strings, and numbers in any notation with their sign: 0x10, 1e3, .5, -1.
LITERAL = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`"
                     r"|(?<![\w.])-?(?:0[xX][\da-fA-F]+|(?:\d[\d_]*\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(?![\w.])")
# What an assertion checks: the words left once its literals, its matcher and the test's own object are taken out.
NOT_SUBJECT = re.compile(r"assert([A-Z_]\w*)?|expect(Exception\w*)?|to[A-Z]\w*|this|self|not|is|None|null|true|false|True|False|pytest|raises|class")
HUNK_HEADER = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
DEBUG_LEFTOVER = re.compile(r"\bvar_dump\(|\bdebugger;|^\s*dd\(|\bbinding\.pry\b|\bbreakpoint\(\)")
CONFLICT_MARKER = re.compile(r"^(<{7}|>{7})( |$)")
# Generated, never written by hand: lock files, and bytecode that imports and test runs leave next to the source.
GENERATED_FILE = re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|go\.sum|[\w.-]+\.lock)$"
                            r"|(^|/)__pycache__/|\.py[co]$")


def git(args, cwd):
    return git_base.run_git(args, cwd=cwd).stdout


def branch_hunks(root):
    """(path, removed lines, added lines) for each hunk the branch changes since it left its base (committed or not),
    and each untracked file as one hunk of added lines: a leftover committed mid-session still reaches the pull
    request. A deleted file's hunks are under its old path."""
    # Pinned against the user's diff settings (interHunkContext, noprefix, an external diff), which change the format.
    diff = git(["-c", "core.quotePath=off", "diff", git_base.merge_base(root), "--unified=0", "--inter-hunk-context=0",
                "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"], root)
    hunks, path, left = [], None, 0
    for line in diff.splitlines():
        if left:  # counted from the hunk header: a removed `-- x` reads as `--- x`, an added `++ x` as `+++ x`
            if line.startswith(("-", "+")):
                hunks[-1][1 if line[0] == "-" else 2].append(line[1:])
                left -= 1
        elif line.startswith("--- "):
            path = line[6:].rstrip("\t") if line.startswith("--- a/") else None  # git ends a name holding a space with a tab
        elif line.startswith("+++ b/"):
            path = line[6:].rstrip("\t")
        elif header := HUNK_HEADER.match(line):
            hunks.append((path, [], []))
            left = sum(1 if count is None else int(count) for count in header.groups())
    for path in git(["-c", "core.quotePath=off", "ls-files", "--others", "--exclude-standard"], root).splitlines():
        try:
            with open(os.path.join(root, path), encoding="utf-8", errors="ignore") as fh:
                hunks.append((path, [], [line.rstrip("\n") for line in fh]))
        except OSError:
            continue
    return [hunk for hunk in hunks if hunk[0]]


def normalized(line):
    return " ".join(line.split())


def masked(line):
    return LITERAL.sub("0", normalized(line))


def subject(line):
    return {word for word in re.findall(r"[A-Za-z_]\w*", masked(line)) if not NOT_SUBJECT.fullmatch(word)}


def is_assertion(line):
    return ASSERTION.search(line) and not COMMENTED_OUT.match(line)


def weakened_assertions(root, hunks):
    """(asked-store key, (path, kind, quote)) for each assertion the branch weakens in a test file it keeps: one removed and not
    added back anywhere, a strict one swapped for a loose one on the same subject in its hunk, or one whose literals
    alone change while the branch also changes code. A rewrite from one strict assertion to another on the same
    subject is none."""
    added_back = {normalized(line) for _, _, added in hunks for line in added}
    removed = {normalized(line) for _, gone, _ in hunks for line in gone}
    changes_code = any(not git_base.NOT_BEHAVIOR.search(path) and not GENERATED_FILE.search(path)
                       for path, _, _ in hunks)
    found = []
    for path, gone, added in hunks:
        if not TEST_FILE.search(path) or not os.path.exists(os.path.join(root, path)):
            continue  # a deleted test file is asked about as a deletion
        lost = [line.strip() for line in gone if is_assertion(line) and normalized(line) not in added_back]
        # Each added line pairs with one removed line at most; its shape and subject are worked out once.
        new = [(line.strip(), masked(line), subject(line)) for line in added
               if is_assertion(line) and normalized(line) not in removed]

        def take(fits):
            at = next((at for at, candidate in enumerate(new) if fits(*candidate)), None)
            return None if at is None else new.pop(at)[0]

        rewritten = []
        for old in lost:  # paired first, so a looser pairing below can't take the line that only changes a value
            changed_value = take(lambda line, shape, about, old_shape=masked(old): shape == old_shape)
            if changed_value is None:
                rewritten.append(old)
            elif changes_code:
                found.append((path, old, "changed", f"`{old}` became `{changed_value}`"))
        for old in rewritten:
            if not STRICT_ASSERTION.search(old):
                found.append((path, old, "removed", f"`{old}`"))
                continue
            old_subject = subject(old)
            loose = take(lambda line, shape, about: about & old_subject and LOOSE_ASSERTION.search(line)
                         and not STRICT_ASSERTION.search(line))
            if loose:
                found.append((path, old, "loosened", f"`{old}` became `{loose}`"))
            elif take(lambda line, shape, about: about & old_subject and STRICT_ASSERTION.search(line)) is None:
                found.append((path, old, "removed", f"`{old}`"))
    return list({f"{root}\t{path}\t{normalized(old)}": (path, kind, quote) for path, old, kind, quote in found}.items())


# Kind: (singular, plural, what to do); a refactor can weaken dozens in one file, so each file and kind is one line.
TAMPER_QUESTIONS = {
    "removed": ("Assertion removed from {path}, not added back anywhere", "Assertions removed from {path}, not added "
                "back anywhere", "Say why each check is no longer needed, or put it back."),
    "loosened": ("Assertion loosened in {path}", "Assertions loosened in {path}",
                 "Say why the looser check is enough, or put the strict one back."),
    "changed": ("Expected value changed in {path} while the branch also changes code", "Expected values changed in "
                "{path} while the branch also changes code", "Confirm the request asks for the new value, or put the old one back."),
}


def tamper_questions(findings):
    """One question per file and kind, listing every finding of `weakened_assertions` in it."""
    grouped = {}
    for path, kind, quote in findings:
        grouped.setdefault((path, kind), []).append(quote)
    questions = []
    for (path, kind), quotes in grouped.items():
        one, many, ask = TAMPER_QUESTIONS[kind]
        questions.append(f"{(one if len(quotes) == 1 else many).format(path=path)}: {'; '.join(quotes)}. {ask}")
    return questions


def leaked_secrets(lines):
    """Secrets in added lines, via gitleaks (redacted). Empty when gitleaks isn't installed."""
    text = "\n".join(f"{path}: {line}" for path, line in lines)
    if not text:
        return []
    try:
        proc = subprocess.run(
            ["gitleaks", "stdin", "--no-banner", "--redact", "--report-format", "json", "--report-path", "-",
             "--log-level", "error", "--exit-code", "0"],
            input=text, capture_output=True, text=True, timeout=60)
        findings = json.loads(proc.stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    out = []
    for f in findings:
        where = (f.get("Match") or "").split(": ", 1)[0] or "diff"
        out.append(f"Possible secret ({f.get('RuleID')}) added in {where}. Remove it and load it from the "
                   "environment or a secret store; if it's a false positive, add `gitleaks:allow` on that line.")
    return out


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    session = re.sub(r"[^\w-]", "_", str(payload.get("session_id") or "unknown"))
    marker = os.path.join(MARKER_DIR, f"{session}.edited")
    if payload.get("stop_hook_active") or not os.path.exists(marker):
        return 0
    # Cleared only once the checks finish (clear_checked): a stop that crashes or is killed leaves it for the next.
    with post_edit.marker_lock(marker), open(marker) as fh:
        read = fh.read()
    edited = [p for p in read.splitlines() if p]

    # Check every checkout the session touched (worktrees included), not only the session's cwd.
    root_of, unfinished = {}, {}
    for path in edited:
        try:
            root_of[path] = checkout_of(path)
        except RuntimeError as error:
            unfinished[path] = error
    roots = list(dict.fromkeys(root for root in root_of.values() if root))
    already_asked = asked_before(session)
    questions, others, asked = [], [], []
    for root in roots:
        try:
            tampered, found = check_checkout(root, already_asked)
            name = f"[{git_base.repo_name(root)}] " if len(roots) > 1 else ""
        except FileNotFoundError:
            if os.path.isdir(root):
                raise
        except RuntimeError as error:  # a git call timed out or failed: say so, and check its edits again next stop
            unfinished[root] = error
            continue
        if not os.path.isdir(root):  # removed while checked, e.g. a worktree freed as the session ends
            continue
        questions += [name + question for question in tamper_questions(finding for _, finding in tampered)]
        asked += [key for key, _ in tampered]
        others += [name + p for p in found]
    questions += [f"Couldn't finish checking {where}: {error}. Its edits are checked again at the next stop."
                  for where, error in unfinished.items()]
    # The cut hides only problems the next check finds again; a question is asked once, so it is always shown.
    room = max(MAX_PROBLEMS - len(questions), 0)
    hidden = len(others) - room
    problems = questions + others[:room] + [f"…and {hidden} more problems not listed: fixing these brings them up at "
                                            "the next stop."] * (hidden > 0)
    if problems:
        print(json.dumps({"decision": "block", "reason": (
            "Before finishing, resolve these or explain to the user why they are intended. If you can't resolve one "
            "honestly, tell the user what you tried and that it is still open; never work around a check "
            "(skipping or loosening tests, deleting files, disabling a rule, editing the hook):\n- "
            + "\n- ".join(problems))}))
        sys.stdout.flush()  # the block is out before its questions are recorded as asked
    mark_asked(session, asked)
    clear_checked(marker, read, [path for path in edited if path in unfinished or root_of.get(path) in unfinished])
    return 0


def checkout_of(path):
    """The top level of the checkout holding path, found from its nearest existing directory, since a deleted file's
    directories may be gone too; "" outside a repository."""
    directory = start = path if os.path.isdir(path) else os.path.dirname(path)
    while not os.path.isdir(start) and os.path.dirname(start) != start:
        start = os.path.dirname(start)
    root = git(["rev-parse", "--show-toplevel"], start).strip()
    # A removed worktree nested in an ignored directory of its main checkout would otherwise read as the main's edit.
    # A file the checkout tracks (in its index, or in HEAD once `git rm` staged the deletion) is still its own.
    relative = os.path.relpath(os.path.realpath(path), root) if root else ""
    if (root and start != directory
            and git_base.run_git(["check-ignore", "-q", relative], cwd=root).returncode == 0
            and not git(["ls-tree", "--name-only", "HEAD", "--", relative], root).strip()):
        return ""
    return root


def clear_checked(marker, read, kept):
    """Remove from the edit marker the lines this stop read, keeping `kept` (paths it couldn't check) and every line
    post_edit appended meanwhile: a subagent can edit while the checks run."""
    with post_edit.marker_lock(marker):
        try:
            with open(marker) as fh:
                later = fh.read().removeprefix(read)
        except FileNotFoundError:
            later = ""
        rest = "".join(path + "\n" for path in kept) + later
        if rest:
            with open(f"{marker}.{os.getpid()}", "w") as fh:
                fh.write(rest)
            os.replace(fh.name, marker)
        elif os.path.exists(marker):
            os.remove(marker)


def asked_before(session):
    try:
        with open(os.path.join(MARKER_DIR, f"{session}.tamper-asked")) as fh:
            return set(fh.read().splitlines())
    except OSError:
        return set()


def mark_asked(session, asked):
    try:
        with open(os.path.join(MARKER_DIR, f"{session}.tamper-asked"), "a") as fh:
            fh.writelines(line + "\n" for line in asked)
    except OSError:
        pass  # asking again next stop beats not asking


def check_checkout(root, already_asked):
    """((key, (path, kind, quote)) for each weakened test not asked about yet, other problems) for one checkout."""
    hunks = branch_hunks(root)
    lines = [(path, line) for path, _, added in hunks for line in added]
    tampered = [(key, finding) for key, finding in weakened_assertions(root, hunks) if key not in already_asked]
    problems = leaked_secrets(lines)
    for path, line in lines:
        if TEST_FILE.search(path) and WEAKENED_TEST.search(line):
            problems.append(f"Skipped or focused test added in {path}: `{line.strip()}`")
        elif not TEST_FILE.search(path) and DEBUG_LEFTOVER.search(line):
            problems.append(f"Debug leftover in {path}: `{line.strip()}`")
        if CONFLICT_MARKER.search(line):
            problems.append(f"Merge conflict marker in {path}")
    deleted = git(["diff", git_base.merge_base(root), "--name-only", "--diff-filter=D"], root).splitlines()
    problems += [f"Test file deleted: {p}" for p in deleted if TEST_FILE.search(p)]
    problem, _ = run_verify(root)
    return tampered, problems + [problem] * bool(problem)


def run_snapshot(overlay, root):
    """Run a copy of the overlay, beside it so paths relative to it still work: bash reads a script as it runs it,
    and another session editing the overlay mid-run made this one fail half-way."""
    with tempfile.NamedTemporaryFile(prefix=".verify-run-", dir=os.path.dirname(overlay)) as snapshot:
        with open(overlay, "rb") as source:
            snapshot.write(source.read())
        snapshot.flush()
        os.chmod(snapshot.name, 0o700)
        result = subprocess.run([snapshot.name], cwd=root, capture_output=True, text=True, errors="replace",
                                timeout=VERIFY_TIMEOUT)
    # A syntax error names the file bash ran: name the overlay the user edits instead.
    result.stdout, result.stderr = (out.replace(snapshot.name, overlay) for out in (result.stdout, result.stderr))
    return result


def run_verify(root):
    """Run the repo's verify in root: (what went wrong or None, its output)."""
    verify = os.path.expanduser(f"~/.agents/repos/{git_base.repo_name(root)}/verify")
    if not os.access(verify, os.X_OK):
        verify = AUTO_VERIFY
    try:
        result = run_snapshot(verify, root) if verify != AUTO_VERIFY else subprocess.run(
            [verify], cwd=root, capture_output=True, text=True, errors="replace", timeout=VERIFY_TIMEOUT)
    except subprocess.TimeoutExpired:
        return f"{verify} timed out after {VERIFY_TIMEOUT}s.", ""
    except OSError as error:
        return f"{verify} couldn't start: {error}", ""
    output = result.stdout + result.stderr
    if result.returncode != 0:
        return f"{verify} failed (exit {result.returncode}):\n{output.strip()[-3000:]}", output
    return None, output


def verify_here():
    toplevel = git_base.run_git(["rev-parse", "--show-toplevel"])
    if toplevel.returncode != 0:
        print(f"stop_checks.py verify: {toplevel.stderr.strip()}", file=sys.stderr)
        return 1
    problem, output = run_verify(toplevel.stdout.strip())
    print(output, end="")
    if problem:
        print(problem.splitlines()[0], file=sys.stderr)
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(verify_here() if sys.argv[1:] == ["verify"] else main())
