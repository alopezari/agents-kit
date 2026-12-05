#!/usr/bin/env python3
"""review-mining/eval.py: cases are added once and checked against their checkout, and a run reviews each case from a
detached worktree with the real bundle.sh, scoring hits, misses, false alarms and errors. The model is a stub that
answers per commit."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import json
import os
import shutil
import subprocess
import tempfile

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
RESULTS = []
STUB = """#!/bin/bash
# Answers with $STUB_ANSWERS/<commit>.out, or fails like a model that errored.
cat > "$STUB_ANSWERS/$(git rev-parse HEAD).prompt"
echo "$(basename "$0") $*" >> "$STUB_ANSWERS/calls"
pwd -P > "$STUB_ANSWERS/$(git rev-parse HEAD).cwd"
answer="$STUB_ANSWERS/$(git rev-parse HEAD).out"
[ -f "$answer" ] || { echo "Not logged in"; echo "model unavailable" >&2; exit 1; }
cat "$answer"
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def setup(base):
    """A HOME whose .agents is the kit except review-mining, which holds eval.py and the evals it writes; a repo with
    a base commit and one commit per case; stub codex and claude commands."""
    home = os.path.join(base, "home")
    agents = os.path.join(home, ".agents")
    os.makedirs(os.path.join(agents, "review-mining"))
    for entry in os.listdir(KIT):
        if entry != "review-mining":
            os.symlink(os.path.join(KIT, entry), os.path.join(agents, entry))
    os.symlink(os.path.join(KIT, "review-mining", "eval.py"), os.path.join(agents, "review-mining", "eval.py"))
    repo = os.path.join(base, "shop")
    os.makedirs(repo)
    git(repo, "init", "--quiet", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    commits = {}
    for name in ("base", "hit", "miss", "clean", "clean2"):
        with open(os.path.join(repo, "cart.py"), "a") as fh:
            fh.writelines(f"line_{name}_{n} = {n}\n" for n in range(40))
        git(repo, "add", "cart.py")
        git(repo, "commit", "--quiet", "-m", name)
        commits[name] = git(repo, "rev-parse", "HEAD")
    bin_dir = os.path.join(base, "bin")
    os.makedirs(bin_dir)
    for model in ("codex", "claude"):
        with open(os.path.join(bin_dir, model), "w") as fh:
            fh.write(STUB)
        os.chmod(os.path.join(bin_dir, model), 0o755)
    answers = os.path.join(base, "answers")
    os.makedirs(answers)
    env = {**os.environ, "HOME": home, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STUB_ANSWERS": answers}
    return env, repo, commits, answers


def evals(env, *args):
    return subprocess.run([os.path.join(env["HOME"], ".agents", "review-mining", "eval.py"), *args],
                          capture_output=True, text=True, env=env)


def cases(env):
    path = os.path.join(env["HOME"], ".agents", "review-mining", "evals", "cases.jsonl")
    return [json.loads(line) for line in open(path)] if os.path.exists(path) else []


def add_bug(env, repo, sha, base, line, lens="Correctness"):
    return evals(env, "add", "--checkout", repo, "--sha", sha, "--base", base, "--lens", lens,
                 "--goal", "Total the cart", "--file", "cart.py", "--line", str(line), "--summary", "total off by one")


def answer(answers, sha, found):
    with open(os.path.join(answers, f"{sha}.out"), "w") as fh:
        fh.write(f"Working notes: looked at cart.py:96 before the section.\n## Found\n{found}\n")


def adds_each_case_once(base):
    env, repo, commits, _ = setup(base)
    worktree = os.path.join(base, "review-worktree")
    git(repo, "worktree", "add", "--quiet", "--detach", worktree)
    assert add_bug(env, worktree, commits["hit"], commits["base"], 60, lens="correctness").returncode == 0
    git(repo, "worktree", "remove", worktree)
    again = add_bug(env, repo, commits["hit"], commits["base"], 60)
    assert again.returncode == 0 and "already" in again.stdout, again
    git(repo, "worktree", "add", "--quiet", "--detach", worktree, commits["clean"])
    clean = evals(env, "add", "--checkout", worktree, "--sha", "HEAD", "--base", "HEAD~1", "--lens", "Correctness",
                  "--goal", "Clean change", "--clean")
    git(repo, "worktree", "remove", worktree)
    assert clean.returncode == 0, clean
    bug, clean_case = cases(env)
    assert (bug["kind"], bug["sha"], bug["base"], bug["file"], bug["line"]) == \
        ("bug", commits["hit"], commits["base"], "cart.py", 60), bug
    assert bug["checkout"] == os.path.realpath(repo) and bug["lens"] == "Correctness", \
        "the main checkout, which outlives the worktree a case is added from, and the lens as bundle.sh names it"
    pinned = subprocess.run(["git", "-C", repo, "for-each-ref", "--format=%(objectname)", "refs/review-evals/"],
                            capture_output=True, text=True).stdout.split()
    assert sorted(pinned) == sorted({commits["hit"], commits["clean"]}), \
        f"each case's commit is pinned, so gc keeps it after its branch is deleted: {pinned}"
    assert clean_case["kind"] == "clean" and clean_case["sha"] == commits["clean"] and "file" not in clean_case \
        and "source" not in clean_case, \
        "HEAD as the worktree named it, stored as a commit, so a moved branch can't change the case"


def a_named_cases_file_takes_the_cases(base):
    """AGENTS_REVIEW_CASES sends cases to a file of the caller's, so a skill eval's runs don't add to the user's cases."""
    env, repo, commits, _ = setup(base)
    named = os.path.join(base, "run", "cases.jsonl")
    added = add_bug({**env, "AGENTS_REVIEW_CASES": named}, repo, commits["hit"], commits["base"], 60)
    assert added.returncode == 0, added
    assert os.path.exists(named) and [json.loads(line)["sha"] for line in open(named)] == [commits["hit"]], \
        f"no case in the named file {named}"
    assert cases(env) == [], "the kit's own cases stay untouched"
    assert add_bug(env, repo, commits["hit"], commits["base"], 60).returncode == 0 and len(cases(env)) == 1, \
        "without the variable the case goes to the kit's file"


def records_where_a_bug_came_from(base):
    env, repo, commits, _ = setup(base)
    assert add_bug(env, repo, commits["hit"], commits["base"], 60).returncode == 0
    review = evals(env, "add", "--checkout", repo, "--sha", commits["miss"], "--base", commits["hit"], "--lens",
                   "Correctness", "--goal", "g", "--file", "cart.py", "--line", "96", "--summary", "s", "--source", "review")
    # kit-review counts a case as recorded only on these two messages
    assert review.returncode == 0 and "eval.py: added a bug case" in review.stdout, review
    explicit = evals(env, "add", "--checkout", repo, "--sha", commits["miss"], "--base", commits["hit"], "--lens",
                     "Correctness", "--goal", "g", "--file", "cart.py", "--line", "3", "--summary", "s", "--source", "escape")
    assert explicit.returncode == 0, f"follow-pr passes --source escape: {explicit}"
    assert [case["source"] for case in cases(env)] == ["escape", "review", "escape"], cases(env)
    path = os.path.join(env["HOME"], ".agents", "review-mining", "evals", "cases.jsonl")
    before = open(path).read()
    same_place = evals(env, "add", "--checkout", repo, "--sha", commits["hit"], "--base", commits["base"], "--lens",
                       "Correctness", "--goal", "g", "--file", "cart.py", "--line", "60", "--summary", "s", "--source", "review")
    assert same_place.returncode == 0 and "that case is already in" in same_place.stdout, same_place
    assert open(path).read() == before, "one place in one commit is one case, whichever source names it first"
    clean = evals(env, "add", "--checkout", repo, "--sha", commits["clean"], "--base", commits["miss"], "--lens",
                  "Correctness", "--goal", "g", "--clean", "--source", "review")
    assert clean.returncode == 2 and "--source review" in clean.stderr, clean
    assert open(path).read() == before, "a refused clean case writes nothing"
    pinned = git(repo, "for-each-ref", "--format=%(objectname)", "refs/review-evals/").split()
    assert commits["clean"] not in pinned, "nor pins its commit"
    unknown = evals(env, "add", "--checkout", repo, "--sha", commits["clean"], "--base", commits["miss"], "--lens",
                    "Correctness", "--goal", "g", "--file", "cart.py", "--line", "3", "--summary", "s", "--source", "ci")
    assert unknown.returncode == 2 and open(path).read() == before, unknown


def reports_recall_per_source_and_limits_each(base):
    """Three escapes (the middle one a line from before sources), then three review-caught and three clean cases, so
    the newest two of each group are neither the newest six overall nor the newest four bugs."""
    env, repo, commits, answers = setup(base)
    shas = {}
    for name in ("e1", "e2", "e3", "r1", "r2", "r3", "c1", "c2", "c3"):
        with open(os.path.join(repo, "cart.py"), "a") as fh:
            fh.writelines(f"line_{name}_{n} = {n}\n" for n in range(40))
        git(repo, "commit", "--quiet", "-am", name)
        shas[name] = git(repo, "rev-parse", "HEAD")
    previous = commits["clean2"]
    for name, sha in shas.items():
        common = ["add", "--checkout", repo, "--sha", sha, "--base", previous, "--lens", "Correctness", "--goal", name]
        if name.startswith("c"):
            out = evals(env, *common, "--clean")
        else:
            out = evals(env, *common, "--file", "cart.py", "--line", "200", "--summary", "s",
                        *(["--source", "review"] if name.startswith("r") else []))
        assert out.returncode == 0, (name, out)
        previous = sha
    path = os.path.join(env["HOME"], ".agents", "review-mining", "evals", "cases.jsonl")
    lines = [json.loads(line) for line in open(path)]
    del lines[1]["source"]  # e2, as a case written before sources existed
    with open(path, "w") as fh:
        fh.writelines(json.dumps(case) + "\n" for case in lines)
    hit, miss = "- Important: x — cart.py:200 — high", "- Important: x — cart.py:400 — high"
    for name, found in (("e1", hit), ("r1", hit), ("c1", "No findings."), ("e2", hit), ("e3", miss),
                        ("r2", hit), ("r3", hit), ("c2", "No findings."), ("c3", hit)):
        answer(answers, shas[name], found)
    out = evals(env, "run", "--model", "codex", "--limit", "2")
    assert out.returncode == 0, out
    replayed = sorted(name for name, sha in shas.items() if os.path.exists(os.path.join(answers, f"{sha}.prompt")))
    assert replayed == ["c2", "c3", "e2", "e3", "r2", "r3"], f"the two newest of each group: {replayed}"
    assert "- Correctness: recall over escapes 1/2, over review-caught 2/2, 0.5 Important per clean case" in out.stdout, \
        f"e2 (no source, an escape) hits and e3 misses; r2 and r3 hit:\n{out.stdout}"
    runs = os.path.join(env["HOME"], ".agents", "review-mining", "evals", "runs")
    [first] = os.listdir(runs)
    rows = {row["sha"]: row["source"] for row in map(json.loads, open(os.path.join(runs, first)))}
    assert rows == {shas["e2"]: "escape", shas["r2"]: "review", shas["c2"]: None, shas["e3"]: "escape",
                    shas["r3"]: "review", shas["c3"]: None}, rows
    with open(os.path.join(runs, first), "w") as fh:  # a run from before sources: its bug rows are escapes
        fh.write("".join(json.dumps({"sha": sha, "lens": "Correctness", "file": "cart.py", "line": 200, "kind": "bug",
                                     "result": result, "important": 1, "error": None}) + "\n"
                         for sha, result in ((shas["e2"], "hit"), (shas["r2"], "miss"))))
    again = evals(env, "run", "--model", "codex", "--limit", "2")
    assert "(previous run: recall over escapes 1/2, over review-caught n/a, no clean case" in again.stdout, again.stdout
    with open(os.path.join(repo, "cart.py"), "a") as fh:  # a new review-caught case rotates r2 out of the next run
        fh.writelines(f"line_r4_{n} = {n}\n" for n in range(40))
    git(repo, "commit", "--quiet", "-am", "r4")
    r4 = git(repo, "rev-parse", "HEAD")
    assert evals(env, "add", "--checkout", repo, "--sha", r4, "--base", shas["c3"], "--lens", "Correctness", "--goal",
                 "r4", "--file", "cart.py", "--line", "200", "--summary", "s", "--source", "review").returncode == 0
    answer(answers, r4, hit)
    rotated = evals(env, "run", "--model", "codex", "--limit", "2")
    assert "the same escapes and clean cases as the previous run, the other cases differ" in rotated.stdout, \
        f"a rotated review-caught set leaves the escapes comparable:\n{rotated.stdout}"


def refuses_a_limit_below_one(base):
    env, _, _, _ = setup(base)
    for limit in ("0", "-3"):
        out = evals(env, "run", "--model", "codex", "--limit", limit)
        assert out.returncode == 2 and "at least 1" in out.stderr, out


def refuses_cases_it_cant_replay(base):
    env, repo, commits, _ = setup(base)
    common = ["--checkout", repo, "--base", commits["base"], "--lens", "Correctness", "--goal", "g"]
    bug = ["--file", "cart.py", "--line", "3", "--summary", "s"]
    for args, message in (
            (["--sha", "f" * 40, *bug], "isn't a commit"),
            (["--sha", commits["hit"], "--file", "nope.py", "--line", "3", "--summary", "s"], "isn't a file"),
            (["--sha", commits["hit"], "--file", "", "--line", "3", "--summary", "s"], "isn't a file"),
            (["--sha", commits["hit"], "--file", ".", "--line", "3", "--summary", "s"], "isn't a file"),
            (["--sha", commits["hit"], *bug, "--clean"], "either --clean"),
            (["--sha", commits["hit"], "--file", "cart.py", "--line", "3"], "either --clean"),
            (["--sha", commits["hit"], "--file", "cart.py", "--line", "81", "--summary", "s"], "isn't a line"),
            (["--sha", commits["hit"], "--file", "cart.py", "--line", "0", "--summary", "s"], "isn't a line"),
            (["--sha", commits["base"], *bug], "no change to review"),
            (["--sha", commits["hit"], *bug, "--base", commits["miss"]], "no change to review"),
            (["--sha", commits["hit"], *bug, "--lens", "spec"], "isn't a lens")):
        out = evals(env, "add", *common, *args)
        assert out.returncode == 2 and message in out.stderr, (args, out)
    assert cases(env) == [], "nothing was written"


def scores_hits_misses_and_false_alarms(base):
    env, repo, commits, answers = setup(base)
    add_bug(env, repo, commits["hit"], commits["base"], 63)
    add_bug(env, repo, commits["miss"], commits["hit"], 96)
    evals(env, "add", "--checkout", repo, "--sha", commits["clean"], "--base", commits["miss"], "--lens", "Correctness",
          "--goal", "Clean change", "--clean")
    answer(answers, commits["hit"], "- Important: total off by one — shop/cart.py:45-48 — high")
    answer(answers, commits["miss"], "- Important: wrong total — cart.py:80 — high")
    evals(env, "add", "--checkout", repo, "--sha", commits["clean2"], "--base", commits["clean"], "--lens", "Correctness",
          "--goal", "Another clean change", "--clean")
    answer(answers, commits["clean"], "- Important: a — cart.py:130\n- Important: b — cart.py:140\n- Nit: c — cart.py:150")
    answer(answers, commits["clean2"], "No findings.")
    out = evals(env, "run", "--model", "codex")
    assert out.returncode == 0, out
    assert "- Correctness: recall over escapes 1/2, over review-caught n/a, 1.0 Important per clean case, 0 errors, 0 skipped (no previous run)" in out.stdout, \
        f"63 is within 15 lines of 45-48's end, 80 is 16 short of 96, and the Nit isn't a false alarm, over two clean cases:\n{out.stdout}"
    prompt = open(os.path.join(answers, f"{commits['hit']}.prompt")).read()
    assert "Goal of the change: Total the cart" in prompt and "+line_hit_0 = 0" in prompt and "behavior bugs only" in prompt, \
        "the model gets bundle.sh's prompt for the case's commit, lens and goal"
    calls = open(os.path.join(answers, "calls")).read().splitlines()
    assert len(calls) == 4 and all("-s read-only" in call for call in calls), calls
    cwd = open(os.path.join(answers, f"{commits['hit']}.cwd")).read().strip()
    assert cwd != os.path.realpath(repo) and not os.path.exists(cwd), f"reviewed in a worktree, then removed: {cwd}"
    assert git(repo, "worktree", "list").count("\n") == 0, git(repo, "worktree", "list")
    runs = os.path.join(env["HOME"], ".agents", "review-mining", "evals", "runs")
    first = os.listdir(runs)
    assert len(first) == 1 and first[0].endswith("-codex.jsonl"), first
    assert [json.loads(line)["result"] for line in open(os.path.join(runs, first[0]))] == ["hit", "miss", "clean", "clean"]
    assert "no previous run (results" in out.stdout, out.stdout
    answer(answers, commits["hit"], "- Important: something else — cart.py:5 — high")
    assert evals(env, "run", "--model", "claude").returncode == 0, "the claude run isn't codex's previous run"
    again = evals(env, "run", "--model", "codex")
    assert "4 cases, same cases as the previous run" in again.stdout and "- Correctness: recall over escapes 0/2, over review-caught n/a, 1.0 Important" \
        in again.stdout and "(previous run: recall over escapes 1/2, over review-caught n/a, 1.0 Important per clean case, 0 errors, 0 skipped)" \
        in again.stdout, again.stdout
    limited = evals(env, "run", "--model", "codex", "--limit", "1")
    assert "2 cases, the cases differ from the previous run's" in limited.stdout and \
        "- Correctness: recall over escapes 0/1, over review-caught n/a, 0.0 Important per clean case" in limited.stdout, \
        f"--limit 1 takes the newest bug case and the newest clean one, and says the set changed:\n{limited.stdout}"
    assert len(os.listdir(runs)) == 4, "each run keeps its own results file"
    answer(answers, commits["hit"], "- Important: total off by one — shop/cart.py:45-48 — high")
    add_bug(env, repo, commits["hit"], commits["base"], 63, lens="Security")
    widened = evals(env, "run", "--model", "codex")
    calls = open(os.path.join(answers, "calls")).read().splitlines()
    claude = next(call for call in calls if call.startswith("claude"))
    assert "Bash(git diff:*)" in claude and "--permission-mode dontAsk" in claude and "--no-session-persistence" \
        in claude, claude
    assert "- Security: recall over escapes 1/1, over review-caught n/a" in widened.stdout and "(not in the previous run)" in widened.stdout, widened.stdout


def scores_only_what_comes_before_the_suspected_heading(base):
    env, repo, commits, answers = setup(base)
    add_bug(env, repo, commits["hit"], commits["base"], 47)
    add_bug(env, repo, commits["miss"], commits["hit"], 96)
    add_bug(env, repo, commits["miss"], commits["hit"], 20)
    evals(env, "add", "--checkout", repo, "--sha", commits["clean"], "--base", commits["miss"], "--lens", "Correctness",
          "--goal", "Clean change", "--clean")
    answer(answers, commits["hit"], "- Nit: naming — cart.py:130\n\n## `Suspected, not traced`\n"
                                    "- Important: total off by one — cart.py:45 — would settle it: a test")
    answer(answers, commits["miss"], "### Findings\n- Important: wrong total — cart.py:96 — traced\n- Nit: a — cart.py:100\n"
                                     "3. suspected, not traced\n- Important: b — cart.py:20 — would settle it: a run")
    answer(answers, commits["clean"], "- Nit: c — cart.py:131\n- Important: f — cart.py:140 — traced\n**Suspected, not traced:**\n"
                                      "- Important: d — cart.py:131\n- Important: e — cart.py:132")
    out = evals(env, "run", "--model", "codex")
    assert out.returncode == 0, out
    assert "- Correctness: recall over escapes 1/3, over review-caught n/a, 1.0 Important per clean case, 0 errors, 0 skipped" in out.stdout, \
        (f"however the heading is decorated, a suspicion naming the bug's file is a miss and one naming Important is no alarm, "
         f"while a traced finding above it, after a subheading or a Nit, still counts:\n{out.stdout}")


def cases_with_the_same_review_share_one_pass(base):
    env, repo, commits, answers = setup(base)
    add_bug(env, repo, commits["hit"], commits["base"], 47)
    add_bug(env, repo, commits["hit"], commits["base"], 75)
    answer(answers, commits["hit"], "- Important: total off by one — cart.py:45-48 — high")
    out = evals(env, "run", "--model", "codex")
    assert "recall over escapes 1/2, over review-caught n/a" in out.stdout, out.stdout
    assert len(open(os.path.join(answers, "calls")).read().splitlines()) == 1, "two comments on one PR, one review"


def a_worktree_left_behind_is_an_error(base):
    env, repo, commits, answers = setup(base)
    add_bug(env, repo, commits["hit"], commits["base"], 47)
    answer(answers, commits["hit"], "- Important: total off by one — cart.py:45-48 — high")
    shims = os.path.join(base, "shims")
    os.makedirs(shims)
    with open(os.path.join(shims, "git"), "w") as fh:
        fh.write(f'#!/bin/bash\n[ "$3 $4" = "worktree remove" ] && exit 1\nexec {shutil.which("git")} "$@"\n')
    os.chmod(os.path.join(shims, "git"), 0o755)
    out = evals({**env, "PATH": f"{shims}:{env['PATH']}"}, "run", "--model", "codex")
    assert "- Correctness: recall over escapes n/a, over review-caught n/a, no clean case, 1 errors" in out.stdout, \
        f"a removal that fails without saying why still fails the case:\n{out.stdout}"
    assert "couldn't remove the worktree" in out.stderr and "exit 1" in out.stderr, out.stderr


def a_failed_review_is_an_error_not_a_miss(base):
    env, repo, commits, answers = setup(base)
    add_bug(env, repo, commits["hit"], commits["base"], 60)
    add_bug(env, repo, commits["miss"], commits["hit"], 96)
    evals(env, "add", "--checkout", repo, "--sha", commits["clean"], "--base", commits["miss"], "--lens", "Correctness",
          "--goal", "Clean change", "--clean")
    with open(os.path.join(answers, f"{commits['miss']}.out"), "w") as fh:
        fh.write("I looked at cart.py:96 and ran out of time.\n")
    gone = os.path.join(base, "gone")
    shutil.copytree(repo, gone)
    add_bug(env, gone, commits["hit"], commits["base"], 10, lens="Security")
    shutil.rmtree(gone)
    out = evals(env, "run", "--model", "claude")
    assert out.returncode == 0, out
    assert "- Correctness: recall over escapes n/a, over review-caught n/a, no clean case, 3 errors, 0 skipped" in out.stdout, \
        f"a failed model, an answer without ## Found and a clean case that failed are errors:\n{out.stdout}"
    assert "- Security: recall over escapes n/a, over review-caught n/a, no clean case, 0 errors, 1 skipped" in out.stdout, out.stdout
    assert "model unavailable" in out.stderr and "Not logged in" in out.stderr and "no ## Found" in out.stderr and "no checkout" in out.stderr, out.stderr
    assert git(repo, "worktree", "list").count("\n") == 0, "worktrees go even when the review fails"
    no_model = evals({**env, "PATH": "/usr/bin:/bin"}, "run", "--model", "codex")
    assert "- Correctness: recall over escapes n/a, over review-caught n/a, no clean case, 3 errors" in no_model.stdout and "No such file" \
        in no_model.stderr, no_model
    skills = os.path.join(env["HOME"], ".agents", "skills")
    os.unlink(skills)
    os.makedirs(os.path.join(skills, "kit-review"))
    os.symlink(os.path.join(KIT, "skills", "kit-review", "lenses.md"), os.path.join(skills, "kit-review", "lenses.md"))
    with open(os.path.join(skills, "kit-review", "bundle.sh"), "w") as fh:
        fh.write("#!/bin/bash\necho 'no such base' >&2; exit 1\n")
    os.chmod(os.path.join(skills, "kit-review", "bundle.sh"), 0o755)
    answer(answers, commits["miss"], "- Important: x — cart.py:96")
    with open(os.path.join(env["HOME"], ".agents", "review-mining", "evals", "cases.jsonl"), "a") as fh:
        fh.write(json.dumps({**cases(env)[0], "lens": "Renamed lens", "line": 5}) + "\n")
    broken = evals(env, "run", "--model", "codex")
    assert "- Renamed lens: recall over escapes n/a, over review-caught n/a, no clean case, 1 errors" in broken.stdout, broken.stdout
    assert "- Correctness: recall over escapes n/a, over review-caught n/a, no clean case, 3 errors" in broken.stdout and "bundle.sh exit 1" in broken.stderr, broken


def escape(env, repo, at, file="cart.py", line=60, *more, record=True):
    return evals(env, "escape", "--checkout", repo, "--at", at, "--file", file, "--line", str(line), "--lens", "Correctness",
                 "--summary", "total off by one", *(["--record"] if record else []), *more)


def commit_file(repo, path, text, message):
    with open(os.path.join(repo, path), "w") as fh:
        fh.write(text)
    git(repo, "add", path)
    git(repo, "commit", "--quiet", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def push_lines_down(repo):
    """Five lines on top of cart.py, so a line at HEAD is five below where the commit that wrote it put it."""
    text = open(os.path.join(repo, "cart.py")).read()
    commit_file(repo, "cart.py", "".join(f"moved_{n} = {n}\n" for n in range(5)) + text, "Five lines on top")


def merged_feature(repo, commits):
    """A branch of three lines in checkout.py merged the way GitHub does, then a pure rename of the file."""
    git(repo, "switch", "--quiet", "-c", "total-cart", commits["clean2"])
    commit_file(repo, "checkout.py", "total = 0\nfor item in cart:\n    total += item.price - 1\n", "Add the cart total")
    git(repo, "switch", "--quiet", "main")
    git(repo, "merge", "--quiet", "--no-ff", "total-cart", "-m", "Merge pull request #7 from dev/total-cart",
        "-m", "Total the cart")
    merge = git(repo, "rev-parse", "HEAD")
    git(repo, "mv", "checkout.py", "basket.py")
    git(repo, "commit", "--quiet", "-m", "Rename checkout to basket")
    return merge


def records_the_commit_that_last_wrote_a_line(base):
    env, repo, commits, _ = setup(base)
    push_lines_down(repo)
    out = escape(env, repo, "HEAD", "cart.py", 65)
    assert out.returncode == 0 and "eval.py: added a bug case" in out.stdout, out
    found = f"eval.py: {commits['hit'][:12]} hit\n  wrote cart.py:60\n"
    assert found in out.stdout and out.stdout.index(found) < out.stdout.index("added a bug case"), \
        f"it prints the commit, its title, and the place it found, before recording: {out.stdout}"
    (case,) = cases(env)
    assert (case["source"], case["kind"], case["sha"], case["base"], case["file"], case["line"], case["goal"],
            case["lens"], case["summary"]) == ("escape", "bug", commits["hit"], commits["base"], "cart.py", 60, "hit",
                                              "Correctness", "total off by one"), \
        f"the line as it is in that commit, not at --at, where five lines above moved it: {case}"
    assert git(repo, "rev-parse", f"refs/review-evals/{commits['hit']}") == commits["hit"], "pinned like add pins"
    given = escape(env, repo, "HEAD", "cart.py", 105, "--goal", "Count items")
    assert given.returncode == 0 and cases(env)[-1]["goal"] == "Count items" and cases(env)[-1]["sha"] == commits["miss"], given


def blames_at_the_ref_given(base):
    env, repo, commits, _ = setup(base)
    push_lines_down(repo)
    out = escape(env, repo, commits["clean2"], "cart.py", 42)
    assert out.returncode == 0, f"line 42 at clean2 is the hit commit's; at HEAD it's the base commit's, with no parent: {out}"
    (case,) = cases(env)
    assert (case["sha"], case["line"]) == (commits["hit"], 42), case


def only_shows_the_commit_until_told_to_record(base):
    env, repo, commits, _ = setup(base)
    assert add_bug(env, repo, commits["hit"], commits["base"], 47).returncode == 0
    out = escape(env, repo, "HEAD", record=False)
    assert out.returncode == 0 and f"eval.py: {commits['hit'][:12]} hit\n  wrote cart.py:60" in out.stdout, out
    assert "cart.py:47 (Correctness)" in out.stdout, f"it names the cases already at that commit: {out.stdout}"
    assert "not recorded" in out.stdout and "--record" in out.stdout and "added a bug case" not in out.stdout, out.stdout
    assert len(cases(env)) == 1, "nothing written until the commit is checked"


def follows_a_path_git_quotes(base):
    env, repo, commits, _ = setup(base)
    first = commit_file(repo, "café.py", "total = 0\ntotal += 1\n", "Add the café")
    git(repo, "mv", "café.py", "crème \"brûlée\".py")
    git(repo, "commit", "--quiet", "-m", "Rename the café")
    out = escape(env, repo, "HEAD", "crème \"brûlée\".py", 2)
    assert out.returncode == 0 and "wrote café.py:2" in out.stdout, out
    (case,) = cases(env)
    assert (case["sha"], case["file"]) == (first, "café.py"), case


def records_the_merge_commit_with_the_pull_request_title(base):
    env, repo, commits, _ = setup(base)
    merge = merged_feature(repo, commits)
    out = escape(env, repo, "HEAD", "basket.py", 3)
    assert out.returncode == 0, out
    (case,) = cases(env)
    assert (case["sha"], case["base"], case["goal"]) == (merge, commits["clean2"], "Total the cart"), \
        f"the merge commit against its first parent, titled by the PR and not by `Merge pull request`: {case}"
    assert "Total the cart" in out.stdout and "checkout.py:3" in out.stdout, out.stdout
    assert (case["file"], case["line"]) == ("checkout.py", 3), \
        f"the path the merge commit knows, though HEAD renamed the file: {case}"


def a_second_run_adds_nothing(base):
    env, repo, commits, _ = setup(base)
    assert escape(env, repo, "HEAD").returncode == 0
    again = escape(env, repo, "HEAD")
    assert again.returncode == 0 and "that case is already in" in again.stdout, again
    assert len(cases(env)) == 1, cases(env)


def refuses_a_line_it_cant_place(base):
    env, repo, commits, _ = setup(base)
    assert add_bug(env, repo, commits["hit"], commits["base"], 60).returncode == 0
    path = os.path.join(env["HOME"], ".agents", "review-mining", "evals", "cases.jsonl")
    before = open(path).read()
    latin1 = b"caf\xe9.py"  # through the index: macOS refuses the name on disk
    blob = subprocess.run(["git", "-C", repo, "hash-object", "-w", "--stdin"], input=b"total = 0\ntotal += 1\n",
                          capture_output=True, check=True).stdout.decode().strip()
    subprocess.run(["git", "-C", repo, "update-index", "--add", "--index-info"],
                   input=b"100644 blob " + blob.encode() + b"\t" + latin1 + b"\n", check=True)
    git(repo, "commit", "--quiet", "-m", "Add a Latin-1 name")
    unknown_lens = evals(env, "escape", "--checkout", repo, "--at", "HEAD", "--file", "cart.py", "--line", "60",
                         "--lens", "Spelling", "--summary", "s", "--record")
    refused = {
        "a commit with no parent": (escape(env, repo, "HEAD", "cart.py", 5), "has no parent"),
        "a REF that isn't a commit": (escape(env, repo, "no-such-ref"), "isn't a commit"),
        "a file not in REF": (escape(env, repo, "HEAD", "missing.py", 1), "can't blame missing.py:1"),
        "a line past the end": (escape(env, repo, "HEAD", "cart.py", 201), "can't blame cart.py:201"),
        "line 0": (escape(env, repo, "HEAD", "cart.py", 0), "at least 1"),
        "a lens with no heading": (unknown_lens, "isn't a lens heading"),
        "a file name that isn't UTF-8": (escape(env, repo, "HEAD", os.fsdecode(latin1), 2), "isn't UTF-8"),
    }
    for why, (out, reason) in refused.items():
        assert out.returncode == 2 and reason in out.stderr, f"{why} is refused, saying {reason!r}: {out}"
        assert "added a bug case" not in out.stdout and "wrote" not in out.stdout, why
    assert open(path).read() == before, "a refusal writes nothing"
    pinned = git(repo, "for-each-ref", "--format=%(objectname)", "refs/review-evals/").split()
    assert pinned == [commits["hit"]], f"nor pins the commit it found: {pinned}"


def a_failed_pin_writes_nothing(base):
    env, repo, commits, _ = setup(base)
    git(repo, "update-ref", "refs/review-evals", commits["base"])  # a ref where the pins' directory goes
    out = escape(env, repo, "HEAD")
    assert out.returncode != 0 and "couldn't pin" in out.stderr, out
    assert "added a bug case" not in out.stdout and cases(env) == [], "a case whose commit isn't pinned isn't recorded"


for test in kit_home.selected((adds_each_case_once, refuses_cases_it_cant_replay, scores_hits_misses_and_false_alarms,
                               scores_only_what_comes_before_the_suspected_heading,
                               cases_with_the_same_review_share_one_pass, a_worktree_left_behind_is_an_error,
                               a_failed_review_is_an_error_not_a_miss, refuses_a_limit_below_one,
                               records_where_a_bug_came_from, reports_recall_per_source_and_limits_each,
                               records_the_commit_that_last_wrote_a_line, blames_at_the_ref_given,
                               only_shows_the_commit_until_told_to_record, follows_a_path_git_quotes,
                               records_the_merge_commit_with_the_pull_request_title, a_second_run_adds_nothing,
                               refuses_a_line_it_cant_place, a_failed_pin_writes_nothing, a_named_cases_file_takes_the_cases)):
    base = tempfile.mkdtemp(prefix="agents-test-review-eval-")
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
