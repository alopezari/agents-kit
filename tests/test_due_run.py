#!/usr/bin/env python3
"""monitors/due-run.py: a scheduled job runs when its latest calendar time in its launchd plist passed after its last
recorded start, and the check refuses to guess when the stamp or the schedule is one it can't read."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import datetime
import os
import plistlib
import pwd
import shutil
import subprocess
import tempfile
import time

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
DUE_RUN = os.path.join(KIT, "monitors", "due-run.py")
USER = pwd.getpwuid(os.getuid()).pw_name
# A zone with daylight saving, the same for this process (stamps, mtimes) and the check it runs.
os.environ["TZ"] = "Europe/Madrid"
time.tzset()
MONTHLY = {"Day": 1, "Hour": 10, "Minute": 0}
WEEKLY = {"Weekday": 1, "Hour": 9, "Minute": 30}  # 2026-11-30 and 2026-12-07 are Mondays
RESULTS = []


def at(text):
    """A local time, as the machine's clock would give it."""
    return datetime.datetime.fromisoformat(text).astimezone()


class Machine:
    """A HOME with one installed job's plist, and the check run against it at a fixed time."""

    def __init__(self, base, schedule, installed="2026-01-01T00:00", job="agents-sample"):
        self.home, self.job = base, job
        self.plist = os.path.join(base, "Library", "LaunchAgents", f"com.{USER}.{job}.plist")
        self.stamp = os.path.join(base, ".agents", "monitors", "state", f"{job}.started")
        os.makedirs(os.path.dirname(self.plist))
        self.install(schedule, installed)

    def install(self, schedule, installed):
        content = {"Label": f"com.{USER}.{self.job}", "ProgramArguments": ["/bin/true"]}
        if schedule is not None:
            content["StartCalendarInterval"] = schedule
        with open(self.plist, "wb") as fh:
            plistlib.dump(content, fh)
        moment = at(installed).timestamp()
        os.utime(self.plist, (moment, moment))

    def started(self, text):
        os.makedirs(os.path.dirname(self.stamp), exist_ok=True)
        with open(self.stamp, "w") as fh:
            fh.write(text + "\n")

    def check(self, now, *args):
        env = {**os.environ, "HOME": self.home, "AGENTS_DUE_RUN_NOW": now}
        return subprocess.run(["python3", DUE_RUN, self.job, *args], capture_output=True, text=True, env=env, timeout=30)


RUN, SKIP = 0, 1


def verdict(done):
    return {RUN: "run", SKIP: "skip"}.get(done.returncode, f"exit {done.returncode}: {done.stderr.strip()}")


def expect(done, wanted):
    got = verdict(done)
    assert got == wanted, f"{wanted} expected, got {got} ({done.stdout.strip()})"


