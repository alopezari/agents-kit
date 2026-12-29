#!/usr/bin/env python3
"""bin/prune-merged: removes the worktrees and local branches whose work is merged into origin's default branch, or that
GitHub reports squash-merged, when nothing would be lost, and says why it keeps each of the others."""
import kit_home  # first: sets HOME
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time

PRUNE = os.path.join(kit_home.CHECKOUT, "bin", "prune-merged")


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def commit(cwd, message):
    sh(cwd, "git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", message)


def setup(base):
    """A main checkout on trunk, with an origin and an ignore file for dependencies, bytecode and .env."""
    origin, main = os.path.join(base, "origin.git"), os.path.join(base, "shop")
    sh(base, "git", "init", "-q", "--bare", "-b", "trunk", origin)
    sh(base, "git", "clone", "-q", origin, main)
    sh(main, "git", "switch", "-q", "-c", "trunk")
    open(os.path.join(main, ".gitignore"), "w").write("node_modules/\n__pycache__/\n.env\n")
    sh(main, "git", "add", ".gitignore")
    commit(main, "init")
    sh(main, "git", "push", "-q", "-u", "origin", "trunk")
    sh(main, "git", "remote", "set-head", "origin", "trunk")
    return main


def worktree(base, main, name, merged=True):
    """A worktree on branch `name` with one commit, merged into origin/trunk unless merged=False."""
    path = os.path.join(base, f"shop-{name}")
    sh(main, "git", "worktree", "add", "-q", "-b", name, path, "trunk")
    commit(path, f"work on {name}")
    if merged:
        sh(main, "git", "-c", "user.email=t@t", "-c", "user.name=t", "merge", "-q", "--no-ff", "-m", f"merge {name}", name)
        sh(main, "git", "push", "-q", "origin", "trunk")
    return path


def branches(main):
    return set(sh(main, "git", "branch", "--format=%(refname:short)").stdout.split())


def line_of(out, branch):
    """The line prune-merged printed about `branch`, or ""."""
    said = re.compile(rf"(deleted|would delete|kept) branch {re.escape(branch)}(?=[ ,:]|$)")
    return next((line for line in out.stdout.splitlines() if said.match(line)), "")


def removes_merged_and_keeps_the_rest_with_reasons(base):
    main = setup(base)
    done = worktree(base, main, "done")
    os.makedirs(os.path.join(done, "node_modules", "x"))
    os.makedirs(os.path.join(done, "__pycache__"))
    os.makedirs(os.path.join(done, ".ruff_cache", "0.16.9"))  # ruff ignores its cache with its own .gitignore
    open(os.path.join(done, ".ruff_cache", ".gitignore"), "w").write("*\n")
    open(os.path.join(done, ".ruff_cache", "0.16.9", "x"), "w").write("cache\n")
    dirty = worktree(base, main, "dirty")
    open(os.path.join(dirty, "notes.txt"), "w").write("draft\n")
    open(os.path.join(dirty, ".gitignore"), "a").write("*.log\n")  # a tracked edit: its status line starts with a space
    secret = worktree(base, main, "secret")
    open(os.path.join(secret, ".env"), "w").write("TOKEN=1\n")
    wip = worktree(base, main, "wip", merged=False)
    locked = worktree(base, main, "locked")
    sh(main, "git", "worktree", "lock", locked)
    busy = worktree(base, main, "busy")
    sleeper = subprocess.Popen(["sleep", "30"], cwd=busy)
    hidden = worktree(base, main, "hidden")
    open(os.path.join(hidden, ".gitignore"), "a").write("")  # tracked, edited after git was told to stop looking
    sh(hidden, "git", "update-index", "--assume-unchanged", ".gitignore")
    open(os.path.join(hidden, ".gitignore"), "a").write("local edit\n")
    sh(main, "git", "symbolic-ref", "refs/heads/alias", "refs/heads/trunk")  # deleting it must not delete trunk
    sh(main, "git", "branch", "old", "trunk~1")  # merged long ago, checked out nowhere
    sh(main, "git", "switch", "-q", "-c", "unmerged-branch")
    commit(main, "not merged")
    sh(main, "git", "switch", "-q", "trunk")
    try:
        before = branches(main)
        dry = sh(main, PRUNE, "--dry-run")
        assert dry.returncode == 0 and os.path.isdir(done) and branches(main) == before, dry
        assert f"would remove {done}" in dry.stdout and "would delete branch done" in dry.stdout, dry.stdout
        out = sh(main, PRUNE)
    finally:
        sleeper.kill()
        sleeper.wait()
    assert out.returncode == 0, out
    assert not os.path.exists(done) and "done" not in branches(main), out.stdout
    assert "old" not in branches(main), "a merged branch checked out nowhere goes"
    for path, reason in ((dirty, "has changes: .gitignore, notes.txt"), (secret, ".env"), (wip, "not in origin/trunk"),
                         (locked, "locked"), (busy, "in use"), (hidden, "assume-unchanged")):
        assert os.path.isdir(path), f"{path} must stay: {out.stdout}"
        line = next((line for line in out.stdout.splitlines() if path in line), "")
        assert line.startswith("kept") and reason in line, (reason, out.stdout)
    assert {"trunk", "alias", "unmerged-branch", "wip", "dirty", "secret", "locked", "busy", "hidden"} <= branches(main), \
        branches(main)


