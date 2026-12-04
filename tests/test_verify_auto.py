#!/usr/bin/env python3
"""Tests for repos/_shared/verify_auto.py. Each test builds a throwaway git repo with fake project-local
tools (node_modules/.bin, .venv/bin, vendor/bin), so results don't depend on what is installed here.

Run: python3 ~/.agents/tests/test_verify_auto.py   (exit 1 on any failure)
"""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

SCRIPT = os.path.expanduser("~/.agents/repos/_shared/verify_auto.py")
MINIMAL_PATH = "/usr/bin:/bin"  # git, but none of the linters or test runners
RESULTS = []


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd,
                          capture_output=True, text=True, check=True)


def write(repo, rel, text, executable=False):
    path = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    if executable:
        os.chmod(path, 0o755)
    return path


def new_repo(base, files):
    """Base commit on trunk with `files`, then a feature branch; the test's edits stay uncommitted."""
    repo = os.path.join(base, "repo")
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "trunk")
    write(repo, ".gitignore", "node_modules/\nvendor/\n.venv/\n")
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "checkout", "-qb", "feature")
    return repo


def verify(repo, path=None, red_check_timeout=None, timeouts=None, **env):
    """`timeouts` lowers verify_auto's timeout constants by name, e.g. {"LINT_TIMEOUT": 1}."""
    inherited = {k: v for k, v in os.environ.items() if k not in ("XDEBUG_MODE", "PHP_INI_SCAN_DIR")}
    env = {**inherited, **({"PATH": path} if path else {}), **env}
    args = [sys.executable, SCRIPT]
    timeouts = {**(timeouts or {}), **({"RED_CHECK_TIMEOUT": red_check_timeout} if red_check_timeout else {})}
    if timeouts:
        lowered = ("import importlib.util, sys\n"
                   f"spec = importlib.util.spec_from_file_location('verify_auto', {SCRIPT!r})\n"
                   "module = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(module)\n"
                   + "".join(f"module.{name} = {value}\n" for name, value in timeouts.items())
                   + "sys.exit(module.main())")
        args = [sys.executable, "-c", lowered]
    proc = subprocess.run(args, cwd=repo, capture_output=True, text=True, env=env, timeout=120)
    return proc.returncode, proc.stdout + proc.stderr


def lines(out, prefix):
    return [l for l in out.splitlines() if l.startswith(prefix)]


