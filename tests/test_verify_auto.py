#!/usr/bin/env python3
"""Tests for repos/_shared/verify_auto.py. Each test builds a throwaway git repo with fake project-local
tools (node_modules/.bin, .venv/bin, vendor/bin), so results don't depend on what is installed here.

Run: python3 ~/.agents/tests/test_verify_auto.py   (exit 1 on any failure)
"""
import kit_home  # first: sets HOME
import os
import shutil
import subprocess
import sys

SCRIPT = os.path.expanduser("~/.agents/repos/_shared/verify_auto.py")
MINIMAL_PATH = "/usr/bin:/bin"  # git, but none of the linters or test runners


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


def verify(repo, path=None, timeouts=None, **env):
    """`timeouts` lowers verify_auto's timeout constants by name, e.g. {"LINT_TIMEOUT": 1}."""
    inherited = {k: v for k, v in os.environ.items() if k not in ("XDEBUG_MODE", "PHP_INI_SCAN_DIR")}
    env = {**inherited, **({"PATH": path} if path else {}), **env}
    args = [sys.executable, SCRIPT]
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


kit_home.run([no_changes_is_nothing_to_check, unsupported_files_only, eslint_reports_only_changed_lines,
              eslint_missing_is_skipped, vitest_failure_is_error, vitest_dependency_not_installed_is_not_run,
              ruff_reports_only_changed_lines, committed_branch_work_is_checked, pytest_runs_related_tests,
              php_lint_catches_syntax_error, phpunit_runs_related_test_and_reports_failures,
              phpunit_that_cannot_start_is_not_run, shell_and_go_without_tools_are_skipped,
              related_runs_without_a_verdict_are_not_run], "verify-auto")
