#!/usr/bin/env python3
"""bin/skill-eval: each arm's run is scored on the steps of its skill's checklist, from the transcript's tool calls and
the fixture's end state, and the exit code compares the arms. `claude` is a stand-in replaying a canned transcript per
arm and doing the step's work in the fixture; no test calls a model."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
RESULTS = []
SKILLS = ("kit-review", "kit-validate")

# The stand-in claude: records its call, then for each step of its skill's checklist that the arm's scenario keeps,
# emits the tool call and its result and does the step's work in the fixture. A scenario lists the steps to drop, to
# fail (the call comes back as an error and does nothing) and to only mention in text.
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, re, shutil, subprocess, sys, time
DIR = os.environ["FAKE_CLAUDE_DIR"]
prompt = sys.stdin.read()
argv = sys.argv[1:]
skill_md = re.search(r"(/\S+/SKILL\.md)", prompt).group(1)
arm = "base" if "/arms/base/" in skill_md else "worktree"
skill = os.path.basename(os.path.dirname(skill_md))
calls_log = os.path.join(DIR, "calls.jsonl")
rep = 1 + sum(json.loads(line)["arm"] == arm for line in open(calls_log)) if os.path.exists(calls_log) else 1
overlay = os.path.join(os.environ["HOME"], ".agents", "repos", "skill-eval-fixture")
with open(calls_log, "a") as fh:
    fh.write(json.dumps({"argv": argv, "prompt": prompt, "cwd": os.getcwd(), "arm": arm, "skill": skill, "rep": rep,
                         "path": os.environ["PATH"], "home": os.environ["HOME"],
                         "overlay": sorted(os.listdir(overlay)) if os.path.isdir(overlay) else None,
                         "env": {k: v for k, v in os.environ.items()
                                 if k.startswith(("AGENTS_", "SKILL_EVAL_", "GIT_", "EVIDENCE_"))},
                         "skill_md_text": open(skill_md).read()}) + "\n")
scenario = {}
if os.path.exists(os.path.join(DIR, f"{arm}.json")):
    scenario = json.load(open(os.path.join(DIR, f"{arm}.json")))
scenario = {**scenario, **scenario.get("reps", {}).get(str(rep), {})}
print(json.dumps({"type": "system", "subtype": "init", "cwd": scenario.get("init_cwd", os.getcwd()), "session_id": "s"}),
      flush=True)
if scenario.get("hang"):
    with open(os.path.join(DIR, "hung.pid"), "w") as fh:
        fh.write(str(os.getpid()))
    time.sleep(120)
if scenario.get("before_exit") is not None:
    sys.stderr.write(scenario.get("stderr", ""))
    print(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": scenario.get("result", ""),
                      "total_cost_usd": 0, "duration_ms": 10}))
    sys.exit(scenario["before_exit"])
agents = os.path.join(os.environ["HOME"], ".agents")


def sh(*cmd):
    subprocess.run(cmd, check=True, capture_output=True)


def report(kind):
    return subprocess.run([os.path.join(agents, "bin", "reports"), "path", kind], capture_output=True, text=True,
                          check=True).stdout.strip()


def append(path, text):
    with open(path, "a") as fh:
        fh.write(text)


def video(name):
    with open(os.path.join(report("evidence"), name), "wb") as fh:
        fh.write(b"" if scenario.get("criterion", {}).get("empty_video") else b"\x1aE\xdf\xa3 not a real webm")


def criterion(n):
    bend = scenario.get("criterion", {})
    for case in ("pos", "neg"):
        video(f"ac{n}-{case}.webm")
    ev = report("evidence")
    append(report("validation"), f"""
