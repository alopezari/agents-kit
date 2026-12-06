#!/usr/bin/env python3
"""bin/mutants: each mutant is applied to its own copy of a scratch repository's working tree and its test command
run there; the verdict lines, the exit codes, the concurrency, the deadline and the cleanup are checked through the CLI."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time

MUTANTS = os.path.expanduser("~/.agents/bin/mutants")
SKILL = os.path.expanduser("~/.agents/skills/kit-validate/SKILL.md")
ADVANCED_TESTS = os.path.expanduser("~/.agents/skills/kit-validate/advanced-tests.md")
RESULTS = []

# Appends "start <t>" and "end <t>" to the file named by $1 around a pause of $2 seconds.
RECORD = '''import sys, time
log, pause = sys.argv[1], float(sys.argv[2])
open(log, "a").write(f"start {time.time()}\\n")
time.sleep(pause)
open(log, "a").write(f"end {time.time()}\\n")
'''


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def write(repo, rel, text):
    path = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def read(repo, rel):
    with open(os.path.join(repo, rel)) as fh:
        return fh.read()


def make_repo(base):
    """A repository with committed src.txt, other.txt and pkg/sub/mod.txt, an edit to src.txt that isn't committed, an
    untracked new.txt, the ignored dependency node_modules/data.txt, the ignored .env and an ignored pkg/__pycache__."""
    repo = os.path.join(base, "repo")
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    write(repo, ".gitignore", "node_modules/\n.env\n__pycache__/\n")
    write(repo, "src.txt", "limit = 10\n")
    write(repo, "other.txt", "unchecked = 1\n")
    write(repo, "pkg/sub/mod.txt", "module\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    write(repo, "src.txt", "limit = 11\n")
    write(repo, "new.txt", "new\n")
    write(repo, "node_modules/data.txt", "dep\n")
    write(repo, "pkg/__pycache__/stale.pyc", "stale\n")
    write(repo, ".env", "SECRET=1\n")
    return repo


# Reads what a copy must hold and writes into an ignored cache directory a copy must share with neither the checkout
# nor the other copies.
GOOD_TEST = ("grep -q 'limit = 11' src.txt && test -f new.txt && grep -q dep node_modules/data.txt && test -f .env"
             " && test -f pkg/sub/mod.txt && test ! -e pkg/__pycache__ && mkdir pkg/__pycache__"
             " && echo written > pkg/__pycache__/out")


def mutant(name, old="limit = 11", new="limit = 12", file="src.txt", test=GOOD_TEST):
    return {"name": name, "file": file, "old": old, "new": new, "test": test}


def run(base, mutants, *args, repo=None, raw=None, tmpdir=None, cwd=None):
    repo = repo or make_repo(base)
    listing = os.path.join(base, "mutants.json")
    with open(listing, "w") as fh:
        fh.write(raw if raw is not None else json.dumps(mutants))
    env = {**os.environ, "TMPDIR": tmpdir} if tmpdir else None
    proc = subprocess.run([MUTANTS, "run", listing, *args], cwd=cwd or repo, capture_output=True, text=True, timeout=60,
                          env=env)
    return proc, repo


def snapshot(repo):
    files = {}
    for root, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names:
            path = os.path.join(root, name)
            files[os.path.relpath(path, repo)] = open(path).read()
    return files, git(repo, "status", "--porcelain", "--ignored")


def a_killed_mutant_and_a_survivor_are_reported_and_the_checkout_is_untouched(base):
    repo = make_repo(base)
    before = snapshot(repo)
    proc, _ = run(base, [mutant("bound"), mutant("loose", old="unchecked = 1", new="unchecked = 2", file="other.txt")],
                  repo=repo)
    assert f"PASS mutant bound killed by {GOOD_TEST}" in proc.stdout.splitlines(), proc.stdout
    assert re.search(r"^FAIL mutant loose survived$", proc.stdout, re.M), proc.stdout
    assert proc.returncode == 1, proc.returncode
    assert snapshot(repo) == before
    from_subdirectory, _ = run(base, [mutant("bound")], repo=repo, cwd=os.path.join(repo, "pkg", "sub"))
    assert f"PASS mutant bound killed by {GOOD_TEST}" in from_subdirectory.stdout.splitlines(), from_subdirectory.stdout
    assert snapshot(repo) == before


def the_copy_holds_uncommitted_edits_untracked_files_and_the_ignored_paths(base):
    # GOOD_TEST reads the edit (limit = 11), new.txt, node_modules/data.txt, .env and the nested file, and fails when
    # the ignored cache is there or shared, so a copy that gets any of it wrong has a failing baseline, not a kill.
    proc, _ = run(base, [mutant("m"), mutant("n", old="module", new="changed", file="pkg/sub/mod.txt",
                                             test=GOOD_TEST + " && ! grep -q changed pkg/sub/mod.txt")], "--jobs", "2")
    assert "PASS mutant m killed by" in proc.stdout, proc.stdout
    assert "PASS mutant n killed by" in proc.stdout, proc.stdout
    assert proc.returncode == 0, (proc.returncode, proc.stdout)


def a_mutant_cannot_change_a_file_linked_from_the_checkout(base):
    repo = make_repo(base)
    proc, _ = run(base, [mutant("dep", old="dep", new="changed", file="node_modules/data.txt")], repo=repo)
    assert re.search(r"^FAIL mutant dep could not be applied: ", proc.stdout, re.M), proc.stdout
    assert read(repo, "node_modules/data.txt") == "dep\n"
    assert proc.returncode == 1


def a_dependency_directory_ignored_by_its_contents_is_linked_whole(base):
    # A `vendor/*` rule with a tracked vendor/.gitkeep makes git list vendor/'s children, not vendor/ itself.
    repo = make_repo(base)
    write(repo, ".gitignore", "/vendor/*\n!/vendor/.gitkeep\n.env\n__pycache__/\nnode_modules/\n")
    write(repo, "vendor/.gitkeep", "")
    git(repo, "add", ".gitignore", "vendor/.gitkeep")
    git(repo, "commit", "-q", "-m", "vendor")
    write(repo, "vendor/autoload.php", "autoload\n")
    write(repo, "vendor/pkg/lib.php", "lib\n")
    test = GOOD_TEST + " && grep -q autoload vendor/autoload.php && grep -q lib vendor/pkg/lib.php"
    proc, _ = run(base, [mutant("m", test=test)], repo=repo)
    assert f"PASS mutant m killed by {test}" in proc.stdout.splitlines(), proc.stdout
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)


def a_mutant_that_does_not_apply_is_never_killed(base):
    repo = make_repo(base)
    write(repo, "twice.txt", "x = 1\nx = 1\n")
    write(base, "outside.txt", "limit = 11\n")  # applies cleanly, so only the outside check refuses it
    proc, _ = run(base, [mutant("absent", old="nowhere"), mutant("twice", old="x = 1", new="x = 2", file="twice.txt",
                                                                   test="test -f twice.txt"),
                         mutant("nofile", file="missing.txt"),
                         mutant("outside", file=os.path.join(base, "outside.txt")),
                         mutant("nul", test=GOOD_TEST + "\0")], repo=repo)
    assert read(base, "outside.txt") == "limit = 11\n"
    for name in ("absent", "twice", "nofile", "outside", "nul"):
        assert re.search(rf"^FAIL mutant {name} could not be applied: \S", proc.stdout, re.M), proc.stdout
    assert "PASS" not in proc.stdout
    assert proc.returncode == 1


def a_test_that_fails_without_the_mutant_is_not_a_kill(base):
    proc, _ = run(base, [mutant("red", test="false"), mutant("missing", test="no-such-command-for-mutants"),
                         mutant("ok")])
    assert re.search(r"^FAIL mutant red: its test fails without the mutant$", proc.stdout, re.M), proc.stdout
    assert re.search(r"^FAIL mutant missing: its test fails without the mutant$", proc.stdout, re.M), proc.stdout
    assert re.search(r"^PASS mutant ok killed by ", proc.stdout, re.M), proc.stdout
    assert proc.returncode == 1


def a_copy_that_cannot_be_prepared_is_not_applied_and_the_run_goes_on(base):
    repo = make_repo(base)
    write(repo, "locked.txt", "secret\n")
    os.chmod(os.path.join(repo, "locked.txt"), 0)
    try:
        proc, _ = run(base, [mutant("m"), mutant("n", old="unchecked = 1", new="unchecked = 2", file="other.txt")],
                      repo=repo)
    finally:
        os.chmod(os.path.join(repo, "locked.txt"), 0o600)
    for name in ("m", "n"):
        assert re.search(rf"^FAIL mutant {name} could not be applied: .*could not be prepared: .*locked\.txt",
                         proc.stdout, re.M), proc.stdout
    assert re.search(r"^note: 0 of 2 mutants killed, 0 not run, in \d+ s$", proc.stdout, re.M), proc.stdout
    assert proc.returncode == 1, (proc.returncode, proc.stderr)


def each_test_command_runs_once_as_a_baseline_and_each_copy_is_removed_after_use(base):
    log = os.path.join(base, "runs.log")
    count = f"ls -d \"$TMPDIR\"/agents-mutants-*/copy-* | grep -vc '[.]log$' >> {log}"
    one, other = f"{count} && ! grep -q 'limit = 12' src.txt", f"{count} && true && ! grep -q 'limit = 12' src.txt"
    tmpdir = os.path.join(base, "tmp")
    os.makedirs(tmpdir)
    proc, _ = run(base, [mutant("a", test=one), mutant("b", test=one), mutant("c", test=other)], "--jobs", "1",
                  tmpdir=tmpdir)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    copies = [int(line) for line in open(log)]
    assert len(copies) == 2 + 3, f"expected 2 baselines and 3 mutants, the tests ran {len(copies)} times"
    assert max(copies) == 1, f"with one job, up to {max(copies)} copies were on disk at once"


def concurrency(base, jobs):
    repo = make_repo(base)
    helper = os.path.join(base, "record.py")
    log = os.path.join(base, "times.log")
    write(base, "record.py", RECORD)
    test = f"python3 {helper} {log} 0.6 && ! grep -q 'limit = 12' src.txt"
    proc, _ = run(base, [mutant(f"m{i}", test=test) for i in range(6)], "--jobs", str(jobs), repo=repo)
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    events = sorted((float(t), 1 if kind == "start" else -1)
                    for kind, t in (line.split() for line in open(log)))
    running = peak = 0
    for _, step in events:
        running += step
        peak = max(peak, running)
    assert peak == jobs, f"most running at once was {peak}, expected {jobs}"


def with_one_job_the_mutants_run_one_at_a_time(base):
    concurrency(base, 1)


def with_three_jobs_the_mutants_run_three_at_a_time(base):
    concurrency(base, 3)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def gone_soon(pids):
    deadline = time.time() + 3
    while time.time() < deadline and any(alive(p) for p in pids):
        time.sleep(0.1)
    return not any(alive(p) for p in pids)


def kill_left(pids_file):
    for pid in (open(pids_file).read().split() if os.path.exists(pids_file) else ()):
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass


def a_hanging_mutant_is_stopped_with_its_process_group_and_its_copy_removed(base):
    tmpdir = os.path.join(base, "tmp")
    os.makedirs(tmpdir)
    pids = os.path.join(base, "pids")
    hang = f"if grep -q 'limit = 12' src.txt; then sleep 60 & a=$!; sleep 60 & b=$!; echo $$ $a $b > {pids}; wait; fi"
    started = time.time()
    try:
        proc, _ = run(base, [mutant("hang", test=hang), mutant("later", test=hang)], "--jobs", "1", "--deadline", "3",
                      tmpdir=tmpdir)
        assert re.search(r"^NOT RUN mutant hang: past the 3 s deadline$", proc.stdout, re.M), proc.stdout
        assert re.search(r"^NOT RUN mutant later: past the 3 s deadline$", proc.stdout, re.M), proc.stdout
        assert time.time() - started < 15
        assert proc.returncode == 3, (proc.returncode, proc.stdout)
        assert re.search(r"^note: 0 of 2 mutants killed, 2 not run, in \d+ s$", proc.stdout, re.M), proc.stdout
        assert gone_soon([int(p) for p in open(pids).read().split()]), "a process of the test's group is still running"
        assert os.listdir(tmpdir) == [], os.listdir(tmpdir)
    finally:
        kill_left(pids)


def a_hanging_baseline_leaves_its_mutants_not_run(base):
    tmpdir = os.path.join(base, "tmp")
    os.makedirs(tmpdir)
    proc, _ = run(base, [mutant("a", test="sleep 60"), mutant("b", test="sleep 60")], "--deadline", "1", tmpdir=tmpdir)
    assert "NOT RUN mutant a: past the 1 s deadline" in proc.stdout, proc.stdout
    assert "NOT RUN mutant b: past the 1 s deadline" in proc.stdout, proc.stdout
    assert proc.returncode == 3
    assert os.listdir(tmpdir) == [], os.listdir(tmpdir)


def stop_with(base, signum):
    """Three mutants with --jobs 1 whose tests hang, stopped by `signum` once the first one's test is running."""
    repo = make_repo(base)
    tmpdir = os.path.join(base, "tmp")
    os.makedirs(tmpdir)
    pids = os.path.join(base, "pids")
    hang = f"if grep -q 'limit = 12' src.txt; then sleep 60 & echo $! > {pids}; wait; fi"
    listing = os.path.join(base, "mutants.json")
    write(base, "mutants.json", json.dumps([mutant(name, test=hang) for name in ("first", "second", "third")]))
    proc = subprocess.Popen([MUTANTS, "run", listing, "--jobs", "1"], cwd=repo, env={**os.environ, "TMPDIR": tmpdir},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if os.path.exists(pids) and open(pids).read().strip():
                break
            time.sleep(0.1)
        proc.send_signal(signum)
        out, err = proc.communicate(timeout=15)
        assert proc.returncode == 128 + signum, (proc.returncode, out, err)
        for name in ("first", "second", "third"):
            assert re.search(rf"^NOT RUN mutant {name}: interrupted$", out, re.M), out
        assert re.search(r"^note: 0 of 3 mutants killed, 3 not run, in \d+ s$", out, re.M), out
        assert gone_soon([int(open(pids).read())]), "the test's child is still running"
        assert os.listdir(tmpdir) == [], os.listdir(tmpdir)
    finally:
        proc.kill()
        kill_left(pids)


def ctrl_c_stops_the_tests_reports_each_mutant_and_exits_130(base):
    stop_with(base, signal.SIGINT)


def sigterm_stops_the_tests_reports_each_mutant_and_exits_143(base):
    stop_with(base, signal.SIGTERM)


def the_exit_code_is_0_when_every_mutant_is_killed(base):
    proc, _ = run(base, [mutant("m")])
    assert proc.returncode == 0
    assert re.search(r"^note: 1 of 1 mutants killed, 0 not run, in \d+ s$", proc.stdout, re.M), proc.stdout


def the_exit_code_is_1_when_a_mutant_survived_or_was_not_applied(base):
    proc, _ = run(base, [mutant("m"), mutant("alive", test="true"), mutant("absent", old="nowhere")])
    assert proc.returncode == 1, proc.returncode
    assert "Traceback" not in proc.stderr, proc.stderr
    assert re.search(r"^note: 1 of 3 mutants killed, 0 not run, in \d+ s$", proc.stdout, re.M), proc.stdout


def a_survivor_next_to_a_not_run_mutant_exits_1(base):
    hang = "if grep -q 'limit = 12' src.txt; then sleep 60; fi"
    proc, _ = run(base, [mutant("alive", test="true"), mutant("hang", test=hang)], "--deadline", "2", "--jobs", "2")
    assert "FAIL mutant alive survived" in proc.stdout, proc.stdout
    assert "NOT RUN mutant hang" in proc.stdout, proc.stdout
    assert proc.returncode == 1, proc.returncode


def bad_arguments_exit_2(base):
    repo = make_repo(base)
    assert run(base, [mutant("m")], "--jobs", "0", repo=repo)[0].returncode == 2
    for deadline in ("0", "nan", "inf"):
        assert run(base, [mutant("m")], "--deadline", deadline, repo=repo)[0].returncode == 2, deadline
    assert subprocess.run([MUTANTS], capture_output=True).returncode == 2
    assert subprocess.run([MUTANTS, "run"], capture_output=True).returncode == 2


def outside_a_git_repository_exits_2(base):
    outside = os.path.join(base, "plain")
    os.makedirs(outside)
    proc, _ = run(base, [mutant("m")], repo=outside)
    assert proc.returncode == 2, proc.returncode
    assert "git" in proc.stderr + proc.stdout


def a_working_tree_git_cannot_list_exits_2(base):
    repo = make_repo(base)
    write(repo, ".git/index", "garbage")
    proc, _ = run(base, [mutant("m")], repo=repo)
    assert proc.returncode == 2, (proc.returncode, proc.stdout, proc.stderr)
    assert "index" in proc.stderr, proc.stderr
    assert "mutant" not in proc.stdout, proc.stdout


def a_bad_list_exits_2_naming_the_problem(base):
    good = mutant("m")
    cases = {
        "a missing file": (None, "no-such-list.json"),
        "invalid JSON": ("{not json", None),
        "an empty list": ("[]", None),
        "an object": (json.dumps(good), None),
        "a non-object entry": (json.dumps([good, "m2"]), None),
        "a missing field": (json.dumps([{k: v for k, v in good.items() if k != "test"}]), None),
        "a non-string field": (json.dumps([{**good, "new": 5}]), None),
        "a duplicate name": (json.dumps([good, good]), None),
    }
    for label, (raw, path) in cases.items():
        if path:
            repo = make_repo(os.path.join(base, label.replace(" ", "-")))
            proc = subprocess.run([MUTANTS, "run", os.path.join(base, path)], cwd=repo, capture_output=True, text=True)
        else:
            proc, _ = run(os.path.join(base, label.replace(" ", "-")), None, raw=raw)
        assert proc.returncode == 2, (label, proc.returncode, proc.stdout, proc.stderr)
        assert "PASS" not in proc.stdout, label
        assert proc.stderr.strip(), label


def skill_paragraph():
    skill = open(SKILL).read()
    assert any("mutation" in line and "`advanced-tests.md`" in line for line in skill.split("\n")), \
        "kit-validate's SKILL.md doesn't send a mutation run to advanced-tests.md"
    text = open(ADVANCED_TESTS).read()
    return next(p for p in text.split("\n") if p.startswith("- **Mutation"))


def kit_validate_runs_hand_written_mutants_through_the_tool(base):
    paragraph = skill_paragraph()
    for needle in ("~/.agents/bin/mutants run", "--replay", "--deadline 300", "--deadline 600", "Infection", "NOT RUN",
                   "$EV/checks/"):
        assert needle in paragraph, f"the mutation paragraph does not name {needle}"


def the_docs_are_current(base):
    proc = subprocess.run([os.path.expanduser("~/.agents/bin/docs"), "--check"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "mutants" in open(os.path.expanduser("~/.agents/docs/framework.md")).read()


for test in kit_home.selected((a_killed_mutant_and_a_survivor_are_reported_and_the_checkout_is_untouched,
                               the_copy_holds_uncommitted_edits_untracked_files_and_the_ignored_paths,
                               a_mutant_cannot_change_a_file_linked_from_the_checkout,
                               a_dependency_directory_ignored_by_its_contents_is_linked_whole,
                               a_mutant_that_does_not_apply_is_never_killed,
                               a_test_that_fails_without_the_mutant_is_not_a_kill,
                               a_copy_that_cannot_be_prepared_is_not_applied_and_the_run_goes_on,
                               each_test_command_runs_once_as_a_baseline_and_each_copy_is_removed_after_use,
                               with_one_job_the_mutants_run_one_at_a_time,
                               with_three_jobs_the_mutants_run_three_at_a_time,
                               a_hanging_mutant_is_stopped_with_its_process_group_and_its_copy_removed,
                               a_hanging_baseline_leaves_its_mutants_not_run,
                               ctrl_c_stops_the_tests_reports_each_mutant_and_exits_130,
                               sigterm_stops_the_tests_reports_each_mutant_and_exits_143,
                               the_exit_code_is_0_when_every_mutant_is_killed,
                               the_exit_code_is_1_when_a_mutant_survived_or_was_not_applied,
                               a_survivor_next_to_a_not_run_mutant_exits_1, bad_arguments_exit_2,
                               outside_a_git_repository_exits_2, a_working_tree_git_cannot_list_exits_2,
                               a_bad_list_exits_2_naming_the_problem,
                               kit_validate_runs_hand_written_mutants_through_the_tool, the_docs_are_current)):
    base = tempfile.mkdtemp(prefix="agents-test-mutants-")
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
raise SystemExit(1 if any(error for _, error in RESULTS) else 0)