def a_monthly_job_off_on_its_day_runs_the_next_day(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-11-01T10:00:05").isoformat())
    expect(machine.check("2026-12-02T09:00"), "run")


def a_weekly_job_skips_before_its_weekday_time_and_runs_after(base):
    machine = Machine(base, WEEKLY)
    machine.started(at("2026-11-30T09:30:02").isoformat())
    expect(machine.check("2026-12-07T09:29"), "skip")
    expect(machine.check("2026-12-07T09:31"), "run")


def weekday_0_and_7_are_both_sunday(base):
    for weekday in (0, 7):
        machine = Machine(os.path.join(base, str(weekday)), {"Weekday": weekday, "Hour": 8, "Minute": 0})
        machine.started(at("2026-11-29T08:00").isoformat())  # a Sunday
        expect(machine.check("2026-12-05T23:00"), "skip")  # Saturday
        expect(machine.check("2026-12-06T08:01"), "run")  # Sunday


def a_list_of_intervals_is_due_at_the_latest_of_them(base):
    machine = Machine(base, [MONTHLY, {"Day": 15, "Hour": 10, "Minute": 0}])
    machine.started(at("2026-12-01T10:00").isoformat())
    expect(machine.check("2026-12-14T12:00"), "skip")
    expect(machine.check("2026-12-15T10:00"), "run")


def a_start_after_the_due_time_skips(base):
    machine = Machine(base, WEEKLY)
    machine.started(at("2026-12-07T11:45").isoformat())  # a manual run on the day, after the time it was due
    expect(machine.check("2026-12-07T18:00"), "skip")
    expect(machine.check("2026-12-13T23:59"), "skip")
    expect(machine.check("2026-12-14T09:30"), "run")


def a_recorded_start_counts_for_its_period(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-11-01T10:00").isoformat())
    recorded = machine.check("2026-12-03T08:00", "--started")
    assert recorded.returncode == 0, recorded.stderr
    assert at(open(machine.stamp).read().strip()) == at("2026-12-03T08:00"), open(machine.stamp).read()
    expect(machine.check("2026-12-03T08:05"), "skip")


def without_a_stamp_the_install_time_is_the_baseline_and_a_later_install_does_not_move_it(base):
    machine = Machine(base, MONTHLY, installed="2026-12-03T14:00")  # after December's run was due
    expect(machine.check("2026-12-04T09:00"), "skip")
    assert at(open(machine.stamp).read().strip()) == at("2026-12-03T14:00"), open(machine.stamp).read()
    machine.install(MONTHLY, installed="2027-01-01T10:15")  # a reinstall after January's time, before the check
    expect(machine.check("2027-01-01T10:30"), "run")


def problem(done):
    assert done.returncode >= 2, (done.returncode, done.stdout, done.stderr)
    return done.stderr


def a_stamp_that_cant_be_read_is_an_error(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-11-01T10:00").isoformat())
    os.chmod(machine.stamp, 0)
    try:
        stderr = problem(machine.check("2026-12-02T09:00"))
    finally:
        os.chmod(machine.stamp, 0o600)
    assert "can't read" in stderr and machine.stamp in stderr, stderr


def a_stamp_that_doesnt_parse_is_an_error(base):
    for text in ("yesterday", "", "2026-11-01T10:00"):  # the last has no offset: which zone it meant is a guess
        machine = Machine(os.path.join(base, str(len(text))), MONTHLY)
        machine.started(text)
        stderr = problem(machine.check("2026-12-02T09:00"))
        assert "not a time" in stderr and machine.stamp in stderr, (text, stderr)


def a_stamp_in_the_future_is_an_error(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-12-20T10:00").isoformat())
    stderr = problem(machine.check("2026-12-02T09:00"))
    assert "in the future" in stderr, stderr


def a_calendar_key_it_doesnt_handle_is_an_error(base):
    machine = Machine(base, {"Month": 1, "Day": 1, "Hour": 10, "Minute": 0})
    machine.started(at("2026-11-01T10:00").isoformat())
    stderr = problem(machine.check("2026-12-02T09:00"))
    assert "Month" in stderr, stderr


def a_plist_without_a_calendar_is_an_error(base):
    machine = Machine(base, None)
    stderr = problem(machine.check("2026-12-02T09:00"))
    assert "StartCalendarInterval" in stderr, stderr
    assert not os.path.exists(machine.stamp), "a baseline written for a job the check can't judge"


def a_missing_plist_is_an_error(base):
    machine = Machine(base, MONTHLY)
    os.remove(machine.plist)
    stderr = problem(machine.check("2026-12-02T09:00"))
    assert machine.plist in stderr, stderr


for test in kit_home.selected((
        a_monthly_job_off_on_its_day_runs_the_next_day, a_weekly_job_skips_before_its_weekday_time_and_runs_after,
        weekday_0_and_7_are_both_sunday, a_list_of_intervals_is_due_at_the_latest_of_them,
        a_start_after_the_due_time_skips, a_recorded_start_counts_for_its_period,
        without_a_stamp_the_install_time_is_the_baseline_and_a_later_install_does_not_move_it,
        a_stamp_that_cant_be_read_is_an_error, a_stamp_that_doesnt_parse_is_an_error, a_stamp_in_the_future_is_an_error,
        a_calendar_key_it_doesnt_handle_is_an_error, a_plist_without_a_calendar_is_an_error, a_missing_plist_is_an_error)):
    base = tempfile.mkdtemp(prefix="agents-test-due-run-")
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