def keeps_the_worktree_it_runs_in(base):
    main = setup(base)
    here = worktree(base, main, "here")
    out = sh(here, PRUNE)
    assert out.returncode == 0 and os.path.isdir(here) and "runs there" in out.stdout, out


def a_failed_fetch_removes_nothing(base):
    main = setup(base)
    done = worktree(base, main, "done")
    sh(main, "git", "remote", "set-url", "origin", os.path.join(base, "gone.git"))
    out = sh(main, PRUNE)
    assert out.returncode == 1 and os.path.isdir(done) and "fetch" in out.stderr, out


def keeps_a_worktree_it_cannot_inspect(base):
    main = setup(base)
    gone = worktree(base, main, "gone")
    shutil.rmtree(gone)  # its directory deleted by hand: git still lists it
    out = sh(main, PRUNE)
    assert out.returncode == 0 and f"kept {gone}: couldn't inspect" in out.stdout, out


FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["GH_CALLS"], "a") as fh:
    fh.write(json.dumps(args) + "\\n")
answer = json.load(open(os.environ["GH_ANSWERS"])).get(args[args.index("--head") + 1], [])
if answer == "fail":
    sys.exit("HTTP 502")
print("<html>rate limited</html>" if answer == "garbled" else json.dumps(answer))
"""


def on_github(base, main, answers, gh=FAKE_GH):
    """Point origin at github.com/acme/shop, served from the local bare repo by an ssh stand-in, and put a gh first in
    PATH (by default one answering `gh pr list --head <branch>` from answers, a {branch: [pull request]} map, and recording
    each call): the env to run prune-merged with, and the file of calls."""
    tools = os.path.join(base, "tools")
    os.makedirs(tools, exist_ok=True)
    ssh = os.path.join(tools, "ssh")
    open(ssh, "w").write(f"#!/bin/sh\nexec git upload-pack {os.path.join(base, 'origin.git')}\n")
    os.chmod(ssh, 0o755)
    sh(main, "git", "config", "core.sshCommand", ssh)
    sh(main, "git", "remote", "set-url", "origin", "git@github.com:acme/shop.git")
    if gh is not None:
        open(os.path.join(tools, "gh"), "w").write(gh)
        os.chmod(os.path.join(tools, "gh"), 0o755)
    calls, answered = os.path.join(base, "gh-calls"), os.path.join(base, "gh-answers.json")
    open(answered, "w").write(json.dumps(answers))
    return {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "GH_CALLS": calls, "GH_ANSWERS": answered}, calls


def idle(path):
    """Backdate what git last wrote in path's git dir by two hours: --worktrees-only keeps a worktree used in the last hour."""
    gitdir = sh(path, "git", "rev-parse", "--absolute-git-dir").stdout.strip()
    for name in ("HEAD", "index", os.path.join("logs", "HEAD")):
        if os.path.exists(os.path.join(gitdir, name)):
            os.utime(os.path.join(gitdir, name), (time.time() - 7200,) * 2)


