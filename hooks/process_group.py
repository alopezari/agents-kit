"""Signal or stop a child started with start_new_session=True, and every process in its group with it."""
import os
import signal
import subprocess


def signal_group(pid, sig):
    """Send sig to the process group pid leads. A group that's gone is left alone, as is one whose leader exited and
    wasn't waited for yet: macOS answers EPERM for it. Any other error raises."""
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def stop_group(process, grace):
    """SIGTERM the group and wait up to grace seconds, less once its leader exits; then SIGKILL what's left of the group,
    as a child the leader leaves behind may still hold its pipes."""
    signal_group(process.pid, signal.SIGTERM)
    try:
        process.wait(grace)
    except subprocess.TimeoutExpired:
        pass
    signal_group(process.pid, signal.SIGKILL)
    process.wait()
