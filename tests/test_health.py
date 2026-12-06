#!/usr/bin/env python3
"""monitors/health.sh: a failing suite is reported by the tests that failed, with their detail, and a quiet week
writes nothing to stderr."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import glob
import os
import plistlib
import pwd
import shutil
import subprocess
import tempfile
import time

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
HEALTH = os.path.join(KIT, "monitors", "health.sh")
RESULTS = []


def script(path, body):
    open(path, "w").write(f"#!/bin/sh\n{body}\n")
    os.chmod(path, 0o755)


def health_home(base, suite_output, suite_status, dangling_links=()):
    """A HOME of its own for health.sh, whose kit has no repo overlay, no log and a suite that prints suite_output and
    counts its runs in base/suite-runs, with each of dangling_links (relative to HOME) linked to a file the kit no
    longer has: the environment to run health.sh in."""
    home, fakes, tmp = os.path.join(base, "home"), os.path.join(base, "fakes"), os.path.join(base, "tmp")
    kit = os.path.join(home, ".agents")
    for folder in (os.path.join(kit, "tests"), os.path.join(kit, "hooks"), os.path.join(kit, "monitors"),
                   os.path.join(home, ".claude"), os.path.join(home, ".codex"), fakes, tmp):
        os.makedirs(folder)
    for name in ("health.sh", "due-run.py"):
        os.symlink(os.path.join(KIT, "monitors", name), os.path.join(kit, "monitors", name))
    open(os.path.join(base, "suite.txt"), "w").write(suite_output)
    script(os.path.join(kit, "tests", "run.sh"), f'echo run >> "{base}/suite-runs"\ncat "{base}/suite.txt"\nexit {suite_status}')
    open(os.path.join(kit, "hooks", "stop_checks.py"), "w").write("")  # leftover-overrides: none
    for program, body in (("osascript", "exit 0"), ("launchctl", "exit 0"), ("claude", "echo 2.1.0"), ("codex", "echo 0.50.0")):
        script(os.path.join(fakes, program), body)
    open(os.path.join(home, ".claude", "settings.json"), "w").write("{}\n")
    open(os.path.join(home, ".codex", "config.toml"), "w").write("[features]\nfast_mode = false\n")
    for link in dangling_links:
        os.symlink(os.path.join(kit, "AGENTS.md"), os.path.join(home, link))
    return {**os.environ, "HOME": home, "PATH": f"{fakes}:{os.environ['PATH']}", "TMPDIR": tmp}


def health(base, suite_output, suite_status, dangling_links=()):
    """health.sh --quiet in health_home: (exit status, report, stderr)."""
    env = health_home(base, suite_output, suite_status, dangling_links)
    done = subprocess.run(["bash", HEALTH, "--quiet"], capture_output=True, text=True, env=env, timeout=120)
    reports = glob.glob(os.path.join(env["HOME"], ".agents", "research", "health", "*.md"))
    assert len(reports) == 1, (reports, done.stdout, done.stderr)
    return done.returncode, open(reports[0]).read(), done.stderr


def section(report, title):
    """The lines under a report's `## <title>`, without the code fence."""
    body = report.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]
    return [line for line in body.splitlines() if line and line != "```"]


def the_failing_tests_are_named_not_the_summary_line(base):
    suite = ("\n== hooks\nok   passes\nFAIL first_failure\n     AssertionError: x\nok   also_passes\nFAIL second_failure\n"
             "\n== install on a new machine\nok   installs\nFAIL third failure, a check's description\n"
             "\n== real hook log untouched\nok   no test logged\n\nFAILURES ABOVE\n")
    status, report, stderr = health(base, suite, 1)
    assert status == 1, report
    assert section(report, "Needs attention") == [
        "- Regression suite failed: FAIL first_failure;FAIL second_failure;FAIL third failure, a check's description;"], report
    assert stderr == "", stderr