def without_gh(env):
    """env with no gh anywhere in PATH: each directory holding one is replaced by one linking the rest of its programs."""
    dirs = []
    for d in env["PATH"].split(":"):
        if not os.path.exists(os.path.join(d, "gh")):
            dirs.append(d)
            continue
        shadow = tempfile.mkdtemp(prefix="no-gh-", dir=kit_home.HOME)
        for name in os.listdir(d):
            if name != "gh":
                os.symlink(os.path.join(d, name), os.path.join(shadow, name))
        dirs.append(shadow)
    return {**env, "PATH": ":".join(dirs)}


def gh_calls(calls):
    """Each recorded `gh` call's arguments."""
    return [json.loads(line) for line in open(calls)] if os.path.exists(calls) else []


def squash_merge(main, name):
    """Merge branch `name` into origin/trunk as GitHub's squash does: one new commit, so the branch's own aren't in trunk."""
    sh(main, "git", "merge", "--squash", "-q", name)
    commit(main, f"{name} (#1)")
    sh(main, "git", "push", "-q", "origin", "trunk")


def head(path):
    return sh(path, "git", "rev-parse", "HEAD").stdout.strip()


def pull_request(tip, state="MERGED", base="trunk"):
    return {"headRefOid": tip, "state": state, "baseRefName": base}


def removes_a_worktree_github_reports_squash_merged(base):
    main = setup(base)
    trees = {name: worktree(base, main, name, merged=False)
             for name in ("squashed", "moved", "open", "closed", "elsewhere", "dirty", "secret", "locked", "detached", "twice")}
    for name in trees:
        squash_merge(main, name)
    ancestor = worktree(base, main, "ancestor")
    open(os.path.join(trees["dirty"], "notes.txt"), "w").write("draft\n")
    open(os.path.join(trees["secret"], ".env"), "w").write("TOKEN=1\n")
    sh(main, "git", "worktree", "lock", trees["locked"])
    sh(trees["detached"], "git", "switch", "-q", "--detach")
    tips = {name: head(path) for name, path in trees.items()}
    answers = {name: [pull_request(tips[name])] for name in trees}
    answers["moved"] = [pull_request(head(main))]  # merged at another commit than the worktree's HEAD
    answers["open"] = [pull_request(tips["open"], state="OPEN")]
    answers["closed"] = [pull_request(tips["closed"], state="CLOSED")]
    answers["elsewhere"] = [pull_request(tips["elsewhere"], base="release")]
    answers["twice"] = [pull_request(tips["twice"], state="CLOSED"), pull_request(tips["twice"])]
    env, calls = on_github(base, main, answers)
    dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
    assert f"would remove {trees['squashed']}" in dry.stdout and os.path.isdir(trees["squashed"]), dry
    os.remove(calls)
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    for name in ("squashed", "twice"):
        assert f"removed {trees[name]}" in out.stdout and not os.path.exists(trees[name]), (name, out.stdout)
    assert f"removed {ancestor}" in out.stdout and not os.path.exists(ancestor), out.stdout
    for name, reason in (("moved", "no merged pull request"), ("open", "no merged pull request"),
                         ("closed", "no merged pull request"), ("elsewhere", "no merged pull request"),
                         ("dirty", "changes"), ("secret", ".env"), ("locked", "locked"), ("detached", "detached")):
        line = next((line for line in out.stdout.splitlines() if trees[name] in line), "")
        assert line.startswith(f"kept {trees[name]}:") and reason in line and os.path.isdir(trees[name]), (name, out.stdout)
    asked = gh_calls(calls)
    assert sorted(call[call.index("--head") + 1] for call in asked) == ["closed", "detached", "elsewhere", "moved", "open", "squashed", "twice"], \
        f"gh is asked once about worktrees every local rule lets go and whose HEAD isn't in trunk, then about branches checked out nowhere: {asked}"
    assert all(call[:2] == ["pr", "list"] and call[call.index("--repo") + 1] == "github.com/acme/shop" and
               call[call.index("--state") + 1] == "merged" and call[call.index("--base") + 1] == "trunk" for call in asked), asked
    assert not {"squashed", "twice", "detached", "ancestor"} & branches(main), \
        f"a full run deletes the branches in trunk's history and those squash-merged at their tip: {branches(main)}"
    assert {"moved", "open", "closed", "elsewhere", "dirty", "secret", "locked"} <= branches(main), branches(main)


