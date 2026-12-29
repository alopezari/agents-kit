#!/usr/bin/env python3
"""bin/evidence: the log, the video and the index a check leaves, and the exit code it keeps."""
import kit_home  # first: sets HOME
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import time

EVIDENCE = os.path.join(kit_home.CHECKOUT, "bin", "evidence")
FAKE_VHS = """#!/bin/sh
for tape; do :; done
cp "$tape" "$(dirname "$0")/../seen.tape"
cat "$(dirname "$tape")/lines" > "$(dirname "$0")/../seen.lines"
echo "publish=$VHS_PUBLISH" >> "$(dirname "$0")/../seen.tape"
[ -z "$VHS_FAILS" ] || { echo "could not open ttyd" >&2; exit 1; }
sed -n 's/^Output "\\(.*\\)"$/\\1/p' "$tape" | while read -r video; do echo webm > "$video"; done
"""


def evidence(base, *args, **env):
    return subprocess.run([EVIDENCE, *args], cwd=base, capture_output=True, text=True, timeout=120, stdin=subprocess.PIPE,
                          env={**os.environ, "EVIDENCE_DIR": os.path.join(base, "ev"), **env})


def read(base, *names):
    with open(os.path.join(base, "ev", *names), encoding="utf-8") as fh:
        return fh.read()


def with_vhs(base, there=True):
    """A PATH whose only vhs is the fake one, or that has none."""
    folder = os.path.join(base, "bin")
    os.makedirs(folder, exist_ok=True)
    if there:
        with open(os.path.join(folder, "vhs"), "w") as fh:
            fh.write(FAKE_VHS)
        os.chmod(os.path.join(folder, "vhs"), 0o755)
    os.symlink(shutil.which("python3"), os.path.join(folder, "python3"))
    return folder + ":/usr/bin:/bin"


def a_check_leaves_its_log_and_a_line_in_the_index_and_keeps_its_exit_code(base):
    done = evidence(base, "Adds two numbers", "sh", "-c", "echo out; echo err >&2")
    assert (done.returncode, done.stdout) == (0, "out\nerr\n") and "adds-two-numbers.txt" in done.stderr, done
    log = read(base, "adds-two-numbers.txt")
    assert "# Adds two numbers\n# $ sh -c 'echo out; echo err >&2'\n" in log and "out\nerr\n" in log and "# exit 0 after" in log, log
    assert evidence(base, "Refuses a | b", "sh", "-c", "exit 7").returncode == 7
    assert evidence(base, "Dies", "sh", "-c", "kill -TERM $$").returncode == 143
    missing = evidence(base, "Not there", "no-such-program")
    assert missing.returncode == 127 and "No such file" in read(base, "not-there.txt"), missing
    rows = read(base, "index.md").splitlines()[2:]
    assert rows == ["| Adds two numbers | passed | [txt](adds-two-numbers.txt) |", r"| Refuses a \| b | exit 7 | [txt](refuses-a-b-13277d.txt) |",
                    "| Dies | exit 143 | [txt](dies.txt) |", "| Not there | exit 127 | [txt](not-there.txt) |"], rows


def running_a_name_again_replaces_what_it_left(base):
    path = with_vhs(base)
    assert evidence(base, "--video", "Works", "sh", "-c", "echo first; exit 1", PATH=path).returncode == 1
    evidence(base, "Another", "true")
    assert "[webm](works.webm)" in read(base, "index.md")
    assert evidence(base, "Works", "echo", "second", PATH=path).returncode == 0
    log, index = read(base, "works.txt"), read(base, "index.md")
    assert "second" in log and "first" not in log, log
    assert index.count("| Works |") == 1 and "| Works | passed | [txt](works.txt) |" in index and "| Another |" in index, index
    assert not os.path.exists(os.path.join(base, "ev", "works.webm")), "the first run's video isn't the second's"


