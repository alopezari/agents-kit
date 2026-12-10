#!/usr/bin/env python3
"""tests/run.sh --only: each section runs only the tests it names, and a name nothing ran fails the run."""
import kit_home
import ast
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
RUN_SH = os.path.join(TESTS_DIR, "run.sh")
WORKFLOW = os.path.join(os.path.dirname(TESTS_DIR), ".github", "workflows", "tests.yml")
TITLES = dict(re.findall(r'"([a-z-]+)\|([^"]+)"', open(RUN_SH).read()))
RESULTS = []
# One test per file whose tests are named functions, by section; hooks holds two such files.
PICKED = {
    "hooks": ["only_the_user_runs_the_switch_cli", "pr_text_is_checked_before_gh"],
    "generic-verify": ["no_changes_is_nothing_to_check"],
    "phase": ["status_line_names_the_branch"],
    "support-run": ["refuses_before_running_with_the_fix"],
    "quality-log": ["refuses_malformed_entries"],
    "test-types": ["counts_each_canonical_type"],
    "pr-comments": ["none_new_says_so"],
    "free-branch": ["leaves_the_main_checkout_alone"],
    "prune-merged": ["a_failed_fetch_removes_nothing"],
    "pr-validation": ["turns_tabs_into_spaces"],
    "decision-report": ["a_template_heading_is_not_the_first_paragraph"],
    "approve": ["names_the_merge_and_protected_push_approvals"],
    "spec": ["lint_exits_2_on_an_unreadable_spec"],
    "build-ab": ["a_repo_without_a_name_is_refused"],
    "verify-changed": ["files_outside_cwd_are_not_linted"],
    "structure-facts": ["outside_a_checkout_exits_2"],
    "outcomes": ["signal_cells"],
    "review-eval": ["refuses_a_limit_below_one"],
    "sessions": ["short_gaps_add_up"],
    "health": ["a_healthy_week_writes_nothing_to_stderr"],
}


def suite_env(**extra):
    env = {**os.environ, **extra}
    # Inherited, the nested run.sh would delete the HOME of the run that started this test when it exits.
    env.pop("AGENTS_SUITE_OWN_HOME", None)
    return env


def run_sh(*args, **env):
    done = subprocess.run(["bash", RUN_SH, *args], capture_output=True, text=True, errors="replace",
                          env=suite_env(**env), timeout=900)
    return done.returncode, done.stdout + done.stderr


def blocks(out):
    """Each `== <title>` block's lines, by title."""
    found, title = {}, None
    for line in out.splitlines():
        if line.startswith("== "):
            title = line[3:]
            found[title] = []
        elif title is not None:
            found[title].append(line)
    return found


def named_lines(out, section):
    """The ok, FAIL and skip lines in a section's block."""
    lines = blocks(out).get(TITLES[section], [])
    return [line for line in lines if line.startswith(("ok   ", "FAIL ", "skip "))]


def phase_tests():
    tree = ast.parse(open(os.path.join(TESTS_DIR, "test_phase.py")).read())
    tests = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "TESTS")
    return [element.id for element in tests.elts]


def the_helper_keeps_only_the_named_tests():
    called = []

    def kept():
        called.append("kept")

    def dropped():
        called.append("dropped")

    def also_kept():
        called.append("also_kept")

    before = os.environ.get("AGENTS_SUITE_ONLY")
    try:
        os.environ["AGENTS_SUITE_ONLY"] = "kept,also_kept"
        for picked in kit_home.selected((kept, dropped, also_kept)):
            picked()
        assert called == ["kept", "also_kept"], called
        os.environ["AGENTS_SUITE_ONLY"] = "also_kept"
        assert kit_home.selected((kept, dropped, also_kept)) == [also_kept], "a name matched part of another"
        os.environ.pop("AGENTS_SUITE_ONLY")
        assert kit_home.selected((kept, dropped)) == [kept, dropped]
    finally:
        if before is None:
            os.environ.pop("AGENTS_SUITE_ONLY", None)
        else:
            os.environ["AGENTS_SUITE_ONLY"] = before