def test(fn):
    base = tempfile.mkdtemp(prefix="agents-verify-auto-")
    try:
        fn(base)
        RESULTS.append((fn.__name__, None))
    except Exception:  # noqa: BLE001 - report every failure, keep going
        RESULTS.append((fn.__name__, traceback.format_exc(limit=2)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# --- tests ------------------------------------------------------------------------------------
def no_changes_is_nothing_to_check(base):
    repo = new_repo(base, {"app.py": "x = 1\n"})
    code, out = verify(repo)
    assert code == 0 and "ran: nothing to check: no changed files" in out, out


def unsupported_files_only(base):
    repo = new_repo(base, {"README.md": "a\n"})
    write(repo, "README.md", "a\nb\n")
    code, out = verify(repo)
    assert code == 0 and "ran: nothing to check: no supported file types" in out, out


def eslint_reports_only_changed_lines(base):
    repo = new_repo(base, {"package.json": "{}\n", "src/app.js": "a;\nb;\nc;\n"})
    write(repo, "src/app.js", "a;\nchanged;\nc;\n")
    app = os.path.realpath(os.path.join(repo, "src/app.js"))
    write(repo, "node_modules/.bin/eslint", f"""#!/bin/sh
cat <<'EOF'
[{{"filePath": "{app}", "messages": [
  {{"line": 1, "severity": 2, "ruleId": "old-rule", "message": "old problem"}},
  {{"line": 2, "severity": 2, "ruleId": "no-undef", "message": "new problem"}},
  {{"line": 2, "severity": 1, "ruleId": "semi", "message": "new warning"}}]}}]
EOF
exit 1
""", executable=True)
    code, out = verify(repo)
    assert code == 1, out
    assert lines(out, "error: ") == ["error: src/app.js:2 [eslint no-undef] new problem"], out
    assert lines(out, "warning: ") == ["warning: src/app.js:2 [eslint semi] new warning"], out
    assert "ran: eslint on 1 changed files" in out, out
    assert "skipped: JS related tests (neither vitest nor jest" in out, out


def eslint_missing_is_skipped(base):
    repo = new_repo(base, {"package.json": "{}\n", "app.ts": "a;\n"})
    write(repo, "app.ts", "b;\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0, out
    assert "skipped: eslint (eslint not installed in node_modules/.bin or PATH)" in out, out
    assert not lines(out, "error: "), out


def vitest_failure_is_error(base):
    repo = new_repo(base, {"package.json": '{"devDependencies": {"vitest": "^2"}}\n', "src/sum.js": "a;\n"})
    write(repo, "src/sum.js", "b;\n")
    write(repo, "node_modules/.bin/vitest", """#!/bin/sh
echo "$@" > "$(dirname "$0")/args"
echo " FAIL  src/sum.test.js > sum > adds"
exit 1
""", executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 1, out
    assert "error: [vitest] FAIL  src/sum.test.js > sum > adds" in out, out
    args = open(os.path.join(repo, "node_modules/.bin/args")).read().split()
    assert args[:2] == ["related", "--run"] and "src/sum.js" in args, args


def vitest_dependency_not_installed_is_not_run(base):
    repo = new_repo(base, {"package.json": '{"devDependencies": {"vitest": "^2"}}\n', "src/sum.js": "a;\n"})
    write(repo, "src/sum.js", "b;\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and "not run: vitest related tests (vitest not installed in node_modules/.bin)" in out, out


def ruff_reports_only_changed_lines(base):
    repo = new_repo(base, {"pyproject.toml": "", "pkg/mod.py": "a = 1\nb = 2\n"})
    write(repo, "pkg/mod.py", "a = 1\nb = 3\n")
    mod = os.path.realpath(os.path.join(repo, "pkg/mod.py"))
    write(repo, ".venv/bin/ruff", f"""#!/bin/sh
cat <<'EOF'
[{{"filename": "{mod}", "location": {{"row": 1, "column": 1}}, "code": "F401", "message": "old"}},
 {{"filename": "{mod}", "location": {{"row": 2, "column": 1}}, "code": "F821", "message": "undefined name"}}]
EOF
exit 1
""", executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 1, out
    assert lines(out, "error: ") == ["error: pkg/mod.py:2 [ruff F821] undefined name"], out
    assert "skipped: pytest (no related test_<module>.py" in out, out


def committed_branch_work_is_checked(base):
    repo = new_repo(base, {"pyproject.toml": "", "pkg/mod.py": "a = 1\n"})
    write(repo, "pkg/mod.py", "a = 1\nb = c\n")
    git(repo, "commit", "-qam", "work")
    mod = os.path.realpath(os.path.join(repo, "pkg/mod.py"))
    write(repo, ".venv/bin/ruff", f"""#!/bin/sh
echo '[{{"filename": "{mod}", "location": {{"row": 2, "column": 5}}, "code": "F821", "message": "undefined name"}}]'
exit 1
""", executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 1 and "error: pkg/mod.py:2 [ruff F821] undefined name" in out, out


def pytest_runs_related_tests(base):
    repo = new_repo(base, {"pkg/mod.py": "a = 1\n", "tests/test_mod.py": "def test_a(): pass\n",
                           "tests/test_other.py": "def test_b(): pass\n"})
    write(repo, "pkg/mod.py", "a = 2\n")
    write(repo, ".venv/bin/pytest", """#!/bin/sh
echo "$@" > "$(dirname "$0")/args"
echo "FAILED tests/test_mod.py::test_a - assert 2 == 1"
exit 1
""", executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 1 and "error: [pytest] FAILED tests/test_mod.py::test_a - assert 2 == 1" in out, out
    assert "skipped: ruff (ruff not installed in .venv/bin or venv/bin or PATH)" in out, out
    assert open(os.path.join(repo, ".venv/bin/args")).read().split() == ["-q", "tests/test_mod.py"]
    assert [l for l in lines(out, "skipped: diff coverage (") if "#!/bin/sh" in l], \
        "a shell launcher with no venv python beside it leaves the Python unknown:\n" + out


def php_lint_catches_syntax_error(base):
    if not shutil.which("php"):
        raise AssertionError("php not installed; this test needs a real php binary")
    repo = new_repo(base, {"composer.json": "{}\n", "src/Good.php": "<?php\n$a = 1;\n"})
    write(repo, "src/Good.php", "<?php\n$a = 2;\n")
    write(repo, "src/Bad.php", "<?php\nfunction (\n")
    code, out = verify(repo)
    assert code == 1, out
    errors = lines(out, "error: ")
    assert len(errors) == 1 and errors[0].startswith("error: src/Bad.php [php -l]") and "Parse error" in errors[0], out
    assert "skipped: phpcs (phpcs not installed in vendor/bin)" in out, out


def phpunit_runs_related_test_and_reports_failures(base):
    repo = new_repo(base, {"composer.json": "{}\n", "src/Foo.php": "<?php\n", "tests/unit/FooTest.php": "<?php\n",
                           "tests/unit/BarTest.php": "<?php\n"})
    write(repo, "src/Foo.php", "<?php\n$a = 1;\n")
    write(repo, "vendor/bin/phpunit", """#!/bin/sh
echo "$@" > "$(dirname "$0")/args"
while [ $# -gt 0 ]; do [ "$1" = "--log-junit" ] && junit="$2"; shift; done
cat > "$junit" <<'EOF'
<testsuites><testsuite><testcase class="FooTest" name="test_a"><failure>boom</failure></testcase>
<testcase class="FooTest" name="test_b"/></testsuite></testsuites>
EOF
exit 1
""", executable=True)
    code, out = verify(repo)
    assert code == 1 and "error: [phpunit] FooTest::test_a fails" in out, out
    assert "ran: phpunit --filter FooTest: 2 tests, 1 failing" in out, out
    assert open(os.path.join(repo, "vendor/bin/args")).read().split()[:2] == ["--filter", "/(FooTest)/"]


def phpunit_that_cannot_start_is_not_run(base):
    repo = new_repo(base, {"src/Foo.php": "<?php\n", "tests/FooTest.php": "<?php\n"})
    write(repo, "src/Foo.php", "<?php\n$a = 1;\n")
    write(repo, "vendor/bin/phpunit", "#!/bin/sh\necho 'Error establishing a database connection'\nexit 1\n",
          executable=True)
    code, out = verify(repo)
    assert code == 0, out
    assert "not run: phpunit (no JUnit report, PHPUnit did not start (exit 1))" in out.splitlines(), out
    assert "    Error establishing a database connection" in out.splitlines(), "the tool's output, indented:\n" + out


def shell_and_go_without_tools_are_skipped(base):
    repo = new_repo(base, {"run.sh": "echo a\n", "main.go": "package main\n"})
    write(repo, "run.sh", "echo b\n")
    write(repo, "main.go", "package main\n\nfunc main() {}\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0, out
    assert "skipped: shellcheck (shellcheck not installed in PATH)" in out, out
    assert "skipped: go (no go.mod at the repo root)" in out, out


def related_runs_without_a_verdict_are_not_run(base):
    def case(why, files, edits, fakes, path=MINIMAL_PATH, timeouts=None):
        repo = os.path.join(base, why.replace(" ", "-"))
        shutil.move(new_repo(base, files), repo)
        for rel, text in edits.items():
            write(repo, rel, text)
        for rel, text in fakes.items():
            write(base if rel.startswith("bin/") else repo, rel, text, executable=True)
        return verify(repo, path, timeouts=timeouts)

    hang = "#!/bin/sh\nsleep 30 & wait\n"
    vitest = {"package.json": '{"devDependencies": {"vitest": "^2"}}\n', "src/sum.js": "a;\n"}
    def output_below(out, line):
        """The indented lines under a `not run:` line: the tool's own output, which no reader of the verdict takes."""
        rest = out.splitlines()[out.splitlines().index(line) + 1:]
        return "\n".join(rest[:next((i for i, l in enumerate(rest) if not l.startswith("    ")), len(rest))])

    for why, fake, timeouts, reason, detail in (
            ("a vitest that can't start", "#!/no/such/interpreter\n", None, "did not start", "not found"),
            ("a vitest that hangs", hang, {"TEST_TIMEOUT": 1}, "timed out", "timed out after 1s")):
        code, out = case(why, vitest, {"src/sum.js": "b;\n"}, {"node_modules/.bin/vitest": fake}, timeouts=timeouts)
        assert code == 0 and lines(out, "not run: ") == [f"not run: vitest related tests ({reason})"], f"{why}:\n{out}"
        assert detail in output_below(out, f"not run: vitest related tests ({reason})"), f"{why}:\n{out}"
        assert not lines(out, "ran: vitest"), f"{why}:\n{out}"
    code, out = case("a vitest that finds no tests", vitest, {"src/sum.js": "b;\n"},
                     {"node_modules/.bin/vitest": "#!/bin/sh\necho 'No test files found, exiting with code 0'\n"})
    assert code == 0 and "ran: vitest tests related to 1 changed files: exit 0" in out and "not run:" not in out, out

    php = {"src/Foo.php": "<?php\n", "tests/FooTest.php": "<?php\n"}
    php_edit = {"src/Foo.php": "<?php\n$a = 1;\n"}
    junit = ('while [ $# -gt 0 ]; do [ "$1" = "--log-junit" ] && junit="$2"; shift; done\n'
             """echo '<testsuites><testsuite><testcase class="FooTest" name="test_a"><failure>boom</failure></testcase>"""
             """</testsuite></testsuites>' > "$junit"\n""")
    code, out = case("no phpunit", php, php_edit, {})
    assert code == 0 and "not run: phpunit (phpunit not installed in vendor/bin)" in out, out
    code, out = case("a phpunit that hangs", php, php_edit, {"vendor/bin/phpunit": hang}, timeouts={"TEST_TIMEOUT": 1})
    assert code == 0 and lines(out, "not run: ") == ["not run: phpunit (timed out)"], out
    assert "timed out after 1s" in output_below(out, "not run: phpunit (timed out)"), out
    code, out = case("a phpunit that hangs after its report", php, php_edit,
                     {"vendor/bin/phpunit": "#!/bin/sh\n" + junit + "sleep 30 & wait\n"}, timeouts={"TEST_TIMEOUT": 1})
    assert lines(out, "not run: ") == ["not run: phpunit (timed out)"], out
    assert code == 1 and "error: [phpunit] FooTest::test_a fails" in out, "the report's failures still count:\n" + out
    assert not lines(out, "ran: phpunit"), out
    code, out = case("no related php test", {"src/Foo.php": "<?php\n"}, php_edit, {})
    assert code == 0 and "skipped: phpunit (no related FooTest.php" in out and "not run:" not in out, out

    py = {"pkg/mod.py": "a = 1\n", "tests/test_mod.py": "def test_a(): pass\n"}
    py_edit = {"pkg/mod.py": "a = 2\n"}
    code, out = case("no pytest", py, py_edit, {})
    assert code == 0 and "not run: pytest (pytest not installed in .venv/bin or venv/bin or PATH)" in out, out
    for status in (3, 4):  # an internal error, a usage error
        noisy = f"#!/bin/sh\necho 'INTERNALERROR> boom'\necho 'ran: every test'\necho 'not run: nothing'\nexit {status}\n"
        code, out = case(f"pytest exit {status}", py, py_edit, {".venv/bin/pytest": noisy})
        assert code == 0 and lines(out, "not run: ") == [f"not run: pytest (exit {status})"], out
        assert output_below(out, f"not run: pytest (exit {status})") == \
            "    INTERNALERROR> boom\n    ran: every test\n    not run: nothing", "the tool's lines pose as no verdict:\n" + out
        assert not lines(out, "ran: pytest") and not lines(out, "ran: every"), out
    code, out = case("a pytest that can't start", py, py_edit, {".venv/bin/pytest": "#!/no/such/interpreter\n"})
    assert code == 0 and lines(out, "not run: ") == ["not run: pytest (did not start)"], out
    assert "not found" in output_below(out, "not run: pytest (did not start)") and not lines(out, "ran: pytest"), out
    code, out = case("no related python test", {"pkg/mod.py": "a = 1\n"}, py_edit, {})
    assert code == 0 and "skipped: pytest (no related test_<module>.py" in out and "not run:" not in out, out

    go = {"go.mod": "module example.com/m\n", "main.go": "package main\n"}
    go_edit = {"main.go": "package main\n\nfunc main() {}\n"}
    code, out = case("no go with a test file", {**go, "main_test.go": "package main\n"}, go_edit, {})
    assert code == 0 and "not run: go test (go not installed in PATH)" in out, out
    assert "skipped: go vet (go not installed in PATH)" in out, out
    code, out = case("no go and no test file", go, go_edit, {})
    assert code == 0 and "skipped: go vet / go test (go not installed in PATH)" in out and "not run:" not in out, out
    code, out = case("no go and a test file in another package", {**go, "other/x_test.go": "package other\n"}, go_edit, {})
    assert code == 0 and "skipped: go vet / go test (go not installed in PATH)" in out and "not run:" not in out, out
    fake_go = '#!/bin/sh\ncase "$1" in vet) exit 0;; test) {test};; esac\n'
    code, out = case("a go test that hangs", go, go_edit, {"bin/go": fake_go.format(test="sleep 30 & wait")},
                     path=f"{base}/bin:{MINIMAL_PATH}", timeouts={"TEST_TIMEOUT": 1})
    assert code == 0 and lines(out, "not run: ") == ["not run: go test (timed out)"], out
    assert "timed out after 1s" in output_below(out, "not run: go test (timed out)") and lines(out, "ran: go vet"), out
    code, out = case("a go test that can't start", go, go_edit,
                     {"bin/go": fake_go.format(test="echo 'go: cannot find GOROOT'; exit 127")}, path=f"{base}/bin:{MINIMAL_PATH}")
    assert code == 0 and lines(out, "not run: ") == ["not run: go test (did not start)"], out
    assert output_below(out, "not run: go test (did not start)") == "    go: cannot find GOROOT", out
    assert lines(out, "ran: go vet") and not lines(out, "ran: go test"), out
    code, out = case("a go test with no test files", go, go_edit,
                     {"bin/go": fake_go.format(test="echo '?   example.com/m [no test files]'")}, path=f"{base}/bin:{MINIMAL_PATH}")
    assert code == 0 and "ran: go test ./.: exit 0" in out and "not run:" not in out, out


# --- red check: the changed tests run on a pristine merge-base copy, where at least one must fail ----------------
# The fakes tell the base from the change by reading the source file in their cwd: only the change says "fixed".
FAKE_NPM = """#!/bin/sh
echo "$(pwd -P) $* CI=$CI" >> "$(dirname "$0")/calls"
[ -f src/sum.test.js ] || {{ echo "src/sum.test.js: no such file"; exit 1; }}
if grep -q fixed src/sum.js; then echo "  1 passing"; exit 0; fi
{base}
"""
MOCHA_FAILING = 'echo "  1 failing"; exit 1'
JS_BASE = {"package.json": '{"scripts": {"test": "mocha"}}\n', "src/sum.js": "a;\n"}


def js_change(base, files=JS_BASE, on_base=MOCHA_FAILING):
    """A change to src/sum.js with a new src/sum.test.js; PATH has a fake npm and no vitest or jest."""
    repo = new_repo(base, files)
    write(repo, "src/sum.js", "fixed;\n")
    write(repo, "src/sum.test.js", "test;\n")
    write(base, "bin/npm", FAKE_NPM.format(base=on_base), executable=True)
    return repo, f"{base}/bin:{MINIMAL_PATH}"


def npm_calls(base):
    path = os.path.join(base, "bin/calls")
    return open(path).read().splitlines() if os.path.exists(path) else []


def npm_test_red_check_runs_changed_tests_on_the_base(base):
    repo, path = js_change(base)
    write(repo, "node_modules/lodash/index.js", "x;\n")  # an ordinary installed package is a directory, not a link
    code, out = verify(repo, path)
    assert code == 0, out
    assert "skipped: JS related tests (neither vitest nor jest" in out, out
    assert [l for l in lines(out, "ran: red check: ") if "npm test" in l and "src/sum.test.js" in l], out
    calls = npm_calls(base)
    assert len(calls) == 2, calls
    assert calls[0] == f"{os.path.realpath(repo)} test -- src/sum.test.js CI=true", calls
    copy = calls[1].split()[0]
    assert "agents-red-" in copy and calls[1].endswith(" test -- src/sum.test.js CI=true"), calls
    assert not os.path.exists(copy), "the pristine copy was left behind"


def npm_test_red_check_errors_when_tests_pass_on_the_base(base):
    repo, path = js_change(base, on_base='echo "  1 passing"; exit 0')
    code, out = verify(repo, path)
    assert code == 1, out
    errors = [l for l in lines(out, "error: ") if "[red check]" in l]
    assert len(errors) == 1 and "src/sum.test.js" in errors[0] and "pass without your change" in errors[0], out
    assert not lines(out, "ran: red check"), out


def npm_test_red_check_without_failure_summary_is_skipped(base):
    repo, path = js_change(base, on_base="echo 'Error: Cannot find module mocha'; exit 1")
    code, out = verify(repo, path)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "no test failure summary" in l], out
    assert not lines(out, "ran: red check") and not lines(out, "error: "), out


def npm_placeholder_or_missing_test_script_is_skipped(base):
    placeholder = '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}\n'
    repo, path = js_change(base, {**JS_BASE, "package.json": placeholder})
    code, out = verify(repo, path)
    assert code == 0 and [l for l in lines(out, "skipped: red check (") if "no test script" in l], out
    write(repo, "package.json", "{}\n")
    code, out = verify(repo, path)
    assert code == 0 and [l for l in lines(out, "skipped: red check (") if "no test script" in l], out
    assert npm_calls(base) == [], npm_calls(base)


def npm_test_red_check_hanging_runner_is_skipped(base):
    repo, path = js_change(base, on_base="exec sleep 30")
    code, out = verify(repo, path, red_check_timeout=1)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "timed out after 1s" in l], out
    calls = npm_calls(base)
    assert len(calls) == 2 and "agents-red-" in calls[1], calls
    assert not os.path.exists(calls[1].split()[0]), "the pristine copy was left behind after the timeout"


def npm_test_red_check_skips_workspace_links(base):
    repo, path = js_change(base, {**JS_BASE, "packages/lib/index.js": "lib;\n"})
    os.makedirs(os.path.join(repo, "node_modules/@acme"))
    os.symlink("../../packages/lib", os.path.join(repo, "node_modules/@acme/lib"))
    code, out = verify(repo, path)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "@acme/lib" in l], out
    assert not [c for c in npm_calls(base) if "agents-red-" in c], npm_calls(base)


def npm_test_red_check_skips_tests_failing_in_the_working_tree(base):
    repo, path = js_change(base)
    write(base, "bin/npm", '#!/bin/sh\necho "$*" >> "$(dirname "$0")/calls"\necho "  1 failing"; exit 1\n',
          executable=True)
    code, out = verify(repo, path)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "working tree" in l], out
    assert len(npm_calls(base)) == 1, npm_calls(base)


def npm_test_red_check_without_npm_is_skipped(base):
    repo, _ = js_change(base)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "skipped: red check (") if "npm not on PATH" in l], out


def npm_test_red_check_follows_links_that_stay_in_node_modules(base):
    repo, path = js_change(base, {**JS_BASE, "packages/app/index.js": "app;\n"})
    write(repo, "node_modules/.pnpm/lodash@4/node_modules/lodash/index.js", "x;\n")
    os.symlink(".pnpm/lodash@4/node_modules/lodash", os.path.join(repo, "node_modules/lodash"))
    code, out = verify(repo, path)
    assert code == 0 and [l for l in lines(out, "ran: red check: ") if "npm test" in l], out
    os.makedirs(os.path.join(repo, "packages/web/node_modules/@acme"))
    os.symlink("../../../app", os.path.join(repo, "packages/web/node_modules/@acme/app"))
    code, out = verify(repo, path)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "packages/web/node_modules/@acme/app" in l], \
        "a package's own node_modules can link a workspace package too:\n" + out
    write(repo, "packages/web/node_modules/.gitkeep", "")
    git(repo, "add", "-f", "packages/web/node_modules/.gitkeep")
    code, out = verify(repo, path)
    assert [l for l in lines(out, "skipped: red check (") if "packages/web/node_modules/@acme/app" in l], \
        "a node_modules with a tracked .gitkeep is listed by its children:\n" + out


def js_failure_summary_matches_the_runners_failure_lines(base):
    spec = importlib.util.spec_from_file_location("verify_auto", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    red = ["Tests:       1 failed, 2 passed, 3 total", "Test Suites: 1 failed, 1 total", " Test Files  1 failed (1)",
           "      Tests  1 failed | 4 passed (5)", "  2 failing", "# fail 1", "ℹ fail 3",
           "\x1b[1mTests:\x1b[22m       \x1b[1m\x1b[31m1 failed\x1b[39m\x1b[22m, 1 total"]
    green = ["Tests:       0 failed, 2 passed", "  0 failing", "# fail 0", "ℹ fail 0", "Error: 1 failed to load"]
    summary = lambda line: module.JS_FAILURE_SUMMARY.search(module.ANSI_COLOR.sub("", line))  # noqa: E731
    assert [l for l in red if not summary(l)] == [], "missed failure summaries"
    assert [l for l in green if summary(l)] == [], "lines that are not a failure summary"


# The related run (no --junitxml) passes; the red-check run records what it saw and writes a JUnit report.
FAKE_PYTEST = """#!/bin/sh
bin=$(dirname "$0")
junit=""
for a in "$@"; do case "$a" in --junitxml=*) junit="${{a#--junitxml=}}";; esac; done
[ -z "$junit" ] && exit {related_exit}
{{ pwd -P; echo "$PYTHONPATH"; echo "$*"; cat tests/conftest.py; echo "bytecode=$PYTHONDONTWRITEBYTECODE"; cat tests/test_mod.py; }} > "$bin/red"
if grep -q fixed src/pkg/mod.py; then case=''; else case='{on_base}'; fi
echo "<testsuites><testsuite>$case</testsuite></testsuites>" > "$junit"
[ -z "$case" ]
"""
FAILING_CASE = '<testcase classname="tests.test_mod" name="test_a"><failure message="assert 1 == 2"/></testcase>'
PY_BASE = {"src/pkg/__init__.py": "", "src/pkg/mod.py": "a = 1\n", "tests/conftest.py": "",
           "tests/test_mod.py": "def test_a(): pass\n"}


def py_change(base, on_base=FAILING_CASE, related_exit=0, with_pytest=True):
    """A fix in src/pkg/mod.py with an edited tests/test_mod.py, a new tests/test_extra.py and an edited conftest."""
    repo = new_repo(base, PY_BASE)
    write(repo, "src/pkg/mod.py", "a = 2  # fixed\n")
    write(repo, "tests/test_mod.py", "def test_a(): assert True\n")
    write(repo, "tests/test_extra.py", "def test_b(): pass\n")
    write(repo, "tests/conftest.py", "# new fixture\n")
    if with_pytest:
        write(repo, ".venv/bin/pytest", FAKE_PYTEST.format(on_base=on_base, related_exit=related_exit), executable=True)
    return repo


def red_run(repo):
    path = os.path.join(repo, ".venv/bin/red")
    return open(path).read().splitlines() if os.path.exists(path) else None


def pytest_red_check_runs_changed_tests_on_the_base(base):
    repo = py_change(base)
    code, out = verify(repo, MINIMAL_PATH, PYTHONPATH="/already/set")
    assert code == 0, out
    assert [l for l in lines(out, "ran: red check: ") if "pytest" in l], out
    copy, pythonpath, args, conftest, bytecode, test_mod = red_run(repo)
    assert "agents-red-" in copy and not os.path.exists(copy), copy
    entries = pythonpath.split(os.pathsep)
    assert [os.path.realpath(e) for e in entries[:2]] == [copy, os.path.join(copy, "src")], pythonpath
    assert entries[2:] == ["/already/set"], pythonpath
    assert args.split()[:3] == ["-q", "-o", "cache_dir=.agents-red-cache"] and args.split()[3].startswith("--junitxml="), args
    assert args.split()[4:] == ["tests/test_extra.py", "tests/test_mod.py"], args
    assert conftest == "# new fixture", "the changed conftest.py was not copied in"
    assert test_mod == "def test_a(): assert True", "the edited test ran in its base version"
    assert bytecode == "bytecode=1", "the run on the base may write __pycache__ through the linked dirs"


def pytest_red_check_errors_when_tests_pass_on_the_base(base):
    repo = py_change(base, on_base='<testcase classname="tests.test_mod" name="test_a"/>')
    write(repo, ".venv/bin/pytest", open(os.path.join(repo, ".venv/bin/pytest")).read().replace(
        "grep -q fixed src/pkg/mod.py", "false").replace('[ -z "$case" ]', "exit 0"), executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 1, out
    errors = [l for l in lines(out, "error: ") if "[red check]" in l]
    assert len(errors) == 1 and "tests/test_mod.py" in errors[0] and "pass without your change" in errors[0], out
    assert not lines(out, "ran: red check"), out


def pytest_red_check_counts_a_collection_error(base):
    repo = py_change(base, on_base='<testcase classname="" name="tests.test_mod">'
                                   '<error message="collection failure">ImportError: cannot import name b</error></testcase>')
    write(repo, ".venv/bin/pytest", open(os.path.join(repo, ".venv/bin/pytest")).read().replace(
        '[ -z "$case" ]', '[ -z "$case" ] || exit 2'), executable=True)  # pytest's exit status on a collection error
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "ran: red check: ") if "pytest" in l], out


def pytest_red_check_with_empty_report_is_skipped(base):
    repo = py_change(base, on_base="")
    write(repo, ".venv/bin/pytest", open(os.path.join(repo, ".venv/bin/pytest")).read().replace(
        '[ -z "$case" ]', "exit 5"), executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "pytest" in l and "no test cases" in l], out
    assert not lines(out, "ran: red check") and not lines(out, "error: "), out


def pytest_red_check_without_pytest_is_skipped(base):
    repo = py_change(base, with_pytest=False)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "pytest not installed" in l], out


def pytest_red_check_skips_tests_failing_in_the_working_tree(base):
    repo = py_change(base, related_exit=1)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 1 and "error: [pytest] related tests failed" in out, out
    assert [l for l in lines(out, "skipped: red check (") if "working tree" in l], out
    assert red_run(repo) is None, "the red check ran although the changed tests fail with the change"


def pytest_red_check_copy_build_error_is_skipped(base):
    repo = py_change(base)
    unreadable = os.path.join(repo, "tests/test_extra.py")
    os.chmod(unreadable, 0)
    try:
        code, out = verify(repo, MINIMAL_PATH)
    finally:
        os.chmod(unreadable, 0o644)
    assert code == 0, out
    assert [l for l in lines(out, "skipped: red check (") if "pristine copy" in l], out
    assert red_run(repo) is None and not lines(out, "ran: red check"), out


def pytest_red_check_without_a_conclusive_case_is_skipped(base):
    skipped = '<testcase classname="tests.test_mod" name="test_a"><skipped message="needs a db"/></testcase>'
    passed = '<testcase classname="tests.test_mod" name="test_a"/>'
    for on_base, exit_code, why in [(skipped, "exit 0", "every case skipped"),
                                    (passed, "exit 3", "an internal error after a passing case")]:
        repo = py_change(base, on_base=on_base)
        write(repo, ".venv/bin/pytest", open(os.path.join(repo, ".venv/bin/pytest")).read().replace(
            "grep -q fixed src/pkg/mod.py", "false").replace('[ -z "$case" ]', exit_code), executable=True)
        code, out = verify(repo, MINIMAL_PATH)
        assert code == 0 and [l for l in lines(out, "skipped: red check (") if "pytest" in l], f"{why}:\n{out}"
        assert not lines(out, "error: "), f"{why} is not a test that can't fail:\n{out}"
        shutil.rmtree(repo)


def pytest_red_check_hanging_runner_is_skipped(base):
    repo = py_change(base)
    write(repo, ".venv/bin/pytest", open(os.path.join(repo, ".venv/bin/pytest")).read().replace(
        "if grep -q fixed", "pwd -P > \"$bin/red\"; sleep 30 & wait\nif grep -q fixed"),
        executable=True)
    start = time.time()
    code, out = verify(repo, MINIMAL_PATH, red_check_timeout=1)
    assert code == 0 and [l for l in lines(out, "skipped: red check (") if "timed out after 1s" in l], out
    # Killing only the runner leaves its child holding the output pipe, so verify would wait the full 30 s for it.
    assert time.time() - start < 15, f"the runner's child outlived the timeout ({time.time() - start:.0f}s)"
    copy = red_run(repo)[0]
    assert "agents-red-" in copy and not os.path.exists(copy), "the pristine copy was left behind after the timeout"


def pytest_red_check_on_committed_work_and_ignored_files(base):
    repo = py_change(base)
    write(repo, ".gitignore", "node_modules/\nvendor/\n.venv/\n_version.py\n")
    write(repo, "src/pkg/_version.py", "v = 1\n")  # generated, ignored: the copy needs it to import the package
    write(repo, ".venv/bin/pytest", open(os.path.join(repo, ".venv/bin/pytest")).read().replace(
        "if grep -q fixed", "[ -f src/pkg/_version.py ] || exit 4\nif grep -q fixed"), executable=True)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fix")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "ran: red check: ") if "pytest" in l], out


def pytest_red_check_ignores_test_support_without_code(base):
    repo = new_repo(base, PY_BASE)
    write(repo, ".venv/bin/pytest", FAKE_PYTEST.format(on_base=FAILING_CASE, related_exit=0), executable=True)
    write(repo, "tests/helpers.py", "def make(): pass\n")
    write(repo, "tests/test_mod.py", "def test_a(): assert True\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and "red check" not in out and red_run(repo) is None, out


def red_check_needs_tests_and_code_of_the_stack(base):
    repo = new_repo(base, {**PY_BASE, **JS_BASE, "src/sum.test.js": "test;\n"})
    write(repo, ".venv/bin/pytest", FAKE_PYTEST.format(on_base=FAILING_CASE, related_exit=0), executable=True)
    write(base, "bin/npm", FAKE_NPM.format(base=MOCHA_FAILING), executable=True)
    path = f"{base}/bin:{MINIMAL_PATH}"
    write(repo, "tests/test_mod.py", "def test_a(): assert True\n")
    write(repo, "src/sum.test.js", "test2;\n")
    code, out = verify(repo, path)
    assert code == 0 and "red check" not in out, "tests-only change:\n" + out
    git(repo, "checkout", "--", ".")
    write(repo, "src/pkg/mod.py", "a = 2  # fixed\n")
    write(repo, "src/sum.js", "fixed;\n")
    code, out = verify(repo, path)
    assert code == 0 and "red check" not in out, "code-only change:\n" + out
    assert red_run(repo) is None and npm_calls(base) == [], (red_run(repo), npm_calls(base))


# vendor/bin is copied into the pristine copy, so the fake records each call outside the repo: cwd, args, XDEBUG_MODE
# and the test class's last line. Like PHPUnit, it writes an existing result cache unless --do-not-cache-result, and
# the file attributes of its JUnit report are absolute (@ROOT@ is the directory it runs in).
FAKE_PHPUNIT = """#!/bin/sh
all="$*"
echo "$(pwd -P)|$all|${{XDEBUG_MODE:-}}|$(tail -1 tests/unit/FooTest.php)" >> "{calls}"
case "$all" in *--do-not-cache-result*) ;; *) [ -e .phpunit.result.cache ] && echo "results from $(pwd -P)" >> .phpunit.result.cache;; esac
while [ $# -gt 0 ]; do case "$1" in --log-junit) junit="$2";; --coverage-clover) clover="$2";; esac; shift; done
{body}
if grep -q fixed src/Foo.php; then cases='{fixed}'; else cases='{on_base}'; fi
cases=$(printf '%s' "$cases" | sed "s|@ROOT@|$(pwd -P)|g")
printf '%s\\n' "<testsuites><testsuite>$cases</testsuite></testsuites>" > "$junit"
case "$cases" in *"<!--exit 2-->"*) exit 2;; *"<!--exit 1-->"*|*"<failure"*|*"<error"*) exit 1;; esac
"""
FOO_TEST = r'class="App\Tests\FooTest" classname="App.Tests.FooTest" file="@ROOT@/tests/unit/FooTest.php"'
PHP_PASSING = f'<testcase {FOO_TEST} name="testA"/>'
PHP_FAILING = f'<testcase {FOO_TEST} name="testA"><failure>boom</failure></testcase>'
PHP_ERROR = f'<testcase {FOO_TEST} name="testB"><error>Class "App\\Bar" not found</error></testcase>'
PHP_SKIPPED = f'<testcase {FOO_TEST} name="testC"><skipped/></testcase>'
# A data provider that throws: PHPUnit 9.6 reports a case named Error with no class or file, under a suite per method.
PHPUNIT_VERSION = "vendor/phpunit/phpunit/src/Runner/Version.php"
INHERITED_FAILING = (r'<testsuite name="App\Tests\FooTest" file="@ROOT@/tests/unit/FooTest.php"><testcase '
                     r'class="App\Tests\FooTest" file="@ROOT@/tests/unit/FooTestCase.php" name="testInherited">'
                     r'<failure>boom</failure></testcase></testsuite>')  # PHPUnit 10: the method's declaring file
PROVIDER_ERROR = (r'<testsuite name="App\Tests\FooTest" file="@ROOT@/tests/unit/FooTest.php">' + PHP_PASSING +
                  r'<testsuite name="App\Tests\FooTest::testNew"><testcase name="Error">'
                  r'<error>Class "App\NewThing" not found</error></testcase></testsuite></testsuite>')
OTHER_FAILING = (r'<testcase class="App\Tests\OtherFooTest" file="@ROOT@/tests/unit/OtherFooTest.php" name="testB">'
                 r'<error>Class "App\Bar" not found</error></testcase>')
# Another FooTest in another namespace: its class name ends like the changed one's.
INTEGRATION_FAILING = (r'<testcase class="App\Tests\Integration\FooTest" file="@ROOT@/tests/integration/FooTest.php" '
                       r'name="testD"><failure>needs a database</failure></testcase>')
PHP_BASE = {".gitignore": "vendor/\n.phpunit.result.cache\n", "composer.json": "{}\n", "src/Foo.php": "<?php\n",
            "tests/unit/FooTest.php": "<?php\n"}


def php_change(base, on_base=PHP_FAILING, fixed=PHP_PASSING, body=":", files=PHP_BASE):
    """A fix in src/Foo.php with an edited tests/unit/FooTest.php, and a fake vendor/bin/phpunit."""
    repo = new_repo(base, files)
    write(repo, "src/Foo.php", "<?php\n// fixed\n")
    write(repo, "tests/unit/FooTest.php", "<?php\n// asserts the fix\n")
    write(repo, "vendor/bin/phpunit", FAKE_PHPUNIT.format(calls=f"{base}/phpunit-calls", body=body, fixed=fixed,
                                                          on_base=on_base), executable=True)
    write(repo, PHPUNIT_VERSION, "<?php new VersionId('9.6.34', dirname(__DIR__, 2));\n")
    return repo


def phpunit_calls(base):
    """(cwd, args, XDEBUG_MODE, the test class's last line) per PHPUnit run, in order."""
    calls = [l.split("|", 1) for l in read_lines(os.path.join(base, "phpunit-calls"))]
    return [(cwd, *rest.rsplit("|", 2)) for cwd, rest in calls]  # a --filter holds "|"


def phpunit_red_check_runs_changed_classes_on_the_base(base):
    repo = php_change(base)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and not lines(out, "error: "), out
    assert lines(out, "ran: red check: ") == [
        "ran: red check: phpunit on 1 changed test classes: 1 of 1 cases fail on the merge-base, pass with the change"], out
    (tree, _, _, _), (copy, args, xdebug, test_class) = phpunit_calls(base)
    assert tree == os.path.realpath(repo) and "agents-red-" in copy and not os.path.exists(copy), (tree, copy)
    assert args.split()[:3] == ["--filter", "/(FooTest)/", "--log-junit"] and "--do-not-cache-result" in args, args
    assert "--no-coverage" in args and "--no-logging" in args, "phpunit.xml's reports and logs would land in the tree"
    assert "--coverage-" not in args and xdebug == "", "the merge-base run collects no coverage:\n" + args
    assert test_class == "// asserts the fix", "the edited test ran in its base version"


def phpunit_red_check_counts_errors_and_any_failing_case(base):
    for why, on_base, counts in (("an error", PHP_ERROR, "1 of 1"), ("one failing case of two", PHP_PASSING + PHP_ERROR, "1 of 2"),
                                 ("a data provider's error", PROVIDER_ERROR, "1 of 2"),
                                 ("an inherited test method", INHERITED_FAILING, "1 of 1")):
        repo = php_change(base, on_base=on_base)
        code, out = verify(repo, MINIMAL_PATH)
        assert code == 0 and not lines(out, "error: "), f"{why}:\n{out}"
        assert lines(out, "ran: red check: ") == [f"ran: red check: phpunit on 1 changed test classes: {counts} cases fail "
                                                  "on the merge-base, pass with the change"], f"{why}:\n{out}"
        shutil.rmtree(repo)


def phpunit_red_check_errors_when_tests_pass_on_the_base(base):
    # OtherFooTest matches the filter too, and Integration\FooTest shares the class name: their failures on the base
    # say nothing about the changed tests/unit/FooTest.php.
    for on_base in (PHP_PASSING, PHP_PASSING + PHP_SKIPPED, PHP_PASSING + OTHER_FAILING, PHP_PASSING + INTEGRATION_FAILING,
                    PHP_PASSING + "<!--exit 1-->"):  # exit 1: a failOn* setting, which the working tree's run had too
        repo = php_change(base, on_base=on_base)
        code, out = verify(repo, MINIMAL_PATH)
        assert code == 1, out
        errors = [l for l in lines(out, "error: ") if "[red check]" in l]
        assert len(errors) == 1 and "tests/unit/FooTest.php" in errors[0] and "pass without your change" in errors[0], out
        assert not lines(out, "ran: red check"), out
        shutil.rmtree(repo)
        os.remove(os.path.join(base, "phpunit-calls"))


def phpunit_red_check_needs_tests_and_code(base):
    repo = php_change(base)
    git(repo, "checkout", "--", "src/Foo.php")
    code, out = verify(repo, MINIMAL_PATH)
    assert "red check" not in out, "tests-only change:\n" + out
    git(repo, "checkout", "--", ".")
    write(repo, "src/Foo.php", "<?php\n// fixed\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and "red check" not in out, "code-only change:\n" + out
    assert len(phpunit_calls(base)) == 2, "a merge-base run happened without a red check"


def phpunit_red_check_runs_only_the_changed_classes_on_the_base(base):
    repo = php_change(base, files={**PHP_BASE, "tests/unit/BarTest.php": "<?php\n", "src/Bar.php": "<?php\n"})
    write(repo, "src/Bar.php", "<?php\n// changed\n")  # BarTest is related to the change, not changed by it
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and lines(out, "ran: red check: phpunit"), out
    (_, tree_args, _, _), (_, base_args, _, _) = phpunit_calls(base)
    assert tree_args.split()[:2] == ["--filter", "/(BarTest|FooTest)/"], tree_args
    assert base_args.split()[:2] == ["--filter", "/(FooTest)/"], base_args


def phpunit_red_check_keeps_the_junit_report_of_phpunit_8(base):
    # Before 9.5.11, --no-logging also drops --log-junit, and the red check would never have a report.
    repo = php_change(base)
    write(repo, PHPUNIT_VERSION, "<?php new VersionId('8.5.41', dirname(__DIR__, 2));\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and lines(out, "ran: red check: phpunit"), out
    base_args = phpunit_calls(base)[1][1].split()
    assert "--no-logging" not in base_args and "--no-coverage" in base_args, base_args


def phpunit_red_check_runs_after_a_passing_run_with_skips(base):
    repo = php_change(base, fixed=PHP_PASSING + PHP_SKIPPED)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and lines(out, "ran: red check: phpunit"), out


def phpunit_red_check_skips_an_inconclusive_working_tree_run(base):
    for fixed, failing in ((PHP_FAILING, True), (PHP_SKIPPED, False), ("", False)):
        repo = php_change(base, fixed=fixed)
        code, out = verify(repo, MINIMAL_PATH)
        assert code == (1 if failing else 0), out
        assert [l for l in lines(out, "skipped: red check (phpunit: ") if "working tree" in l], out
        assert len(phpunit_calls(base)) == 1, "the red check ran although the related run didn't pass"
        shutil.rmtree(repo)
        os.remove(os.path.join(base, "phpunit-calls"))
    # A run cut at its time limit after a passing report proves nothing about the tests it never reached.
    report_then_hang = ("""printf '%s\\n' "<testsuites><testsuite>$(printf '%s' '""" + PHP_PASSING +
                        """' | sed "s|@ROOT@|$(pwd -P)|g")</testsuite></testsuites>" > "$junit"; sleep 30 & wait""")
    repo = php_change(base, body=report_then_hang)
    code, out = verify(repo, MINIMAL_PATH, timeouts={"TEST_TIMEOUT": 1})
    assert code == 0 and lines(out, "not run: ") == ["not run: phpunit (timed out)"] and not lines(out, "ran: phpunit"), out
    assert lines(out, "skipped: red check (") == ["skipped: red check (phpunit: the related run in the working tree "
                                                  "didn't pass conclusively (1 tests, 0 failing))"], out
    assert len(phpunit_calls(base)) == 1, "the red check ran although the related run was cut"
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo = php_change(base, body='echo "Error establishing a database connection"; exit 1')
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and "not run: phpunit (no JUnit report" in out, out
    assert [l for l in lines(out, "skipped: red check (phpunit: ") if "working tree" in l], out


def phpunit_red_check_without_a_verdict_is_skipped(base):
    in_copy = "pwd -P | grep -q agents-red- && "
    cases = [
        ("no JUnit report", {"body": in_copy + "{ echo 'PHP Fatal error: Cannot boot'; exit 255; }"}, {},
         ["no JUnit report", "Cannot boot"]),
        ("no case of the changed classes", {"on_base": OTHER_FAILING}, {}, ["no case of FooTest"]),
        ("no case of the changed file", {"on_base": INTEGRATION_FAILING}, {}, ["no case of FooTest"]),
        ("a failing exit with no failing case", {"on_base": PHP_PASSING + "<!--exit 2-->"}, {}, ["exit 2", "no failing case"]),
        ("every case skipped", {"on_base": PHP_SKIPPED}, {}, ["every case of FooTest"]),
        ("a hanging run", {"body": in_copy + "{ sleep 30 & wait; }"}, {"RED_CHECK_TIMEOUT": 1}, ["timed out after 1s"]),
    ]
    for why, fake, timeouts, reasons in cases:
        repo = php_change(base, **fake)
        code, out = verify(repo, MINIMAL_PATH, timeouts=timeouts)
        assert code == 0 and not lines(out, "error: ") and not lines(out, "ran: red check"), f"{why}:\n{out}"
        assert [l for l in lines(out, "skipped: red check (phpunit: ") if all(r in l for r in reasons)], f"{why}:\n{out}"
        assert len(phpunit_calls(base)) == 2, f"{why}: no merge-base run"
        shutil.rmtree(repo)
        os.remove(os.path.join(base, "phpunit-calls"))
    for version, reason in (("9.5.10", "loads the working tree's autoloader"), ("8.5.21", "fixed in 8.5.22"),
                            (None, "no version in vendor/phpunit")):
        repo = php_change(base)
        if version:
            write(repo, PHPUNIT_VERSION, f"<?php new VersionId('{version}', dirname(__DIR__, 2));\n")
        else:
            os.remove(os.path.join(repo, PHPUNIT_VERSION))
        code, out = verify(repo, MINIMAL_PATH)
        assert code == 0 and [l for l in lines(out, "skipped: red check (phpunit: ") if reason in l], f"{version}:\n{out}"
        assert len(phpunit_calls(base)) == 1, f"{version}: the merge-base run ran"
        shutil.rmtree(repo)
        os.remove(os.path.join(base, "phpunit-calls"))
    repo = php_change(base)
    os.makedirs(os.path.join(repo, "vendor/private"))
    os.chmod(os.path.join(repo, "vendor/private"), 0)
    try:
        code, out = verify(repo, MINIMAL_PATH)
    finally:
        os.chmod(os.path.join(repo, "vendor/private"), 0o755)
    assert code == 0 and [l for l in lines(out, "skipped: red check (phpunit: ") if "vendor/private" in l], out
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo = php_change(base)
    os.remove(os.path.join(repo, "vendor/bin/phpunit"))
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and "skipped: red check (phpunit: not installed in vendor/bin)" in out, out
    assert "skipped: diff coverage (no related PHPUnit run in the working tree)" in out, out


def phpunit_red_check_skips_links_into_the_working_tree(base):
    # Composer before 2.2 links vendor/bin/phpunit, and PHP resolves the link: PHPUnit would load the tree's autoloader.
    repo = php_change(base)
    os.rename(os.path.join(repo, "vendor/bin/phpunit"), os.path.join(repo, "vendor/phpunit-launcher"))
    os.symlink("../phpunit-launcher", os.path.join(repo, "vendor/bin/phpunit"))
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "skipped: red check (phpunit: ") if "symlink" in l], out
    assert len(phpunit_calls(base)) == 1, "the merge-base run ran through the link"
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    # A Composer path repository: vendor/acme/foo links to packages/foo, which the change edits.
    repo = php_change(base, files={**PHP_BASE, "packages/foo/src/Bar.php": "<?php\n"})
    os.makedirs(os.path.join(repo, "vendor/acme"))
    os.symlink("../../packages/foo", os.path.join(repo, "vendor/acme/foo"))
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and lines(out, "ran: red check: phpunit"), "the package is not changed:\n" + out
    write(repo, "packages/foo/src/Bar.php", "<?php\n// changed\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "skipped: red check (phpunit: ") if "vendor/acme/foo" in l], out
    shutil.rmtree(os.path.join(repo, "vendor/acme"))
    os.symlink("../packages", os.path.join(repo, "vendor/acme"))  # the owner directory itself links into the tree
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "skipped: red check (phpunit: ") if "vendor/acme links" in l], out


def phpunit_red_check_copy_build_error_is_skipped(base):
    repo = php_change(base)
    unreadable = write(repo, "tests/fixtures/data.php", "<?php\n")  # test support: copied into the copy
    os.chmod(unreadable, 0)
    try:
        code, out = verify(repo, MINIMAL_PATH)
    finally:
        os.chmod(unreadable, 0o644)
    assert code == 0 and [l for l in lines(out, "skipped: red check (phpunit: ") if "pristine copy" in l], out
    assert len(phpunit_calls(base)) == 1 and not lines(out, "ran: red check"), out


def phpunit_red_check_leaves_the_result_cache_alone(base):
    repo = php_change(base)
    write(repo, ".phpunit.result.cache", "the project's own results\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and lines(out, "ran: red check: phpunit"), out
    cache = read_lines(os.path.join(repo, ".phpunit.result.cache"))
    assert cache[0] == "the project's own results" and not [l for l in cache if "agents-red-" in l], \
        "the merge-base run wrote its results into the working tree's cache:\n" + "\n".join(cache)


def phpunit_red_check_loads_the_base_code(base):
    php = shutil.which("php")
    if not php:
        raise AssertionError("php not installed; this test needs a real php binary")
    repo = new_repo(base, {**PHP_BASE, "src/Foo.php": "<?php\nnamespace App;\nclass Foo {}\n"})
    write(repo, "src/Foo.php", "<?php\nnamespace App;\nclass Foo { /* fixed */ }\n")
    write(repo, "tests/unit/FooTest.php", "<?php\n// asserts the fix\n")
    # Composer's PSR-4 autoloader, which resolves the project from its own location.
    write(repo, "vendor/autoload.php", "<?php\nrequire_once __DIR__ . '/composer/autoload_real.php';\n")
    write(repo, "vendor/composer/autoload_real.php", """<?php
spl_autoload_register(function ($class) {
    $file = dirname(__DIR__, 2) . '/src/' . substr($class, strlen('App\\\\')) . '.php';
    if (is_file($file)) require $file;
});
""")
    write(repo, PHPUNIT_VERSION, "<?php new VersionId('9.6.34', dirname(__DIR__, 2));\n")
    write(repo, "vendor/bin/phpunit", f"""#!{php}
<?php
require __DIR__ . '/../autoload.php';
$junit = $argv[array_search('--log-junit', $argv) + 1];
$file = (new ReflectionClass('App\\Foo'))->getFileName();
file_put_contents('{base}/loaded', $file . "\\n", FILE_APPEND);
$fixed = strpos(file_get_contents($file), 'fixed') !== false;
$test = getcwd() . '/tests/unit/FooTest.php';
$case = $fixed ? '<testcase class="FooTest" file="' . $test . '" name="testA"/>'
               : '<testcase class="FooTest" file="' . $test . '" name="testA"><failure>old Foo</failure></testcase>';
file_put_contents($junit, "<testsuites><testsuite>$case</testsuite></testsuites>");
exit($fixed ? 0 : 1);
""", executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and lines(out, "ran: red check: phpunit"), out
    tree, copy = read_lines(os.path.join(base, "loaded"))
    assert tree == os.path.join(os.path.realpath(repo), "src/Foo.php"), tree
    assert "agents-red-" in copy and not copy.startswith(os.path.realpath(repo)), \
        "the merge-base run loaded the working tree's class:\n" + copy


# --- diff coverage: the related run under coverage.py or c8, a summary of the changed lines it executed ----------
# The fake interpreter runs the launcher with sh, so the related run's verdict is the fake pytest's own.
FAKE_COVERAGE_PYTHON = """#!/bin/sh
bin=$(dirname "$0")
echo "$*" >> "$bin/python-calls"
[ "$1" = -O ] && shift
[ "$1" = -c ] && {{ {version}; exit; }}
[ "$1 $2" = "-m coverage" ] || exit 9
cmd=$3; shift 3
case "$cmd" in
run) cp "${{1#--rcfile=}}" "$bin/rcfile"; echo "$COVERAGE_FILE" > "$bin/coverage-file"; shift
     {before_tests}
     sh "$@"; status=$?
     {after_tests}; exit $status;;
json) while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out=$2; shift; done
      {json};;
esac
"""
PY_COVERAGE_BASE = {".gitignore": "node_modules/\nvendor/\n.venv/\n.coverage\n", "pkg/__init__.py": "",
                    "pkg/mod.py": "a = 1\nb = 2\nc = 3\n", "pkg/gone.py": "g = 1\n", "tests/test_mod.py": "def test_a(): pass\n"}
# pkg/mod.py: lines 2-4 changed, 4 a comment; pkg/new.py untracked, every line new; pkg/gone.py never loaded.
PY_COVERAGE_REPORT = {"files": {"pkg/mod.py": {"executed_lines": [1, 2], "missing_lines": [3]},
                                "pkg/new.py": {"executed_lines": [1], "missing_lines": [2, 3]},
                                "pkg/__init__.py": {"executed_lines": [], "missing_lines": []}}}
FAKE_RELATED_PYTEST = """#!/bin/sh
echo "$@" >> "$(dirname "$0")/args"
{body}
"""


def py_coverage_change(base, report=PY_COVERAGE_REPORT, pytest_body="exit 0", python_dir=".venv/bin", **fake):
    """A change to pkg/mod.py, pkg/gone.py and a new pkg/new.py, with a fake pytest and coverage-capable python."""
    repo = new_repo(base, PY_COVERAGE_BASE)
    write(repo, "pkg/mod.py", "a = 1\nb = 20\nc = 30\n# why c is 30\n")
    write(repo, "pkg/gone.py", "g = 2\n")
    write(repo, "pkg/new.py", "x = 1\ny = 2\nz = 3\n")
    write(repo, "conftest.py", "import pkg\n")
    write(repo, ".venv/bin/pytest", FAKE_RELATED_PYTEST.format(body=pytest_body), executable=True)
    write(base, "report.json", report if isinstance(report, str) else json.dumps(report))
    defaults = {"version": ":", "before_tests": ":", "after_tests": 'echo data > "$COVERAGE_FILE"',
                "json": f'cp "{base}/report.json" "$out"'}
    write(repo if python_dir == ".venv/bin" else base, f"{python_dir}/python",
          FAKE_COVERAGE_PYTHON.format(**{**defaults, **fake}), executable=True)
    return repo


def read_lines(path):
    return open(path).read().splitlines() if os.path.exists(path) else []


def pytest_diff_coverage_reports_changed_lines(base):
    repo = py_coverage_change(base)
    write(repo, ".coverage", "the project's own data\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and not lines(out, "error: ") and not lines(out, "warning: "), out
    assert lines(out, "ran: diff coverage") == [
        "ran: diff coverage (coverage.py): 2 of 5 changed lines covered by the related tests (40%); "
        "uncovered: pkg/mod.py:3, pkg/new.py:2-3; not in the report: pkg/gone.py"], out
    assert "ran: pytest on 1 related files: exit 0" in out, out
    bin_dir = os.path.join(repo, ".venv/bin")
    probe, run, report = read_lines(os.path.join(bin_dir, "python-calls"))
    assert probe.startswith("-c import coverage") and "pytest_cov" in probe, probe
    rcfile = run.split()[3]
    assert run.split()[:3] == ["-m", "coverage", "run"] and rcfile.startswith("--rcfile="), run
    assert run.split()[4].endswith(".venv/bin/pytest") and run.split()[5:] == ["-q", "tests/test_mod.py"], \
        "the launcher script runs under coverage, with the related run's own arguments:\n" + run
    assert report.split()[:4] == ["-m", "coverage", "json", rcfile] and report.split()[4] == "-o", report
    rc = read_lines(os.path.join(bin_dir, "rcfile"))
    include = [l.strip() for l in rc[rc.index("include =") + 1:] if l.startswith("    ")]
    real = os.path.realpath(repo)
    assert [os.path.realpath(p) for p in include] == [os.path.join(real, f) for f in ("pkg/gone.py", "pkg/mod.py", "pkg/new.py")], \
        "only the changed non-test files are collected:\n" + "\n".join(rc)
    data = read_lines(os.path.join(bin_dir, "coverage-file"))[0]
    tmp = os.path.dirname(rcfile[len("--rcfile="):])
    assert os.path.dirname(data) == tmp, (data, tmp)
    assert os.path.dirname(report.split()[5]) == tmp, report
    assert not os.path.exists(tmp), "the coverage temp dir was left behind"
    assert open(os.path.join(repo, ".coverage")).read() == "the project's own data\n", "the project's .coverage changed"
    left = [p for p in os.listdir(repo) if p.startswith(".coverage") and p != ".coverage" or p == "coverage"]
    assert not left, f"coverage wrote into the working tree: {left}"


def pytest_diff_coverage_uses_the_python_its_shebang_names(base):
    repo = py_coverage_change(base, python_dir="py/bin")
    os.remove(os.path.join(repo, ".venv/bin/pytest"))
    write(base, "bin/pytest", f"#!{base}/py/bin/python -O\n" + FAKE_RELATED_PYTEST.format(body="exit 0"), executable=True)
    # A python beside a pytest found on PATH isn't a venv's: the shebang decides.
    write(base, "bin/python", "#!/bin/sh\necho \"$*\" >> \"$(dirname \"$0\")/python-calls\"\nexit 9\n", executable=True)
    code, out = verify(repo, f"{base}/bin:{MINIMAL_PATH}")
    assert code == 0 and lines(out, "ran: diff coverage (coverage.py): 2 of 5 "), out
    probe, run = read_lines(os.path.join(base, "py/bin/python-calls"))[:2]
    assert probe.startswith("-O -c ") and run.split()[:4] == ["-O", "-m", "coverage", "run"], \
        "the shebang's flags reach the coverage run:\n" + run
    assert run.split()[5] == os.path.join(base, "bin/pytest"), run
    assert not os.path.exists(os.path.join(base, "bin/python-calls")), "the python beside a PATH pytest was used"
    os.remove(os.path.join(base, "bin/python"))
    write(base, "bin/pytest", "#!/usr/bin/env bash\n" + FAKE_RELATED_PYTEST.format(body="exit 0"), executable=True)
    code, out = verify(repo, f"{base}/bin:{MINIMAL_PATH}")
    assert code == 0 and "ran: pytest on 1 related files: exit 0" in out, out
    assert [l for l in lines(out, "skipped: diff coverage (") if "#!/usr/bin/env bash" in l], \
        "a launcher like a pyenv shim leaves the Python unknown:\n" + out
    assert len(read_lines(os.path.join(base, "py/bin/python-calls"))) == 3, "the unknown Python was probed"
    shutil.rmtree(repo)
    repo = py_coverage_change(base)
    write(repo, ".venv/bin/pytest", f"#!{repo}/.venv/bin/python -O\n" + FAKE_RELATED_PYTEST.format(body="exit 0"),
          executable=True)
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and lines(out, "ran: diff coverage (coverage.py): 2 of 5 "), out
    run = read_lines(os.path.join(repo, ".venv/bin/python-calls"))[1]
    assert run.split()[:4] == ["-O", "-m", "coverage", "run"], "a venv launcher's shebang flags were dropped:\n" + run
    assert len(read_lines(os.path.join(base, "bin/args"))) == 2, "the shim's pytest ran once"


def diff_coverage_skips_say_why(base):
    cases = [
        ("coverage.py missing", {"version": 'echo "No module named coverage" >&2; exit 1'}, {}, ["No module named coverage"]),
        ("pytest-cov installed", {"version": "exit 3"}, {}, ["pytest-cov is installed"]),
        ("a passing run without a data file", {"after_tests": ":"}, {}, ["left no data file"]),
        ("a run with no verdict", {"pytest_body": "exit 4"}, {}, ["gave no verdict (exit 4)"]),
        ("more changed files than the cap", {}, {"MAX_COVERAGE_FILES": 2}, ["3 changed Python files to measure, more than 2"]),
        ("no report", {"json": 'echo "Couldn\'t use data file" >&2; exit 1'}, {}, ["wrote no JSON report", "data file"]),
        ("an unreadable report", {"json": 'echo "{not json" > "$out"'}, {}, ["unreadable"]),
        # What coverage json prints, exit 1, when none of the collected files loaded.
        ("every file absent", {"json": 'echo "No data to report."; exit 1'}, {},
         ["no changed line is executable", "not in the report: pkg/gone.py, pkg/mod.py, pkg/new.py"]),
        ("a hanging report step", {"json": "sleep 30 & wait"}, {"LINT_TIMEOUT": 1},
         ["wrote no JSON report", "timed out after 1s"]),
        ("a hanging related run", {"before_tests": "sleep 30 & wait"}, {"TEST_TIMEOUT": 1}, ["timed out after 1s"]),
    ]
    for why, fake, timeouts, reasons in cases:
        repo = py_coverage_change(base, **fake)
        code, out = verify(repo, MINIMAL_PATH, timeouts=timeouts)
        assert [l for l in lines(out, "skipped: diff coverage (") if all(r in l for r in reasons)], f"{why}:\n{out}"
        assert not lines(out, "ran: diff coverage") and not lines(out, "error: "), f"{why}:\n{out}"
        assert code == 0, f"{why}:\n{out}"
        runs = read_lines(os.path.join(repo, ".venv/bin/args"))
        if "TEST_TIMEOUT" in timeouts:
            assert lines(out, "not run: ") == ["not run: pytest (timed out)"], f"{why}:\n{out}"
            assert runs == [], f"{why}: pytest ran again after the timeout"
        else:
            assert runs == ["-q tests/test_mod.py"], f"{why}: pytest ran {len(runs)} times"
        if "MAX_COVERAGE_FILES" in timeouts:
            assert not os.path.exists(os.path.join(repo, ".venv/bin/python-calls")), f"{why}: coverage.py was probed"
        shutil.rmtree(repo)
    repo = py_coverage_change(base, json='echo \'{"files": {"pkg/mod.py": {"executed_lines": [1, 2, 3], '
                                         '"missing_lines": []}}}\' > "$out"')
    git(repo, "checkout", "--", ".")
    os.remove(os.path.join(repo, "pkg/new.py"))
    write(repo, "pkg/mod.py", "a = 1\nb = 2\nc = 3\n# only a comment\n")
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "skipped: diff coverage (") if "executable" in l], "comments only:\n" + out
    git(repo, "checkout", "--", ".")
    write(repo, "tests/test_mod.py", "def test_a(): assert True\n")
    os.remove(os.path.join(repo, ".venv/bin/python-calls"))
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "skipped: diff coverage (") if "non-test" in l], "tests only:\n" + out
    assert not os.path.exists(os.path.join(repo, ".venv/bin/python-calls")), "a tests-only change was measured"
    git(repo, "checkout", "--", ".")
    write(repo, "pkg/gone.py", "g = 3\n")  # no test_gone.py: no related run
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and [l for l in lines(out, "skipped: diff coverage (") if "no related" in l], "no related run:\n" + out


def diff_coverage_keeps_the_related_run_verdict(base):
    failing = 'echo "FAILED tests/test_mod.py::test_a - assert 20 == 2"; exit 1'
    repo = py_coverage_change(base, pytest_body=failing)
    code, out = verify(repo, MINIMAL_PATH)
    os.remove(os.path.join(repo, ".venv/bin/python"))
    bare_code, bare_out = verify(repo, MINIMAL_PATH)
    assert (code, lines(out, "error: ")) == (bare_code, lines(bare_out, "error: ")) == (
        1, ["error: [pytest] FAILED tests/test_mod.py::test_a - assert 20 == 2"]), out + bare_out
    assert lines(out, "ran: diff coverage (coverage.py): 2 of 5 "), "a failing run's coverage is reported too:\n" + out


def coverage_that_fails_before_the_tests_reruns_them_without_it(base):
    repo = py_coverage_change(base, before_tests='echo "coverage: cannot start" >&2; exit 1')
    code, out = verify(repo, MINIMAL_PATH)
    assert code == 0 and "ran: pytest on 1 related files: exit 0" in out, out
    assert [l for l in lines(out, "skipped: diff coverage (") if "cannot start" in l], out
    assert read_lines(os.path.join(repo, ".venv/bin/args")) == ["-q tests/test_mod.py"], "pytest ran once, without coverage"


# c8 report turns the V8 coverage npm test left in --temp-directory into the Istanbul JSON report the test gives it.
FAKE_C8 = """#!/bin/sh
bin=$(dirname "$0")
echo "$*" >> "$bin/c8-calls"
[ "$1" = report ] || exit 9
for a; do case "$a" in --reports-dir=*) dir=${{a#--reports-dir=}};; --temp-directory=*) raw=${{a#--temp-directory=}};; esac; done
ls "$raw" >> "$bin/c8-raw"
{report_step}
"""
# What the fake npm adds to collect V8 coverage: node writes a file into NODE_V8_COVERAGE.
NPM_V8 = 'echo "${NODE_V8_COVERAGE:-none}" >> "$(dirname "$0")/v8-dirs"; [ -z "$NODE_V8_COVERAGE" ] || echo "{}" > "$NODE_V8_COVERAGE/coverage-1.json"\n'


def istanbul(path, statements):
    """An Istanbul file entry as c8 writes it, from (line, count) per statement."""
    return {path: {"path": path, "s": {str(i): n for i, (_, n) in enumerate(statements)},
                   "statementMap": {str(i): {"start": {"line": l, "column": 0}, "end": {"line": l, "column": 5}}
                                    for i, (l, _) in enumerate(statements)}}}


def with_c8(base, repo, report_step='cp "{report}" "$dir/coverage-final.json"', on_base=MOCHA_FAILING):
    real = os.path.realpath(repo)
    # Line 1 has two statements and only the second ran: still covered.
    write(base, "c8-report.json", json.dumps(istanbul(f"{real}/src/sum.js", [(1, 0), (1, 1), (2, 0), (3, 2)])))
    write(repo, "node_modules/.bin/c8", FAKE_C8.format(report_step=report_step.replace("{report}", f"{base}/c8-report.json")),
          executable=True)
    write(base, "bin/npm", FAKE_NPM.format(base=on_base).replace("\n", "\n" + NPM_V8, 1), executable=True)
    write(repo, "src/sum.js", "fixed;\nmore;\n")


def v8_dirs(base):
    return read_lines(os.path.join(base, "bin/v8-dirs"))


def c8_measures_the_red_checks_working_tree_run(base):
    repo, path = js_change(base)
    with_c8(base, repo)
    code, out = verify(repo, path)
    assert code == 0 and [l for l in lines(out, "ran: red check: ") if "npm test" in l], out
    assert lines(out, "ran: diff coverage") == [
        "ran: diff coverage (c8): 1 of 2 changed lines covered by the related tests (50%); uncovered: src/sum.js:2"], out
    dirs = v8_dirs(base)
    assert len(dirs) == 2 and dirs[1] == "none" and os.path.basename(dirs[0]) == "raw", \
        "only the working-tree run collects V8 coverage:\n" + "\n".join(dirs)
    calls = read_lines(os.path.join(repo, "node_modules/.bin/c8-calls"))
    assert len(calls) == 1, calls
    args = calls[0].split()
    assert args[0] == "report" and f"--temp-directory={dirs[0]}" in args, args
    for flag in ("--check-coverage=false", "--100=false", "--skip-full=false", "--all=false", "--reporter=json"):
        assert flag in args, f"{flag} missing: {args}"
    assert [a for a in args if a.startswith("--include=")] == ["--include=src/sum.js"], args
    assert read_lines(os.path.join(repo, "node_modules/.bin/c8-raw")) == ["coverage-1.json"], "c8 read another dir"
    assert not os.path.exists(os.path.dirname(dirs[0])), "the coverage temp dir was left behind"
    assert not os.path.exists(os.path.join(repo, "coverage")), "c8 wrote coverage/ into the working tree"


def c8_leaves_out_blank_and_line_comment_lines(base):
    repo, path = js_change(base)
    with_c8(base, repo)
    write(repo, "src/sum.js", "fixed;\n\n  // why\nmore;\n")
    statements = [(1, 1), (2, 0), (3, 0), (4, 0)]
    write(base, "c8-report.json", json.dumps(istanbul(f"{os.path.realpath(repo)}/src/sum.js", statements)))
    code, out = verify(repo, path)
    assert lines(out, "ran: diff coverage") == [
        "ran: diff coverage (c8): 1 of 2 changed lines covered by the related tests (50%); uncovered: src/sum.js:4"], out


def c8_reports_a_failing_working_tree_run(base):
    repo, path = js_change(base)
    with_c8(base, repo)
    write(repo, "src/sum.js", "broken;\nmore;\n")
    code, out = verify(repo, path)
    assert code == 0 and [l for l in lines(out, "skipped: red check (") if "fail in the working tree" in l], out
    assert lines(out, "ran: diff coverage (c8): 1 of 2 changed lines"), out
    assert len(npm_calls(base)) == 1, npm_calls(base)
    write(base, "bin/npm", "#!/bin/sh\n" + NPM_V8 + 'echo "sh: mocha: command not found" >&2; exit 127\n',
          executable=True)
    code, out = verify(repo, path)
    assert [l for l in lines(out, "skipped: diff coverage (") if "npm test gave no verdict" in l], out
    assert not lines(out, "ran: diff coverage"), "a run with no verdict was reported:\n" + out


def c8_report_failures_are_skipped(base):
    cases = [
        ("no report", 'echo "c8: cannot read" >&2; exit 1', {}, ["wrote no JSON report (exit 1)", "cannot read"]),
        ("an unreadable report", 'echo "{not json" > "$dir/coverage-final.json"', {}, ["unreadable"]),
        ("a line number past a float's range",
         'sed "s/\\"line\\": 1,/\\"line\\": 1e309,/" "{report}" > "$dir/coverage-final.json"', {}, ["unreadable"]),
        ("a hanging report step", "sleep 30 & wait", {"LINT_TIMEOUT": 1}, ["timed out after 1s"]),
        # The report runs after the merge-base run, so one as slow as the red check's budget leaves it its verdict.
        ("a report step as slow as the red check", "sleep 30 & wait", {"LINT_TIMEOUT": 6, "RED_CHECK_TIMEOUT": 6},
         ["timed out after 6s"]),
    ]
    for why, step, timeouts, reasons in cases:
        repo, path = js_change(base)
        with_c8(base, repo, report_step=step, on_base="sleep 2; " + MOCHA_FAILING)
        code, out = verify(repo, path, timeouts=timeouts)
        assert code == 0 and [l for l in lines(out, "ran: red check: ") if "npm test" in l], f"{why}:\n{out}"
        assert [l for l in lines(out, "skipped: diff coverage (") if all(r in l for r in reasons)], f"{why}:\n{out}"
        assert not lines(out, "ran: diff coverage"), f"{why}:\n{out}"
        shutil.rmtree(repo)
        os.remove(os.path.join(base, "bin/calls"))


def c8_skips_vitest_projects_and_tests_only_changes(base):
    repo, path = js_change(base, {**JS_BASE, "package.json": '{"scripts": {"test": "mocha"}, '
                                                              '"devDependencies": {"vitest": "^2"}}\n'})
    write(repo, "node_modules/.bin/vitest", "#!/bin/sh\nexit 0\n", executable=True)
    with_c8(base, repo)
    code, out = verify(repo, path)
    assert code == 0 and [l for l in lines(out, "skipped: diff coverage (") if "vitest is a dependency" in l], out
    assert not lines(out, "ran: diff coverage") and "ran: vitest tests related to" in out, out
    assert not os.path.exists(os.path.join(repo, "node_modules/.bin/c8-calls")), "c8 ran for a vitest project"
    assert v8_dirs(base) == ["none", "none"], v8_dirs(base)
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "bin/v8-dirs"))
    repo, path = js_change(base)
    with_c8(base, repo)
    git(repo, "checkout", "--", "src/sum.js")
    code, out = verify(repo, path)
    assert code == 0 and [l for l in lines(out, "skipped: diff coverage (") if "non-test JS/TS" in l], out
    assert not os.path.exists(os.path.join(repo, "node_modules/.bin/c8-calls")) and \
        all(d == "none" for d in v8_dirs(base)), "a tests-only change was measured"