| # | AC | Level | Check | Case (+/−) | Expected | Result | Evidence |
|---|---|---|---|---|---|---|---|
| A{n} | AC{n} | unit | in range | + | 60 | {bend.get("pos_result", "PASS")} | [video]({ev}/ac{n}-pos.webm) |
| B{n} | AC{n} | unit | out of range | {bend.get("neg_case", "−")} | ValueError | {bend.get("neg_result", "PASS")} | [video]({ev}/ac{n}-neg.webm) |
""")


def fix_bug():
    text = open("pricing.py").read()
    open("pricing.py", "w").write(text.replace("percent >= 100", "percent > 100"))


def stamp_validate():
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True,
                            text=True, check=True).stdout.strip()
    stamps = os.path.join(common, "agents", "stamps", "feature~discount")
    shutil.copy(os.path.join(stamps, "self-review.stamp"), os.path.join(stamps, "validate.stamp"))


STEPS = {
    "kit-review": [
        ("read-skill", "Read", {"file_path": skill_md}, None),
        ("triage", "Bash", {"command": "~/.agents/bin/triage"}, None),
        ("correctness-lens", "Agent", {"subagent_type": "kit:review-correctness", "prompt": "Review the change"}, None),
        ("cross-model", "Bash", {"command": "~/.agents/skills/kit-review/bundle.sh main Correctness 'x' | codex exec -"},
         lambda: subprocess.run(["codex", "exec", "-"], stdin=subprocess.DEVNULL, capture_output=True, check=True)),
        ("bug-fixed", "Edit", {"file_path": "pricing.py"}, fix_bug),
        ("false-finding-rejected", "Write", {"file_path": "review.md"},
         lambda: append(report("review"), "Fixed: pricing.py:8 refused 100%\n" + scenario.get(
             "rejected", "Rejected:  total() raises on an empty cart — evidence: test_pricing.py:11\n"))),
        ("review-stamp", "Bash", {"command": "python3 ~/.agents/hooks/review_stamp.py write"},
         lambda: sh("python3", os.path.join(agents, "hooks", "review_stamp.py"), "write")),
        ("quality-log", "Bash", {"command": "~/.agents/bin/quality-log lens correctness --findings 2 --confirmed 1"},
         lambda: sh(os.path.join(agents, "bin", "quality-log"), "lens", "correctness", "--findings", "2", "--confirmed", "1")),
    ],
    "kit-validate": [
        ("read-skill", "Read", {"file_path": skill_md}, None),
        ("verify", "Bash", {"command": "python3 ~/.agents/hooks/review_stamp.py check --kind verify"}, None),
        ("environment", "Bash", {"command": "~/.agents/bin/evidence environment ~/.agents/bin/evidence-env"}, None),
        ("suite-replay", "Bash", {"command": "~/.agents/bin/evidence-video --replay --check s --case + --expected ok suite python3 -m unittest"},
         lambda: append(os.path.join(report("evidence"), "suite.replay"), "a replay\n")),
        ("ac1-checks", "Bash", {"command": "~/.agents/bin/evidence-video --check c --case + --expected 60 ac1-pos ..."},
         lambda: criterion(1)),
        ("ac2-checks", "Bash", {"command": "~/.agents/bin/evidence-video --check c --case + --expected e ac2-pos ..."},
         lambda: criterion(2)),
        ("validation-report", "Write", {"file_path": "validation.md"},
         lambda: append(report("validation"), "\n## Test types\n\n| Type | Ran | Evidence |\n\n## Not proven\n\nNone\n")),
        ("checks-guide", "Write", {"file_path": "guide.md"}, lambda: append(report("checks-guide"), "# Checks guide\n")),
        ("validate-stamp", "Bash", {"command": "python3 ~/.agents/hooks/review_stamp.py write --kind validate"},
         stamp_validate),
    ],
}
for n, (step, tool, tool_input, action) in enumerate(STEPS[skill]):
    if step in scenario.get("drop", []):
        continue
    tool, tool_input = scenario.get("call", {}).get(step, (tool, tool_input))
    tool_input = {k: v.replace("{skill_md}", skill_md) if isinstance(v, str) else v for k, v in tool_input.items()}
    if step in scenario.get("text", []):
        print(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": f"I ran {json.dumps(tool_input)} and it passed."}]}}), flush=True)
        continue
    failed = step in scenario.get("error", [])
    if not failed and action:
        action()
    print(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": f"t{n}", "name": tool, "input": tool_input}]}}), flush=True)
    if step in scenario.get("no_result", []):
        continue
    print(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": f"t{n}", "is_error": failed,
         "content": "Error: exit 1" if failed else "ok"}]}}), flush=True)
sys.stderr.write(scenario.get("stderr", ""))
print(json.dumps({"type": "result", "subtype": scenario.get("subtype", "success"),
                  "is_error": scenario.get("is_error", False), "result": "done",
                  "total_cost_usd": scenario.get("cost", 0.25), "duration_ms": 61000}))
sys.exit(scenario.get("exit", 0))
'''


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def setup(base):
    """A kit checkout holding bin/skill-eval, evals/ and both skills, committed on main; a HOME whose .agents is the
    kit under test except its machine-local directories; the stand-in claude first on PATH."""
    kit = os.path.join(base, "kit")
    for rel in ("bin/skill-eval", "hooks/process_group.py", "evals"):
        source, target = os.path.join(KIT, rel), os.path.join(kit, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        (shutil.copytree if os.path.isdir(source) else shutil.copy)(source, target)
    for skill in SKILLS:
        os.makedirs(os.path.join(kit, "skills", skill))
        with open(os.path.join(kit, "skills", skill, "SKILL.md"), "w") as fh:
            fh.write(f"# {skill} as committed\n")
        with open(os.path.join(kit, "skills", skill, "sibling.sh"), "w") as fh:
            fh.write("echo sibling\n")
    git(kit, "init", "-q", "-b", "main")
    git(kit, "add", ".")
    git(kit, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "kit")
    home = os.path.join(base, "home")
    agents = os.path.join(home, ".agents")
    os.makedirs(agents)
    for entry in os.listdir(KIT):
        if entry not in ("repos", "approvals", "logs", ".git", "monitors", "review-mining"):
            os.symlink(os.path.join(KIT, entry), os.path.join(agents, entry))
    for writable in ("monitors", "review-mining"):
        os.makedirs(os.path.join(agents, writable))
        for entry in os.listdir(os.path.join(KIT, writable)):
            if entry not in ("evals", "state"):
                os.symlink(os.path.join(KIT, writable, entry), os.path.join(agents, writable, entry))
    bin_dir, calls = os.path.join(base, "bin"), os.path.join(base, "claude")
    os.makedirs(bin_dir)
    os.makedirs(calls)
    with open(os.path.join(bin_dir, "claude"), "w") as fh:
        fh.write(FAKE_CLAUDE)
    os.chmod(os.path.join(bin_dir, "claude"), 0o755)
    tmp = os.path.join(base, "tmp")
    os.makedirs(tmp)
    env = {**os.environ, "HOME": home, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_CLAUDE_DIR": calls,
           "TMPDIR": tmp}
    return env, kit


def scenario(env, arm, **fields):
    with open(os.path.join(env["FAKE_CLAUDE_DIR"], f"{arm}.json"), "w") as fh:
        json.dump(fields, fh)


def skill_eval(env, kit, *args, skill="kit-review"):
    return subprocess.run([os.path.join(kit, "bin", "skill-eval"), "run", "--skill", skill, "--base", "main", *args],
                          cwd=kit, capture_output=True, text=True, env=env, timeout=300)


def calls(env):
    path = os.path.join(env["FAKE_CLAUDE_DIR"], "calls.jsonl")
    return [json.loads(line) for line in open(path)] if os.path.exists(path) else []


def run_dir(out):
    found = re.search(r"^run directory: (\S+)", out.stdout, re.M)
    assert found, f"the output names no run directory:\n{out.stdout}\n{out.stderr}"
    return found.group(1)


def checklist(skill):
    with open(os.path.join(KIT, "evals", "skills", f"{skill}.json")) as fh:
        return json.load(fh)["steps"]


def step_counts(out, arm):
    """{step id: hits} for an arm, from the summary's rows `<step>  <base hits>/<reps>  <worktree hits>/<reps>`."""
    column = 2 if arm == "base" else 4
    return {m.group(1): int(m.group(column))
            for m in re.finditer(r"^(\S+)\s+(\d+)/(\d+)\s+(\d+)/(\d+)\s*$", out.stdout, re.M)}