def names_that_differ_only_in_signs_keep_a_log_each(base):
    names = ("total > 1", "total < 1", "x" * 90 + "a", "x" * 90 + "b", "log in", "log-in", "log - in", "check", "check.")
    for name in names:
        evidence(base, name, "echo", "said " + name)
    logs = [read(base, name) for name in os.listdir(os.path.join(base, "ev")) if name.endswith(".txt")]
    assert len(logs) == len(names) == read(base, "index.md").count("| passed |"), logs


def a_file_added_to_a_check_joins_its_line_until_the_check_runs_again(base):
    with open(os.path.join(base, "shot.png"), "w") as fh:
        fh.write("shot")
    evidence(base, "Pays", "sh", "-c", "exit 3")
    evidence(base, "--add", "Pays", "shot.png")
    assert "| Pays | exit 3 | [txt](pays.txt) · [png](pays.png) |" in read(base, "index.md"), read(base, "index.md")
    evidence(base, "Pays", "true")
    assert "| Pays | passed | [txt](pays.txt) |" in read(base, "index.md"), read(base, "index.md")
    assert not os.path.exists(os.path.join(base, "ev", "pays.png")), "a picture of the failed run isn't evidence of this one"
    for _ in range(2):
        evidence(base, "Links to [the total](pays.txt)", "true")
    assert "# Pays" in read(base, "pays.txt"), "a link in the name isn't a file of the check"


def a_file_added_never_takes_the_place_of_one_the_check_has(base):
    evidence(base, "Pays", "echo", "the log")
    for name, text in (("a.txt", "notes"), ("a.png", "first"), ("b.png", "second"), ("b.png", "second")):
        with open(os.path.join(base, name), "w") as fh:
            fh.write(text)
        evidence(base, "--add", "Pays", name)
    assert "the log" in read(base, "pays.txt") and read(base, "pays--2.txt") == "notes"
    assert read(base, "pays.png") == "first" and read(base, "pays--2.png") == "second"
    assert "| Pays | passed | [txt](pays.txt) · [txt](pays--2.txt) · [png](pays.png) · [png](pays--2.png) |" in read(base, "index.md")
    evidence(base, "pays", "true")
    assert read(base, "index.md").count("ays |") == 1, "a name that differs only in case has the same files, so it is one check"
    assert sorted(os.listdir(os.path.join(base, "ev"))) == ["index.md", "pays.txt"]


def a_check_gets_no_input_and_never_waits_for_what_it_leaves_running(base):
    done = evidence(base, "Reads nothing", "sh", "-c", "read -r x && echo got-input || echo no-input")
    assert done.returncode == 0 and "no-input" in done.stdout, done
    started = time.monotonic()
    done = evidence(base, "Leaves a server", "sh", "-c", "sleep 30 & echo up")
    assert done.returncode == 0 and "up" in read(base, "leaves-a-server.txt") and time.monotonic() - started < 20, done


def files_made_elsewhere_are_kept(base):
    for name in ("one.PNG", "two.webm"):
        with open(os.path.join(base, name), "w") as fh:
            fh.write(name)
    done = evidence(base, "--add", "The empty state", "one.PNG", "two.webm")
    assert done.returncode == 0 and read(base, "the-empty-state.png") == "one.PNG" and read(base, "the-empty-state.webm") == "two.webm", done
    assert "| The empty state | added | [png](the-empty-state.png) · [webm](the-empty-state.webm) |" in read(base, "index.md")
    done = evidence(base, "--add", "Another", "one.PNG", "gone.png")
    assert done.returncode == 64 and "gone.png" in done.stderr and "Another" not in read(base, "index.md"), done


def a_call_it_cannot_understand_runs_nothing(base):
    for args in ([], ["Only a name"], ["", "touch", "ran"], ["--vidoe", "Name", "touch", "ran"], ["--video"], ["--add", "Name"],
                 ["***", "touch", "ran"]):
        done = evidence(base, *args)
        assert done.returncode == 64 and done.stderr.startswith("evidence: "), (args, done)
    assert not os.path.exists(os.path.join(base, "ran"))