def each_harness_runs_only_the_named_test():
    names = [name for picked in PICKED.values() for name in picked]
    code, out = run_sh("--only", ",".join(names), *PICKED)
    assert code == 0, out
    for section, picked in PICKED.items():
        assert sorted(named_lines(out, section)) == sorted(f"ok   {name}" for name in picked), (section, out)


def two_names_run_both():
    code, out = run_sh("--only", "status_line_names_the_branch,reports_path_takes_several_kinds", "phase")
    assert code == 0, out
    assert sorted(named_lines(out, "phase")) == ["ok   reports_path_takes_several_kinds", "ok   status_line_names_the_branch"], out
    assert "2/2 passed" in blocks(out)[TITLES["phase"]], out


def an_unknown_name_fails_the_run():
    code, out = run_sh("--only", "status_line_names_the_branch,no_such_test", "phase")
    assert code != 0, out
    assert named_lines(out, "phase") == ["ok   status_line_names_the_branch"], out
    assert "FAIL no test named no_such_test in phase" in out.splitlines(), out


def a_name_one_file_of_a_section_holds_is_enough():
    code, out = run_sh("--only", "kit_prs_are_checked", "hooks")
    assert code == 0, out
    assert named_lines(out, "hooks") == ["ok   kit_prs_are_checked"], out
    assert "no test named" not in out, out


def usage_errors_stop_before_any_section():
    for args in (["--only", "a"], ["--only", "", "phase"], ["--only", "a,,b", "phase"], ["--only", ",", "phase"],
                 ["--only", "a,", "phase"], ["--skip", "x", "--only", "a"], ["--only"],
                 ["--skip", "--only", "a", "phase"], ["--only", "--skip", "phase"], ["--only", "a\nb", "phase"],
                 ["--only", "a b", "phase"]):
        code, out = run_sh(*args)
        assert code == 2, (args, code, out)
        assert "== " not in out and "unknown section" not in out and "--only" in out, (args, out)
    code, out = run_sh("--skip", "phase", "--only", "a")
    assert code == 2 and "--skip" in out and "unknown section" not in out, out


def without_only_every_test_runs_whatever_the_environment_holds():
    code, out = run_sh("phase", AGENTS_SUITE_ONLY="status_line_names_the_branch")
    assert code == 0, out
    assert sorted(named_lines(out, "phase")) == sorted(f"ok   {name}" for name in phase_tests()), out


def only_survives_the_home_re_execution():
    with tempfile.TemporaryDirectory() as home:
        code, out = run_sh("--only", "status_line_names_the_branch", "phase", HOME=home,
                           AGENTS_SUITE_ONLY="walks_the_flow")
    assert code == 0, out
    assert named_lines(out, "phase") == ["ok   status_line_names_the_branch"], out


def every_harness_with_named_tests_applies_the_selection():
    for name in sorted(os.listdir(TESTS_DIR)):
        if re.fullmatch(r"test_.*\.py", name):
            source = open(os.path.join(TESTS_DIR, name)).read()
            if re.search(r"^(for test in |for t in |TESTS = )", source, re.M):
                assert re.search(r"^\s*(for test in |for t in |TESTS = )kit_home\.selected\(", source, re.M), \
                    f"{name} loops over named tests without kit_home.selected"


def a_child_runs_its_named_test_whatever_the_selection():
    for harness, name, other in (("test_phase.py", "status_line_names_the_branch", "walks_the_flow"),
                                 ("test_hooks.py", "only_the_user_runs_the_switch_cli", "stamp_flags_take_an_equals_sign")):
        done = subprocess.run([sys.executable, os.path.join(TESTS_DIR, harness), name], capture_output=True, text=True,
                              errors="replace", env=suite_env(AGENTS_SUITE_ONLY=other), timeout=600)
        assert done.returncode == 0 and f"ok   {name}" in done.stdout.splitlines(), (harness, done.stdout, done.stderr)


