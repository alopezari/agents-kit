#!/usr/bin/env python3
"""SessionStart hook for every agent the installer knows.

Once a day per repository, starts `bin/prune-merged --worktrees-only` in the background from the session's directory,
so a worktree whose pull request merged goes away without anyone running it (that run keeps one git used in the last
hour, where a session may be working). It starts nothing outside a git
repository, in a bare one, in one without origin/HEAD or without a linked worktree, or when the repository's last start
is less than a day old; a start stamp dated in the future counts as old. The stamp, a lock and the last run's output
(`prune-daily.log`, written over the one before) live in the repository's `agents/` directory in its common git
directory, which the main checkout and every worktree share.

The run shares no stdin, stdout or stderr with the harness, can't prompt for credentials, and is stopped after
RUN_LIMIT seconds with everything it started. The hook exits 0 whatever happens, and says on stderr
why it couldn't start a run; a run's own trouble is in its `prune-daily.log`.

`prune_daily.py --run` is that background run: it is what the hook starts.
"""
import fcntl
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import process_group  # noqa: E402

HOOK = os.path.realpath(__file__)
PRUNE = os.path.join(os.path.dirname(os.path.dirname(HOOK)), "bin", "prune-merged")  # this kit's, not PATH's
DAY = 24 * 3600
RUN_LIMIT = 300  # seconds the whole run may take, its `gh` calls included
STOP_GRACE = 5  # seconds a run past its limit has to stop on SIGTERM before SIGKILL
GIT_TIMEOUT = 3  # seconds each of the hook's own git calls may take: the harness waits on it


def git(cwd, *args):
    """git's output in cwd, or None when it fails."""
    done = subprocess.run(["git", "-C", cwd, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=GIT_TIMEOUT)
    return done.stdout if done.returncode == 0 else None


def ran_today(stamp):
    try:
        age = time.time() - os.path.getmtime(stamp)
    except FileNotFoundError:
        return False
    return 0 <= age < DAY


def start(payload):
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return
    found = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", "--is-bare-repository")
    if found is None:
        return
    common, bare = found.splitlines()
    if bare == "true":
        return
    agents = os.path.join(common, "agents")
    stamp = os.path.join(agents, "prune-daily.stamp")
    if ran_today(stamp):
        return
    if git(cwd, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/HEAD") is None:
        return
    worktrees = git(cwd, "worktree", "list", "--porcelain") or ""
    if sum(line.startswith("worktree ") for line in worktrees.splitlines()) < 2:
        return
    os.makedirs(agents, exist_ok=True)
    with open(os.path.join(agents, "prune-daily.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # another session is starting it now
        if ran_today(stamp):
            return
        if not os.access(PRUNE, os.X_OK):
            return
        with open(stamp, "w"):
            pass
        try:
            with open(os.path.join(agents, "prune-daily.log"), "w") as output:
                subprocess.Popen([sys.executable, HOOK, "--run"], cwd=cwd,
                                 stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                 start_new_session=True,
                                 env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"})
        except OSError:
            os.remove(stamp)  # the next session tries again
            raise


def stop(run):
    """SIGTERM first, which prune-merged passes on to the `gh` it runs in a group of its own; then SIGKILL to whatever
    of the group is left after STOP_GRACE."""
    process_group.stop_group(run, STOP_GRACE)


def supervise():
    """Runs prune-merged in its own process group and stops the group past RUN_LIMIT."""
    run = subprocess.Popen([PRUNE, "--worktrees-only"], stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        run.wait(timeout=RUN_LIMIT)
    except subprocess.TimeoutExpired:
        stop(run)
        print(f"stopped prune-merged after {RUN_LIMIT} s", flush=True)


def main():
    if sys.argv[1:2] == ["--run"]:
        supervise()
        return
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    try:
        start(payload)
    except Exception as error:  # a session must start whatever happens here
        print(f"prune_daily: {type(error).__name__}: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
