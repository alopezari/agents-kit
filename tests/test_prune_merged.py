#!/usr/bin/env python3
"""bin/prune-merged: removes the worktrees and local branches whose work is merged into origin's default branch, or that
GitHub reports squash-merged, when nothing would be lost, and says why it keeps each of the others."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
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

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
PRUNE = os.path.join(KIT, "bin", "prune-merged")
RESULTS = []
# prune-merged deletes phase switches in HOME's store: never the user's own, whatever the test sets.
os.environ["HOME"] = os.path.realpath(tempfile.mkdtemp(prefix="agents-test-prune-home-"))
KINDS = ("spec", "verify", "review", "validation", "checks-guide", "staging-guide", "follow-pr", "pr-body", "decision-notes")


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


def branch_store(home):
    """The store's folder of branch switches for the one repo whose phases the test switched."""
    root = os.path.join(home, ".agents", "approvals", "phases", "branch")
    (repo,) = os.listdir(root)
    return os.path.join(root, repo)


def kit_files(main, key, guide=None):
    """Every file the kit keeps for a branch key, in .git/agents and in $TMPDIR/agents-specs, its evidence and stamps
    holding a file each; the checks guide holds `guide` when given."""
    paths = []
    for where in (os.path.join(main, ".git", "agents"), os.path.join(os.environ["TMPDIR"], "agents-specs")):
        os.makedirs(where, exist_ok=True)
        for kind in KINDS:
            paths.append(os.path.join(where, f"{kind}-shop-{key}.md"))
            open(paths[-1], "w").write(guide if guide is not None and kind == "checks-guide" else f"# {kind}\n")
        paths.append(os.path.join(where, f"decision-shop-{key}.html"))
        open(paths[-1], "w").write("<!doctype html>\n")
        paths.append(os.path.join(where, f"decision-shop-{key}.notice.json"))
        open(paths[-1], "w").write("{}\n")
        paths.append(os.path.join(where, f"browser-ab-spec-shop-{key}.json"))
        open(paths[-1], "w").write("{}\n")
        paths.append(os.path.join(where, f"evidence-shop-{key}"))
        os.makedirs(paths[-1])
        open(os.path.join(paths[-1], "E1.txt"), "w").write("ran\n")
    paths.append(os.path.join(main, ".git", "agents", "stamps", key))
    os.makedirs(paths[-1])
    open(os.path.join(paths[-1], "self-review.stamp"), "w").write("abc\n")
    return paths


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


def forgets_the_phase_switches_of_the_branches_it_deletes(base):
    main = setup(base)
    home = os.path.join(base, "home")
    os.makedirs(home)
    env = {**os.environ, "HOME": home}  # the store lives in HOME: never the user's own
    done, open_ = worktree(base, main, "done"), worktree(base, main, "open", merged=False)
    for path in (done, open_):
        switched = subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"],
                                  cwd=path, capture_output=True, text=True, env=env)
        assert switched.returncode == 0, switched.stdout + switched.stderr
    store = branch_store(home)
    assert sorted(os.listdir(store)) == ["done.json", "open.json"], os.listdir(store)
    dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
    assert "would delete branch done and its phase switches" in dry.stdout, dry.stdout
    assert sorted(os.listdir(store)) == ["done.json", "open.json"], "--dry-run changes nothing"
    label = os.path.join(main, ".git", "agents", "phase", "done.json")  # bin/phase's cached label, 15 s fresh
    os.makedirs(os.path.dirname(label), exist_ok=True)
    open(label, "w").write('{"label": "audit off"}')
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "deleted branch done and its phase switches" in out.stdout, out
    assert os.listdir(store) == ["open.json"], f"a branch kept keeps its switches: {os.listdir(store)}"
    assert not os.path.exists(label), "a new branch named done must not show the old branch's label"


def forgets_the_role_of_a_branch_with_no_switches(base):
    main = setup(base)
    home = os.path.join(base, "home")
    os.makedirs(home)
    env = {**os.environ, "HOME": home}
    done = worktree(base, main, "done")
    subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "role", "support", "codex"],
                   cwd=done, capture_output=True, text=True, env=env, check=True)
    roles = os.path.join(home, ".agents", "approvals", "phases", "roles", "branch")
    (store,) = [os.path.join(roles, repo) for repo in os.listdir(roles)]
    assert os.listdir(store) == ["done.json"], os.listdir(store)
    dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
    assert "would delete branch done and its phase switches" in dry.stdout, dry.stdout
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "deleted branch done and its phase switches" in out.stdout, out
    assert os.listdir(store) == [], "a new branch named done must not inherit the old one's support role"