def a_section_that_dies_without_naming_a_failure_is_named():
    with tempfile.TemporaryDirectory() as home:
        kit = os.path.join(home, ".agents")
        tests = os.path.join(kit, "tests")
        os.makedirs(tests)
        shutil.copy(RUN_SH, tests)
        # The doctor runs on its own, before the others, and a warning fails it without a FAIL line.
        open(os.path.join(kit, "install.sh"), "w").write('#!/bin/sh\necho "  warn a stale link"\n')
        os.chmod(os.path.join(kit, "install.sh"), 0o755)
        # The indented line is the detail of a run inside the section: it quotes a FAIL and names no test of this one.
        for name, body in (("test_phase.py", 'import sys\nsys.stdout.write("ok   started\\n     FAIL quoted_from_an_inner_run\\n'
                                             'stopped mid-line")\nraise SystemExit(3)'),
                           ("test_quality_log.py", 'print("FAIL named_test")\nraise SystemExit(1)'),
                           ("test_test_types.py", 'print("ok   fine")')):
            open(os.path.join(tests, name), "w").write(body + "\n")
        done = subprocess.run(["bash", os.path.join(tests, "run.sh"), "doctor", "phase", "quality-log", "test-types"],
                              capture_output=True, text=True, errors="replace", env=suite_env(HOME=home), timeout=300)
    out = done.stdout + done.stderr
    assert done.returncode == 1, out
    failed = {section: [line for line in blocks(out)[TITLES[section]] if line.startswith("FAIL ")]
              for section in ("doctor", "phase", "quality-log", "test-types")}
    assert failed == {"doctor": ["FAIL doctor exited 1 without naming a failing test"],
                      "phase": ["FAIL phase exited 3 without naming a failing test"], "quality-log": ["FAIL named_test"],
                      "test-types": []}, (failed, out)


# A stub section records when it starts and ends into events.log, so a test reads which sections overlapped.
STUB_HEADER = """import os, subprocess, sys, time
DIR = os.environ["STUB_DIR"]
def mark(event):
    with open(os.path.join(DIR, "events.log"), "a") as log:
        log.write(f"{time.time()} {NAME} {event} {os.getpid()}\\n")
mark("start")
"""
STUB_FILES = {"baselines": "test_baseline.py", "phase": "test_phase.py", "quality-log": "test_quality_log.py",
              "test-types": "test_test_types.py", "pr-comments": "test_pr_comments.py"}


def stub_source(name, seconds=0.0, code=0, body=""):
    return f"NAME = {name!r}\n{STUB_HEADER}{body}\ntime.sleep({seconds})\nmark('end')\nsys.exit({code})\n"


def write_executable(path, source):
    with open(path, "w") as file:
        file.write(source)
    os.chmod(path, 0o755)


def fake_kit(root, stubs, cores, alone=0.0):
    """A kit with run.sh, a stub test file per section in `stubs` ({section: stub_source kwargs}), a getconf that answers
    `cores` (None: it fails with no answer) and, when `alone` is set, a doctor and a claude that take that long."""
    kit = os.path.join(root, "home", ".agents")
    tests, bin_dir = os.path.join(kit, "tests"), os.path.join(root, "bin")
    os.makedirs(tests)
    os.makedirs(bin_dir)
    shutil.copy(RUN_SH, tests)
    for section, kwargs in stubs.items():
        with open(os.path.join(tests, STUB_FILES[section]), "w") as file:
            file.write(stub_source(section, **kwargs))
    write_executable(os.path.join(bin_dir, "getconf"), "#!/bin/sh\n" + ("exit 1\n" if cores is None else f"echo {cores}\n"))
    if alone:
        os.makedirs(os.path.join(kit, "mods", "kit"))
        shebang = "#!/usr/bin/env python3\n"
        write_executable(os.path.join(kit, "install.sh"), shebang + stub_source("doctor", alone))
        write_executable(os.path.join(bin_dir, "claude"), shebang + stub_source("mods", alone))
    return suite_env(HOME=os.path.join(root, "home"), STUB_DIR=root, PATH=bin_dir + os.pathsep + os.environ["PATH"]), tests