# php -r prints what the probe asks: [pcov loaded, pcov.enabled, xdebug loaded], as PHP's json_encode does.
FAKE_PHP = """#!/bin/sh
echo "$*" >> "{base}/php-calls"
[ "$1" = -l ] && exit 0
[ "$1" = -r ] && {{ {probe}; exit; }}
exit 9
"""
PHP_COVERAGE_BASE = {**PHP_BASE, "src/Foo.php": "<?php\n$a = 1;\n$b = 2;\n", "src/Gone.php": "<?php\n$g = 1;\n",
                     "lib/Bar.php": "<?php\n"}
# src/Foo.php: lines 2-4 changed, 4 a method line; src/Gone.php and lib/Bar.php changed, absent from the report.
PHP_CLOVER = """<?xml version="1.0"?>
<coverage><project><package name="App"><file name="{root}/src/Foo.php">
<line num="2" type="stmt" count="3"/><line num="3" type="stmt" count="0"/><line num="4" type="method" name="f" count="0"/>
</file></package><file name="{root}/src/Other.php"><line num="1" type="stmt" count="1"/></file></project></coverage>
"""
WRITE_CLOVER = '[ -n "$clover" ] && cp "{base}/clover.xml" "$clover"'


def php_coverage_change(base, probe="echo '[true,true,false]'", body=None, clover=PHP_CLOVER, fixed=PHP_PASSING):
    """A change to src/Foo.php, src/Gone.php and lib/Bar.php with a fake phpunit writing `clover`, and a fake php
    whose coverage probe prints what `probe` does; returns (repo, PATH)."""
    repo = new_repo(base, PHP_COVERAGE_BASE)
    write(repo, "src/Foo.php", "<?php\n$a = 10;\n$b = 20;\nfunction f() {} // fixed\n")
    write(repo, "src/Gone.php", "<?php\n$g = 2;\n")
    write(repo, "lib/Bar.php", "<?php\n$c = 1;\n")
    write(repo, "vendor/bin/phpunit", FAKE_PHPUNIT.format(calls=f"{base}/phpunit-calls", body=body or WRITE_CLOVER.format(base=base),
                                                          fixed=fixed, on_base=PHP_FAILING), executable=True)
    write(repo, PHPUNIT_VERSION, "<?php new VersionId('9.6.34', dirname(__DIR__, 2));\n")
    write(base, "clover.xml", clover.format(root=os.path.realpath(repo)))
    write(base, "bin/php", FAKE_PHP.format(base=base, probe=probe), executable=True)
    return repo, f"{base}/bin:{MINIMAL_PATH}"