def forgets_only_the_switches_of_its_own_repo(base):
    home = os.path.join(base, "home")
    os.makedirs(home)
    env = {**os.environ, "HOME": home}
    checkouts = []
    for owner in ("a", "b"):  # two repos whose main checkouts are both named shop
        os.makedirs(os.path.join(base, owner))
        main = setup(os.path.join(base, owner))
        fix = worktree(os.path.join(base, owner), main, "fix")
        subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"], cwd=fix,
                       capture_output=True, text=True, env=env, check=True)
        checkouts.append((main, fix))
    (a, a_fix), (b, b_fix) = checkouts
    sh(a, "git", "worktree", "remove", a_fix)
    out = subprocess.run([PRUNE], cwd=a, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "deleted branch fix and its phase switches" in out.stdout, out
    read = ("import sys; sys.path.insert(0, sys.argv[1]); import phase_switches; "
            "print(phase_switches.phases_off(sys.argv[2]))")
    left = subprocess.run(["python3", "-c", read, os.path.join(KIT, "hooks"), b_fix], capture_output=True, text=True,
                          env=env)
    assert left.stdout.strip() == "{'audit': 'branch'}", f"the other shop keeps its fix's switches: {left}"


def forgets_the_switches_of_a_renamed_branch_never_read(base):
    main = setup(base)
    home = os.path.join(base, "home")
    os.makedirs(home)
    env = {**os.environ, "HOME": home}
    done = worktree(base, main, "old")
    subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"], cwd=done,
                   capture_output=True, text=True, env=env, check=True)
    sh(done, "git", "branch", "-m", "old", "done")  # nothing reads done's switches before prune
    sh(main, "git", "worktree", "remove", done)
    dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
    assert "would delete branch done and its phase switches" in dry.stdout, dry
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "deleted branch done and its phase switches" in out.stdout, out
    assert os.listdir(branch_store(home)) == [], "old's file must not wait for a branch named old"



def keeps_a_branch_whose_rename_history_it_cannot_read(base):
    main = setup(base)
    home = os.path.join(base, "home")
    env = {**os.environ, "HOME": home}
    gone = worktree(base, main, "gone")
    subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"], cwd=gone,
                   capture_output=True, text=True, env=env, check=True)
    sh(gone, "git", "branch", "-m", "gone", "unread")
    sh(main, "git", "worktree", "remove", gone)
    files = kit_files(main, "unread") + kit_files(main, "gone")  # a guide of the earlier name it can't find may wait
    reflog = os.path.join(main, ".git", "logs", "refs", "heads", "unread")
    os.chmod(reflog, 0)
    try:
        dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
        out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    finally:
        os.chmod(reflog, 0o644)
    for run in (dry, out):
        assert run.returncode == 1 and line_of(run, "unread").startswith(
            "kept branch unread: couldn't read its rename history to find its files"), run
    assert "unread" in branches(main) and all(os.path.exists(path) for path in files), out.stdout
    assert os.listdir(branch_store(home)) == ["gone.json"], "its switches stay with it"


def says_when_it_cannot_check_the_switches(base):
    main = setup(base)
    home = os.path.join(base, "home")
    os.makedirs(home)
    env = {**os.environ, "HOME": home}
    done = worktree(base, main, "done")
    subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"], cwd=done,
                   capture_output=True, text=True, env=env, check=True)
    sh(main, "git", "worktree", "remove", done)
    store = branch_store(home)
    os.chmod(store, 0o600)  # can't be searched: whether done.json is there is unknown, not no
    try:
        dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
    finally:
        os.chmod(store, 0o700)
    assert "would delete branch done, but couldn't check its phase switches:" in dry.stdout, dry


def keeps_the_switches_when_it_cannot_name_the_repo(base):
    main = setup(base)
    worktree(base, main, "done")
    sh(main, "git", "worktree", "remove", os.path.join(base, "shop-done"))
    # git answers prune-merged but not phase_switches.checkout: its failure is the one under test
    run = ("import importlib.machinery, sys; sys.argv = [sys.argv[1]]; "
           "import importlib.util; loader = importlib.machinery.SourceFileLoader('prune', sys.argv[0]); "
           "prune = importlib.util.module_from_spec(importlib.util.spec_from_loader('prune', loader)); "
           "loader.exec_module(prune); "
           "prune.phase_switches.checkout = lambda cwd: (_ for _ in ()).throw(OSError('git rev-parse failed')); "
           "sys.exit(prune.main())")
    out = subprocess.run(["python3", "-B", "-c", run, PRUNE], cwd=main, capture_output=True, text=True)
    assert out.returncode == 1, out
    assert "deleted branch done, but kept its phase switches: couldn't name the repo" in out.stdout, out.stdout
    assert "done" not in branches(main)


def deletes_the_branch_even_when_its_switches_stay(base):
    main = setup(base)
    home = os.path.join(base, "home")
    os.makedirs(home)
    env = {**os.environ, "HOME": home}
    done = worktree(base, main, "done")
    subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"], cwd=done,
                   capture_output=True, text=True, env=env, check=True)
    store = branch_store(home)
    os.chmod(store, 0o500)  # the switch file can't be removed
    try:
        out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    finally:
        os.chmod(store, 0o700)
    assert out.returncode == 1 and "deleted branch done, but kept its phase switches:" in out.stdout, out
    assert "done" not in branches(main) and os.listdir(store) == ["done.json"], (branches(main), os.listdir(store))