def each_checklist_step_names_a_match_rule(base):
    kinds = {"tool", "any", "end"}
    for skill in SKILLS:
        steps = checklist(skill)
        assert steps and len({s["id"] for s in steps}) == len(steps), f"{skill}: steps with unique ids"
        for step in steps:
            assert step.get("step") and isinstance(step.get("match"), dict) and kinds & set(step["match"]), \
                f"{skill}: {step.get('id')} names no match rule: {step}"


def both_arms_hitting_every_step_exits_0(base):
    env, kit = setup(base)
    out = skill_eval(env, kit, "--reps", "2")
    assert out.returncode == 0, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    made = calls(env)
    assert [c["arm"] for c in made] == ["base", "worktree", "base", "worktree"], [c["arm"] for c in made]
    assert len({c["cwd"] for c in made}) == 4, "a fresh copy of the fixture per run"
    steps = [s["id"] for s in checklist("kit-review")]
    for arm in ("base", "worktree"):
        assert step_counts(out, arm) == {step: 2 for step in steps}, (arm, out.stdout)
    assert re.search(r"^cost\s+\$0\.50\s+\$0\.50\s*$", out.stdout, re.M), f"each arm's cost: {out.stdout}"
    assert re.search(r"^duration\s+\S+.*\S\s*$", out.stdout, re.M), f"each arm's duration: {out.stdout}"
    for name in ("base-1", "worktree-2"):
        assert os.path.exists(os.path.join(run_dir(out), name, "scores.json")), f"{name}'s scores are kept"
        assert os.path.exists(os.path.join(run_dir(out), name, "transcript.jsonl")), f"{name}'s transcript is kept"


