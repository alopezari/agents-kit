#!/usr/bin/env python3
"""repos/_shared/verify_changed.py: linters configured for --cwd only judge files inside it, and a
linter whose config excludes every changed file isn't a failure.

Runs against throwaway repos with fake phpcs and phpstan.
"""
import kit_home  # first: sets HOME
import os
import subprocess

SCRIPT = os.path.expanduser("~/.agents/repos/_shared/verify_changed.py")
FAKE_PHPCS = """#!/usr/bin/env python3
import json, sys
files = [a for a in sys.argv[1:] if not a.startswith("-")]
print(json.dumps({"files": {f: {"messages": [{"line": 1, "type": "ERROR", "source": "Fake.Rule", "message": "flagged"}]}
                            for f in files}}))
"""

# PHPStan 1.x when its config excludes every path it is given: exit 0, nothing on stdout.
FAKE_PHPSTAN_NOTHING_IN_SCOPE = """#!/bin/sh
echo ' ! [NOTE] No files found to analyse.' >&2
"""
def executable(path, text):
    open(path, "w").write(text)
    os.chmod(path, 0o755)
    return path


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, check=True,
                   capture_output=True)


def run(base, cwd_arg):
    repo = os.path.join(base, "repo")
    os.makedirs(os.path.join(repo, "plugin", "src"))
    os.makedirs(os.path.join(repo, "ci"))
    git(repo, "init", "-q", "-b", "trunk")
    git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    git(repo, "checkout", "-q", "-b", "feature")
    open(os.path.join(repo, "plugin", "src", "Builder.php"), "w").write("<?php\n")
    open(os.path.join(repo, "ci", "fixture.php"), "w").write("<?php\n")
    phpcs = os.path.join(base, "phpcs")
    open(phpcs, "w").write(FAKE_PHPCS)
    os.chmod(phpcs, 0o755)
    return subprocess.run(["python3", SCRIPT, "--cwd", cwd_arg, "--phpcs", phpcs], cwd=repo,
                          capture_output=True, text=True).stdout


def files_outside_cwd_are_not_linted(base):
    out = run(base, "plugin")
    assert "plugin/src/Builder.php:1 [phpcs" in out, out
    assert "ci/fixture.php" not in out, "a CI fixture was judged by the plugin's phpcs rules:\n" + out


def repo_root_cwd_lints_everything(base):
    out = run(base, ".")
    assert "plugin/src/Builder.php:1 [phpcs" in out and "ci/fixture.php:1 [phpcs" in out, out


def phpstan_with_nothing_in_scope_is_not_a_failure(base):
    repo = os.path.join(base, "repo")
    os.makedirs(os.path.join(repo, "tests"))
    git(repo, "init", "-q", "-b", "trunk")
    git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    open(os.path.join(repo, "tests", "PriceTest.php"), "w").write("<?php\n")
    phpstan = executable(os.path.join(base, "phpstan"), FAKE_PHPSTAN_NOTHING_IN_SCOPE)
    proc = subprocess.run(["python3", SCRIPT, "--phpstan", phpstan], cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 0 and "did not run" not in proc.stdout, proc.stdout
    assert "phpstan: none of the 1 changed files is in its configured paths" in proc.stdout and "phpstan on" not in proc.stdout, \
        proc.stdout
    executable(phpstan, FAKE_PHPSTAN_NOTHING_IN_SCOPE + "echo 'PHP Fatal error: Allowed memory size exhausted' >&2\n" * 20 + "exit 255\n")
    proc = subprocess.run(["python3", SCRIPT, "--phpstan", phpstan], cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 1 and "phpstan did not run" in proc.stdout, "a crash after the note is a failure:\n" + proc.stdout


kit_home.run([files_outside_cwd_are_not_linted, repo_root_cwd_lints_everything,
              phpstan_with_nothing_in_scope_is_not_a_failure], "verify-changed")