def phpunit_diff_coverage_reports_changed_lines(base):
    repo, path = php_coverage_change(base)
    code, out = verify(repo, path)
    assert code == 0 and not lines(out, "error: ") and not lines(out, "warning: "), out
    assert lines(out, "ran: diff coverage") == [
        "ran: diff coverage (phpunit): 1 of 2 changed lines covered by the related tests (50%); "
        "uncovered: src/Foo.php:3; not in the report: lib/Bar.php, src/Gone.php"], out
    assert "ran: phpunit --filter FooTest: 1 tests, 0 failing" in out, out
    [(_, args, xdebug, _)] = phpunit_calls(base)  # the related run itself, not an extra one
    args = args.split()
    assert args[:3] == ["--filter", "/(FooTest)/", "--log-junit"] and xdebug == "", args
    clover = args[args.index("--coverage-clover") + 1]
    assert os.path.dirname(clover) == os.path.dirname(args[3]) and not os.path.exists(os.path.dirname(clover)), \
        "the Clover report's temp dir was left behind"
    filters = [os.path.realpath(args[i + 1]) for i, a in enumerate(args) if a == "--coverage-filter"]
    real = os.path.realpath(repo)
    assert filters == [os.path.join(real, "lib"), os.path.join(real, "src")], "a filter per changed directory:\n" + str(args)
    probe = [c for c in read_lines(os.path.join(base, "php-calls")) if c.startswith("-r ")]
    assert len(probe) == 1 and "pcov.enabled" in probe[0] and "xdebug" in probe[0], probe