def run_kit(root, stubs, cores, *args, alone=0.0, **environment):
    env, tests = fake_kit(root, stubs, cores, alone)
    done = subprocess.run(["bash", os.path.join(tests, "run.sh"), *(args or stubs)], capture_output=True, text=True,
                          errors="replace", env={**env, **environment}, timeout=300)
    return done.returncode, done.stdout + done.stderr, read_events(root)


def read_events(root):
    """{stub: {start, end, pids}}: the first start and the last end of a stub that ran more than once (claude does)."""
    runs = {}
    path = os.path.join(root, "events.log")
    for line in open(path).read().splitlines() if os.path.exists(path) else []:
        at, name, event, pid = line.split()
        run = runs.setdefault(name, {"start": None, "end": None, "pids": []})
        if event == "start":
            run["start"] = float(at) if run["start"] is None else min(run["start"], float(at))
            run["pids"].append(int(pid))
        else:
            run["end"] = max(run["end"] or 0, float(at))
    return runs


def overlap(a, b):
    return a["start"] < b["end"] and b["start"] < a["end"]


def peak_workers(runs, workers):
    """The most workers the stubs, counted by `workers`, had going at once."""
    points = sorted([(run["start"], 1, workers[name]) for name, run in runs.items()]
                    + [(run["end"], 0, -workers[name]) for name, run in runs.items()])
    peak = now = 0
    for _, _, change in points:
        now += change
        peak = max(peak, now)
    return peak


def sections_never_use_more_workers_than_the_cores():
    # phase runs a pool, so it counts both cores. quality-log starts ahead of it, test-types once quality-log ends.
    stubs = {"baselines": {"seconds": 1.5}, "phase": {"seconds": 0.5}, "quality-log": {"seconds": 0.2},
             "test-types": {"seconds": 0.2}, "pr-comments": {"seconds": 0.2}}
    with tempfile.TemporaryDirectory() as root:
        code, out, runs = run_kit(root, stubs, "2")
    assert code == 0, out
    peak = peak_workers(runs, {"baselines": 1, "phase": 2, "quality-log": 1, "test-types": 1, "pr-comments": 1})
    assert peak <= 2, f"{peak} workers at once on 2 cores: {runs}"
    assert overlap(runs["baselines"], runs["quality-log"]), runs
    assert not any(overlap(runs["phase"], run) for name, run in runs.items() if name != "phase"), runs
    assert runs["quality-log"]["start"] < runs["phase"]["start"], "a later one-worker section waited behind the pooled one"
    wait = runs["test-types"]["start"] - runs["quality-log"]["end"]
    assert 0 <= wait < 2, f"the waiting section started {wait:.2f} s after room was freed"


def a_pooled_section_counts_at_most_eight_workers():
    stubs = {"baselines": {"seconds": 1.5}, "phase": {"seconds": 0.6}, "quality-log": {"seconds": 0.2}}
    with tempfile.TemporaryDirectory() as root:
        code, out, runs = run_kit(root, stubs, "9")
    assert code == 0, out
    assert overlap(runs["baselines"], runs["phase"]), "with nine cores the pool counted nine, not eight"
    assert runs["quality-log"]["start"] >= min(runs["phase"]["end"], runs["baselines"]["end"]), "a tenth worker started"