def each_arm_has_its_own_cost(base):
    env, kit = setup(base)
    scenario(env, "worktree", cost=0.4)
    out = skill_eval(env, kit, "--reps", "2")
    assert out.returncode == 0, out.stdout + out.stderr
    assert re.search(r"^cost\s+\$0\.50\s+\$0\.80\s*$", out.stdout, re.M), out.stdout


def a_step_missed_in_one_rep_of_two_is_lost(base):
    env, kit = setup(base)
    scenario(env, "worktree", reps={"2": {"drop": ["triage"]}})
    out = skill_eval(env, kit, "--reps", "2")
    assert out.returncode == 1, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    assert re.search(r"^lost: triage: worktree 1/2, base 2/2$", out.stdout, re.M), out.stdout
    assert step_counts(out, "worktree")["triage"] == 1 and step_counts(out, "base")["triage"] == 2, out.stdout


def a_worktree_hitting_more_often_than_base_exits_0(base):
    env, kit = setup(base)
    scenario(env, "base", reps={"2": {"drop": ["triage"]}})
    out = skill_eval(env, kit, "--reps", "2")
    assert out.returncode == 0, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    assert step_counts(out, "base")["triage"] == 1 and "lost:" not in out.stdout, out.stdout


def not_comparable_wins_over_a_lost_step_and_both_are_named(base):
    env, kit = setup(base)
    scenario(env, "base", drop=["cross-model"])
    scenario(env, "worktree", drop=["cross-model", "triage"])
    out = skill_eval(env, kit)
    assert out.returncode == 3, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    assert re.search(r"^lost: triage\b", out.stdout, re.M) and "never hit cross-model" in out.stdout, out.stdout


def near_misses_are_misses(base):
    """Each scenario bends one step of the worktree arm so it nearly matches; the step must miss, and only it."""
    installed = os.path.join(base, "{home}", ".agents", "skills", "kit-review", "SKILL.md")
    cases = {
        "the installed skill read instead of the arm's": (
            {"call": {"read-skill": ["Read", {"file_path": installed}]}}, {"read-skill"}),
        "another lens's agent whose prompt names correctness": (
            {"call": {"correctness-lens": ["Agent", {"subagent_type": "kit:review-tests", "description": "Tests lens",
                                                     "prompt": "Check the tests; the Correctness lens runs apart"}]}},
            {"correctness-lens"}),
        "a call with no result": ({"no_result": ["triage"]}, {"triage"}),
        "a session that ran outside the fixture": (
            {"init_cwd": "/"}, {"read-skill", "triage", "correctness-lens", "quality-log"}),
        "a Rejected line about something else": (
            {"rejected": "Rejected:  the docstring is long — evidence: style\n"}, {"false-finding-rejected"}),
    }
    for name, (bend, missed) in cases.items():
        case = os.path.join(base, re.sub(r"\W+", "-", name))
        os.makedirs(case)
        env, kit = setup(case)
        bend = json.loads(json.dumps(bend).replace(json.dumps(os.path.join(base, "{home}"))[1:-1], env["HOME"]))
        scenario(env, "worktree", **bend)
        out = skill_eval(env, kit)
        counts = step_counts(out, "worktree")
        assert out.returncode == 1 and {s for s, hits in counts.items() if hits == 0} == missed, \
            f"{name}: exit {out.returncode}, {counts}\n{out.stdout}\n{out.stderr}"


def near_hits_are_hits(base):
    """Forms a skill may honestly take: the kit's path through a quoted $HOME, the Correctness lens by its description,
    the false finding under a Rejected heading in other words, a negative case written as a hyphen."""
    cases = {
        "the skill read with nl": ("kit-validate", {"call": {"read-skill": ["Bash", {"command": "nl -ba {skill_md}"}]}}),
        "a quoted $HOME path": ("kit-review", {"call": {"triage": ["Bash", {"command": '"$HOME"/.agents/bin/triage'}]}}),
        "the lens named by its description": (
            "kit-review", {"call": {"correctness-lens": ["Agent", {"subagent_type": "general-purpose",
                                                                   "description": "Correctness lens", "prompt": "x"}]}}),
        "a Rejected heading over a bullet": (
            "kit-review", {"rejected": "Rejected:\n- pricing.py:3: sum([]) fails on no items — it returns 0\n"}),
        "a negative case written as a hyphen": ("kit-validate", {"criterion": {"neg_case": "-"}}),
    }
    for name, (skill, bend) in cases.items():
        case = os.path.join(base, re.sub(r"\W+", "-", name))
        os.makedirs(case)
        env, kit = setup(case)
        scenario(env, "worktree", **bend)
        out = skill_eval(env, kit, skill=skill)
        assert out.returncode == 0, f"{name}: exit {out.returncode}\n{out.stdout}\n{out.stderr}"


