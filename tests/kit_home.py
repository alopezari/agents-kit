"""Imported first by every test: gives it a HOME of its own whose ~/.agents holds this checkout's files and no state
(logs, approvals, evidence, personal overlays), so it runs from any worktree and never touches the real one."""
import atexit
import os
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
for name in ("EVIDENCE_DIR", "AGENTS_LOCAL_DIR", "SECOND_OPINION", "CLAUDECODE", "CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID"):
    os.environ.pop(name, None)
CHECKOUT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HOME = os.path.realpath(tempfile.mkdtemp(prefix="agents-test-home-"))
os.makedirs(os.path.join(HOME, ".agents", "repos"))
for name in ("adapters", "bin", "hooks", "skills", "instructions.md", "repos/_shared"):
    os.symlink(os.path.join(CHECKOUT, name), os.path.join(HOME, ".agents", name))
os.environ["HOME"] = HOME
atexit.register(shutil.rmtree, HOME, ignore_errors=True)


def selected(tests):
    names = sys.argv[1:]
    unknown = set(names) - {test.__name__ for test in tests}
    if unknown:
        sys.exit(f"no test named {', '.join(sorted(unknown))}")
    return [test for test in tests if not names or test.__name__ in names]


def run(tests, prefix):
    """Run each test in a temporary folder of its own, report every failure and exit."""
    failed, tests = 0, selected(tests)
    for test in tests:
        base = os.path.realpath(tempfile.mkdtemp(prefix=f"agents-test-{prefix}-"))
        try:
            test(base)
            print(f"ok   {test.__name__}", flush=True)
        except Exception as error:  # noqa: BLE001 - report every failure, keep running the rest
            failed += 1
            print(f"FAIL {test.__name__}\n     {type(error).__name__}: {error}", flush=True)
        finally:
            shutil.rmtree(base, ignore_errors=True)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
