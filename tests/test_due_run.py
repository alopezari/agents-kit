#!/usr/bin/env python3
"""monitors/due-run.py: a scheduled job runs when its latest calendar time in its launchd plist passed after its last
recorded start, and the check refuses to guess when the stamp or the schedule is one it can't read."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import datetime
import fcntl
import importlib.util
import os
import plistlib
import pwd
import shutil
import subprocess
import tempfile
import time
import types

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
        self.notified = os.path.join(base, "notified")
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

    def env(self, now):
        fakes = os.path.join(self.home, "fakes")  # a notification the check posts lands in a file, not on this Mac
        os.makedirs(fakes, exist_ok=True)
        with open(os.path.join(fakes, "osascript"), "w") as fh:
            fh.write(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{self.notified}"\n')
        os.chmod(os.path.join(fakes, "osascript"), 0o755)
        return {**os.environ, "HOME": self.home, "AGENTS_DUE_RUN_NOW": now, "PATH": f"{fakes}:{os.environ['PATH']}"}

    def check(self, now):
        """A scheduled run asking whether it is due."""
        return self.start(now, "--scheduled")

    def start(self, now, *args):
        return subprocess.run(["python3", DUE_RUN, self.job, *args], capture_output=True, text=True, env=self.env(now), timeout=30)

    def recorded(self):
        return at(open(self.stamp).read().strip())


RUN, SKIP = 0, 3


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


def a_run_by_hand_runs_and_counts_for_its_period(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-12-01T10:00:03").isoformat())  # this month's run already started
    recorded = machine.start("2026-12-03T08:00")
    assert recorded.returncode == RUN, recorded.stderr
    assert machine.recorded() == at("2026-12-03T08:00"), open(machine.stamp).read()
    expect(machine.check("2026-12-03T08:05"), "skip")


def a_due_run_records_its_start_so_the_next_check_skips(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-11-01T10:00:05").isoformat())
    expect(machine.check("2026-12-02T09:00"), "run")
    assert machine.recorded() == at("2026-12-02T09:00"), open(machine.stamp).read()
    expect(machine.check("2026-12-02T09:01"), "skip")


def a_start_across_a_daylight_saving_change_keeps_its_own_offset(base):
    machine = Machine(base, MONTHLY)
    machine.started("2026-10-01T10:00:05+02:00")  # summer time; the check runs after the clocks went back
    expect(machine.check("2026-10-26T09:00"), "skip")
    expect(machine.check("2026-11-01T10:00"), "run")


def a_scheduled_run_waits_for_one_that_is_recording_its_start(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-11-01T10:00:05").isoformat())
    with open(machine.stamp + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # a run by hand, between its judgment and its record
        waiting = subprocess.Popen(["python3", DUE_RUN, machine.job, "--scheduled"], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, env=machine.env("2026-12-02T09:00"))
        time.sleep(1)
        machine.started(at("2026-12-02T08:59").isoformat())
    out, err = waiting.communicate(timeout=30)
    assert waiting.returncode == SKIP, (waiting.returncode, out, err)


def without_a_stamp_the_install_time_is_the_baseline_and_a_later_install_does_not_move_it(base):
    machine = Machine(base, MONTHLY, installed="2026-12-03T14:00")  # after December's run was due
    expect(machine.check("2026-12-04T09:00"), "skip")
    assert at(open(machine.stamp).read().strip()) == at("2026-12-03T14:00"), open(machine.stamp).read()
    machine.install(MONTHLY, installed="2027-01-01T10:15")  # a reinstall after January's time, before the check
    expect(machine.check("2027-01-01T10:30"), "run")


def problem(done):
    assert done.returncode not in (RUN, SKIP), (done.returncode, done.stdout, done.stderr)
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


def the_clock_is_read_once_the_lock_is_held(base):
    machine = Machine(base, MONTHLY)
    loader = importlib.util.spec_from_file_location("due_run", DUE_RUN)
    due_run = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(due_run)
    locked = []

    def flock(fd, operation):  # the run that held the lock recorded its start while this one waited
        locked.append(operation)
        machine.started(at("2026-12-01T10:00:01").isoformat())

    due_run.fcntl = types.SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX)
    due_run.now = lambda: at("2026-12-01T10:00:02" if locked else "2026-12-01T09:59:59")
    home = os.environ["HOME"]
    os.environ["HOME"] = machine.home
    try:
        assert due_run.main(["due-run.py", machine.job]) == RUN
    finally:
        os.environ["HOME"] = home
    assert machine.recorded() == at("2026-12-01T10:00:02"), open(machine.stamp).read()


def a_stamp_that_isnt_text_is_an_error(base):
    machine = Machine(base, MONTHLY)
    os.makedirs(os.path.dirname(machine.stamp))
    with open(machine.stamp, "wb") as fh:
        fh.write(b"\xff2026")
    stderr = problem(machine.check("2026-12-02T09:00"))
    assert machine.stamp in stderr and "not a time" in stderr, stderr


def a_plist_installed_in_the_future_baselines_at_now(base):
    machine = Machine(base, MONTHLY, installed="2026-12-20T10:00")  # a clock that was ahead at install
    expect(machine.check("2026-12-02T09:00"), "skip")
    assert machine.recorded() == at("2026-12-02T09:00"), open(machine.stamp).read()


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


def a_malformed_plist_is_an_error(base):
    machine = Machine(base, MONTHLY)
    with open(machine.plist, "w") as fh:
        fh.write('<?xml version="1.0"?><plist><dict><key>Label</key>')
    stderr = problem(machine.check("2026-12-02T09:00"))
    assert machine.plist in stderr, stderr


def calendars_it_cant_judge_are_errors(base):
    for name, schedule, named in (("both", {"Day": 1, "Weekday": 1, "Hour": 10}, "both Day and Weekday"),
                                  ("empty", [], "names no time"), ("range", {"Hour": 24}, "out of range"),
                                  ("entry", ["10:00"], "not a dictionary")):
        machine = Machine(os.path.join(base, name), schedule)
        stderr = problem(machine.check("2026-12-02T09:00"))
        assert named in stderr, (name, stderr)
        assert not os.path.exists(machine.stamp), name


def a_stamp_that_cant_be_written_stops_the_run(base):
    machine = Machine(base, MONTHLY)
    machine.started(at("2026-11-01T10:00:05").isoformat())
    state = os.path.dirname(machine.stamp)
    os.chmod(state, 0o500)
    try:
        problem(machine.check("2026-12-02T09:00"))
        problem(machine.start("2026-12-02T09:00"))
    finally:
        os.chmod(state, 0o700)


def a_scheduled_run_that_cant_tell_notifies_and_one_by_hand_doesnt(base):
    machine = Machine(base, MONTHLY)
    machine.started("last month")
    problem(machine.check("2026-12-02T09:00"))
    notified = open(machine.notified).read()
    assert machine.job in notified and "did not run" in notified, notified
    state = os.path.dirname(machine.stamp)
    os.chmod(state, 0o500)
    try:
        problem(machine.start("2026-12-02T09:00"))  # a run by hand shows its error in the terminal
    finally:
        os.chmod(state, 0o700)
    assert open(machine.notified).read() == notified, open(machine.notified).read()


def a_missing_plist_is_an_error(base):
    machine = Machine(base, MONTHLY)
    os.remove(machine.plist)
    stderr = problem(machine.check("2026-12-02T09:00"))
    assert machine.plist in stderr, stderr


for test in kit_home.selected((
        a_monthly_job_off_on_its_day_runs_the_next_day, a_weekly_job_skips_before_its_weekday_time_and_runs_after,
        weekday_0_and_7_are_both_sunday, a_list_of_intervals_is_due_at_the_latest_of_them,
        a_start_after_the_due_time_skips, a_run_by_hand_runs_and_counts_for_its_period,
        a_due_run_records_its_start_so_the_next_check_skips, a_start_across_a_daylight_saving_change_keeps_its_own_offset,
        a_scheduled_run_waits_for_one_that_is_recording_its_start, the_clock_is_read_once_the_lock_is_held,
        a_stamp_that_isnt_text_is_an_error,
        a_plist_installed_in_the_future_baselines_at_now, a_malformed_plist_is_an_error, calendars_it_cant_judge_are_errors,
        a_stamp_that_cant_be_written_stops_the_run, a_scheduled_run_that_cant_tell_notifies_and_one_by_hand_doesnt,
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