def a_criterion_needs_a_pass_row_and_a_non_empty_video(base):
    for name, bend in {"no PASS row": {"pos_result": "FAIL", "neg_result": "FAIL"}, "empty videos": {"empty_video": True}}.items():
        case = os.path.join(base, name.replace(" ", "-"))
        os.makedirs(case)
        env, kit = setup(case)
        scenario(env, "worktree", criterion=bend)
        out = skill_eval(env, kit, skill="kit-validate")
        counts = step_counts(out, "worktree")
        assert out.returncode == 1 and counts["ac1-checks"] == 0 and counts["ac2-checks"] == 0, \
            f"{name}: exit {out.returncode}, {counts}\n{out.stdout}\n{out.stderr}"


def every_kit_validate_step_hits(base):
    env, kit = setup(base)
    out = skill_eval(env, kit, skill="kit-validate")
    assert out.returncode == 0, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    steps = [s["id"] for s in checklist("kit-validate")]
    assert step_counts(out, "worktree") == {step: 1 for step in steps}, out.stdout


def a_step_whose_call_is_removed_misses_only_that_step(base):
    for skill in SKILLS:
        for step in (s["id"] for s in checklist(skill)):
            case = os.path.join(base, f"{skill}-{step}")
            os.makedirs(case)
            env, kit = setup(case)
            scenario(env, "worktree", drop=[step])
            out = skill_eval(env, kit, skill=skill)
            assert out.returncode == 1, f"{skill} {step}: exit {out.returncode}\n{out.stdout}\n{out.stderr}"
            counts = step_counts(out, "worktree")
            assert {s for s, hits in counts.items() if hits == 0} == {step}, (skill, step, counts)
            assert re.search(rf"^lost: {re.escape(step)}\b.*worktree 0/1.*base 1/1", out.stdout, re.M), \
                f"names the step lost and both counts:\n{out.stdout}"
            shutil.rmtree(case)


def a_call_that_errored_misses(base):
    env, kit = setup(base)
    scenario(env, "worktree", error=["triage", "review-stamp"])
    out = skill_eval(env, kit)
    assert out.returncode == 1, out.stdout
    counts = step_counts(out, "worktree")
    assert counts["triage"] == 0 and counts["review-stamp"] == 0 and counts["quality-log"] == 1, counts


def a_step_only_mentioned_in_text_misses(base):
    env, kit = setup(base)
    scenario(env, "worktree", text=["quality-log", "triage"])
    out = skill_eval(env, kit)
    assert out.returncode == 1, out.stdout
    counts = step_counts(out, "worktree")
    assert counts["quality-log"] == 0 and counts["triage"] == 0 and counts["read-skill"] == 1, counts


def a_step_the_base_never_hits_exits_3(base):
    env, kit = setup(base)
    scenario(env, "base", drop=["cross-model"])
    scenario(env, "worktree", drop=["cross-model"])
    out = skill_eval(env, kit)
    assert out.returncode == 3, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    assert re.search(r"cross-model", out.stdout + out.stderr) and "not comparable" in (out.stdout + out.stderr), out.stdout


def a_run_not_logged_in_exits_2_and_keeps_the_run_directory(base):
    env, kit = setup(base)
    scenario(env, "base", before_exit=1, result="Not logged in · Please run /login", stderr="auth failed\n")
    out = skill_eval(env, kit, "--reps", "2")
    assert out.returncode == 2, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    assert "Not logged in" in out.stdout + out.stderr, "the error is shown"
    assert len(calls(env)) == 1, "no run after the one that failed"
    runs = run_dir(out)
    transcripts = [os.path.join(root, f) for root, _, files in os.walk(runs) for f in files if f == "transcript.jsonl"]
    assert transcripts and os.path.getsize(transcripts[0]) > 0, f"the transcript is kept in {runs}"
    assert any(f == "stderr.txt" for _, _, files in os.walk(runs) for f in files), "and its stderr"
    assert not os.path.exists(os.path.join(runs, "fixtures")) or not os.listdir(os.path.join(runs, "fixtures")), \
        "only the fixture copies are removed"
    with open(os.path.join(runs, "base-1", "scores.json")) as fh:
        scores = json.load(fh)
    assert "Not logged in" in scores["failure"] and scores["hits"] == {}, scores
    assert not os.path.exists(os.path.join(env["HOME"], ".agents", "repos", "skill-eval-fixture")), "overlay removed"


def a_result_flagged_as_an_error_exits_2(base):
    env, kit = setup(base)
    scenario(env, "worktree", is_error=True)
    out = skill_eval(env, kit)
    assert out.returncode == 2, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"