def deletes_the_files_kept_for_the_branches_it_deletes(base):
    main = setup(base)
    done = worktree(base, main, "done")
    sh(main, "git", "worktree", "remove", done)
    sh(main, "git", "branch", "fix/a", "trunk")  # merged; its files under the old dash key fix-a belong to...
    live = worktree(base, main, "fix-a", merged=False)  # ...the branch named fix-a, which is live
    gone = kit_files(main, "done") + kit_files(main, "fix~a")
    kept = kit_files(main, "fix-a") + kit_files(main, "open")
    worktree(base, main, "open", merged=False)
    dry = sh(main, PRUNE, "--dry-run")
    assert dry.returncode == 0 and all(os.path.exists(path) for path in gone + kept), dry
    for path in gone:
        assert path in dry.stdout, f"--dry-run lists {path}: {dry.stdout}"
    out = sh(main, PRUNE)
    assert out.returncode == 0, out
    assert "done" not in branches(main) and "fix/a" not in branches(main), out.stdout
    left = [path for path in gone if os.path.exists(path)]
    assert not left, f"left behind: {left}\n{out.stdout}"
    assert all(path in out.stdout for path in gone), out.stdout
    assert all(os.path.exists(path) for path in kept), f"a live branch's files stay: {out.stdout}"
    assert os.path.isdir(live)


def deletes_the_files_of_a_renamed_branch_but_not_of_a_copy_source(base):
    main = setup(base)
    renamed = worktree(base, main, "feat/old")
    sh(renamed, "git", "branch", "-m", "feat/old", "done")
    sh(main, "git", "worktree", "remove", renamed)
    gone = kit_files(main, "feat~old") + kit_files(main, "feat-old")
    source = worktree(base, main, "orig", merged=False)
    sh(source, "git", "branch", "-m", "orig", "src")
    sh(source, "git", "branch", "-c", "src", "copy")  # copies src's reflog, orig's rename included
    commit(source, "more on src")  # src stays live: its worktree has work not in origin
    sh(main, "git", "-c", "user.email=t@t", "-c", "user.name=t", "merge", "-q", "--no-ff", "-m", "merge copy", "copy")
    sh(main, "git", "push", "-q", "origin", "trunk")
    kept = kit_files(main, "orig")
    reused = worktree(base, main, "was")
    sh(reused, "git", "branch", "-m", "was", "now")
    sh(main, "git", "worktree", "remove", reused)
    worktree(base, main, "was", merged=False)  # a new branch takes the earlier name: its files are its own
    kept += kit_files(main, "was")
    out = sh(main, PRUNE)
    assert out.returncode == 0 and {"done", "copy", "now"}.isdisjoint(branches(main)), out
    assert not [path for path in gone if os.path.exists(path)], f"the earlier names' files go: {out.stdout}"
    assert all(os.path.exists(path) for path in kept), f"a copy's source keeps its earlier name's files: {out.stdout}"


def keeps_a_branch_whose_steps_after_the_merge_have_not_passed(base):
    main = setup(base)
    table = "\n## Results (2026-10-0{})\n\n| Step | Result | Evidence |\n|---|---|---|\n{}"
    head = "# Checks guide\n\n## After the merge\n\n### P1. Load the job\n\n### P2. One full run\n"
    guides = {
        "no-result": (head + table.format(1, "| P1 | PASS | p1.txt |\n"), "P2"),
        "rerun": (head + table.format(1, "| P1 | PASS | p1.txt |\n| P2 | PASS | p2.txt |\n")
                  + table.format(2, "| P2 | NOT RUN | again after the fix |\n"), "P2"),
        "failed": (head + table.format(1, "| P1 | FAIL | p1.txt |\n| P2 | PASS | p2.txt |\n"), "P1"),
        "sub-step": (head + table.format(1, "| P1 | PASS | p1.txt |\n| P2a | PASS | p2a.txt |\n| P2b | NOT RUN | |\n"), "P2"),
        "declared": (head.replace("### P2. One full run\n", "### P2a. A full run\n\n### P2b. A second one\n")
                     + table.format(1, "| P1 | PASS | p1.txt |\n| P2a | PASS | p2a.txt |\n"), "P2"),
        "passed": (head + "\n### M1. Pay on a phone\n" + table.format(1, "| P1 | PASS | p1.txt |\n| P2a | PASS | p2a.txt |\n"
                                                                          "| P2b | PASS | p2b.txt |\n"), None),
    }
    files = {}
    for name, (guide, _) in guides.items():
        sh(main, "git", "branch", name, "trunk")
        files[name] = kit_files(main, name, guide)
    sh(main, "git", "branch", "legacy", "trunk")  # a guide from before checks-guide, under its old name only
    files["legacy"] = kit_files(main, "legacy")
    for where in (os.path.join(main, ".git", "agents"), os.path.join(os.environ["TMPDIR"], "agents-specs")):
        os.remove(os.path.join(where, "checks-guide-shop-legacy.md"))
        files["legacy"].remove(os.path.join(where, "checks-guide-shop-legacy.md"))
        open(os.path.join(where, "staging-guide-shop-legacy.md"), "w").write(head)
    passed = guides["passed"][0]
    sh(main, "git", "branch", "tmp-only", "trunk")  # pending only in the copy a sandbox kept in $TMPDIR
    files["tmp-only"] = kit_files(main, "tmp-only", passed)
    open(os.path.join(os.environ["TMPDIR"], "agents-specs", "checks-guide-shop-tmp-only.md"), "w").write(head)
    sh(main, "git", "branch", "was", "trunk")  # pending only under the name it had before
    files["now"] = kit_files(main, "was", head) + kit_files(main, "now", passed)
    sh(main, "git", "branch", "-m", "was", "now")
    sh(main, "git", "branch", "unreadable", "trunk")
    files["unreadable"] = kit_files(main, "unreadable", head + table.format(1, "| P1 | PASS | p1.txt |\n| P2 | PASS | p2.txt |\n"))
    unreadable = os.path.join(main, ".git", "agents", "checks-guide-shop-unreadable.md")
    os.chmod(unreadable, 0)
    try:
        dry = sh(main, PRUNE, "--dry-run")
        out = sh(main, PRUNE)
    finally:
        os.chmod(unreadable, 0o644)
    for name, (_, pending) in guides.items():
        if pending:
            for run in (dry, out):
                line = line_of(run, name)
                assert line.startswith(f"kept branch {name}:") and "after the merge" in line and pending in line, \
                    (name, run.stdout)
            assert name in branches(main) and all(os.path.exists(path) for path in files[name]), (name, out.stdout)
    for name in ("tmp-only", "now"):
        assert "haven't passed: P1, P2" in line_of(out, name) and name in branches(main), (name, out.stdout)
        assert all(os.path.exists(path) for path in files[name]), (name, out.stdout)
    assert "P1, P2" in line_of(out, "legacy") and "legacy" in branches(main), out.stdout
    assert all(os.path.exists(path) for path in files["legacy"]), out.stdout
    line = line_of(out, "unreadable")
    assert line.startswith("kept branch unreadable: couldn't read its checks guide") and unreadable in line, out.stdout
    assert "unreadable" in branches(main) and all(os.path.exists(path) for path in files["unreadable"])
    assert "passed" not in branches(main) and not any(os.path.exists(path) for path in files["passed"]), out.stdout
    assert line_of(dry, "passed").startswith("would delete branch passed"), dry.stdout
    assert out.returncode == 0, out