def warnings_dont_take_the_failing_tests_places(base):
    warnings = "".join(f"  warn stale link {n}\n" for n in range(1, 7))
    failures = "".join(f"FAIL failure_{n}\n" for n in range(1, 7))
    suite = (f"\n== install doctor\nFAIL install.sh --doctor exited 1:   warn  a stale link\n{warnings}"
             f"\n== hooks\n{failures}\nFAILURES ABOVE\n")
    status, report, stderr = health(base, suite, 1)
    assert status == 1, report
    assert section(report, "Needs attention") == [
        "- Regression suite failed: FAIL install.sh --doctor exited 1:   warn  a stale link;"
        + "".join(f"FAIL failure_{n};" for n in range(1, 5)) + "".join(f"  warn stale link {n};" for n in range(1, 6))], report
    assert stderr == "", stderr


def a_failing_block_keeps_its_traceback_and_detail(base):
    detail = "".join(f"detail {n}\n" for n in range(1, 61))
    suite = ("\n== hooks\nok   passes_one\nTraceback (most recent call last):\n  File \"test_hooks.py\", line 10, in <module>\n"
             "ValueError: broken fixture\nFAIL a_failing_test\nexpected 2 lines, got 3\nok   passes_two\n"
             f"\n== install on a new machine\nFAIL a_long_failure\n{detail}FAIL a_late_failure\nits detail\n"
             "\n== flow phase\nok   phase_one\n2/2 passed\n\nFAILURES ABOVE\n")
    status, report, stderr = health(base, suite, 1)
    assert status == 1, report
    kept = section(report, "Regression suite")
    assert kept == ["== hooks", "Traceback (most recent call last):", '  File "test_hooks.py", line 10, in <module>',
                    "ValueError: broken fixture", "FAIL a_failing_test", "expected 2 lines, got 3",
                    "== install on a new machine", "FAIL a_long_failure", *[f"detail {n}" for n in range(1, 40)],
                    "FAIL a_late_failure",
                    "== flow phase", "ok   phase_one", "2/2 passed", "FAILURES ABOVE"], kept
    assert stderr == "", stderr


def a_runner_that_names_no_failure_gives_its_status_and_last_lines(base):
    suite = "".join(f"setup line {n}\n" for n in range(1, 25)) + "run.sh: no temp directory\n"
    status, report, stderr = health(base, suite, 2)
    assert status == 1, report
    assert section(report, "Needs attention") == [
        "- Regression suite failed: exited 2 without naming a failing test; its last line: run.sh: no temp directory;"], report
    assert section(report, "Regression suite") == [*(f"setup line {n}" for n in range(6, 25)), "run.sh: no temp directory"], report
    assert stderr == "", stderr


def a_healthy_week_writes_nothing_to_stderr(base):
    suite = "\n== hooks\nok   passes\n3/3 passed\nsome chatter\n\n== real hook log untouched\nok   no test logged\n\nALL PASSED\n"
    status, report, stderr = health(base, suite, 0)
    assert status == 0, report
    assert section(report, "Needs attention") == ["Nothing."], report
    assert section(report, "Regression suite") == ["== hooks", "ok   passes", "3/3 passed", "== real hook log untouched",
                                                   "ok   no test logged", "ALL PASSED"], report
    assert stderr == "", stderr


def a_dangling_instructions_link_needs_attention(base):
    """A pull without an install leaves the harnesses linked to a file the kit moved: every session then runs without
    the global instructions, and says nothing."""
    suite = "\n== hooks\nok   passes\n\nALL PASSED\n"
    status, report, _ = health(base, suite, 0, dangling_links=(".claude/CLAUDE.md", ".codex/AGENTS.md"))
    kit = os.path.join(base, "home", ".agents")
    assert status == 1, report
    assert section(report, "Needs attention") == [
        f"- {base}/home/.claude/CLAUDE.md links to {kit}/AGENTS.md, which is missing: sessions load no global instructions; run ~/.agents/install.sh.",
        f"- {base}/home/.codex/AGENTS.md links to {kit}/AGENTS.md, which is missing: sessions load no global instructions; run ~/.agents/install.sh.",
    ], report


HEALTHY_SUITE = "\n== hooks\nok   passes\n\nALL PASSED\n"