def keeps_a_squash_merged_worktree_when_github_cannot_answer(base):
    main = setup(base)
    squashed = worktree(base, main, "squashed", merged=False)
    squash_merge(main, "squashed")
    answers = {"squashed": [pull_request(head(squashed))]}
    failing = "#!/bin/sh\necho 'To get started with GitHub CLI, please run:  gh auth login' >&2\nexit 4\n"
    hanging = "#!/bin/sh\nsleep 60\necho '[]'\n"  # its sleep holds the output pipe: the whole group must go
    garbled = "#!/bin/sh\necho '<html>rate limited</html>'\n"
    for case, gh, reason in (("absent", None, "No such file"), ("failing", failing, "gh auth login"), ("hanging", hanging, "15 s"),
                             ("garbled", garbled, "couldn't read GitHub's answer")):
        sh(main, "git", "remote", "set-url", "origin", os.path.join(base, "origin.git"))  # the stand-in ssh can't push
        ancestor = worktree(base, main, f"ancestor-{case}")
        env, _ = on_github(base, main, answers, gh)
        if gh is None:  # first, so no stand-in is in tools yet
            env = without_gh(env)
        idle(squashed), idle(ancestor)
        started = time.monotonic()
        out = subprocess.run([PRUNE, "--worktrees-only"], cwd=main, capture_output=True, text=True, env=env, timeout=60)
        took = time.monotonic() - started
        line = next((line for line in out.stdout.splitlines() if squashed in line), "")
        assert line.startswith(f"kept {squashed}: has commits not in origin/trunk") and reason in line, (case, out)
        assert os.path.isdir(squashed) and f"removed {ancestor}" in out.stdout and not os.path.exists(ancestor), (case, out)
        assert case != "hanging" or took < 30, f"a gh that hangs is given up after 15 s: {took:.1f} s"


def worktrees_only_removes_the_worktrees_and_nothing_else(base):
    main = setup(base)
    squashed = worktree(base, main, "squashed", merged=False)
    squash_merge(main, "squashed")
    done = worktree(base, main, "done")
    sh(main, "git", "worktree", "remove", done)  # a merged branch checked out nowhere: a full run would delete it
    env, _ = on_github(base, main, {"squashed": [pull_request(head(squashed))]})
    idle(squashed)
    out = subprocess.run([PRUNE, "--worktrees-only"], cwd=main, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and f"removed {squashed}" in out.stdout and not os.path.exists(squashed), out
    assert "branch" not in out.stdout, f"no line about a branch: {out.stdout}"
    assert {"squashed", "done"} <= branches(main), branches(main)


def worktrees_only_keeps_a_worktree_git_used_in_the_last_hour(base):
    main = setup(base)
    trees = {name: worktree(base, main, name) for name in ("fresh", "stale", "dry")}
    for name in ("stale", "dry"):
        idle(trees[name])
    dry = subprocess.run([PRUNE, "--worktrees-only", "--dry-run"], cwd=main, capture_output=True, text=True)
    assert dry.returncode == 0 and f"would remove {trees['dry']}" in dry.stdout and os.path.isdir(trees["dry"]), dry
    out = subprocess.run([PRUNE, "--worktrees-only"], cwd=main, capture_output=True, text=True)
    line = next((line for line in out.stdout.splitlines() if trees["fresh"] in line), "")
    assert line.startswith(f"kept {trees['fresh']}:") and "last 60 minutes" in line and os.path.isdir(trees["fresh"]), out
    assert f"removed {trees['stale']}" in out.stdout and not os.path.exists(trees["stale"]), out
    full = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True)
    assert f"removed {trees['fresh']}" in full.stdout, f"a run by hand doesn't wait the hour: {full.stdout}"