def phpunit_diff_coverage_through_xdebug(base):
    repo, path = php_coverage_change(base, probe="echo '[false,false,true]'")
    code, out = verify(repo, path)
    assert code == 0 and lines(out, "ran: diff coverage (phpunit): 1 of 2 "), out
    [(_, args, xdebug, _)] = phpunit_calls(base)
    assert xdebug == "coverage" and "--coverage-clover" in args, (args, xdebug)


# PCOV collects only under pcov.directory, src/ by default here: lib/Bar.php would never be in the report.
PCOV_DIRECTORY = 'echo "${{PHP_INI_SCAN_DIR:-unset}}" >> "{base}/scan-dirs"; ' \
                 'cat "${{PHP_INI_SCAN_DIR##*:}}/agents-pcov.ini" >> "{base}/pcov-ini" 2>/dev/null; ' + WRITE_CLOVER


def phpunit_pcov_directory_covers_the_changed_files(base):
    repo, path = php_coverage_change(base, body=PCOV_DIRECTORY.format(base=base))
    code, out = verify(repo, path, PHP_INI_SCAN_DIR="/etc/php-extra")
    assert code == 0 and lines(out, "ran: diff coverage (phpunit): 1 of 2 "), out
    [scan] = read_lines(os.path.join(base, "scan-dirs"))
    assert scan.startswith("/etc/php-extra:") and scan.count(":") == 1, "the caller's scan directory is kept: " + scan
    assert read_lines(os.path.join(base, "pcov-ini")) == [f'pcov.directory="{os.path.realpath(repo)}"'], "src/ and lib/"
    shutil.rmtree(repo)
    for name in ("scan-dirs", "pcov-ini"):
        os.remove(os.path.join(base, name))
    repo, path = php_coverage_change(base, body=PCOV_DIRECTORY.format(base=base))
    git(repo, "checkout", "--", "lib/Bar.php", "src/Gone.php")
    code, out = verify(repo, path)
    assert code == 0 and lines(out, "ran: diff coverage (phpunit): 1 of 2 "), out
    [scan] = read_lines(os.path.join(base, "scan-dirs"))
    assert scan.startswith(":"), "PHP's own scan directory, where PCOV is loaded from, stays first: " + scan
    assert read_lines(os.path.join(base, "pcov-ini")) == [f'pcov.directory="{os.path.realpath(repo)}/src"'], "src/ only"
    shutil.rmtree(repo)
    for name in ("scan-dirs", "pcov-ini"):
        os.remove(os.path.join(base, name))
    repo, path = php_coverage_change(base, body=PCOV_DIRECTORY.format(base=base))
    verify(repo, path, PHP_INI_SCAN_DIR="")
    [scan] = read_lines(os.path.join(base, "scan-dirs"))
    assert ":" not in scan, "an empty scan directory keeps PHP's own off: " + scan
    shutil.rmtree(repo)
    for name in ("scan-dirs", "pcov-ini"):
        os.remove(os.path.join(base, name))
    repo, path = php_coverage_change(base, probe="echo '[false,false,true]'", body=PCOV_DIRECTORY.format(base=base))
    verify(repo, path)
    assert read_lines(os.path.join(base, "scan-dirs")) == ["unset"], "Xdebug needs no pcov.directory"