WAITING_GUIDE = """# Checks guide

## After the merge

### Step 0. What you need

export SHOP_URL=https://shop.test

### P1. Load the job

Run it once.

### P2. The next monthly run

```bash
# a comment, not a heading
grep -c totals "$SHOP_URL/log"
```

### P3. Publish the site

## Results after the deploy (2026-12-06)

| Step | Result | Evidence |
|---|---|---|
| P1 | PASS | p1.txt |
| P2 | WAITING | the monthly run on 2027-01-01 |
| P3 | WAIVED | publishing the site is the owner's step |
"""


def watch_list(main):
    """The watch list's entries and the directories beside them."""
    watch = os.path.join(main, ".git", "agents", "watch-shop")
    return sorted(os.listdir(watch)) if os.path.isdir(watch) else []


def entries(stem):
    """An entry, and the directory it runs with."""
    return [stem, stem + ".md"]


def moves_a_waiting_step_to_the_watch_list_and_deletes_the_branch(base):
    main = setup(base)
    files = {}
    for name, guide in (("fix/moved", WAITING_GUIDE), ("failed", WAITING_GUIDE.replace("| P2 | WAITING |", "| P2 | FAIL |")),
                        ("pending", WAITING_GUIDE.replace("| P2 | WAITING |", "| P2 | PENDING |"))):
        sh(main, "git", "branch", name, "trunk")
        files[name] = kit_files(main, name.replace("/", "~"), guide)
    checks = os.path.join(main, ".git", "agents", "evidence-shop-fix~moved", "checks")
    os.makedirs(checks)
    open(os.path.join(checks, "P2.sh"), "w").write("echo the monthly run\n")
    tip = sh(main, "git", "rev-parse", "fix/moved").stdout.strip()
    watch = os.path.join(main, ".git", "agents", "watch-shop")
    stem = f"fix~moved-{tip[:12]}-P2"
    entry = stem + ".md"
    dry = sh(main, PRUNE, "--dry-run")
    line = line_of(dry, "fix/moved")
    assert dry.returncode == 0 and line.startswith("would delete branch fix/moved") and "P2" in line and watch in line, dry.stdout
    named = re.sub(r"/\S+", "", line)  # a temporary directory's random name could hold a P1
    assert "P2" in named and "P3" not in named and "P1" not in named, f"only the waiting step moves: {line}"
    assert not os.path.exists(watch), "--dry-run writes nothing"
    out = sh(main, PRUNE)
    line = line_of(out, "fix/moved")
    assert out.returncode == 0 and line.startswith("deleted branch fix/moved") and "P2" in line and watch in line, out.stdout
    assert "fix/moved" not in branches(main) and not any(os.path.exists(path) for path in files["fix/moved"]), out.stdout
    assert watch_list(main) == entries(stem), watch_list(main)
    assert open(os.path.join(watch, stem, "checks", "P2.sh")).read() == "echo the monthly run\n", "the step's scripts outlive the evidence"
    text = open(os.path.join(watch, entry)).read()
    for kept in ("fix/moved", tip, f"EVIDENCE_DIR={os.path.join(watch, stem)}", "### Step 0. What you need\n\nexport SHOP_URL=https://shop.test\n\n",
                 "### P2. The next monthly run\n\n```bash\n# a comment, not a heading\ngrep -c totals \"$SHOP_URL/log\"\n```\n\n",
                 "| P2 | WAITING | the monthly run on 2027-01-01 |"):
        assert kept in text, (kept, text)
    assert "### P1" not in text and "### P3" not in text and "| P1 |" not in text, text
    for name in ("failed", "pending"):
        assert line_of(out, name).startswith(f"kept branch {name}:") and "P2" in line_of(out, name), out.stdout
        assert name in branches(main) and all(os.path.exists(path) for path in files[name]), out.stdout