def asks_github_once_when_it_cannot_answer(base):
    main = setup(base)
    trees = [worktree(base, main, name, merged=False) for name in ("one", "two", "three")]
    for name in ("one", "two", "three"):
        squash_merge(main, name)
    failing = "#!/bin/sh\necho call >> \"$GH_CALLS\"\necho 'HTTP 502' >&2\nexit 1\n"
    env, calls = on_github(base, main, {}, failing)
    for path in trees:
        idle(path)
    out = subprocess.run([PRUNE, "--worktrees-only"], cwd=main, capture_output=True, text=True, env=env, timeout=60)
    kept = [line for line in out.stdout.splitlines() if line.startswith("kept ")]
    assert len(kept) == 3 and all("HTTP 502" in line for line in kept), out
    assert len(open(calls).read().splitlines()) == 1, "after GitHub fails once, the rest of the run doesn't ask it again"


def stopping_it_stops_the_gh_it_runs(base):
    main = setup(base)
    squashed = worktree(base, main, "squashed", merged=False)
    squash_merge(main, "squashed")
    hanging = "#!/bin/sh\necho $$ > \"$GH_CALLS\"\nexec sleep 60\n"
    env, calls = on_github(base, main, {}, hanging)
    idle(squashed)
    run = subprocess.Popen([PRUNE, "--worktrees-only"], cwd=main, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    deadline = time.monotonic() + 30
    while not (os.path.exists(calls) and open(calls).read().strip()) and time.monotonic() < deadline:
        time.sleep(0.1)
    gh = int(open(calls).read())
    try:
        run.send_signal(signal.SIGTERM)
        assert run.wait(timeout=10) == 128 + signal.SIGTERM, run.communicate()
        time.sleep(0.3)
        assert subprocess.run(["ps", "-p", str(gh)], capture_output=True).returncode != 0, "its gh stops with it"
        assert os.path.isdir(squashed)
    finally:
        try:
            os.kill(gh, signal.SIGKILL)
        except ProcessLookupError:
            pass


def stopping_it_as_gh_exits_still_stops_cleanly(base):
    # macOS: killpg on a group left only with unreaped members raises PermissionError, not ProcessLookupError.
    prune = load_prune()
    prune.asking = subprocess.Popen(["true"], start_new_session=True)
    time.sleep(0.5)
    try:
        prune.stopped(signal.SIGTERM, None)
    except SystemExit as stop:
        assert stop.code == 128 + signal.SIGTERM, stop.code
    else:
        raise AssertionError("stopped() returned instead of ending the run")
    finally:
        prune.asking.wait()


def load_prune():
    """bin/prune-merged as a module, so a test can call one of its functions."""
    loader = importlib.machinery.SourceFileLoader("prune_merged", PRUNE)
    prune = importlib.util.module_from_spec(importlib.util.spec_from_loader("prune_merged", loader))
    loader.exec_module(prune)
    return prune


def names_the_origin_it_can_ask_github_about(base):
    main = setup(base)
    squashed = worktree(base, main, "squashed", merged=False)
    squash_merge(main, "squashed")
    idle(squashed)
    out = subprocess.run([PRUNE, "--worktrees-only"], cwd=main, capture_output=True, text=True)
    line = next((line for line in out.stdout.splitlines() if squashed in line), "")
    assert line.startswith(f"kept {squashed}:") and "origin isn't on GitHub" in line, out
    prune = load_prune()
    for url, repo in (("https://github.com/acme/shop.git", "github.com/acme/shop"),
                      ("https://token@github.com/acme/shop", "github.com/acme/shop"),
                      ("ssh://git@github.com/acme/shop.git", "github.com/acme/shop"),
                      ("git@github.com:acme/shop.git", "github.com/acme/shop"),
                      ("https://github.example.com/acme/shop.git", None),
                      ("https://gitlab.com/acme/shop.git", None),
                      ("git@work-alias:acme/shop.git", None)):
        sh(main, "git", "remote", "set-url", "origin", url)
        assert prune.github_repo(main) == repo, (url, prune.github_repo(main))


def loose_squash_merged(base, main, name, date=None):
    """A branch `name` with one commit, squash-merged into origin/trunk and checked out nowhere: its tip."""
    sh(main, "git", "branch", name, "trunk")
    path = os.path.join(base, f"loose-{name}")
    sh(main, "git", "worktree", "add", "-q", path, name)
    env = {**os.environ, "GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date} if date else None
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", f"work on {name}"],
                   cwd=path, capture_output=True, env=env)
    sh(main, "git", "worktree", "remove", path)
    squash_merge(main, name)
    return sh(main, "git", "rev-parse", name).stdout.strip()


def asked_branches(calls):
    return sorted(call[call.index("--head") + 1] for call in gh_calls(calls))


def deletes_a_branch_github_reports_squash_merged(base):
    main = setup(base)
    tips = {name: loose_squash_merged(base, main, name) for name in ("fix/squashed", "moved", "elsewhere", "unmerged")}
    held = worktree(base, main, "held", merged=False)  # squash-merged, but checked out in a worktree that has changes
    squash_merge(main, "held")
    open(os.path.join(held, "notes.txt"), "w").write("draft\n")
    sh(main, "git", "branch", "-f", "moved", tips["moved"])
    moved = os.path.join(base, "moved-on")
    sh(main, "git", "worktree", "add", "-q", moved, "moved")
    commit(moved, "more on moved after its merge")
    sh(main, "git", "worktree", "remove", moved)
    answers = {"fix/squashed": [pull_request(tips["fix/squashed"])], "moved": [pull_request(tips["moved"])],
               "elsewhere": [pull_request(tips["elsewhere"], base="release")], "held": [pull_request(head(held))]}
    env, calls = on_github(base, main, answers)
    proofs = {name: os.path.join(kit_home.HOME, ".agents", "evidence", "shop", name) for name in ("fix/squashed", "moved")}
    for path in proofs.values():
        os.makedirs(path)
    dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
    line = line_of(dry, "fix/squashed")
    assert dry.returncode == 0 and line.startswith("would delete branch fix/squashed"), dry
    assert "fix/squashed" in branches(main) and os.path.isdir(proofs["fix/squashed"]), "--dry-run changes nothing"
    os.remove(calls)
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    line = line_of(out, "fix/squashed")
    assert out.returncode == 0 and line.startswith("deleted branch fix/squashed"), out
    assert "fix/squashed" not in branches(main), out.stdout
    assert not os.path.exists(proofs["fix/squashed"]) and os.path.isdir(proofs["moved"]), "only its own evidence goes with it"
    for name in ("moved", "elsewhere", "unmerged", "held"):
        assert name in branches(main) and line_of(out, name) == "", (name, out.stdout)
    assert asked_branches(calls) == ["elsewhere", "fix/squashed", "moved", "unmerged"], \
        f"each unmerged branch checked out nowhere is asked about once; held, kept for its changes, not at all: {gh_calls(calls)}"
    assert all(call[call.index("--base") + 1] == "trunk" and call[call.index("--state") + 1] == "merged"
               for call in gh_calls(calls)), gh_calls(calls)


def worktrees_only_asks_github_about_no_branch(base):
    main = setup(base)
    tip = loose_squash_merged(base, main, "squashed")
    env, calls = on_github(base, main, {"squashed": [pull_request(tip)]})
    out = subprocess.run([PRUNE, "--worktrees-only"], cwd=main, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "squashed" in branches(main) and "branch" not in out.stdout, out
    assert gh_calls(calls) == [], f"no branch is asked about: {gh_calls(calls)}"


def keeps_the_squash_merged_branches_when_github_cannot_answer(base):
    main = setup(base)
    tips = {name: loose_squash_merged(base, main, name) for name in ("one", "two")}
    failing = "#!/bin/sh\necho call >> \"$GH_CALLS\"\necho 'HTTP 502' >&2\nexit 1\n"
    env, calls = on_github(base, main, {}, failing)
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env, timeout=60)
    assert {"one", "two"} <= branches(main), out
    said = [line for line in out.stdout.splitlines() if "HTTP 502" in line]
    assert len(said) == 1 and "2 unmerged branches" in said[0] and "squash" in said[0], out.stdout
    assert len(open(calls).read().splitlines()) == 1, "after GitHub fails once, no other branch is asked about"
    env = without_gh(env)
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env, timeout=60)
    said = [line for line in out.stdout.splitlines() if "squash" in line]
    assert len(said) == 1 and "2 unmerged branches" in said[0] and "No such file" in said[0] and {"one", "two"} <= branches(main), out