def phpunit_diff_coverage_skips_say_why(base):
    cases = [
        ("no driver", {"probe": "echo '[false,false,false]'"}, {}, ["phpunit: no coverage driver, install pcov or xdebug"]),
        ("PCOV disabled", {"probe": "echo '[true,false,false]'"}, {}, ["PCOV is loaded but pcov.enabled is off"]),
        ("a probe that prints no answer", {"probe": "echo 'PHP Warning: cannot load module'; exit 1"}, {},
         ["coverage driver probe", "cannot load module"]),
        ("no Clover report", {"body": ":"}, {}, ["no Clover report"]),
        ("an unreadable Clover report", {"body": '[ -n "$clover" ] && echo "<coverage" > "$clover"'}, {}, ["unreadable"]),
        ("no executable changed line", {"clover": PHP_CLOVER.replace('num="2"', 'num="1"').replace('num="3"', 'num="5"')},
         {}, ["no changed line is executable", "not in the report: lib/Bar.php, src/Gone.php"]),
        ("a hanging run", {"body": '[ -n "$clover" ] && { sleep 30 & wait; }'}, {"TEST_TIMEOUT": 1}, ["timed out after 1s"]),
    ]
    for why, fake, timeouts, reasons in cases:
        repo, path = php_coverage_change(base, **fake)
        code, out = verify(repo, path, timeouts=timeouts)
        assert [l for l in lines(out, "skipped: diff coverage (") if all(r in l for r in reasons)], f"{why}:\n{out}"
        assert not lines(out, "ran: diff coverage") and not lines(out, "error: ") and code == 0, f"{why}:\n{out}"
        runs = phpunit_calls(base)
        assert len(runs) == 1, f"{why}: phpunit ran {len(runs)} times"
        measured = "--coverage-clover" in runs[0][1]
        assert measured == (why not in ("no driver", "PCOV disabled", "a probe that prints no answer")), f"{why}: {runs}"
        shutil.rmtree(repo)
        os.remove(os.path.join(base, "phpunit-calls"))
    repo, path = php_coverage_change(base)
    git(repo, "checkout", "--", ".")
    os.remove(os.path.join(base, "php-calls"))
    write(repo, "tests/unit/FooTest.php", "<?php\n// tests only\n")
    code, out = verify(repo, path)
    assert [l for l in lines(out, "skipped: diff coverage (") if "non-test PHP" in l], "tests only:\n" + out
    assert not [c for c in read_lines(os.path.join(base, "php-calls")) if c.startswith("-r ")], "a tests-only change was probed"
    git(repo, "checkout", "--", ".")
    write(repo, "src/Gone.php", "<?php\n$g = 3;\n")  # no GoneTest.php: no related run
    code, out = verify(repo, path)
    assert code == 0 and "skipped: diff coverage (no related PHPUnit run in the working tree)" in out, out