def an_unreadable_core_count_runs_one_section_at_a_time():
    # The pooled one too: counted from a number that isn't one, it would count nothing and let the others start beside it.
    stubs = {"baselines": {"seconds": 0.3}, "phase": {"seconds": 0.3}, "quality-log": {"seconds": 0.3},
             "test-types": {"seconds": 0.3}}
    for cores in ("many", "0", None):
        with tempfile.TemporaryDirectory() as root:
            code, out, runs = run_kit(root, stubs, cores)
        assert code == 0, (cores, out)
        assert "run.sh: line" not in out, (cores, "the shell reported an error", out)
        ran = sorted(runs.values(), key=lambda run: run["start"])
        assert [run["start"] >= before["end"] for before, run in zip(ran, ran[1:])] == [True] * 3, (cores, runs)


def a_section_that_ended_early_keeps_its_result():
    # One core: each section ends before the next starts, so the runner reads the first ones' results long after.
    stubs = {"baselines": {"seconds": 0.1, "body": "print('ok   passed')"},
             "quality-log": {"seconds": 0.1, "code": 3, "body": "sys.stdout.write('ok   began\\nstopped mid-line')"},
             "test-types": {"seconds": 0.1, "code": 1, "body": "print('FAIL named_test')"},
             "pr-comments": {"seconds": 0.5, "body": "print('ok   last')"}}
    with tempfile.TemporaryDirectory() as root:
        code, out, runs = run_kit(root, stubs, "1")
    assert code == 1, out
    shown = {title: [line for line in lines if line] for title, lines in blocks(out).items()}
    listed = ("baselines", "quality-log", "test-types", "pr-comments")
    assert [title for title in shown if title in TITLES.values()] == [TITLES[name] for name in listed], out
    assert shown[TITLES["baselines"]] == ["ok   passed"], out
    assert [line for line in shown[TITLES["quality-log"]] if line.startswith("FAIL ")] == \
        ["FAIL quality-log exited 3 without naming a failing test"], out
    assert [line for line in shown[TITLES["test-types"]] if line.startswith("FAIL ")] == ["FAIL named_test"], out
    assert shown[TITLES["pr-comments"]] == ["ok   last"], out
    assert runs["test-types"]["end"] < runs["pr-comments"]["start"], f"the last section started before the others ended: {runs}"


def a_status_the_shell_no_longer_holds_does_not_change_the_result():
    # What bash 3.2 did for a section that had ended long before the runner waited for it: this message, and 127.
    forgets = ('wait() {\n  [ $# = 0 ] && { builtin wait; return; }\n  builtin wait "$@"\n'
               '  echo "wait: pid $1 is not a child of this shell" >&2\n  return 127\n}\n')
    stubs = {"baselines": {"seconds": 0.1, "body": "print('ok   passed')"},
             "test-types": {"seconds": 0.1, "code": 1, "body": "print('FAIL named_test')"}}
    with tempfile.TemporaryDirectory() as root:
        shell_setup = os.path.join(root, "forgets-statuses")
        with open(shell_setup, "w") as file:
            file.write(forgets)
        code, out, _ = run_kit(root, stubs, "1", BASH_ENV=shell_setup)
    assert code == 1, out
    shown = {title: [line for line in lines if line] for title, lines in blocks(out).items()}
    assert shown[TITLES["baselines"]] == ["ok   passed"], out
    assert shown[TITLES["test-types"]] == ["FAIL named_test"], out
    assert "not a child of this shell" not in out, out


def doctor_and_mods_run_first_each_alone():
    stubs = {"baselines": {"seconds": 1.5}, "quality-log": {"seconds": 0.2}, "test-types": {"seconds": 0.2}}
    kept = ("doctor", "mods", *stubs)
    for args in (kept, ("--skip", *(name for name in TITLES if name not in kept))):
        with tempfile.TemporaryDirectory() as root:
            code, out, runs = run_kit(root, stubs, "8", *args, alone=0.3)
        assert code == 0, (args, out)
        assert not overlap(runs["doctor"], runs["mods"]), (args, runs)
        assert all(max(runs["doctor"]["end"], runs["mods"]["end"]) <= runs[name]["start"] for name in stubs), (args, runs)
        assert overlap(runs["baselines"], runs["quality-log"]), (args, "the others stopped running together", runs)