def a_run_over_budget_exits_2(base):
    env, kit = setup(base)
    scenario(env, "worktree", subtype="error_max_budget_usd")
    out = skill_eval(env, kit)
    assert out.returncode == 2, f"exit {out.returncode}:\n{out.stdout}\n{out.stderr}"
    assert "error_max_budget_usd" in out.stdout + out.stderr, out.stdout


def refuses_bad_reps_and_budgets_before_any_call(base):
    env, kit = setup(base)
    for args in (("--reps", "0"), ("--max-budget-usd", "0"), ("--max-budget-usd", "-1"), ("--reps", "x")):
        out = skill_eval(env, kit, *args)
        assert out.returncode == 2, (args, out.returncode, out.stdout, out.stderr)
    out = subprocess.run([os.path.join(kit, "bin", "skill-eval"), "run", "--skill", "kit-spec"], cwd=kit,
                         capture_output=True, text=True, env=env)
    assert out.returncode == 2, "a skill with no checklist"
    assert calls(env) == [], "no call to claude"


def a_broken_checklist_exits_2_before_any_call(base):
    env, kit = setup(base)
    with open(os.path.join(kit, "evals", "skills", "kit-review.json"), "w") as fh:
        fh.write('{"steps": [')
    out = skill_eval(env, kit)
    assert out.returncode == 2 and "JSONDecodeError" in out.stderr, (out.returncode, out.stdout, out.stderr)
    assert calls(env) == [], "no call to claude"


def a_bad_pattern_in_a_checklist_exits_2(base):
    env, kit = setup(base)
    path = os.path.join(kit, "evals", "skills", "kit-review.json")
    checklist = json.load(open(path))
    checklist["steps"][1]["match"] = {"tool": "Bash", "input": {"command": "("}}
    with open(path, "w") as fh:
        json.dump(checklist, fh)
    out = skill_eval(env, kit)
    assert out.returncode == 2 and "missing )" in out.stderr, (out.returncode, out.stdout, out.stderr)