def a_watch_entry_it_cannot_write_keeps_the_branch(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    both = WAITING_GUIDE.replace("| P1 | PASS | p1.txt |", "| P1 | WAITING | the next build |")
    files = kit_files(main, "done", both)
    first = sh(main, "git", "rev-parse", "done").stdout.strip()[:12]
    watch = os.path.join(main, ".git", "agents", "watch-shop")
    os.makedirs(watch)
    os.chmod(watch, 0o500)
    try:
        out = sh(main, PRUNE)
    finally:
        os.chmod(watch, 0o700)
    line = line_of(out, "done")
    assert out.returncode == 1 and line.startswith("kept branch done: couldn't write its watch entry") and watch in line, out
    assert "done" in branches(main) and all(os.path.exists(path) for path in files), out.stdout
    assert watch_list(main) == [], watch_list(main)
    os.makedirs(os.path.join(watch, f"done-{first}-P2.md"))  # P1's entry is written, then P2's can't be
    out = sh(main, PRUNE)
    assert out.returncode == 1 and line_of(out, "done").startswith("kept branch done: couldn't write its watch entry"), out
    assert "done" in branches(main) and all(os.path.exists(path) for path in files), out.stdout
    assert watch_list(main) == [f"done-{first}-P2.md"], f"P1's entry goes with the run that failed: {watch_list(main)}"
    open(os.path.join(watch, f"done-{first}-P1.md"), "w").write("stale\n")  # an earlier run's, cut short after it
    out = sh(main, PRUNE)
    assert out.returncode == 1 and watch_list(main) == [f"done-{first}-P1.md", f"done-{first}-P2.md"], \
        f"an entry there before the run stays: {watch_list(main)}"
    os.rmdir(os.path.join(watch, f"done-{first}-P2.md"))
    out = sh(main, PRUNE)
    assert out.returncode == 0 and "done" not in branches(main), out
    assert watch_list(main) == entries(f"done-{first}-P1") + entries(f"done-{first}-P2"), f"one entry per step: {watch_list(main)}"
    assert "### P1" in open(os.path.join(watch, f"done-{first}-P1.md")).read(), "the run writes the entry again"
    earlier = open(os.path.join(watch, f"done-{first}-P2.md")).read()
    worktree(base, main, "done")  # the name again, on another tip
    kit_files(main, "done", WAITING_GUIDE)
    second = sh(main, "git", "rev-parse", "done").stdout.strip()[:12]
    out = sh(main, PRUNE)
    assert out.returncode == 0 and "done" not in branches(main) and second != first, out
    assert watch_list(main) == sorted(entries(f"done-{first}-P1") + entries(f"done-{first}-P2") + entries(f"done-{second}-P2")), watch_list(main)
    assert open(os.path.join(watch, f"done-{first}-P2.md")).read() == earlier, "the earlier tip's entry stays as it was"


def a_branch_it_cannot_delete_leaves_no_watch_entry(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    files = kit_files(main, "done", WAITING_GUIDE)
    lock = os.path.join(main, ".git", "refs", "heads", "done.lock")
    open(lock, "w").close()  # git can't delete the branch while another process holds its lock
    out = sh(main, PRUNE)
    os.remove(lock)
    assert out.returncode == 1 and line_of(out, "done").startswith("kept branch done:"), out
    assert "done" in branches(main) and all(os.path.exists(path) for path in files), out.stdout
    assert watch_list(main) == [], f"its guide still holds the step, so it would be moved twice: {watch_list(main)}"


def a_branch_deleted_by_another_run_keeps_the_entries_it_wrote(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    kit_files(main, "done", WAITING_GUIDE)
    tip = sh(main, "git", "rev-parse", "done").stdout.strip()[:12]
    # another run deletes the branch, after writing the same entries, between this run's write and its own delete
    run = ("import importlib.machinery, subprocess, sys; sys.argv = [sys.argv[1]]; "
           "import importlib.util; loader = importlib.machinery.SourceFileLoader('prune', sys.argv[0]); "
           "prune = importlib.util.module_from_spec(importlib.util.spec_from_loader('prune', loader)); "
           "loader.exec_module(prune); real = prune.git\n"
           "def git(root, *args):\n"
           "    if args[0] == 'update-ref':\n"
           "        real(root, *args)\n"
           "        raise prune.GitFailed('cannot lock ref: unable to resolve reference')\n"
           "    return real(root, *args)\n"
           "prune.git = git; sys.exit(prune.main())")
    out = subprocess.run(["python3", "-B", "-c", run, PRUNE], cwd=main, capture_output=True, text=True)
    assert out.returncode == 1 and line_of(out, "done").startswith("kept branch done:"), out
    assert "done" not in branches(main) and watch_list(main) == entries(f"done-{tip}-P2"), \
        f"the other run moved its step there: {watch_list(main)}"


def a_watch_entry_copies_the_checks_a_sandbox_kept_in_tmpdir(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    kit_files(main, "done", WAITING_GUIDE)
    checks = os.path.join(os.environ["TMPDIR"], "agents-specs", "evidence-shop-done", "checks")
    os.makedirs(checks)
    open(os.path.join(checks, "P2.sh"), "w").write("echo the monthly run\n")
    tip = sh(main, "git", "rev-parse", "done").stdout.strip()[:12]
    out = sh(main, PRUNE)
    assert out.returncode == 0 and "done" not in branches(main), out
    copy = os.path.join(main, ".git", "agents", "watch-shop", f"done-{tip}-P2", "checks", "P2.sh")
    assert os.path.isfile(copy) and not os.path.exists(checks), "the step's scripts outlive the evidence in $TMPDIR"


def a_copy_cut_short_is_made_again_on_the_next_run(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    kit_files(main, "done", WAITING_GUIDE)
    checks = os.path.join(main, ".git", "agents", "evidence-shop-done", "checks")
    os.makedirs(checks)
    for name in ("P2.sh", "P2-lib.sh"):
        open(os.path.join(checks, name), "w").write(f"echo {name}\n")
    # the run is stopped halfway through the copy, past any cleanup a caught error would do
    run = ("import importlib.machinery, importlib.util, os, shutil, sys; sys.argv = [sys.argv[1]]; "
           "loader = importlib.machinery.SourceFileLoader('prune', sys.argv[0]); "
           "prune = importlib.util.module_from_spec(importlib.util.spec_from_loader('prune', loader)); "
           "loader.exec_module(prune)\n"
           "def copytree(src, dst, **kwargs):\n"
           "    os.makedirs(dst)\n"
           "    shutil.copy(os.path.join(src, 'P2.sh'), dst)\n"
           "    os._exit(9)\n"
           "prune.shutil.copytree = copytree; sys.exit(prune.main())")
    out = subprocess.run(["python3", "-B", "-c", run, PRUNE], cwd=main, capture_output=True, text=True)
    assert out.returncode == 9 and "done" in branches(main), out
    out = sh(main, PRUNE)
    assert out.returncode == 0 and "done" not in branches(main), out
    stems = [name for name in watch_list(main) if not name.endswith(".md") and not name.startswith(".")]
    assert len(stems) == 1, f"the stopped run's copy stays hidden: {watch_list(main)}"
    copied = sorted(os.listdir(os.path.join(main, ".git", "agents", "watch-shop", stems[0], "checks")))
    assert copied == ["P2-lib.sh", "P2.sh"], f"the whole checks/, not what the stopped run left: {copied}"


def a_branch_with_no_waiting_step_needs_no_watch_list(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    kit_files(main, "done", WAITING_GUIDE.replace("| P2 | WAITING |", "| P2 | PASS |"))
    watch = os.path.join(main, ".git", "agents", "watch-shop")
    open(watch, "w").close()  # where the list would go, something it can't make a directory of
    out = sh(main, PRUNE)
    assert out.returncode == 0 and line_of(out, "done").startswith("deleted branch done"), out
    assert "done" not in branches(main) and os.path.isfile(watch), out.stdout


def a_watch_entry_holds_each_sub_step_and_its_latest_row(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    guide = ("# Checks guide\n\n### P2a. The first run\n\nrun a\n\n### P2b. The next run\n\nrun b\n\n### P3. Later\n\n"
             "## Results\n\n| Step | Result | Evidence |\n|---|---|---|\n| P2a | PENDING | after the install |\n"
             "| P2b | PENDING | after the install |\n| P3 | PENDING | after the install |\n\n"
             "## Results after the deploy (2026-12-06)\n\n| Step | Result | Evidence |\n|---|---|---|\n| P2a | PASS | a.txt |\n"
             "| P2b | WAITING | the run on 2027-01-01 |\n| P3 | PASS | p3.txt |\n\n"
             "## Results after the deploy (2026-12-07)\n\n| Step | Result | Evidence |\n|---|---|---|\n| P2b | | |\n")
    kit_files(main, "done", guide)
    tip = sh(main, "git", "rev-parse", "done").stdout.strip()[:12]
    out = sh(main, PRUNE)
    assert out.returncode == 0 and watch_list(main) == entries(f"done-{tip}-P2"), (out, watch_list(main))
    text = open(os.path.join(main, ".git", "agents", "watch-shop", f"done-{tip}-P2.md")).read()
    for kept in ("### P2a. The first run\n\nrun a\n", "### P2b. The next run\n\nrun b\n",
                 "## Results after the deploy (2026-12-06)\n\n| Step | Result | Evidence |\n|---|---|---|\n"
                 "| P2a | PASS | a.txt |\n| P2b | WAITING | the run on 2027-01-01 |\n"):
        assert kept in text, (kept, text)
    assert "PENDING" not in text and "2026-12-07" not in text and "### P3" not in text, text


def a_renamed_branch_moves_the_waiting_step_of_each_of_its_guides(base):
    main = setup(base)
    renamed = worktree(base, main, "feat/old")
    sh(renamed, "git", "branch", "-m", "feat/old", "done")
    sh(main, "git", "worktree", "remove", renamed)
    kit_files(main, "feat~old", WAITING_GUIDE)
    kit_files(main, "done", WAITING_GUIDE.replace("the monthly run on 2027-01-01", "the yearly run on 2027-12-31"))
    tip = sh(main, "git", "rev-parse", "done").stdout.strip()[:12]
    out = sh(main, PRUNE)
    assert out.returncode == 0 and "done" not in branches(main), out
    assert watch_list(main) == sorted(entries(f"done-{tip}-P2") + entries(f"feat~old-{tip}-P2")), watch_list(main)
    watch = os.path.join(main, ".git", "agents", "watch-shop")
    assert "the yearly run on 2027-12-31" in open(os.path.join(watch, f"done-{tip}-P2.md")).read()
    assert "the monthly run on 2027-01-01" in open(os.path.join(watch, f"feat~old-{tip}-P2.md")).read()


def keeps_a_branch_when_it_cannot_search_for_its_guide(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    files = kit_files(main, "done")
    tmp = os.path.join(os.environ["TMPDIR"], "agents-specs")
    os.chmod(tmp, 0)
    try:
        out = sh(main, PRUNE)
    finally:
        os.chmod(tmp, 0o755)
    assert line_of(out, "done").startswith("kept branch done: couldn't read its checks guide"), out.stdout
    assert "done" in branches(main) and all(os.path.exists(path) for path in files), out.stdout


def keeps_a_branch_whose_guide_link_is_dangling(base):
    main = setup(base)
    sh(main, "git", "branch", "done", "trunk")
    files = kit_files(main, "done")
    guide = os.path.join(main, ".git", "agents", "checks-guide-shop-done.md")
    os.remove(guide)
    os.symlink(os.path.join(base, "gone.md"), guide)  # its target was removed: the guide exists but can't be read
    out = sh(main, PRUNE)
    assert line_of(out, "done").startswith("kept branch done: couldn't read its checks guide"), out.stdout
    assert "done" in branches(main) and all(os.path.lexists(path) for path in files), out.stdout


def names_the_files_it_cannot_delete(base):
    main = setup(base)
    for name in ("stuck", "zz-other"):  # one handled after the failure: git lists branches by name
        sh(main, "git", "branch", name, "trunk")
    stuck, other = kit_files(main, "stuck"), kit_files(main, "zz-other")
    evidence = os.path.join(main, ".git", "agents", "evidence-shop-stuck")
    os.chmod(evidence, 0o500)  # E1.txt can't be removed from it
    try:
        out = sh(main, PRUNE)
    finally:
        os.chmod(evidence, 0o700)
    assert out.returncode == 1, out
    line = line_of(out, "stuck")
    assert line.startswith("deleted branch stuck") and f"couldn't delete {evidence}" in line, out.stdout
    assert os.path.exists(os.path.join(evidence, "E1.txt")), "the file it couldn't delete is still there"
    assert not [path for path in stuck if path != evidence and os.path.exists(path)], out.stdout
    assert not any(os.path.exists(path) for path in other) and "zz-other" not in branches(main), \
        f"the other branches still go: {out.stdout}"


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
        shadow = tempfile.mkdtemp(prefix="no-gh-", dir=os.environ["TMPDIR"])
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
    home = os.path.join(base, "home")
    os.makedirs(home)
    squashed = worktree(base, main, "squashed", merged=False)
    squash_merge(main, "squashed")
    done = worktree(base, main, "done")
    for path in (squashed, done):
        subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"], cwd=path,
                       capture_output=True, text=True, env={**os.environ, "HOME": home}, check=True)
    sh(main, "git", "worktree", "remove", done)  # a merged branch checked out nowhere: a full run would delete it
    files = kit_files(main, "squashed", WAITING_GUIDE) + kit_files(main, "done", WAITING_GUIDE)
    env, _ = on_github(base, main, {"squashed": [pull_request(head(squashed))]})
    env["HOME"] = home
    store = sorted(os.listdir(branch_store(home)))
    idle(squashed)
    out = subprocess.run([PRUNE, "--worktrees-only"], cwd=main, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and f"removed {squashed}" in out.stdout and not os.path.exists(squashed), out
    assert "branch" not in out.stdout, f"no line about a branch: {out.stdout}"
    assert {"squashed", "done"} <= branches(main), branches(main)
    assert sorted(os.listdir(branch_store(home))) == store == ["done.json", "squashed.json"], store
    assert all(os.path.exists(path) for path in files), [path for path in files if not os.path.exists(path)]
    assert watch_list(main) == [], "no waiting step moves to the watch list"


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
    home = os.path.join(base, "home")
    os.makedirs(home)
    tips = {name: loose_squash_merged(base, main, name) for name in ("fix/squashed", "moved", "elsewhere", "unmerged")}
    held = worktree(base, main, "held", merged=False)  # squash-merged, but checked out in a worktree that has changes
    squash_merge(main, "held")
    open(os.path.join(held, "notes.txt"), "w").write("draft\n")
    sh(main, "git", "branch", "-f", "moved", tips["moved"])
    moved = os.path.join(base, "moved-on")
    sh(main, "git", "worktree", "add", "-q", moved, "moved")
    commit(moved, "more on moved after its merge")
    sh(main, "git", "worktree", "remove", moved)
    switching = os.path.join(base, "switching")  # a phase is switched for the branch checked out where it runs
    sh(main, "git", "worktree", "add", "-q", switching, "fix/squashed")
    subprocess.run(["python3", os.path.join(KIT, "hooks", "phase_switches.py"), "set", "off", "audit"], cwd=switching,
                   capture_output=True, text=True, env={**os.environ, "HOME": home}, check=True)
    sh(main, "git", "worktree", "remove", switching)
    files = kit_files(main, "fix~squashed", WAITING_GUIDE)
    answers = {"fix/squashed": [pull_request(tips["fix/squashed"])], "moved": [pull_request(tips["moved"])],
               "elsewhere": [pull_request(tips["elsewhere"], base="release")], "held": [pull_request(head(held))]}
    env, calls = on_github(base, main, answers)
    env["HOME"] = home
    dry = subprocess.run([PRUNE, "--dry-run"], cwd=main, capture_output=True, text=True, env=env)
    line = line_of(dry, "fix/squashed")
    assert dry.returncode == 0 and line.startswith("would delete branch fix/squashed and its phase switches") and "P2" in line, dry
    assert "fix/squashed" in branches(main) and all(os.path.exists(path) for path in files) and watch_list(main) == [], \
        "--dry-run changes nothing"
    os.remove(calls)
    out = subprocess.run([PRUNE], cwd=main, capture_output=True, text=True, env=env)
    line = line_of(out, "fix/squashed")
    assert out.returncode == 0 and line.startswith("deleted branch fix/squashed and its phase switches") and "P2" in line, out
    assert "fix/squashed" not in branches(main) and not any(os.path.exists(path) for path in files), out.stdout
    assert watch_list(main) == entries(f"fix~squashed-{tips['fix/squashed'][:12]}-P2"), watch_list(main)
    assert os.listdir(branch_store(home)) == [], "its phase switches go with it"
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


for test in kit_home.selected((removes_merged_and_keeps_the_rest_with_reasons, keeps_the_worktree_it_runs_in,
                               a_failed_fetch_removes_nothing, keeps_a_worktree_it_cannot_inspect,
                               forgets_the_phase_switches_of_the_branches_it_deletes, forgets_the_role_of_a_branch_with_no_switches,
                               forgets_only_the_switches_of_its_own_repo,
                               forgets_the_switches_of_a_renamed_branch_never_read, keeps_a_branch_whose_rename_history_it_cannot_read,
                               deletes_the_branch_even_when_its_switches_stay, keeps_a_branch_when_it_cannot_search_for_its_guide,
                               keeps_a_branch_whose_guide_link_is_dangling,
                               says_when_it_cannot_check_the_switches, keeps_the_switches_when_it_cannot_name_the_repo,
                               deletes_the_files_kept_for_the_branches_it_deletes, deletes_the_files_of_a_renamed_branch_but_not_of_a_copy_source,
                               keeps_a_branch_whose_steps_after_the_merge_have_not_passed, names_the_files_it_cannot_delete,
                               moves_a_waiting_step_to_the_watch_list_and_deletes_the_branch, a_watch_entry_it_cannot_write_keeps_the_branch,
                               a_branch_it_cannot_delete_leaves_no_watch_entry, a_branch_deleted_by_another_run_keeps_the_entries_it_wrote,
                               a_branch_with_no_waiting_step_needs_no_watch_list, a_watch_entry_copies_the_checks_a_sandbox_kept_in_tmpdir,
                               a_copy_cut_short_is_made_again_on_the_next_run,
                               a_watch_entry_holds_each_sub_step_and_its_latest_row,
                               a_renamed_branch_moves_the_waiting_step_of_each_of_its_guides,
                               removes_a_worktree_github_reports_squash_merged, keeps_a_squash_merged_worktree_when_github_cannot_answer,
                               worktrees_only_removes_the_worktrees_and_nothing_else,
                               worktrees_only_keeps_a_worktree_git_used_in_the_last_hour, asks_github_once_when_it_cannot_answer,
                               stopping_it_stops_the_gh_it_runs, stopping_it_as_gh_exits_still_stops_cleanly, names_the_origin_it_can_ask_github_about,
                               deletes_a_branch_github_reports_squash_merged, worktrees_only_asks_github_about_no_branch,
                               keeps_the_squash_merged_branches_when_github_cannot_answer,
                               deletes_a_branch_confirmed_before_github_stopped_answering,
                               says_which_branches_github_answered_unreadably, asks_about_the_newest_branches_first_up_to_the_cap)):
    base = os.path.realpath(tempfile.mkdtemp(prefix="agents-test-prune-"))
    # the copies of reports a sandbox keeps in $TMPDIR/agents-specs: never the user's own, nor another test's.
    os.environ["TMPDIR"] = os.path.join(base, "tmp")
    os.makedirs(os.environ["TMPDIR"])
    try:
        test(base)
        RESULTS.append((test.__name__, None))
    except Exception as error:  # noqa: BLE001 - report every failure, keep running the rest
        RESULTS.append((test.__name__, f"{type(error).__name__}: {error}"))
    finally:
        shutil.rmtree(base, ignore_errors=True)

for name, error in RESULTS:
    print(f"{'FAIL' if error else 'ok  '} {name}")
    if error:
        print(f"     {error}")
shutil.rmtree(os.environ["HOME"], ignore_errors=True)
raise SystemExit(1 if any(error for _, error in RESULTS) else 0)