def an_interrupt_ends_the_running_sections_and_starts_no_other():
    hold = {"seconds": 300}
    child = ("child = subprocess.Popen(['sleep', '300'])\n"
             "open(os.path.join(DIR, 'child'), 'w').write(f'{child.pid}\\n')")

    def child_pid(root):  # None until the stub has written all of it: the signal could end the stub mid-write
        path = os.path.join(root, "child")
        text = open(path).read() if os.path.exists(path) else ""
        return int(text) if text.endswith("\n") else None

    stubs = {"baselines": {**hold, "body": child}, "quality-log": hold, "test-types": hold, "pr-comments": hold}
    # A background job ignores SIGINT, and a shell can't trap a signal it started ignoring: undo it for the runner.
    reset = lambda: [signal.signal(each, signal.SIG_DFL) for each in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)]
    # Two cores leave two sections waiting when the signal arrives; with eight, all four have started.
    for sent, expected, cores, started in ((signal.SIGHUP, 129, "2", ["baselines", "quality-log"]),
                                           (signal.SIGINT, 130, "2", ["baselines", "quality-log"]),
                                           (signal.SIGTERM, 143, "2", ["baselines", "quality-log"]),
                                           (signal.SIGTERM, 143, "8", sorted(stubs))):
        with tempfile.TemporaryDirectory() as root:
            tmp = os.path.join(root, "tmp")
            os.mkdir(tmp)
            env, tests = fake_kit(root, stubs, cores)
            runner = subprocess.Popen(["bash", os.path.join(tests, "run.sh"), *stubs], env={**env, "TMPDIR": tmp},
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                                      preexec_fn=reset)
            try:
                waited = time.time() + 60
                while len(read_events(root)) < len(started) or child_pid(root) is None:
                    assert time.time() < waited and runner.poll() is None, (sent, cores, "sections missing", read_events(root))
                    time.sleep(0.05)
                assert sorted(read_events(root)) == started, (sent, cores, "a waiting section started", read_events(root))
                runner.send_signal(sent)
                assert runner.wait(timeout=60) == expected, (sent, cores, runner.returncode)
                runs = read_events(root)
                assert sorted(runs) == started, (sent, cores, "a section started after the interrupt", runs)
                alive = [*(pid for run in runs.values() for pid in run["pids"]), child_pid(root)]
                for _ in range(100):
                    alive = [pid for pid in alive if subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode == 0]
                    if not alive:
                        break
                    time.sleep(0.05)
                assert not alive, (sent, cores, "still running", alive)
                assert os.listdir(tmp) == [], (sent, cores, "the run's temp root is left", os.listdir(tmp))
            finally:
                try:
                    os.killpg(runner.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def run_with_approvals(stub_body, before=None, installed=False, unreadable=False):
    """run.sh's phase section from a kit checkout outside ~/.agents, so it re-runs under a HOME of its own as from a
    worktree (or, installed, from the checkout HOME's .agents links to, as from ~/.agents), with `before` ({path under
    approvals/: text}) written first, or approvals/ a file when unreadable, and a phase test that runs `stub_body`.
    The exit code, the output and the approvals left, as {path: text}."""
    with tempfile.TemporaryDirectory() as root:
        kit = os.path.join(root, "kit")
        tests, approvals = os.path.join(kit, "tests"), os.path.join(kit, "approvals")
        os.makedirs(tests)
        os.makedirs(os.path.join(root, "home"))
        shutil.copy(RUN_SH, tests)
        with open(os.path.join(tests, STUB_FILES["phase"]), "w") as file:
            file.write(stub_source("phase", body=stub_body))
        for path, text in (before or {}).items():
            os.makedirs(os.path.dirname(os.path.join(approvals, path)), exist_ok=True)
            with open(os.path.join(approvals, path), "w") as file:
                file.write(text)
        if unreadable:
            open(approvals, "w").close()
        if installed:
            os.symlink(kit, os.path.join(root, "home", ".agents"))
        done = subprocess.run(["bash", os.path.join(tests, "run.sh"), "phase"], capture_output=True, text=True,
                              errors="replace", env=suite_env(HOME=os.path.join(root, "home"), STUB_DIR=root),
                              timeout=300)
        left = {os.path.relpath(os.path.join(top, name), approvals): open(os.path.join(top, name)).read()
                for top, _, names in os.walk(approvals) for name in names} if os.path.isdir(approvals) else {}
    return done.returncode, done.stdout + done.stderr, left


def approvals_report(out):
    """The approvals check's lines: the last block, without the run's verdict that follows it."""
    return [line for line in blocks(out)["the kit's approvals untouched"] if line not in ("", "ALL PASSED", "FAILURES ABOVE")]


KEPT_APPROVALS = {"phases/.lock": "", "phases/repo/mine-1234abcd.json": '{"spec": "off"}'}


def a_test_that_writes_the_kits_approvals_fails_the_run():
    code, out, _ = run_with_approvals('path = os.path.expanduser("~/.agents/approvals/phases/repo/repo-0badc0de.json")\n'
                                      'os.makedirs(os.path.dirname(path))\n'
                                      'open(path, "w").write("{}")')
    assert code == 1, out
    assert named_lines(out, "phase") == [], f"the phase test itself passed: {out}"
    report = approvals_report(out)
    assert report[0].startswith("FAIL "), out
    assert report[1:] == ["  created approvals/", "  created approvals/phases/", "  created approvals/phases/repo/",
                          "  created approvals/phases/repo/repo-0badc0de.json"], out


def a_test_that_changes_or_removes_a_kept_approval_fails_the_run():
    code, out, _ = run_with_approvals('open(os.path.expanduser("~/.agents/approvals/phases/.lock"), "w").write("held")\n'
                                      'os.remove(os.path.expanduser("~/.agents/approvals/phases/repo/mine-1234abcd.json"))',
                                      KEPT_APPROVALS)
    assert code == 1, out
    report = approvals_report(out)
    assert report[0].startswith("FAIL "), out
    assert report[1:] == ["  changed approvals/phases/.lock", "  removed approvals/phases/repo/mine-1234abcd.json"], out


def approvals_no_test_touches_pass_whether_or_not_some_were_kept():
    for before in ({}, KEPT_APPROVALS):
        code, out, left = run_with_approvals("", before)
        assert code == 0, (before, out)
        assert left == before, (before, left)
        report = approvals_report(out)
        assert len(report) == 1 and re.fullmatch(r"ok   no test wrote \S+/\.agents/approvals", report[0]), (before, out)


def approvals_it_cannot_read_before_the_run_fail_it():
    code, out, _ = run_with_approvals("", unreadable=True)
    assert code == 1, out
    report = approvals_report(out)
    assert report[0].startswith("FAIL couldn't read ") and report[0].endswith("/.agents/approvals before the run"), out
    assert "approvals is not a directory" in out, f"stderr names why: {out}"


def from_the_live_kit_approvals_are_checked_only_while_none_are_kept():
    writes = 'path = os.path.expanduser("~/.agents/approvals/phases/repo/repo-0badc0de.json")\n' \
             'os.makedirs(os.path.dirname(path), exist_ok=True)\nopen(path, "w").write("{}")'
    code, out, left = run_with_approvals(writes, KEPT_APPROVALS, installed=True)
    report = approvals_report(out)
    assert code == 0 and len(report) == 1 and report[0].startswith("skipped: ") and "a run from a worktree checks it" in report[0], out
    assert "phases/repo/repo-0badc0de.json" in left, "the stub did write, so the skip is what passed the run"
    code, out, _ = run_with_approvals(writes, installed=True)
    report = approvals_report(out)
    assert code == 1 and report[0].startswith("FAIL tests wrote the kit's approvals"), \
        f"with no approvals kept before the run, the live kit's run checks them too: {out}"


def every_test_file_with_a_worker_pool_is_in_a_pooled_section():
    source = open(RUN_SH).read()
    listed = re.search(r'^pooled_sections="([^"]*)"', source, re.M)
    pooled = set(listed.group(1).split()) if listed else set()
    functions = {name.replace("_", "-"): body for name, body in
                 re.findall(r"^section_(\w+)\(\)([^\n]*\n(?:[ \t}][^\n]*\n)*)", source, re.M)}
    expected = set()
    for name in sorted(os.listdir(TESTS_DIR)):
        if re.fullmatch(r"test_.*\.py", name) \
                and re.search(r"(?:Thread|Process)PoolExecutor\(", open(os.path.join(TESTS_DIR, name)).read()):
            running = {section for section, body in functions.items() if f"python3 {name}" in body}
            assert running, f"no section runs {name}, which starts a pool"
            expected |= running
    assert pooled == expected, f"run.sh counts {sorted(pooled)} as pools, the test files that start one are in {sorted(expected)}"


def ci_runs_every_section_in_one_job():
    jobs = [line.split() for line in re.findall(r"^ +sections: (.+)$", open(WORKFLOW).read(), re.M)]
    skipped = [job[1:] for job in jobs if job[0] == "--skip"]
    named = [name for job in jobs if job[0] != "--skip" for name in job]
    assert len(skipped) == 1, f"one job runs what the others don't name; the jobs that skip: {skipped}"
    assert named and len(named) == len(set(named)) and set(named) <= set(TITLES), f"an unknown section, or one named twice: {named}"
    assert sorted(skipped[0]) == sorted(named), f"the job that skips leaves out {sorted(skipped[0])}, the others run {sorted(named)}"


for test in kit_home.selected((the_helper_keeps_only_the_named_tests, usage_errors_stop_before_any_section,
                               each_harness_runs_only_the_named_test, two_names_run_both, an_unknown_name_fails_the_run,
                               a_name_one_file_of_a_section_holds_is_enough,
                               without_only_every_test_runs_whatever_the_environment_holds,
                               a_child_runs_its_named_test_whatever_the_selection,
                               only_survives_the_home_re_execution,
                               every_harness_with_named_tests_applies_the_selection,
                               a_section_that_dies_without_naming_a_failure_is_named,
                               sections_never_use_more_workers_than_the_cores,
                               a_pooled_section_counts_at_most_eight_workers,
                               an_unreadable_core_count_runs_one_section_at_a_time,
                               a_section_that_ended_early_keeps_its_result,
                               a_status_the_shell_no_longer_holds_does_not_change_the_result,
                               doctor_and_mods_run_first_each_alone,
                               an_interrupt_ends_the_running_sections_and_starts_no_other,
                               a_test_that_writes_the_kits_approvals_fails_the_run,
                               a_test_that_changes_or_removes_a_kept_approval_fails_the_run,
                               approvals_no_test_touches_pass_whether_or_not_some_were_kept, approvals_it_cannot_read_before_the_run_fail_it,
                               from_the_live_kit_approvals_are_checked_only_while_none_are_kept,
                               every_test_file_with_a_worker_pool_is_in_a_pooled_section,
                               ci_runs_every_section_in_one_job)):
    try:
        test()
        RESULTS.append((test.__name__, None))
    except Exception as error:  # noqa: BLE001 - report every failure, keep running the rest
        RESULTS.append((test.__name__, f"{type(error).__name__}: {str(error)[:3000]}"))

for name, error in RESULTS:
    print(f"{'FAIL' if error else 'ok  '} {name}")
    if error:
        print(f"     {error}")
sys.exit(1 if any(error for _, error in RESULTS) else 0)