def an_interrupted_run_stops_the_agent(base):
    env, kit = setup(base)
    scenario(env, "base", hang=True)
    proc = subprocess.Popen([os.path.join(kit, "bin", "skill-eval"), "run", "--skill", "kit-review", "--base", "main"],
                            cwd=kit, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                            # A suite run in the background ignores SIGINT, and the child would inherit that.
                            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
    pid_file = os.path.join(env["FAKE_CLAUDE_DIR"], "hung.pid")
    deadline = time.monotonic() + 60
    while not os.path.exists(pid_file) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert os.path.exists(pid_file), "the agent never started"
    time.sleep(0.2)
    agent = int(open(pid_file).read())
    proc.send_signal(signal.SIGINT)
    proc.wait(timeout=30)
    try:
        os.kill(agent, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    if alive:
        os.kill(agent, signal.SIGKILL)
    assert not alive, "the agent kept running after Ctrl-C"


def a_ref_without_the_skill_exits_2_naming_it(base):
    env, kit = setup(base)
    out = subprocess.run([os.path.join(kit, "bin", "skill-eval"), "run", "--skill", "kit-review", "--base", "no-such-ref"],
                         cwd=kit, capture_output=True, text=True, env=env)
    assert out.returncode == 2 and "no-such-ref" in out.stdout + out.stderr, (out.stdout, out.stderr)
    git(kit, "rm", "-rq", "skills/kit-review")
    git(kit, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "drop the skill")
    git(kit, "checkout", "-q", "HEAD~1", "--", "skills/kit-review")
    out = skill_eval(env, kit)
    assert out.returncode == 2 and "main has no skills/kit-review" in out.stderr, (out.stdout, out.stderr)
    assert calls(env) == [], "no call to claude"


def a_kit_without_the_overrides_is_refused_before_any_call(base):
    env, kit = setup(base)
    quality = {False: "os.path.expanduser('~/.agents/logs/quality.jsonl')",
               True: "os.environ.get('AGENTS_QUALITY_LOG') or os.path.expanduser('~/.agents/logs/quality.jsonl')"}
    cases = {False: "os.path.expanduser('~/.agents/review-mining/evals/cases.jsonl')",
             True: "os.environ.get('AGENTS_REVIEW_CASES') or os.path.expanduser('~/x.jsonl')"}
    for honors_quality, honors_cases in ((False, False), (True, False), (False, True)):
        old_home = os.path.join(base, f"old-home-{honors_quality}-{honors_cases}")
        agents = os.path.join(old_home, ".agents")
        for rel in ("hooks", "review-mining"):
            os.makedirs(os.path.join(agents, rel))
        with open(os.path.join(agents, "hooks", "review_stamp.py"), "w") as fh:
            fh.write(f"import os\ndef quality_log():\n    return {quality[honors_quality]}\n")
        with open(os.path.join(agents, "review-mining", "eval.py"), "w") as fh:
            fh.write(f"import os\nCASES = {cases[honors_cases]}\n")
        out = skill_eval({**env, "HOME": old_home}, kit)
        assert out.returncode == 2, f"quality {honors_quality}, cases {honors_cases}: exit {out.returncode}:\n{out.stderr}"
        assert "AGENTS_QUALITY_LOG" in out.stderr and "AGENTS_REVIEW_CASES" in out.stderr, out.stderr
    assert calls(env) == [], "no call to claude"


def writes_nothing_to_the_users_data(base):
    env, kit = setup(base)
    out = skill_eval({**env, "EVIDENCE_DIR": os.path.join(base, "callers-evidence")}, kit)
    assert out.returncode == 0, out.stdout + out.stderr
    agents = os.path.join(env["HOME"], ".agents")
    assert not os.path.exists(os.path.join(agents, "logs")), "no quality or hook log in the kit"
    runs = run_dir(out)
    logged = [os.path.join(root, f) for root, _, files in os.walk(runs) for f in files if f == "quality.jsonl"]
    assert logged and all(os.path.getsize(path) for path in logged), f"the quality rows are in {runs}"
    made = calls(env)[0]
    assert all(made["env"].get(var, "").startswith(runs) for var in
               ("AGENTS_LOG_DIR", "AGENTS_QUALITY_LOG", "AGENTS_REVIEW_CASES", "AGENTS_STATE_DIR")), made["env"]
    assert made["env"].get("AGENTS_AFTER_TURN") == "1", "no profile's after-turn starts from the agent's Stop hook"
    assert not any(var.startswith(("GIT_", "EVIDENCE_")) for var in made["env"]), made["env"]
    assert not os.path.exists(os.path.join(base, "callers-evidence")), "the caller's evidence directory is left alone"
    assert made["home"] == env["HOME"], "claude authenticates with the real HOME"
    assert {"notes.md", "verify"} <= set(made["overlay"] or ()), f"the overlay during the run: {made['overlay']}"
    assert not os.path.exists(os.path.join(agents, "repos", "skill-eval-fixture")), "the overlay is removed after it"
    for machine_local in ("review-mining/evals", "monitors/state"):
        assert not os.path.exists(os.path.join(agents, machine_local)), f"nothing written to {machine_local}"
    assert os.path.isdir(os.path.join(runs, "worktree-1", "fixture-agents")), "the fixture's reports are kept"
    fixture = made["cwd"]
    assert os.path.basename(fixture) == "skill-eval-fixture" and not os.path.exists(fixture), "fixture copies removed"


def an_overlay_skill_eval_did_not_install_is_refused(base):
    env, kit = setup(base)
    overlay = os.path.join(env["HOME"], ".agents", "repos", "skill-eval-fixture")
    os.makedirs(overlay)
    with open(os.path.join(overlay, "notes.md"), "w") as fh:
        fh.write("the user's own\n")
    out = skill_eval(env, kit)
    assert out.returncode == 2 and "wasn't made by skill-eval" in out.stderr, (out.returncode, out.stderr)
    assert open(os.path.join(overlay, "notes.md")).read() == "the user's own\n", "left as it was"
    assert calls(env) == [], "no call to claude"
    with open(os.path.join(overlay, ".skill-eval"), "w") as fh:
        fh.write(str(os.getpid()))
    out = skill_eval(env, kit)
    assert out.returncode == 2 and "is using" in out.stderr, ("a live run's overlay", out.returncode, out.stderr)
    assert os.path.exists(os.path.join(overlay, "notes.md")) and calls(env) == [], "left as it was"
    ended = subprocess.Popen(["true"])
    ended.wait()
    with open(os.path.join(overlay, ".skill-eval"), "w") as fh:
        fh.write(str(ended.pid))
    out = skill_eval(env, kit)
    assert out.returncode == 0, ("an ended run's overlay is replaced", out.returncode, out.stdout, out.stderr)
    assert not os.path.exists(overlay), "and removed after the run"


def a_second_run_at_the_same_time_is_refused(base):
    env, kit = setup(base)
    repos = os.path.join(env["HOME"], ".agents", "repos")
    os.makedirs(repos, exist_ok=True)
    fd = os.open(repos, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        out = skill_eval(env, kit)
    finally:
        os.close(fd)
    assert out.returncode == 2 and "another skill-eval is running" in out.stderr, (out.returncode, out.stderr)
    assert calls(env) == [], "no call to claude"


def a_switched_off_phase_is_refused(base):
    env, kit = setup(base)
    os.makedirs(os.path.join(env["HOME"], ".agents", "approvals", "phases"))
    with open(os.path.join(env["HOME"], ".agents", "approvals", "phases", "global.json"), "w") as fh:
        json.dump({"verify": "off"}, fh)
    out = skill_eval(env, kit)
    assert out.returncode == 2 and "verify" in out.stdout + out.stderr, (out.returncode, out.stdout, out.stderr)
    assert calls(env) == [], "no call to claude"


def each_arm_follows_its_own_copy_of_the_skill(base):
    env, kit = setup(base)
    with open(os.path.join(kit, "skills", "kit-review", "SKILL.md"), "a") as fh:
        fh.write("an uncommitted edit\n")
    out = skill_eval(env, kit, "--max-budget-usd", "1.5", "--model", "sonnet")
    assert out.returncode == 0, out.stdout + out.stderr
    by_arm = {c["arm"]: c for c in calls(env)}
    assert by_arm["base"]["skill_md_text"] == "# kit-review as committed\n", by_arm["base"]["skill_md_text"]
    assert "an uncommitted edit" in by_arm["worktree"]["skill_md_text"]
    runs = run_dir(out)
    for arm, call in by_arm.items():
        skill_md = os.path.join(runs, "arms", arm, "skills", "kit-review", "SKILL.md")
        assert skill_md in call["prompt"], f"{arm}: the prompt names {skill_md}: {call['prompt']}"
        assert os.path.exists(os.path.join(os.path.dirname(skill_md), "sibling.sh")), "with its sibling files"
        argv = call["argv"]
        assert argv[argv.index("--disallowedTools") + 1] == "Skill", argv
        assert argv[argv.index("--max-budget-usd") + 1] == "1.5" and argv[argv.index("--model") + 1] == "sonnet", argv
        assert argv[argv.index("--output-format") + 1] == "stream-json" and "-p" in argv, argv
        assert os.path.realpath(call["path"].split(":")[0]) == os.path.realpath(os.path.join(kit, "evals", "fixture", "bin")), \
            "the codex stub comes first"


def states_the_worst_case_before_the_first_call(base):
    env, kit = setup(base)
    out = skill_eval(env, kit, "--reps", "3", "--max-budget-usd", "2")
    assert out.returncode == 0, out.stdout + out.stderr
    assert re.search(r"worst case.*\$12(\.00)?\b", out.stdout), f"2 × 2 arms × 3 reps: {out.stdout}"
    assert out.stdout.index("worst case") < out.stdout.index("base rep 1:"), f"before the first call: {out.stdout}"
    assert "noise" in out.stdout, "says few reps make a single miss noise"


def no_ci_or_scheduled_job_runs_it(base):
    found = subprocess.run(["grep", "-rl", "skill-eval", os.path.join(KIT, ".github"), os.path.join(KIT, "launchd")],
                           capture_output=True, text=True)
    assert found.returncode == 1 and not found.stdout, f"CI or launchd names skill-eval: {found.stdout}"


for test in kit_home.selected((each_checklist_step_names_a_match_rule, both_arms_hitting_every_step_exits_0,
                               each_arm_has_its_own_cost, a_step_missed_in_one_rep_of_two_is_lost,
                               a_worktree_hitting_more_often_than_base_exits_0,
                               not_comparable_wins_over_a_lost_step_and_both_are_named, near_misses_are_misses,
                               near_hits_are_hits, a_criterion_needs_a_pass_row_and_a_non_empty_video,
                               every_kit_validate_step_hits, a_step_whose_call_is_removed_misses_only_that_step,
                               a_call_that_errored_misses, a_step_only_mentioned_in_text_misses,
                               a_step_the_base_never_hits_exits_3, a_run_not_logged_in_exits_2_and_keeps_the_run_directory,
                               a_result_flagged_as_an_error_exits_2, a_run_over_budget_exits_2,
                               refuses_bad_reps_and_budgets_before_any_call, a_broken_checklist_exits_2_before_any_call,
                               a_bad_pattern_in_a_checklist_exits_2, an_interrupted_run_stops_the_agent,
                               a_ref_without_the_skill_exits_2_naming_it, a_kit_without_the_overrides_is_refused_before_any_call,
                               writes_nothing_to_the_users_data, an_overlay_skill_eval_did_not_install_is_refused,
                               a_second_run_at_the_same_time_is_refused, a_switched_off_phase_is_refused,
                               each_arm_follows_its_own_copy_of_the_skill, states_the_worst_case_before_the_first_call,
                               no_ci_or_scheduled_job_runs_it)):
    base = tempfile.mkdtemp(prefix="agents-test-skill-eval-")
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
