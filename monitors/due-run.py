#!/usr/bin/env python3
"""Records that a kit job starts, and for a scheduled run first whether it is due: the latest time its installed launchd
plist's StartCalendarInterval names has passed since the job's last recorded start. launchd runs a job missed during
sleep at wake, but not one missed while the Mac was off; the kit's jobs also start at login (RunAtLoad), and this check
keeps that from running them twice.
  ~/.agents/monitors/due-run.py <job>               records that the job starts now (a run by hand always runs)
  ~/.agents/monitors/due-run.py <job> --scheduled   records it only when the job is due
Exit 0: run it, its start recorded; 3: not due, skip it; anything else: can't tell (why, on stderr), don't run it.
A scheduled run that can't tell also posts a notification: it fails the same way every period until someone fixes it.
With no start recorded, the plist's install time is the baseline: runs missed before the job was installed are not caught up.
"""
import datetime
import fcntl
import os
import plistlib
import pwd
import re
import subprocess
import sys
import tempfile
from xml.parsers.expat import ExpatError

RUN, SKIP, CANT_TELL = 0, 3, 2  # not 1, which a crashing Python exits with: a crash must never read as a skip
KEY_RANGES = {"Minute": range(0, 60), "Hour": range(0, 24), "Day": range(1, 32), "Weekday": range(0, 8)}
LOOKBACK_DAYS = 62  # Day 31 recurs within 62 days, the longest gap the keys above allow


class CantTell(Exception):
    pass


def local(moment):
    return moment.astimezone()


def now():
    fixed = os.environ.get("AGENTS_DUE_RUN_NOW")  # a fixed clock, for tests
    return local(datetime.datetime.fromisoformat(fixed)) if fixed else local(datetime.datetime.now())


def calendar_intervals(plist):
    try:
        with open(plist, "rb") as fh:
            content = plistlib.load(fh)
    except (OSError, plistlib.InvalidFileException, ValueError, ExpatError) as error:
        raise CantTell(f"can't read the job's plist {plist}: {error}") from None
    intervals = content.get("StartCalendarInterval") if isinstance(content, dict) else None
    if intervals is None:
        raise CantTell(f"{plist} has no StartCalendarInterval")
    intervals = intervals if isinstance(intervals, list) else [intervals]
    for interval in intervals:
        if not isinstance(interval, dict):
            raise CantTell(f"{plist}: a StartCalendarInterval entry is not a dictionary")
        unhandled = sorted(set(interval) - set(KEY_RANGES))
        if unhandled:
            raise CantTell(f"{plist}: StartCalendarInterval key {', '.join(unhandled)} is not one this check handles")
        if "Day" in interval and "Weekday" in interval:
            raise CantTell(f"{plist}: StartCalendarInterval sets both Day and Weekday, which this check doesn't handle")
        for key, value in interval.items():
            if type(value) is not int or value not in KEY_RANGES[key]:
                raise CantTell(f"{plist}: StartCalendarInterval {key} {value!r} is out of range")
    return intervals


def latest_due(intervals, moment):
    """The latest local time at or before moment that one of the intervals names; a key left out matches any value."""
    wall = moment.replace(tzinfo=None)
    due = []
    for interval in intervals:
        hours = [interval["Hour"]] if "Hour" in interval else range(23, -1, -1)
        minutes = [interval["Minute"]] if "Minute" in interval else range(59, -1, -1)
        for back in range(LOOKBACK_DAYS + 1):
            day = wall.date() - datetime.timedelta(days=back)
            if interval.get("Day", day.day) != day.day or interval.get("Weekday", day.isoweekday()) % 7 != day.isoweekday() % 7:
                continue
            times = [datetime.datetime.combine(day, datetime.time(hour, minute)) for hour in hours for minute in minutes]
            past = [time for time in times if time <= wall]
            if past:
                due.append(local(max(past)))
                break
    if not due:
        raise CantTell(f"StartCalendarInterval names no time in the {LOOKBACK_DAYS} days before {moment.isoformat()}")
    return max(due)


def write_stamp(stamp, moment):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(stamp), prefix=os.path.basename(stamp) + ".")
    with os.fdopen(fd, "w") as fh:
        fh.write(moment.isoformat(timespec="seconds") + "\n")
    os.replace(tmp, stamp)


def read_stamp(stamp):
    """The recorded start, or None when there is none yet."""
    try:
        with open(stamp) as fh:
            text = fh.read().strip()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise CantTell(f"can't read {stamp}: {error.strerror}") from None
    except UnicodeDecodeError:
        raise CantTell(f"{stamp} holds bytes that aren't text, not a time with its UTC offset") from None
    try:
        start = datetime.datetime.fromisoformat(text)
    except ValueError:
        start = None
    if start is None or start.tzinfo is None:
        raise CantTell(f"{stamp} holds {text[:40]!r}, not a time with its UTC offset")
    return start


def main(argv):
    if len(argv) not in (2, 3) or not re.fullmatch(r"[\w.-]+", argv[1]) or argv[2:] not in ([], ["--scheduled"]):
        print("usage: due-run.py <job> [--scheduled]", file=sys.stderr)
        return CANT_TELL
    job, scheduled = argv[1], argv[2:] == ["--scheduled"]
    home = os.path.expanduser("~")
    plist = os.path.join(home, "Library", "LaunchAgents", f"com.{pwd.getpwuid(os.getuid()).pw_name}.{job}.plist")
    stamp = os.path.join(home, ".agents", "monitors", "state", f"{job}.started")
    try:
        os.makedirs(os.path.dirname(stamp), exist_ok=True)
        # One run at a time judges and records: a login's catch-up and a run by hand started together don't both work.
        with open(stamp + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            moment = now()  # after the wait: a time read before it could record a start older than the holder's
            if scheduled:
                due = latest_due(calendar_intervals(plist), moment)  # before any baseline: a plist it can't judge gets none
                start = read_stamp(stamp)
                if start is None:
                    start = min(local(datetime.datetime.fromtimestamp(os.stat(plist).st_mtime)), moment)
                    write_stamp(stamp, start)
                if start > moment:
                    raise CantTell(f"{stamp} records a start in the future, {start.isoformat()}; it is {moment.isoformat(timespec='seconds')}")
                if due <= start:
                    print(f"{job}: last started {start.isoformat()}, not before its latest due time {due.isoformat()}: skipped")
                    return SKIP
                print(f"{job}: due at {due.isoformat()}, last started {start.isoformat()}: running")
            write_stamp(stamp, moment)
    except (CantTell, OSError) as error:
        print(f"due-run {job}: {error}", file=sys.stderr)
        if scheduled:
            notification = f'display notification "{job} did not run: see its err log" with title "Agent kit"'
            subprocess.run(["osascript", "-e", notification], capture_output=True, timeout=10, check=False)
        return CANT_TELL
    return RUN


if __name__ == "__main__":
    sys.exit(main(sys.argv))