def deletes_a_branch_confirmed_before_github_stopped_answering(base):
    main = setup(base)
    confirmed = worktree(base, main, "confirmed", merged=False)  # removed, its branch confirmed squash-merged
    squash_merge(main, "confirmed")
    worktree(base, main, "failing", merged=False)  # asked next: GitHub fails here
    unasked = loose_squash_merged(base, main, "unasked")
    env, calls = on_github(base, main, {"confirmed": [pull_request(head(confirmed))], "failing": "fail",
                                        "unasked": [pull_request(unasked)]})
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env, timeout=60)
    assert "confirmed" not in branches(main) and "deleted branch confirmed\n" in out.stdout, out
    assert {"failing", "unasked"} <= branches(main), out
    said = [line for line in out.stdout.splitlines() if "without knowing" in line]
    assert len(said) == 1 and said[0].startswith("kept 1 unmerged branch ") and "HTTP 502" in said[0], out.stdout
    assert asked_branches(calls) == ["confirmed", "failing"], gh_calls(calls)


def says_which_branches_github_answered_unreadably(base):
    main = setup(base)
    tips = {name: loose_squash_merged(base, main, name) for name in ("garbled", "squashed")}
    env, calls = on_github(base, main, {"garbled": "garbled", "squashed": [pull_request(tips["squashed"])]})
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env, timeout=60)
    assert "squashed" not in branches(main) and "garbled" in branches(main), out
    said = [line for line in out.stdout.splitlines() if "couldn't read GitHub's answer" in line]
    assert len(said) == 1 and said[0].startswith("kept 1 unmerged branch ") and "squash" in said[0], out.stdout


