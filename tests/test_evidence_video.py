#!/usr/bin/env python3
"""bin/evidence-video: a check run through bin/evidence inside a VHS-recorded terminal. Most tests put a stub `vhs` on
PATH that runs the script the tape types and writes what it printed as the "video"; the ones that need the real vhs
skip without it (CI doesn't install it).
Run: python3 ~/.agents/tests/test_evidence_video.py   (exit 1 on any failure)
"""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
RECORDER = os.path.join(KIT, "bin", "evidence-video")
EVIDENCE = os.path.join(KIT, "bin", "evidence")
RESULTS = []
# Runs the script the tape types, as vhs's terminal would, and writes its screen text as the video. On a Wait it can't
# match before its timeout, it fails and leaves the check running, as the real vhs did with a check that ignores SIGHUP.
STUB_VHS = r'''#!/usr/bin/env python3
import os, re, shutil, subprocess, sys, threading, time
tape_path = [a for a in sys.argv[1:] if not a.startswith("-")][0]
tape = open(tape_path).read()
if os.environ.get("STUB_VHS_TAPE"):
    shutil.copy(tape_path, os.environ["STUB_VHS_TAPE"])
if os.environ.get("STUB_VHS_MODE") == "fail":
    print("failed to execute command: stub vhs broke", file=sys.stderr)
    sys.exit(1)
output = re.search(r'^Output "(.*)"$', tape, re.M).group(1)
typed = re.findall(r"^Type (.*)$", tape, re.M)
assert len(typed) == 1, typed
if os.environ.get("STUB_VHS_MODE") == "no-ready":
    print("failed to execute command: timeout waiting for the terminal to be ready", file=sys.stderr)
    sys.exit(1)
if os.environ.get("STUB_VHS_MODE") == "no-run":
    open(output, "w").write("a terminal that ran nothing")
    sys.exit(0)
if os.environ.get("VHS_PUBLISH") != "false":
    print("stub vhs: VHS_PUBLISH must be false, or the real vhs uploads the recording", file=sys.stderr)
    sys.exit(2)
check = subprocess.Popen(["bash", "-c", typed[0].strip("'\"")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, start_new_session=True)
screen = []
threading.Thread(target=lambda: [screen.append(c.decode(errors="replace")) for c in iter(lambda: check.stdout.read1(4096), b"")],
                 daemon=True).start()
# The tape's commands in order: each Wait polls the screen, and an Enter after the first Wait is the terminal's keystroke
# (the one before it runs the typed script, which the stub ran already). Sleeps don't wait: the tests read them from the tape.
waited = False
for command in tape.splitlines():
    wait = re.match(r"Wait\+Screen@(\d+)s /(.*)/$", command)
    if wait:
        waited = True
        deadline = time.time() + int(wait.group(1))
        while not re.search(wait.group(2), "".join(screen)):
            if time.time() > deadline:
                print(f"failed to execute command: timeout waiting for /{wait.group(2)}/", file=sys.stderr)
                sys.exit(1)
            time.sleep(0.05)
    elif command == "Enter" and waited:
        check.stdin.write(b"\n")
        check.stdin.flush()
try:
    check.wait(timeout=10)  # the script prints its last lines once the tape's last keystroke reaches it
except subprocess.TimeoutExpired:
    pass
time.sleep(0.2)  # the reader thread's last chunk
if os.environ.get("STUB_VHS_MODE") == "late":
    print("failed to execute command: timeout waiting for the marker, just after the check ended", file=sys.stderr)
    sys.exit(1)
open(output, "w").write("".join(screen))
print("Host your GIF on vhs.charm.sh: vhs publish <file>.gif")
print("Host your GIF on vhs.charm.sh: vhs publish <file>.gif", file=sys.stderr)
'''


class Skip(Exception):
    pass


def stub_path(base):
    bin_dir = os.path.join(base, "stub-bin")
    os.makedirs(bin_dir, exist_ok=True)
    with open(os.path.join(bin_dir, "vhs"), "w") as fh:
        fh.write(STUB_VHS)
    os.chmod(os.path.join(bin_dir, "vhs"), 0o755)
    return bin_dir + os.pathsep + os.environ["PATH"]


# Every run names its check, case and expectation: the recorder refuses one without them.
EXPLAINED = ("--check", "the check", "--case", "+", "--expected", "what it asserts")
REPLAY = ("--replay", *EXPLAINED)


def record(base, check_id, *command, options=EXPLAINED, evidence=None, path=None, recorder=RECORDER, input=None, timeout=120, **env):
    """(the recorder's run, the evidence directory), run from base/work."""
    evidence = evidence or os.path.join(base, "evidence dir")
    work = os.path.join(base, "work")
    os.makedirs(evidence, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    run_env = {**os.environ, "EVIDENCE_DIR": evidence, "PATH": path or stub_path(base), **env}
    run_env = {name: value for name, value in run_env.items() if value is not None}  # None: left out of the environment
    done = subprocess.run([recorder, *options, check_id, *command], cwd=work, capture_output=True, text=True, env=run_env, input=input, timeout=timeout)
    return done, evidence


def read(path):
    with open(path) as fh:
        return fh.read()


def header_exit(log):
    return int(re.match(r"# in .*, exit (\d+)", read(log)).group(1))


def need_real_vhs():
    missing = [p for p in ("vhs", "ttyd", "ffprobe") if not shutil.which(p)]
    if missing:
        raise Skip(f"{', '.join(missing)} not installed (brew install vhs ffmpeg)")


def duration(video):
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                           capture_output=True, text=True, timeout=60)
    return float(probe.stdout.strip())


