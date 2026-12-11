#!/usr/bin/env python3
"""hooks/process_group.py: signalling and stopping a child's whole process group, the one way bin/ and hooks/ do it."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import os
import signal
import subprocess
import sys
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.expanduser("~/.agents"), "hooks"))
import process_group  # noqa: E402

RESULTS = []


def gone(pid, within=5):
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def signal_group_ignores_a_group_that_is_gone_or_only_an_unreaped_leader():
    for error in (ProcessLookupError, PermissionError):
        with mock.patch.object(os, "killpg", side_effect=error) as killpg:
            process_group.signal_group(1234, signal.SIGTERM)
        assert killpg.call_args == mock.call(1234, signal.SIGTERM), killpg.call_args
    reaped = subprocess.Popen(["true"], start_new_session=True)
    reaped.wait()
    process_group.signal_group(reaped.pid, signal.SIGKILL)
    zombie = subprocess.Popen(["true"], start_new_session=True)
    time.sleep(0.5)  # exited, not waited for: macOS answers EPERM for its group
    try:
        process_group.signal_group(zombie.pid, signal.SIGKILL)
    finally:
        zombie.wait()


def signal_group_raises_any_other_error():
    sleeper = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        try:
            process_group.signal_group(sleeper.pid, 9999)  # no such signal: EINVAL
        except OSError as error:
            assert not isinstance(error, (ProcessLookupError, PermissionError)), error
        else:
            raise AssertionError("an invalid signal is an error the caller must see")
    finally:
        os.killpg(sleeper.pid, signal.SIGKILL)
        sleeper.wait()


def stop_group_kills_what_ignores_sigterm_after_the_grace():
    # The leader and its child both ignore SIGTERM, and the child holds no pipe: only SIGKILL to the group ends it.
    ignoring = ("import signal, subprocess; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "child = subprocess.Popen(['sleep', '30'], stdout=subprocess.DEVNULL); print(child.pid, flush=True); child.wait()")
    leader = subprocess.Popen([sys.executable, "-c", ignoring], stdout=subprocess.PIPE, text=True, start_new_session=True)
    child = int(leader.stdout.readline())
    leader.stdout.close()
    started = time.monotonic()
    process_group.stop_group(leader, 0.5)
    took = time.monotonic() - started
    assert leader.returncode == -signal.SIGKILL, leader.returncode
    assert 0.5 <= took < 5, f"SIGKILL comes after the grace, not before or long after: {took:.1f} s"
    assert gone(child), "the leader's child is killed with it"


def stop_group_kills_what_the_leader_leaves_as_soon_as_it_exits():
    # Only the child ignores SIGTERM: the leader exits on it and leaves the child behind in the group.
    leaving = ("import signal, subprocess; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
               "child = subprocess.Popen(['sleep', '30'], stdout=subprocess.DEVNULL); "
               "signal.signal(signal.SIGTERM, signal.SIG_DFL); print(child.pid, flush=True); child.wait()")
    leader = subprocess.Popen([sys.executable, "-c", leaving], stdout=subprocess.PIPE, text=True, start_new_session=True)
    child = int(leader.stdout.readline())
    leader.stdout.close()
    started = time.monotonic()
    process_group.stop_group(leader, 10)
    took = time.monotonic() - started
    assert leader.returncode == -signal.SIGTERM, leader.returncode
    assert took < 5, f"a leader that exits on SIGTERM isn't waited the whole grace: {took:.1f} s"
    assert gone(child), "what the leader leaves in its group is killed, not left running"


for test in kit_home.selected((signal_group_ignores_a_group_that_is_gone_or_only_an_unreaped_leader,
                               signal_group_raises_any_other_error, stop_group_kills_what_ignores_sigterm_after_the_grace,
                               stop_group_kills_what_the_leader_leaves_as_soon_as_it_exits)):
    try:
        test()
        RESULTS.append((test.__name__, None))
    except Exception as error:  # noqa: BLE001 - report every failure, keep running the rest
        RESULTS.append((test.__name__, f"{type(error).__name__}: {error}"))

for name, error in RESULTS:
    print(f"{'FAIL' if error else 'ok  '} {name}")
    if error:
        print(f"     {error}")
sys.exit(1 if any(error for _, error in RESULTS) else 0)