def install_job(env, installed_days_ago):
    """The kit's agents-health plist rendered into the HOME as install.sh does, installed that many days ago:
    the command launchd runs."""
    home = env["HOME"]
    label = f"com.{pwd.getpwuid(os.getuid()).pw_name}.agents-health"
    rendered = open(os.path.join(KIT, "launchd", "agents-health.plist")).read() \
        .replace("__HOME__", home).replace("__LABEL__", label).replace("__NODEBIN__", "/usr/local/bin")
    plist = os.path.join(home, "Library", "LaunchAgents", f"{label}.plist")
    os.makedirs(os.path.dirname(plist))
    open(plist, "w").write(rendered)
    installed = time.time() - installed_days_ago * 86400
    os.utime(plist, (installed, installed))
    job = plistlib.loads(rendered.encode())
    assert job.get("RunAtLoad") is True, f"RunAtLoad is {job.get('RunAtLoad')!r}"
    return job["ProgramArguments"]


def run_health(env, command):
    """(exit status, stdout, stderr, the reports written, the suite's runs so far)."""
    done = subprocess.run(command, capture_output=True, text=True, env=env, timeout=120)
    reports = glob.glob(os.path.join(env["HOME"], ".agents", "research", "health", "*.md"))
    runs_file = os.path.join(os.path.dirname(env["HOME"]), "suite-runs")
    runs = len(open(runs_file).read().splitlines()) if os.path.exists(runs_file) else 0
    return done.returncode, done.stdout, done.stderr, reports, runs


def stamp_of(env):
    return os.path.join(env["HOME"], ".agents", "monitors", "state", "agents-health.started")


def a_scheduled_week_missed_while_off_runs_once_at_login(base):
    env = health_home(base, HEALTHY_SUITE, 0)
    command = install_job(env, installed_days_ago=30)
    assert command[2:] == ["--quiet", "--scheduled"], command
    status, stdout, stderr, reports, runs = run_health(env, command)
    assert (status, len(reports), runs) == (0, 1, 1), (status, stdout, stderr)
    assert "Healthy." not in stdout, stdout
    assert os.path.exists(stamp_of(env)), "no start recorded"
    os.remove(reports[0])
    status, stdout, stderr, reports, runs = run_health(env, command)
    assert (status, reports, runs) == (0, [], 1), (status, stdout, stderr, reports, runs)


def a_manual_run_counts_for_its_week(base):
    env = health_home(base, HEALTHY_SUITE, 0)
    command = install_job(env, installed_days_ago=30)
    status, stdout, stderr, reports, runs = run_health(env, ["bash", HEALTH])
    assert (status, len(reports), runs) == (0, 1, 1), (status, stdout, stderr)
    assert "Healthy." in stdout, stdout
    os.remove(reports[0])
    status, stdout, stderr, reports, runs = run_health(env, command)
    assert (status, reports, runs) == (0, [], 1), (status, stdout, stderr, reports, runs)


def quiet_holds_beside_scheduled_in_either_order(base):
    env = health_home(base, HEALTHY_SUITE, 0)
    install_job(env, installed_days_ago=30)
    status, stdout, stderr, reports, runs = run_health(env, ["bash", HEALTH, "--scheduled", "--quiet"])
    assert (status, len(reports), runs) == (0, 1, 1), (status, stdout, stderr)
    assert "Healthy." not in stdout, stdout


def a_check_that_cant_tell_stops_the_job(base):
    env = health_home(base, HEALTHY_SUITE, 0)
    command = install_job(env, installed_days_ago=30)
    os.makedirs(os.path.dirname(stamp_of(env)))
    open(stamp_of(env), "w").write("last monday\n")
    status, stdout, stderr, reports, runs = run_health(env, command)
    assert status >= 2 and (reports, runs) == ([], 0), (status, stdout, stderr, reports, runs)
    assert stamp_of(env) in stderr, stderr
    assert open(stamp_of(env)).read() == "last monday\n"


for test in kit_home.selected((the_failing_tests_are_named_not_the_summary_line, warnings_dont_take_the_failing_tests_places,
                               a_failing_block_keeps_its_traceback_and_detail,
                               a_runner_that_names_no_failure_gives_its_status_and_last_lines,
                               a_healthy_week_writes_nothing_to_stderr, a_dangling_instructions_link_needs_attention,
                               a_scheduled_week_missed_while_off_runs_once_at_login, a_manual_run_counts_for_its_week,
                               quiet_holds_beside_scheduled_in_either_order, a_check_that_cant_tell_stops_the_job)):
    base = tempfile.mkdtemp(prefix="agents-test-health-")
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