def without_a_folder_named_it_uses_the_repository_and_branch(base):
    repo = os.path.join(base, "shop")
    subprocess.run(["git", "init", "-q", "-b", "fix/total", repo], check=True)
    done = subprocess.run([EVIDENCE, "--dir"], cwd=repo, capture_output=True, text=True)
    assert done.stdout.strip() == os.path.join(kit_home.HOME, ".agents", "evidence", "shop", "fix", "total"), done


def the_video_replays_the_log_and_is_never_uploaded(base):
    path = with_vhs(base)
    done = evidence(base, "--video", "Lists items", "sh", "-c", r"printf 'ok one\n\033[2Jbar\rdone\n\033[1;31mFAIL\033[0m two\n'; exit 3", PATH=path, VHS_PUBLISH="true")
    assert done.returncode == 3 and "| Lists items | exit 3 | [txt](lists-items.txt) · [webm](lists-items.webm) |" in read(base, "index.md"), done
    with open(os.path.join(base, "seen.lines")) as fh:
        lines = fh.read()
    assert "\033[32mok one" in lines and "\033[31mFAIL two" in lines and "\033[2J" not in lines, repr(lines)
    with open(os.path.join(base, "seen.tape")) as fh:
        assert "publish=false" in fh.read()


def a_check_with_no_video_still_counts_and_says_why(base):
    done = evidence(base, "--video", "Works", "echo", "hi", PATH=with_vhs(base), VHS_FAILS="1")
    assert done.returncode == 0 and "no video, vhs failed (exit 1): could not open ttyd" in done.stderr, done
    assert "| Works | passed | [txt](works.txt) |" in read(base, "index.md")
    shutil.rmtree(os.path.join(base, "bin"))
    done = evidence(base, "--video", "Works", "sh", "-c", "exit 4", PATH=with_vhs(base, there=False))
    assert done.returncode == 4 and "no video, vhs isn't installed" in done.stderr, done


def a_long_log_replays_its_failures_and_its_end(base):
    loader = importlib.machinery.SourceFileLoader("evidence_tool", EVIDENCE)
    tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("evidence_tool", loader))
    loader.exec_module(tool)
    log = [f"ok {n}" for n in range(500)] + ["FAIL late"] + [f"line {n}" for n in range(100)]
    shown = tool.replay_lines("\n".join(log))
    assert len(shown) <= tool.VIDEO_LINES and "FAIL late" in shown and shown[-20:] == log[-20:], shown
    assert any("lines left out" in line for line in shown), shown
    assert tool.replay_lines("a\nb\n\n") == ["a", "b"]


def real_vhs_makes_a_video(base):
    if not shutil.which("vhs"):
        print("     (vhs isn't installed: nothing recorded)")
        return
    done = evidence(base, "--video", "Counts", "sh", "-c", "echo ok 1; echo ok 2")
    video = os.path.join(base, "ev", "counts.webm")
    assert done.returncode == 0 and os.path.getsize(video) > 1000, done
    with open(video, "rb") as fh:
        assert fh.read(4) == b"\x1a\x45\xdf\xa3", "a WebM file"


kit_home.run([a_check_leaves_its_log_and_a_line_in_the_index_and_keeps_its_exit_code, running_a_name_again_replaces_what_it_left,
              names_that_differ_only_in_signs_keep_a_log_each, a_file_added_to_a_check_joins_its_line_until_the_check_runs_again,
              a_file_added_never_takes_the_place_of_one_the_check_has,
              a_check_gets_no_input_and_never_waits_for_what_it_leaves_running, files_made_elsewhere_are_kept,
              a_call_it_cannot_understand_runs_nothing, without_a_folder_named_it_uses_the_repository_and_branch,
              the_video_replays_the_log_and_is_never_uploaded, a_check_with_no_video_still_counts_and_says_why,
              a_long_log_replays_its_failures_and_its_end, real_vhs_makes_a_video], "evidence")