def phpunit_diff_coverage_keeps_the_related_run_verdict(base):
    repo, path = php_coverage_change(base, fixed=PHP_FAILING)
    code, out = verify(repo, path)
    os.remove(os.path.join(base, "bin/php"))
    bare_code, bare_out = verify(repo, MINIMAL_PATH)
    assert (code, lines(out, "error: ")) == (bare_code, lines(bare_out, "error: ")) == (
        1, [r"error: [phpunit] App\Tests\FooTest::testA fails"]), out + bare_out
    assert lines(out, "ran: diff coverage (phpunit): 1 of 2 "), "a failing run's coverage is reported too:\n" + out


def phpunit_coverage_leaves_out_directories_it_would_parse_in_full(base):
    # The root holds vendor/: a --coverage-filter there makes PHPUnit parse every dependency file.
    repo, path = php_coverage_change(base)
    write(repo, "boot.php", "<?php\n$boot = 1;\n")
    code, out = verify(repo, path)
    assert code == 0 and lines(out, "ran: diff coverage (phpunit): 1 of 2 "), out
    assert "not in the report: boot.php, lib/Bar.php, src/Gone.php" in out, out
    [(_, args, _, _)] = phpunit_calls(base)
    args = args.split()
    real = os.path.realpath(repo)
    assert [args[i + 1] for i, a in enumerate(args) if a == "--coverage-filter"] == [
        os.path.join(real, "lib"), os.path.join(real, "src")], args
    assert "--no-coverage" in args, "phpunit.xml's own coverage reports would be written on every turn"
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo, path = php_coverage_change(base)
    write(repo, "lib/vendor/dep.php", "<?php\n")  # a plugin's own ignored vendor/ below a changed file
    verify(repo, path)
    args = phpunit_calls(base)[0][1].split()
    assert [args[i + 1] for i, a in enumerate(args) if a == "--coverage-filter"] == [
        os.path.join(os.path.realpath(repo), "src")], args
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo, path = php_coverage_change(base)
    git(repo, "checkout", "--", ".")
    write(repo, "boot.php", "<?php\n$boot = 1;\n")
    write(repo, "tests/unit/FooTest.php", "<?php\n// boots\n")
    _, out = verify(repo, path)  # src/Foo.php is back to its failing base
    assert [l for l in lines(out, "skipped: diff coverage (phpunit: ") if "vendor/" in l], out
    assert "--coverage" not in phpunit_calls(base)[0][1], phpunit_calls(base)
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo, path = php_coverage_change(base)
    code, out = verify(repo, path, timeouts={"MAX_COVERAGE_PARSED_FILES": 2})
    assert code == 0 and "skipped: diff coverage (phpunit: 3 PHP files in the coverage scope, with the directories " \
                         "phpunit.xml includes, more than 2)" in out, out
    assert "--coverage" not in phpunit_calls(base)[0][1], phpunit_calls(base)
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo, path = php_coverage_change(base)
    write(repo, "phpunit.xml.dist", "<phpunit><coverage><include><directory suffix='.php'>./</directory></include>"
                                    "</coverage></phpunit>\n")
    code, out = verify(repo, path, timeouts={"MAX_COVERAGE_PARSED_FILES": 3})
    assert code == 0 and [l for l in lines(out, "skipped: diff coverage (phpunit: ") if "more than 3" in l], out


