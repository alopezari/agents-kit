#!/usr/bin/env python3
"""What a branch changes and the repository it belongs to: git lookups the stop hook and the verify scripts share.

Run as a command, prints the commit the branch left its base at: `git diff "$(python3 ~/.agents/hooks/git_base.py)"`.
"""
import os
import re
import subprocess
import sys

TEST_PATH = r"(^|/)(tests?|__tests__|spec)/|[._-](test|spec)\.[a-z]+$|Test\.php$"
TEST_FILE = re.compile(TEST_PATH, re.I)
NOT_BEHAVIOR = re.compile(TEST_PATH + r"|(^|/)docs?/|\.(md|txt|rst)$|(^|/)(CHANGELOG|README)", re.I)
GIT_TIMEOUT = 30  # normal calls take milliseconds; a hung git would hang every stop


def run_git(args, cwd=None):
    """git's completed process; raises RuntimeError naming the command when it runs past GIT_TIMEOUT."""
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        command = next((arg for at, arg in enumerate(args)
                        if not arg.startswith("-") and (at == 0 or args[at - 1] not in ("-c", "-C"))), "")
        raise RuntimeError(f"git {command} timed out after {GIT_TIMEOUT}s") from None


def git(*args, cwd=None):
    return run_git(args, cwd=cwd).stdout.strip()


def base_ref(cwd=None):
    remote_head = git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", cwd=cwd)
    candidates = [remote_head] if remote_head else []
    candidates += ["origin/trunk", "origin/main", "origin/master", "origin/develop", "trunk", "main", "master", "develop"]
    for ref in candidates:
        if git("rev-parse", "--verify", "--quiet", ref, cwd=cwd):
            return ref
    return "HEAD"


def repo_name(cwd=None):
    """The main checkout's directory name, the same from any worktree: the key of ~/.agents/repos/<name>."""
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd)
    name = os.path.basename(common)
    return os.path.basename(os.path.dirname(common)) if name == ".git" else name.removesuffix(".git")


def branch_base(cwd=None):
    """The ref this branch's change is measured against: the base recorded in `branch.<name>.agentsBase`, else the
    nearest pushed branch in its first-parent history (the parent of a stacked branch), else the default branch.
    A nearer base hides lines from the checks, so only positive evidence moves it."""
    default = base_ref(cwd)
    branch = git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=cwd)
    if not branch:
        return default
    # Not all of @{upstream}: a branch started from origin/parent tracks its parent; after `git push -u` it is the
    # branch's own copy, which the same-named refs below already cover.
    own = {branch} | {f"{remote}/{branch}" for remote in git("remote", cwd=cwd).split()}
    own_full = {f"refs/heads/{branch}"} | {f"refs/remotes/{ref}" for ref in own - {branch}}
    recorded = git("config", "--get", f"branch.{branch}.agentsBase", cwd=cwd)
    # HEAD and refs/heads/x spell the branch too; checked before the origin/ copy, as origin/HEAD is the default branch.
    if recorded and git("rev-parse", "--symbolic-full-name", recorded, cwd=cwd) in own_full:
        recorded = ""
    for ref in (f"origin/{recorded}", recorded) if recorded else ():
        own_copy = git("rev-parse", "--symbolic-full-name", ref, cwd=cwd) in own_full
        if not own_copy and git("rev-parse", "--verify", "--quiet", ref, cwd=cwd):
            if ref == default or git("merge-base", "HEAD", ref, cwd=cwd):
                return ref
            break
    fork_point = git("merge-base", "HEAD", default, cwd=cwd)
    if not fork_point:
        return default
    tips = {}
    for line in git("for-each-ref", "--format=%(objectname) %(refname:short)", "refs/remotes", cwd=cwd).splitlines():
        sha, ref = line.split(" ", 1)
        if ref not in own and "/" in ref and not ref.endswith("/HEAD"):  # origin/HEAD's short name is "origin"
            tips.setdefault(sha, ref)
    # HEAD itself is skipped: a pushed branch there would leave nothing to review.
    history = git("rev-list", "--first-parent", "--max-count=1000", f"{fork_point}..HEAD", cwd=cwd).split()[1:]
    return next((tips[sha] for sha in history if sha in tips), default)


def merge_base(cwd=None):
    """Where this branch left its base (branch_base); HEAD when on the default branch itself, or on a branch with no
    commit yet. Raises when they share no commit: measuring from HEAD would leave every committed line unchecked."""
    base = branch_base(cwd)
    found = run_git(["merge-base", "HEAD", base], cwd=cwd)
    if found.returncode == 0:
        return found.stdout.strip()
    if not git("rev-parse", "--verify", "--quiet", "HEAD", cwd=cwd):
        return "HEAD"
    if found.returncode != 1:  # 1 is git's "no common ancestor"; anything else is git failing
        raise RuntimeError(f"git merge-base HEAD {base} failed: {' '.join(found.stderr.split())}")
    branch = git("branch", "--show-current", cwd=cwd)
    raise RuntimeError(f"git merge-base HEAD {base} found no common commit, so the change can't be measured. Record "
                       f"the branch it starts from with `git config branch.{branch}.agentsBase <branch>`, or fetch "
                       "the history a shallow clone is missing (`git fetch --unshallow`).")


if __name__ == "__main__":
    try:
        print(merge_base())
    except RuntimeError as error:
        sys.exit(f"git_base.py: {error}")