# A check that only SIGKILL stops, with the token in its own argv, so `ps` finds it.
STUBBORN = ("import signal, time; signal.signal(signal.SIGHUP, signal.SIG_IGN); signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            "print('started', flush=True); time.sleep({seconds})")


def leftovers(token):
    listed = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    return [line for line in listed.splitlines() if token in line and "ps -axo" not in line]


# AC1

def a_check_leaves_its_log_and_video_and_exits_with_its_code(base):
    for check_id, code in (("P1", 0), ("F1", 3)):
        done, evidence = record(base, check_id, "bash", "-c", f'echo "step: open the cart"; echo "in $PWD as $KIT_SEEN"; exit {code}',
                                KIT_SEEN="the caller")
        assert done.returncode == code, (check_id, done.returncode, done.stderr)
        log = read(os.path.join(evidence, f"{check_id}.txt"))
        work = os.path.join(base, "work")
        assert log.startswith(f"# in {work}, ") and header_exit(os.path.join(evidence, f"{check_id}.txt")) == code, log
        assert "$ bash -c 'echo \"step: open the cart\"" in log, log
        assert "step: open the cart\n" in log and f"in {work} as the caller\n" in log, log
        video = os.path.join(evidence, f"{check_id}.webm")
        assert os.path.getsize(video) > 0, "no video"
        screen = read(video)
        assert "step: open the cart" in screen and "bash -c" in screen, screen
    assert sorted(os.listdir(evidence)) == ["F1.txt", "F1.webm", "P1.txt", "P1.webm"], os.listdir(evidence)


def the_log_is_printed_and_the_output_is_not_lost(base):
    done, _ = record(base, "O1", "bash", "-c", "echo the line the runner reads")
    assert done.returncode == 0, done.stderr
    assert "the line the runner reads" in done.stdout, done.stdout


def an_empty_evidence_dir_is_refused(base):
    done, _ = record(base, "E1", "true", EVIDENCE_DIR="")
    assert done.returncode == 74 and "EVIDENCE_DIR" in done.stderr, (done.returncode, done.stderr)


def a_bad_id_is_refused_before_anything_is_removed(base):
    evidence = os.path.join(base, "evidence dir")
    os.makedirs(evidence)
    outside = os.path.join(base, "x.txt")
    open(outside, "w").write("keep me")
    done, _ = record(base, "../x", "true", evidence=evidence)
    assert done.returncode == 64 and os.path.exists(outside), (done.returncode, done.stderr)
    assert subprocess.run([RECORDER, "only-an-id"], capture_output=True).returncode == 64


# AC7

def the_video_opens_on_a_header_and_highlights_steps_but_the_log_stays_plain(base):
    done, evidence = record(base, "H1", "bash", "-c", 'echo "precondition: an empty cart"; echo "step: apply coupon ONE"; echo "note: the cache is cold";'
                            ' echo "one discount line"',
                            options=("--check", "refresh keeps one discount", "--case", "+", "--expected", "one discount line"))
    assert done.returncode == 0, done.stderr
    screen = read(os.path.join(evidence, "H1.webm"))
    assert "\033[1;36mH1 · + case · refresh keeps one discount\033[0m" in screen, screen
    assert "\033[36mexpected: one discount line\033[0m" in screen, screen
    for line, style in (("precondition: an empty cart", "1;33"), ("step: apply coupon ONE", "1;33"), ("note: the cache is cold", "3;35")):
        assert f"\033[{style}m{line}\033[0m" in screen, (line, screen)
    log = read(os.path.join(evidence, "H1.txt"))
    assert "\033" not in log and "expected:" not in log and "H1 ·" not in log, log
    assert "note: the cache is cold\n" in log and "step: apply coupon ONE\n" in log, log


def an_option_without_its_value_is_a_usage_error(base):
    for args in (("--check",), ("--case", "+", "--expected"), ("--check", "--case", "+")):
        done, evidence = record(base, "U2", "true", options=args)
        assert done.returncode == 64 and "usage: evidence-video" in done.stderr, (args, done.returncode, done.stderr)
        assert os.listdir(evidence) == [], os.listdir(evidence)
    alone = subprocess.run([RECORDER, "--check"], capture_output=True, text=True, timeout=30)
    assert alone.returncode == 64 and "usage: evidence-video" in alone.stderr, (alone.returncode, alone.stderr)


# AC2

def any_argument_reaches_the_command_unchanged(base):
    tricky = 'a b "c" \'d\' `e` $HOME $(echo f) \\ \n end'
    tape = os.path.join(base, "tape.txt")
    done, evidence = record(base, "Q1", "python3", "-c", "import json, sys; print(json.dumps(sys.argv[1:]))", tricky,
                            STUB_VHS_TAPE=tape)
    assert done.returncode == 0, done.stderr
    printed = [line for line in read(os.path.join(evidence, "Q1.txt")).splitlines() if line.startswith("[")]
    assert printed and json.loads(printed[-1]) == [tricky], printed
    typed = re.findall(r"^Type (.*)$", read(tape), re.M)
    assert len(typed) == 1 and "import json" not in typed[0] and "evidence dir" not in read(tape), read(tape)


def an_early_exit_line_or_an_old_marker_does_not_end_the_recording(base):
    old = "evidence-video: exit 0, run 0123456789abcdef"  # the marker's format, with another run's nonce
    done, evidence = record(base, "M1", "bash", "-c", f'echo "exit 0"; echo "{old}"; sleep 1; echo "the late line"')
    assert done.returncode == 0, done.stderr
    assert "the late line" in read(os.path.join(evidence, "M1.webm")), "the recording stopped before the check ended"


# AC3

def without_vhs_the_check_runs_on_bin_evidence_alone(base):
    evidence = os.path.join(base, "evidence dir")
    os.makedirs(evidence)
    open(os.path.join(evidence, "N1.webm"), "w").write("an older run's video")
    done, _ = record(base, "N1", "bash", "-c", "echo ran; exit 3", evidence=evidence, path="/usr/bin:/bin")
    assert done.returncode == 3, (done.returncode, done.stderr)
    assert "evidence-video: no video: vhs is not installed" in done.stderr, done.stderr
    assert "ran" in done.stdout and header_exit(os.path.join(evidence, "N1.txt")) == 3
    assert not os.path.exists(os.path.join(evidence, "N1.webm")), "an older run's video is left beside this run's log"
    open(os.path.join(evidence, "N1.replay"), "w").write("an older replay's marker")
    done, _ = record(base, "N1", "bash", "-c", "echo ran; exit 3", evidence=evidence, path="/usr/bin:/bin", options=REPLAY)
    assert done.returncode == 3 and "vhs is not installed" in done.stderr, (done.returncode, done.stderr)
    assert sorted(os.listdir(evidence)) == ["N1.txt"], ("a replay without vhs left more than its log", os.listdir(evidence))


def old_files(evidence, check_id):
    os.makedirs(evidence, exist_ok=True)
    open(os.path.join(evidence, f"{check_id}.txt"), "w").write("# in /x, 2026-10-26 09:00:00 +0100, exit 0, commit none\n$ true\n\n")
    open(os.path.join(evidence, f"{check_id}.webm"), "w").write("an older run's video")


def a_failing_vhs_leaves_no_video_and_exits_74(base):
    evidence = os.path.join(base, "evidence dir")
    old_files(evidence, "V1")
    done, _ = record(base, "V1", "true", evidence=evidence, STUB_VHS_MODE="fail")
    assert done.returncode == 74, (done.returncode, done.stderr)
    assert "vhs failed" in done.stderr and "stub vhs broke" in done.stderr, done.stderr
    assert not os.path.exists(os.path.join(evidence, "V1.webm")) and not os.path.exists(os.path.join(evidence, "V1.txt"))


def no_log_written_leaves_no_video_and_exits_74(base):
    evidence = os.path.join(base, "evidence dir")
    old_files(evidence, "W1")
    done, _ = record(base, "W1", "true", evidence=evidence, STUB_VHS_MODE="no-run")
    assert done.returncode == 74, (done.returncode, done.stderr)
    assert "no log" in done.stderr, done.stderr
    assert os.listdir(evidence) == [], os.listdir(evidence)


# AC4

def the_cap_stops_the_check_and_leaves_nothing(base):
    token = f"cap-check-{os.getpid()}-{time.time_ns()}"
    started = time.time()
    done, evidence = record(base, "C1", "python3", "-c", STUBBORN.format(seconds=30), token, EVIDENCE_VIDEO_MAX="2")
    assert done.returncode == 124, (done.returncode, done.stderr)
    assert time.time() - started < 20, "the cap didn't stop it"
    for words in ("stopped at the cap", "may have partly run", "--replay"):
        assert words in done.stderr, (words, done.stderr)
    assert os.listdir(evidence) == [], os.listdir(evidence)
    time.sleep(0.5)
    assert leftovers(token) == [], leftovers(token)


def a_check_that_ends_as_the_cap_hits_is_still_capped(base):
    evidence = os.path.join(base, "evidence")
    done, _ = record(base, "C2", "true", evidence=evidence, STUB_VHS_MODE="late")
    assert done.returncode == 124 and "stopped at the cap" in done.stderr, (done.returncode, done.stderr)
    assert os.listdir(evidence) == [], os.listdir(evidence)


def a_vhs_that_times_out_before_the_check_starts_is_a_vhs_failure(base):
    evidence = os.path.join(base, "evidence")
    done, _ = record(base, "C3", "true", evidence=evidence, STUB_VHS_MODE="no-ready")
    assert done.returncode == 74 and "vhs failed" in done.stderr and "cap" not in done.stderr, (done.returncode, done.stderr)
    assert os.listdir(evidence) == [], os.listdir(evidence)


def bin_evidence_failing_after_its_log_is_not_a_pass(base):
    fake_bin = os.path.join(base, "fake-bin")
    os.makedirs(fake_bin)
    shutil.copy(RECORDER, fake_bin)
    with open(os.path.join(fake_bin, "evidence"), "w") as fh:
        fh.write('#!/bin/bash\nprintf "# in %s, 2026-11-06 08:00:00 +0000, exit 0\\n" "$PWD" > "$EVIDENCE_DIR/$1.txt"\n'
                 'echo "evidence: couldn\'t save it all" >&2\nexit 74\n')
    os.chmod(os.path.join(fake_bin, "evidence"), 0o755)
    done, _ = record(base, "E1", "true", recorder=os.path.join(fake_bin, "evidence-video"))
    assert done.returncode == 74 and "bin/evidence exited 74" in done.stderr, (done.returncode, done.stderr)


def sleeps(tape):
    """The seconds a tape's Sleep commands add up to."""
    return sum(float(n) / (1000 if unit == "ms" else 1) for n, unit in re.findall(r"^Sleep (\d+(?:\.\d+)?)(ms|s)$", read(tape), re.M))


# The replay of a long check's saved log

def a_replay_keeps_the_exit_code_and_says_it_is_a_replay(base):
    done, evidence = record(base, "L1", "bash", "-c", 'echo "step: run the suite"; echo "PASS one"; echo "FAIL two"; exit 3',
                            options=REPLAY)
    assert done.returncode == 3, (done.returncode, done.stderr)
    assert header_exit(os.path.join(evidence, "L1.txt")) == 3 and "FAIL two" in done.stdout, done.stdout
    screen = read(os.path.join(evidence, "L1.webm"))
    assert "\033[1;36mL1 \u00b7 + case \u00b7 the check\033[0m" in screen and "expected: what it asserts" in screen, screen
    assert "replay of the saved log L1.txt" in screen, screen
    for line, style in (("step: run the suite", "1;33"), ("PASS one", "32"), ("FAIL two", "31")):
        assert f"\033[{style}m{line}\033[0m" in screen, (line, screen)
    assert os.path.getsize(os.path.join(evidence, "L1.replay")) > 0, "no marker tells the page the video is a replay"
    assert sorted(os.listdir(evidence)) == ["L1.replay", "L1.txt", "L1.webm"], os.listdir(evidence)


def a_long_log_replays_its_failures_within_60_seconds(base):
    script = os.path.join(base, "long.py")
    with open(script, "w") as fh:
        fh.write("for n in range(1, 5001):\n"
                 "    print('FAIL the tenth line' if n == 10 else f'PASS check {n}' if n % 16 == 0 and n // 16 <= 300 else f'line {n}')\n")
    tape = os.path.join(base, "tape.txt")
    done, evidence = record(base, "L2", "python3", script, options=REPLAY, STUB_VHS_TAPE=tape)
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert len(read(os.path.join(evidence, "L2.txt")).splitlines()) > 5000, "the log keeps every line"
    assert sleeps(tape) <= 60, f"the replay plays for {sleeps(tape)}s"
    screen = read(os.path.join(evidence, "L2.webm"))
    assert "\033[31mFAIL the tenth line\033[0m" in screen, "the replay dropped the FAIL"
    shown = re.findall(r"\033\[32mPASS check \d+\033\[0m", screen)
    assert 0 < len(shown) <= 39 + 20, len(shown)
    assert re.search(r"\b261 more .*left out", screen), "no line says how many highlighted lines were left out"
    assert "line 5000" in screen and "line 4981" in screen, "the log's last 20 lines aren't shown"


def a_late_fail_displaces_an_earlier_pass_and_ends_the_replay(base):
    script = os.path.join(base, "late.py")
    with open(script, "w") as fh:  # the FAIL is past the first 40 highlighted lines and before the last 20
        fh.write("for n in range(1, 5001):\n"
                 "    print('FAIL the late one' if n == 4900 else f'PASS check {n}' if n % 16 == 0 and n // 16 <= 300 else f'line {n}')\n")
    tape = os.path.join(base, "tape.txt")
    done, evidence = record(base, "L6", "python3", script, options=REPLAY, STUB_VHS_TAPE=tape)
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert sleeps(tape) <= 60, f"the replay plays for {sleeps(tape)}s"
    screen = read(os.path.join(evidence, "L6.webm"))
    replayed, _, last_frame = screen.partition("the log's last 20 lines:")
    passes = re.findall(r"\033\[32mPASS check (\d+)\033\[0m", replayed)
    assert len(passes) == 39 and passes[-1] == "624", "the FAIL didn't take the place of the 40th PASS"
    assert replayed.index("PASS check 624") < replayed.index("\033[31mFAIL the late one"), "the replay doesn't keep the log's order"
    assert "the check exited 0" in last_frame and "1 FAIL line, the first:" in last_frame, last_frame
    assert last_frame.rindex("replay of the saved log L6.txt") > last_frame.rindex("line 5000"), "the last frame lost the header"


def a_replay_runs_past_the_live_cap(base):
    done, evidence = record(base, "L7", "bash", "-c", "sleep 2; echo finished; exit 5", options=REPLAY, EVIDENCE_VIDEO_MAX="1")
    assert done.returncode == 5 and "finished" in read(os.path.join(evidence, "L7.txt")), (done.returncode, done.stderr)
    assert sorted(os.listdir(evidence)) == ["L7.replay", "L7.txt", "L7.webm"], os.listdir(evidence)


def a_replay_shows_a_multiline_command_and_a_raw_log_as_plain_lines(base):
    tape = os.path.join(base, "tape.txt")
    done, evidence = record(base, "L8", "bash", "-c", "printf 'PASS \\033[2Jcleared\\rback\\n'\nprintf '%s\\n' 'x\\ny'\n"
                            "printf 'note: \\033creset \\033]8;;u\\033\\\\link\\033]8;;\\033\\\\ end\\n'",
                            options=REPLAY, STUB_VHS_TAPE=tape)
    assert done.returncode == 0, (done.returncode, done.stderr)
    screen = read(os.path.join(evidence, "L8.webm"))
    assert "\033[2J" not in screen and "\r" not in screen, "a log's control sequences reached the replay's screen"
    assert "PASS clearedback" in screen and "note: reset link end" in screen, screen
    assert "\033c" not in screen and "\033]" not in screen, "an escape other than CSI reached the replay's screen"
    step = re.search(r"step: (.*)", screen).group(1)
    assert r"printf '\''%s\n'\'' '\''x\ny'\''" in step, f"the command lost its backslashes or its one line: {step}"


def a_replay_reads_no_result_or_step_from_its_command_and_ends_on_a_short_frame(base):
    command = "".join(f"# comment {n}\n" for n in range(40)) + "cat >/dev/null <<'EOF'\nFAIL never printed\nstep: never taken\nEOF\necho 'PASS printed'"
    done, evidence = record(base, "L9", "bash", "-c", command, options=REPLAY)
    assert done.returncode == 0, (done.returncode, done.stderr)
    screen = read(os.path.join(evidence, "L9.webm"))
    assert "FAIL line" not in screen and "step: $ bash -c" in screen, "the command's own text was replayed as a result or a step"
    last_frame = screen[screen.rindex("L9 · + case"):]
    assert "the check exited 0" in last_frame and len(last_frame.splitlines()) <= 8, ("the last frame doesn't fit the screen", last_frame)


def a_stepless_log_replays_its_command_as_its_step(base):
    done, evidence = record(base, "L3", "bash", "-c", "echo hello", options=REPLAY)
    assert done.returncode == 0, done.stderr
    assert "\033[1;33mstep: $ bash -c 'echo hello'\033[0m" in read(os.path.join(evidence, "L3.webm")), read(os.path.join(evidence, "L3.webm"))


def a_live_run_removes_the_replay_marker(base):
    done, evidence = record(base, "L4", "true", options=REPLAY)
    assert done.returncode == 0 and os.path.exists(os.path.join(evidence, "L4.replay")), done.stderr
    done, _ = record(base, "L4", "true")
    assert done.returncode == 0 and sorted(os.listdir(evidence)) == ["L4.txt", "L4.webm"], os.listdir(evidence)


def a_replay_whose_vhs_fails_keeps_the_log_and_exits_74(base):
    done, evidence = record(base, "L5", "bash", "-c", "echo ran; exit 2", options=REPLAY, STUB_VHS_MODE="fail")
    assert done.returncode == 74 and "vhs failed" in done.stderr, (done.returncode, done.stderr)
    assert header_exit(os.path.join(evidence, "L5.txt")) == 2 and sorted(os.listdir(evidence)) == ["L5.txt"], os.listdir(evidence)


def a_run_without_its_explanation_is_refused(base):
    explained = dict(zip(EXPLAINED[::2], EXPLAINED[1::2]))
    for mode in ((), ("--replay",)):
        for name in explained:
            for value in (None, "", "   "):
                given = [part for option, text in explained.items() if option != name or value is not None
                         for part in (option, text if option != name else value)]
                done, evidence = record(base, "U3", "true", options=(*mode, *given))
                assert done.returncode == 64 and "usage: evidence-video" in done.stderr, (mode, name, value, done.returncode, done.stderr)
                assert os.listdir(evidence) == [], os.listdir(evidence)


def real_vhs_replays_a_long_log_within_60_seconds(base):
    need_real_vhs()
    done, evidence = record(base, "R4", "bash", "-c", 'for i in $(seq 1 3000); do echo "noise line $i"; done; echo "FAIL the last one"',
                            options=REPLAY, path=os.environ["PATH"], timeout=300)  # few highlighted lines: a 60 s render under the suite's load fails the hooks' orphan tests beside it
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert os.path.exists(os.path.join(evidence, "R4.replay"))
    assert 0 < duration(os.path.join(evidence, "R4.webm")) <= 60, duration(os.path.join(evidence, "R4.webm"))


def a_check_that_reads_its_input_gets_none_and_goes_on(base):
    for path in (None, "/usr/bin:/bin"):
        done, evidence = record(base, "I1", "bash", "-c", 'read -r line; echo "read exit $?"', path=path, input="an answer\n",
                                EVIDENCE_VIDEO_MAX="10")
        assert done.returncode == 0, (path, done.returncode, done.stderr)
        assert "read exit 1" in read(os.path.join(evidence, "I1.txt")), (path, read(os.path.join(evidence, "I1.txt")))


def nothing_is_ever_uploaded(base):
    source = read(RECORDER)
    assert "publish" not in source and not re.search(r"\svhs\b[^\n]*\s-p\b", source), "the recorder names VHS's upload"
    assert "VHS_PUBLISH=false" in source, "a caller's VHS_PUBLISH=true would upload the check's terminal"
    tape = os.path.join(base, "tape.txt")
    done, _ = record(base, "U1", "true", STUB_VHS_TAPE=tape, VHS_PUBLISH="true")
    assert done.returncode == 0, done.stderr
    assert "publish" not in read(tape), read(tape)
    assert "vhs.charm.sh" not in done.stdout + done.stderr and "publish" not in done.stdout + done.stderr, (done.stdout, done.stderr)


# Real vhs

def real_vhs_records_the_check_until_it_ends(base):
    need_real_vhs()
    tricky = 'a b "c" \'d\' `e` $HOME'
    check = ("import json, sys, time; print('step: print the arguments'); print(json.dumps(sys.argv[2:]));"
             "print('exit 0', flush=True); time.sleep(float(sys.argv[1])); print('after the exit line')")
    lengths = {}
    for wait in ("0", "4"):
        done, evidence = record(base, f"R1-{wait}", "python3", "-c", check, wait, tricky, path=os.environ["PATH"])
        assert done.returncode == 0, (done.returncode, done.stderr)
        log = read(os.path.join(evidence, f"R1-{wait}.txt"))
        assert json.loads([line for line in log.splitlines() if line.startswith("[")][0]) == [tricky], log
        assert "step: print the arguments" in log and "after the exit line" in log, log
        video = os.path.join(evidence, f"R1-{wait}.webm")
        assert os.path.getsize(video) > 0
        lengths[wait] = duration(video)
    # vhs drops frames on a loaded machine, so a video runs shorter than the wall clock (3.5s for 5s on CI): compare
    # two recordings on the same machine, not one against a fixed length. A recorder that stopped at the `exit 0` line
    # would make both the same length.
    assert lengths["4"] - lengths["0"] > 2, f"the 4s after `exit 0` add {lengths['4'] - lengths['0']:.2f}s to the video: {lengths}"


def real_vhs_records_output_longer_than_its_screen(base):
    need_real_vhs()
    done, evidence = record(base, "R2", "bash", "-c", 'for i in $(seq 1 100); do echo "line $i, long enough to wrap across'
                            ' the recorded terminal at its width of eight hundred pixels"; done', path=os.environ["PATH"])
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert "line 100," in read(os.path.join(evidence, "R2.txt"))
    assert os.path.getsize(os.path.join(evidence, "R2.webm")) > 0


def real_vhs_runs_a_check_whose_header_is_taller_than_its_screen(base):
    need_real_vhs()
    check = "a check described at length, " * 60
    done, evidence = record(base, "R3", "echo", "ran", options=("--check", check, "--case", "+", "--expected", "exit 0"), path=os.environ["PATH"])
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert "ran" in read(os.path.join(evidence, "R3.txt"))


def a_last_line_longer_than_the_screen_still_fits_it(base):
    program = re.search(r"awk -v rows=\$\(\(rows - 3\)\) -v cols=\$cols %q %q\\n' '(.*?)' \"\$tmp/screen\"", read(RECORDER), re.S).group(1)
    screen = os.path.join(base, "screen")
    open(screen, "w").write("header\n" + "x" * 5000 + "\n")
    printed = subprocess.run(["awk", "-v", "rows=20", "-v", "cols=80", program, screen], capture_output=True, text=True).stdout
    assert 0 < len(printed.rstrip("\n")) <= 20 * 80, f"the reprint fills {len(printed) // 80} rows of 20"
    assert printed.rstrip("\n").endswith("x"), printed[-100:]


def the_reprint_keeps_only_the_last_lines_that_fit(base):
    program = re.search(r"awk -v rows=\$\(\(rows - 3\)\) -v cols=\$cols %q %q\\n' '(.*?)' \"\$tmp/screen\"", read(RECORDER), re.S).group(1)
    screen = os.path.join(base, "screen")
    open(screen, "w").write("".join(f"\033[1;33mline {i}\033[0m\n" for i in range(1, 101)))
    printed = subprocess.run(["awk", "-v", "rows=20", "-v", "cols=80", program, screen], capture_output=True, text=True).stdout
    assert printed.splitlines() == [f"\033[1;33mline {i}\033[0m" for i in range(81, 101)], printed


def real_vhs_cap_stops_the_check(base):
    need_real_vhs()
    token = f"real-cap-{os.getpid()}-{time.time_ns()}"
    started = time.time()
    # A check far longer than the cap, so the bound tells a stop from a wait even when vhs starts slowly.
    done, evidence = record(base, "R2", "python3", "-c", STUBBORN.format(seconds=60), token, path=os.environ["PATH"], EVIDENCE_VIDEO_MAX="3")
    assert done.returncode == 124, (done.returncode, done.stderr)
    assert time.time() - started < 40, f"took {time.time() - started:.1f}s"
    assert os.listdir(evidence) == [], os.listdir(evidence)
    time.sleep(1)
    assert leftovers(token) == [], leftovers(token)


# The hook lines of a check

# Logs as a hook does, prints the directory its line went to and that line, then stays for argv[3] seconds and exits argv[2].
LOGGING_CHECK = ("import os, sys, time; sys.path.insert(0, os.path.join(sys.argv[1], 'hooks')); import hooklog; "
                 "hooklog.log('guard_bash', 'deny', {'session_id': 's'}, 'a deny the check provoked'); "
                 "log_dir = os.environ.get('AGENTS_LOG_DIR', ''); print('LOG_DIR=' + log_dir, flush=True); "
                 "print(open(os.path.join(log_dir, 'hooks.jsonl')).read() if log_dir else 'no log directory', end='', flush=True); "
                 "time.sleep(float(sys.argv[3])); sys.exit(int(sys.argv[2]))")


def logging_check(base, check_id, status=0, recorder=EVIDENCE, options=(), **env):
    """(the run, the check's saved log, the log directory it printed, its HOME's real hook log), the check run with a HOME of its own."""
    home = os.path.join(base, "home")
    os.makedirs(home, exist_ok=True)
    done, evidence = record(base, check_id, "python3", "-c", LOGGING_CHECK, KIT, str(status), "0", options=options, recorder=recorder,
                            HOME=home, **env)
    saved = read(os.path.join(evidence, f"{check_id}.txt"))
    log_dir = re.search(r"^LOG_DIR=(.*)$", saved, re.M).group(1)
    return done, saved, log_dir, os.path.join(home, ".agents", "logs", "hooks.jsonl")


def assert_hook_line_stayed_in_the_runs_own_directory(what, saved, log_dir, real_log):
    assert not os.path.exists(real_log), f"{what}: the check's hook line reached the real log: {read(real_log)}"
    # The line as the log holds it: the saved command line has the same words, and starts with `$`.
    assert log_dir and re.search(r"^\{.*a deny the check provoked", saved, re.M), \
        f"{what}: the check had no log directory of its own to read its line from: {saved}"
    assert not os.path.exists(log_dir), f"{what}: the run's log directory {log_dir} is still there after it exited"


def a_hook_run_by_a_check_logs_in_a_directory_that_is_gone_after_it(base):
    own = []
    for name, status, value in (("passing, unset", 0, None), ("failing, unset", 3, None), ("passing, empty", 0, ""), ("failing, empty", 3, "")):
        case = os.path.join(base, name.replace(", ", "-"))
        done, saved, log_dir, real_log = logging_check(case, "H1", status, AGENTS_LOG_DIR=value)
        assert done.returncode == status, (name, done.returncode, done.stderr)
        assert_hook_line_stayed_in_the_runs_own_directory(f"bin/evidence, {name}", saved, log_dir, real_log)
        own.append(log_dir)
    assert len(set(own)) == len(own), f"two runs shared a log directory, so one's exit would remove the other's: {own}"


def a_hook_run_through_the_recorder_logs_in_a_directory_that_is_gone_after_it(base):
    for name, options, more in (("live", EXPLAINED, {}), ("replay", REPLAY, {}), ("without vhs", EXPLAINED, {"path": "/usr/bin:/bin"})):
        done, saved, log_dir, real_log = logging_check(os.path.join(base, name.replace(" ", "-")), "H2", 3, recorder=RECORDER,
                                                       options=options, AGENTS_LOG_DIR=None, **more)
        assert done.returncode == 3, (name, done.returncode, done.stderr)
        assert_hook_line_stayed_in_the_runs_own_directory(f"bin/evidence-video {name}", saved, log_dir, real_log)


def a_check_stopped_by_sigterm_leaves_no_log_directory(base):
    home = os.path.join(base, "home")
    evidence = os.path.join(base, "evidence")
    os.makedirs(home)
    os.makedirs(evidence)
    env = {**{k: v for k, v in os.environ.items() if k != "AGENTS_LOG_DIR"}, "HOME": home, "EVIDENCE_DIR": evidence}
    # The recorder's cap sends SIGTERM to the check's whole process group.
    run = subprocess.Popen([EVIDENCE, "H3", "python3", "-c", LOGGING_CHECK, KIT, "0", "60"], cwd=base, env=env, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        log_dir = run.stdout.readline().strip().removeprefix("LOG_DIR=")
        line = run.stdout.readline()
        assert "a deny the check provoked" in line, f"the check printed no hook line: {line!r}"
        assert log_dir and os.path.isdir(log_dir), f"the check had no log directory to read while it ran: {log_dir!r}"
        assert run.poll() is None, f"the check ended by itself (exit {run.returncode}) before the signal"
        os.killpg(run.pid, signal.SIGTERM)
        run.wait(timeout=20)
    finally:
        if run.poll() is None:
            os.killpg(run.pid, signal.SIGKILL)
            run.wait()
    assert run.returncode in (-signal.SIGTERM, 128 + signal.SIGTERM), f"bin/evidence didn't end on SIGTERM: exit {run.returncode}"
    assert not os.path.exists(log_dir), f"the log directory {log_dir} is still there after SIGTERM"
    assert not os.path.exists(os.path.join(home, ".agents", "logs", "hooks.jsonl")), "the hook line reached the real log"


def an_agents_log_dir_the_caller_set_is_kept(base):
    mine = os.path.join(base, "my logs")
    done, saved, log_dir, real_log = logging_check(base, "K1", 3, AGENTS_LOG_DIR=mine)
    assert done.returncode == 3 and log_dir == mine, (done.returncode, log_dir, done.stderr)
    assert os.path.isdir(mine), "bin/evidence removed the log directory its caller named"
    lines = read(os.path.join(mine, "hooks.jsonl")).splitlines()
    assert len(lines) == 1 and "a deny the check provoked" in lines[0], f"the caller's own log directory lost its line: {lines}"
    assert not os.path.exists(real_log), "the hook line also reached the real log"
    # A name is kept as given: the check reads "$AGENTS_LOG_DIR/hooks.jsonl" itself, where `~` is no home directory.
    done, saved, log_dir, real_log = logging_check(os.path.join(base, "tilde"), "K2", 3, AGENTS_LOG_DIR="~/my logs")
    assert done.returncode == 3 and log_dir == "~/my logs", (done.returncode, log_dir, saved)
    kept = os.path.join(base, "tilde", "work", "~", "my logs", "hooks.jsonl")
    assert os.path.isfile(kept) and not os.path.exists(os.path.join(base, "tilde", "home", "my logs")), \
        f"a log directory named with a `~` went to the home directory: {saved}"


def a_failing_check_is_saved_and_exits_as_before_the_log_directory(base):
    done, evidence = record(base, "S1", "bash", "-c", 'echo "step: one"; echo "bad" >&2; exit 3', options=(), recorder=EVIDENCE)
    assert done.returncode == 3, (done.returncode, done.stderr)
    assert done.stdout == "step: one\nbad\n", done.stdout
    saved = read(os.path.join(evidence, "S1.txt"))
    work = os.path.join(base, "work")
    assert re.fullmatch(rf"# in {re.escape(work)}, [\d-]+ [\d:]+ [+-]\d{{4}}, exit 3, commit none\n"
                        r"\$ bash -c 'echo \"step: one\"; echo \"bad\" >&2; exit 3'\n\nstep: one\nbad\n", saved), saved
    assert os.listdir(evidence) == ["S1.txt"], os.listdir(evidence)


def a_log_directory_that_cannot_be_made_exits_74_before_the_check_runs(base):
    stub = os.path.join(base, "stub-mktemp")
    os.makedirs(stub)
    # Only the directory fails: the output file's mktemp comes first and must still work, as when the disk is full later.
    with open(os.path.join(stub, "mktemp"), "w") as fh:
        fh.write('#!/bin/bash\nfor arg in "$@"; do [ "$arg" = -d ] && { echo "mktemp: no space" >&2; exit 1; }; done\nexec /usr/bin/mktemp "$@"\n')
    os.chmod(os.path.join(stub, "mktemp"), 0o755)
    marker = os.path.join(base, "ran")
    temp = os.path.join(base, "temp")
    os.makedirs(temp)
    done, evidence = record(base, "M1", "touch", marker, options=(), recorder=EVIDENCE, path=stub + os.pathsep + os.environ["PATH"],
                            AGENTS_LOG_DIR=None, TMPDIR=temp)
    assert done.returncode == 74, (done.returncode, done.stderr)
    assert "evidence" in done.stderr and "log directory" in done.stderr, done.stderr
    assert not os.path.exists(marker), "the check ran without a log directory"
    assert os.listdir(evidence) == [], os.listdir(evidence)
    assert os.listdir(temp) == [], f"the output file made before the directory was left behind: {os.listdir(temp)}"


def kit_validate_sends_its_own_checks_to_the_recorder(base):
    skill = read(os.path.join(KIT, "skills", "kit-validate", "SKILL.md"))
    step = skill[skill.index("\n## 4. "):skill.index("\n## 5. ")]
    for needle in ("Run every check through `~/.agents/bin/evidence-video", "`EVIDENCE_VIDEO_MAX`",
                   "`--replay` for the full suite, mutation runs and any check past the cap",
                   "`--check <text> --case <+|−> --expected <text>`", "`precondition:`, `step:` and `note:` lines, and `PASS` and `FAIL` ones", "the first three under Steps and the last two under Actual", "`sleep 1`"):
        assert needle in step, needle
    assert "a check that reads the hook log reads `$AGENTS_LOG_DIR/hooks.jsonl`" in step and "sets `AGENTS_LOG_DIR` to a place of its own" in step, \
        "the skill doesn't tell a check where its hook log is, or how to keep it"
    assert "stay on `bin/evidence`" not in skill, "the skill still keeps some checks off the recorder"
    suite = skill[skill.index("\n## 3. "):skill.index("\n## 4. ")]
    assert "--replay" in suite and "unit-suite-verify.md" not in suite, "step 3 still reuses the verify report, which has no video"
    report = skill[skill.index("\n## 5. "):skill.index("\n## 6. ")]
    assert "screenshots in addition, never instead" in report and "not below the table" in report, \
        "the skill doesn't say each row's video goes in its own Evidence cell"
    assert re.search(r"\[output\]\([^)]*/A1\.txt\) \[video\]\([^)]*/A1\.webm\)", skill), "the Evidence cell example links no log and video pair"
    assert "marking the long ones for `--replay`" in skill, "the skill doesn't tell the runner which checks to replay"
    runner = read(os.path.join(KIT, "mods", "kit", "hooks", "register.js"))
    runner = runner[runner.index("const RUNNER_PROMPT"):runner.index("].join", runner.index("const RUNNER_PROMPT"))]
    assert "Run every check through" in runner and "`~/.agents/bin/evidence <id>" not in runner, \
        "kit:validate-runner's prompt still runs some checks without a video"
    assert "`~/.agents/bin/evidence-video [--replay] --check <text> --case <+|−> --expected <text> <id> <command>`" in runner, \
        "kit:validate-runner's prompt doesn't name the recorder with its options"
    assert "EVIDENCE_VIDEO_MAX (90 by default) plus 90 seconds" in runner, "the runner isn't told the command timeout"
    assert "A replay has no cap" in runner, "the runner would cut a replay at the live cap"
    assert "plus 90 seconds" in step, "the skill doesn't give the command timeout"
    ship = read(os.path.join(KIT, "skills", "kit-ship", "SKILL.md"))
    assert re.search(r"marked as yours, through `~/\.agents/bin/evidence-video`[^\n]*`--replay`[^\n]*Results table", ship), \
        "kit-ship doesn't record the agent's after-merge steps"

def test(fn):
    with tempfile.TemporaryDirectory(prefix="agents-test-evidence-video-") as base:
        try:
            fn(os.path.realpath(base))
            RESULTS.append((fn.__name__, None, None))
        except Skip as skipped:
            RESULTS.append((fn.__name__, None, str(skipped)))
        except Exception:
            RESULTS.append((fn.__name__, traceback.format_exc(), None))


for t in kit_home.selected([a_check_leaves_its_log_and_video_and_exits_with_its_code, the_log_is_printed_and_the_output_is_not_lost,
                            an_empty_evidence_dir_is_refused, a_bad_id_is_refused_before_anything_is_removed,
                            any_argument_reaches_the_command_unchanged, an_early_exit_line_or_an_old_marker_does_not_end_the_recording,
                            without_vhs_the_check_runs_on_bin_evidence_alone, a_failing_vhs_leaves_no_video_and_exits_74,
                            no_log_written_leaves_no_video_and_exits_74, the_cap_stops_the_check_and_leaves_nothing,
                            a_check_that_ends_as_the_cap_hits_is_still_capped, bin_evidence_failing_after_its_log_is_not_a_pass,
                            a_vhs_that_times_out_before_the_check_starts_is_a_vhs_failure,
                            a_check_that_reads_its_input_gets_none_and_goes_on, real_vhs_records_output_longer_than_its_screen,
                            real_vhs_runs_a_check_whose_header_is_taller_than_its_screen, a_last_line_longer_than_the_screen_still_fits_it,
                            the_reprint_keeps_only_the_last_lines_that_fit,
                            nothing_is_ever_uploaded, real_vhs_records_the_check_until_it_ends, real_vhs_cap_stops_the_check,
                            kit_validate_sends_its_own_checks_to_the_recorder,
                            a_hook_run_by_a_check_logs_in_a_directory_that_is_gone_after_it,
                            a_hook_run_through_the_recorder_logs_in_a_directory_that_is_gone_after_it,
                            a_check_stopped_by_sigterm_leaves_no_log_directory, an_agents_log_dir_the_caller_set_is_kept,
                            a_failing_check_is_saved_and_exits_as_before_the_log_directory,
                            a_log_directory_that_cannot_be_made_exits_74_before_the_check_runs,
                            the_video_opens_on_a_header_and_highlights_steps_but_the_log_stays_plain,
                            an_option_without_its_value_is_a_usage_error,
                            a_replay_keeps_the_exit_code_and_says_it_is_a_replay, a_long_log_replays_its_failures_within_60_seconds,
                            a_stepless_log_replays_its_command_as_its_step, a_live_run_removes_the_replay_marker,
                            a_late_fail_displaces_an_earlier_pass_and_ends_the_replay, a_replay_runs_past_the_live_cap,
                            a_replay_reads_no_result_or_step_from_its_command_and_ends_on_a_short_frame,
                     a_replay_shows_a_multiline_command_and_a_raw_log_as_plain_lines,
                            a_replay_whose_vhs_fails_keeps_the_log_and_exits_74, a_run_without_its_explanation_is_refused,
                            real_vhs_replays_a_long_log_within_60_seconds]):
    test(t)

failed = [(n, e) for n, e, _ in RESULTS if e]
for name, err, skipped in RESULTS:
    if skipped:
        print(f"skip {name}: {skipped}")
        continue
    print(f"{'FAIL' if err else 'ok  '} {name}")
    if err:
        print("     " + err.strip().replace("\n", "\n     "))
print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
sys.exit(1 if failed else 0)