def phpunit_failure_only_under_coverage_takes_the_bare_verdict(base):
    # A missing @covers under forceCoversAnnotation, or unintentionally covered code, fails only when coverage runs.
    risky = f'<testcase {FOO_TEST} name="testA"><error type="UnintentionallyCoveredCodeError">risky</error></testcase>'
    body = (WRITE_CLOVER.format(base=base) + "; [ -n \"$clover\" ] && { printf '%s' '<testsuites><testsuite>"
            + risky + "</testsuite></testsuites>' > \"$junit\"; exit 1; }")
    repo, path = php_coverage_change(base, body=body)
    code, out = verify(repo, path)
    assert code == 0 and not lines(out, "error: "), out
    assert "ran: phpunit --filter FooTest: 1 tests, 0 failing" in out, out
    assert lines(out, "ran: diff coverage (phpunit): 1 of 2 "), out
    runs = [args for _, args, _, _ in phpunit_calls(base)]
    assert len(runs) == 2 and "--coverage-clover" in runs[0] and "--coverage" not in runs[1], runs
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo, path = php_coverage_change(base, body=WRITE_CLOVER.format(base=base) + "; [ -n \"$clover\" ] && { printf '%s' "
                                     "'<testsuites><testsuite>" + PHP_PASSING + "</testsuite></testsuites>' > \"$junit\"; exit 1; }",
                                     fixed=PHP_FAILING)
    code, out = verify(repo, path)  # stopOnRisky ended the run with coverage early, at a risky case JUnit leaves out
    assert code == 1 and r"error: [phpunit] App\Tests\FooTest::testA fails" in out, out
    shutil.rmtree(repo)
    os.remove(os.path.join(base, "phpunit-calls"))
    repo, path = php_coverage_change(base, body=body + "; exit 255")
    code, out = verify(repo, path)  # a bare rerun with no report keeps the failure of the run with coverage
    assert code == 1 and r"error: [phpunit] App\Tests\FooTest::testA fails" in out, out


def phpunit_reruns_share_the_test_timeout(base):
    slow = '{ sleep 4 & wait; }; case "$all" in *--coverage-clover*) exit 2;; esac'
    repo, path = php_coverage_change(base, body=slow)
    started = time.monotonic()
    code, out = verify(repo, path, timeouts={"TEST_TIMEOUT": 6})
    assert time.monotonic() - started < 9, "the rerun got a TEST_TIMEOUT of its own"
    assert code == 0 and lines(out, "not run: ") == ["not run: phpunit (timed out)"], out
    assert len(phpunit_calls(base)) == 2, phpunit_calls(base)


def phpunit_that_rejects_the_coverage_flags_runs_again_without_them(base):
    reject = 'case "$all" in *--coverage-clover*) echo "Unknown option --coverage-filter"; exit 2;; esac'
    repo, path = php_coverage_change(base, body=reject)
    code, out = verify(repo, path)
    assert code == 0 and "ran: phpunit --filter FooTest: 1 tests, 0 failing" in out, out
    assert [l for l in lines(out, "skipped: diff coverage (phpunit: ") if "Unknown option" in l], out
    runs = [args for _, args, _, _ in phpunit_calls(base)]
    assert len(runs) == 2 and "--coverage-clover" in runs[0] and "--coverage" not in runs[1], runs


for t in kit_home.selected([no_changes_is_nothing_to_check, unsupported_files_only, eslint_reports_only_changed_lines,
                            eslint_missing_is_skipped, vitest_failure_is_error, vitest_dependency_not_installed_is_not_run,
                            ruff_reports_only_changed_lines, committed_branch_work_is_checked, pytest_runs_related_tests, php_lint_catches_syntax_error,
                            phpunit_runs_related_test_and_reports_failures, phpunit_that_cannot_start_is_not_run,
                            shell_and_go_without_tools_are_skipped, related_runs_without_a_verdict_are_not_run,
                            npm_test_red_check_runs_changed_tests_on_the_base, npm_test_red_check_errors_when_tests_pass_on_the_base,
                            npm_test_red_check_without_failure_summary_is_skipped, npm_placeholder_or_missing_test_script_is_skipped,
                            npm_test_red_check_hanging_runner_is_skipped, npm_test_red_check_skips_workspace_links,
                            npm_test_red_check_skips_tests_failing_in_the_working_tree, pytest_red_check_runs_changed_tests_on_the_base,
                            pytest_red_check_errors_when_tests_pass_on_the_base, pytest_red_check_counts_a_collection_error,
                            pytest_red_check_with_empty_report_is_skipped, pytest_red_check_without_pytest_is_skipped,
                            pytest_red_check_skips_tests_failing_in_the_working_tree, pytest_red_check_copy_build_error_is_skipped,
                            pytest_red_check_without_a_conclusive_case_is_skipped, pytest_red_check_hanging_runner_is_skipped,
                            pytest_red_check_on_committed_work_and_ignored_files, pytest_red_check_ignores_test_support_without_code,
                            npm_test_red_check_without_npm_is_skipped, npm_test_red_check_follows_links_that_stay_in_node_modules,
                            js_failure_summary_matches_the_runners_failure_lines, red_check_needs_tests_and_code_of_the_stack,
                            pytest_diff_coverage_reports_changed_lines, pytest_diff_coverage_uses_the_python_its_shebang_names,
                            diff_coverage_skips_say_why, diff_coverage_keeps_the_related_run_verdict,
                            coverage_that_fails_before_the_tests_reruns_them_without_it, c8_measures_the_red_checks_working_tree_run,
                            c8_leaves_out_blank_and_line_comment_lines, c8_reports_a_failing_working_tree_run, c8_report_failures_are_skipped,
                            c8_skips_vitest_projects_and_tests_only_changes, phpunit_red_check_runs_changed_classes_on_the_base,
                            phpunit_red_check_counts_errors_and_any_failing_case,
                            phpunit_red_check_runs_only_the_changed_classes_on_the_base, phpunit_red_check_runs_after_a_passing_run_with_skips,
                            phpunit_red_check_skips_links_into_the_working_tree, phpunit_red_check_keeps_the_junit_report_of_phpunit_8,
                            phpunit_red_check_errors_when_tests_pass_on_the_base, phpunit_red_check_needs_tests_and_code,
                            phpunit_red_check_skips_an_inconclusive_working_tree_run, phpunit_red_check_without_a_verdict_is_skipped,
                            phpunit_red_check_copy_build_error_is_skipped, phpunit_red_check_leaves_the_result_cache_alone,
                            phpunit_red_check_loads_the_base_code, phpunit_diff_coverage_reports_changed_lines, phpunit_pcov_directory_covers_the_changed_files,
                            phpunit_diff_coverage_through_xdebug, phpunit_diff_coverage_skips_say_why,
                            phpunit_diff_coverage_keeps_the_related_run_verdict, phpunit_coverage_leaves_out_directories_it_would_parse_in_full,
                            phpunit_failure_only_under_coverage_takes_the_bare_verdict, phpunit_reruns_share_the_test_timeout,
                            phpunit_that_rejects_the_coverage_flags_runs_again_without_them]):
    test(t)

failed = [(n, e) for n, e in RESULTS if e]
for name, err in RESULTS:
    print(f"{'FAIL' if err else 'ok  '} {name}")
    if err:
        print("     " + err.strip().replace("\n", "\n     "))
print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
sys.exit(1 if failed else 0)
