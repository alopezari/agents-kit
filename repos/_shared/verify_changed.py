#!/usr/bin/env python3
"""Deterministic checks on the lines a change adds, for the per-repo `verify` scripts.

Only findings on added or modified lines count, so touching a file with old
problems doesn't block the agent. Exit 1 when an error-level finding lands on
a changed line; warnings are printed but don't fail.

Usage (from a repo's verify script):
  verify_changed.py [--phpcs "CMD"] [--phpstan "CMD"] [--cwd SUBDIR]
The commands get the changed PHP files appended and must emit JSON.
"""
import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "hooks"))
import git_base  # noqa: E402


def git(args, cwd):
    return git_base.run_git(args, cwd=cwd).stdout


def changed_lines(root):
    """{path: set(line numbers)} for lines added or modified since the branch left the default branch
    (committed or not), plus whole untracked files: what the pull request will contain."""
    result = {}
    path = None
    base = git_base.merge_base(root)
    for line in git(["diff", base, "--unified=0", "--no-color", "--diff-filter=AMR"], root).splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif path and line.startswith("@@"):
            m = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line)
            start, count = int(m.group(1)), int(m.group(2) or 1)
            result.setdefault(path, set()).update(range(start, start + count))
    for path in git(["ls-files", "--others", "--exclude-standard"], root).splitlines():
        result[path] = None  # None means every line is new
    return result


def on_changed_line(changes, path, line):
    lines = changes.get(path, set())
    return lines is None or line in lines


def execute(args, cwd=None, timeout=600, env=None):
    """Run a tool; a missing binary or a timeout comes back as a failed run, so callers report it as NOT RUN."""
    try:
        # Own process group: on a timeout the runner's children (npm -> jest -> workers) die with it.
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
    except FileNotFoundError as e:
        return subprocess.CompletedProcess(args, 127, "", f"{e.filename or args[0]}: not found")
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        return subprocess.CompletedProcess(args, 124, "", f"{args[0]}: timed out after {timeout}s")
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def run_json(cmd, cwd, not_run, nothing_in_scope=None):
    """The tool's JSON report; {"nothing_in_scope": True} when every line it printed matches `nothing_in_scope`."""
    proc = execute(cmd, cwd)
    stdout = proc.stdout or ""
    printed = [line.strip() for line in (stdout + (proc.stderr or "")).splitlines() if line.strip()]
    if nothing_in_scope and printed and all(nothing_in_scope.search(line) for line in printed):
        return {"nothing_in_scope": True}
    try:
        # PHP deprecation notices can surround the JSON on stdout; decode the first object only.
        data = json.JSONDecoder().raw_decode(stdout[stdout.index("{"):])[0]
        if "files" in data or "results" in data:
            return data
    except ValueError:
        pass
    # A tool that didn't run must not look like a clean pass.
    not_run.append(f"{os.path.basename(cmd[0])} did not run, so its checks are NOT RUN; fix the setup or say so to the user:\n"
                   f"{(proc.stdout + proc.stderr).strip()[-600:]}")
    return {}


TEST_FILE = re.compile(r"Test\.php$")
# All PHPStan prints when its config excludes every file it is given (exit 0 before 2.0, non-zero after). Any other
# line, a fatal error after the note for one, is a failure.
PHPSTAN_NOTHING_IN_SCOPE = re.compile(r"No files found to analyse|^\[WARNING\] This will cause a non-zero exit code")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phpcs", help="PHPCS command emitting JSON; changed PHP files are appended")
    ap.add_argument("--phpstan", help="PHPStan command emitting JSON; changed PHP files are appended")
    ap.add_argument("--cwd", default=".", help="subdirectory the PHPCS and PHPStan commands run from")
    args = ap.parse_args()

    root = git(["rev-parse", "--show-toplevel"], os.getcwd()).strip()
    changes = changed_lines(root)
    php = [p for p in changes if p.endswith(".php") and os.path.isfile(os.path.join(root, p))]
    if not php:
        print("ran: nothing to check: no changed PHP files")
        return 0
    errors, warnings, not_run = [], [], []
    ran = []  # Evidence for the report: what actually ran, not only what failed.

    tool_cwd = os.path.join(root, args.cwd)
    # PHPCS and PHPStan are configured for --cwd: a file outside it (a CI fixture, another package)
    # would be judged by rules and autoloading that were never meant for it.
    scope = os.path.normpath(args.cwd)
    rel = [os.path.relpath(os.path.join(root, p), tool_cwd) for p in php
           if scope == "." or p.startswith(scope + os.sep)]

    if args.phpcs and rel:
        out = run_json(shlex.split(args.phpcs) + ["--report=json", "-q", *rel], tool_cwd, not_run)
        for fpath, data in (out.get("files") or {}).items():
            repo_path = os.path.relpath(os.path.realpath(fpath if os.path.isabs(fpath) else os.path.join(tool_cwd, fpath)), os.path.realpath(root))
            for m in data.get("messages", []):
                if on_changed_line(changes, repo_path, m["line"]):
                    msg = f"{repo_path}:{m['line']} [phpcs {m['source']}] {m['message']}"
                    (errors if m["type"] == "ERROR" else warnings).append(msg)
        if out:
            ran.append(f"phpcs on {len(rel)} files (changed lines only)")

    if args.phpstan and rel:
        out = run_json(shlex.split(args.phpstan) + ["--error-format=json", "--no-progress", *rel], tool_cwd, not_run,
                       PHPSTAN_NOTHING_IN_SCOPE)
        for fpath, data in (out.get("files") or {}).items():
            repo_path = os.path.relpath(os.path.realpath(fpath), os.path.realpath(root))
            for m in data.get("messages", []):
                if on_changed_line(changes, repo_path, m.get("line") or 0):
                    errors.append(f"{repo_path}:{m.get('line')} [phpstan] {m['message']}")
        if out.get("nothing_in_scope"):
            ran.append(f"phpstan: none of the {len(rel)} changed files is in its configured paths")
        elif out:
            ran.append(f"phpstan on {len(rel)} files (changed lines only)")

    for r in ran:
        print(f"ran: {r}")
    for w in warnings[:30]:
        print(f"warning: {w}")
    for e in errors[:30]:
        print(f"error: {e}")
    for n in not_run:
        print(f"error: {n}")
    return 1 if errors or not_run else 0


if __name__ == "__main__":
    sys.exit(main())