def asks_about_the_newest_branches_first_up_to_the_cap(base):
    main = setup(base)
    # named against their dates, so refname order would ask about the wrong one
    tips = {"z-newer": loose_squash_merged(base, main, "z-newer", "2026-06-01T10:00:00Z"),
            "a-older": loose_squash_merged(base, main, "a-older", "2026-01-01T10:00:00Z"),
            "held": loose_squash_merged(base, main, "held", "2026-09-01T10:00:00Z")}
    held = os.path.join(base, "held")  # the newest, but checked out: it isn't counted against the cap
    sh(main, "git", "worktree", "add", "-q", held, "held")
    open(os.path.join(held, "notes.txt"), "w").write("draft\n")
    env, calls = on_github(base, main, {name: [pull_request(tip)] for name, tip in tips.items()})
    run = ("import importlib.machinery, sys; sys.argv = [sys.argv[1]]; "
           "import importlib.util; loader = importlib.machinery.SourceFileLoader('prune', sys.argv[0]); "
           "prune = importlib.util.module_from_spec(importlib.util.spec_from_loader('prune', loader)); "
           "loader.exec_module(prune); prune.SQUASH_BRANCHES = 1; sys.exit(prune.main())")
    out = subprocess.run(["python3", "-B", "-c", run, PRUNE], cwd=main, capture_output=True, text=True, env=env, timeout=60)
    assert out.returncode == 0 and "z-newer" not in branches(main) and {"a-older", "held"} <= branches(main), out
    assert asked_branches(calls) == ["z-newer"], gh_calls(calls)
    said = [line for line in out.stdout.splitlines() if "1 more" in line]
    assert len(said) == 1 and "squash" in said[0], out.stdout


kit_home.run([removes_merged_and_keeps_the_rest_with_reasons, keeps_the_worktree_it_runs_in,
              a_failed_fetch_removes_nothing, keeps_a_worktree_it_cannot_inspect,
              removes_a_worktree_github_reports_squash_merged,
              keeps_a_squash_merged_worktree_when_github_cannot_answer,
              worktrees_only_removes_the_worktrees_and_nothing_else,
              worktrees_only_keeps_a_worktree_git_used_in_the_last_hour, asks_github_once_when_it_cannot_answer,
              stopping_it_stops_the_gh_it_runs, stopping_it_as_gh_exits_still_stops_cleanly,
              names_the_origin_it_can_ask_github_about, deletes_a_branch_github_reports_squash_merged,
              worktrees_only_asks_github_about_no_branch, keeps_the_squash_merged_branches_when_github_cannot_answer,
              deletes_a_branch_confirmed_before_github_stopped_answering,
              says_which_branches_github_answered_unreadably,
              asks_about_the_newest_branches_first_up_to_the_cap], "prune")
