#!/usr/bin/env python3
"""skills/kit-spec: the lint that checks a spec's shape, and the prompt for its second reading."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile

KIT = os.path.expanduser("~/.agents")
os.environ["TMPDIR"] = tempfile.mkdtemp(prefix="agents-test-spec-tmp-")  # path.sh moves specs out of $TMPDIR
LINT = os.path.join(KIT, "skills", "kit-spec", "lint.py")
REVIEW_PROMPT = os.path.join(KIT, "skills", "kit-spec", "review-prompt.sh")
SPEC_PATH = os.path.join(KIT, "skills", "kit-spec", "path.sh")

GOOD = """# SHOP-12: Require Compose v2

Goal: The installer accepts a standalone Compose v2 binary and rejects v1 with install steps.

Risk: standard — changes what the installer accepts; no auth, schema or public API

## Acceptance criteria
1. A standalone `docker-compose` v2 is accepted — verify: tests/test_compose.py::accepts_v2
2. Compose v1 is rejected with the install steps, and the
   installer exits 1 — verify: run `./install --dry-run` with a v1 stub on PATH
3. The plugin form `docker compose` still works — verify: tests/test_compose.py::plugin

## Out of scope
- Podman.

## Assumptions
- v2.0.0 is the lowest version we accept.

## Open questions
- None.
"""
HIGH = GOOD.replace("Risk: standard", "Risk: high")


def lint(base, text):
    path = os.path.join(base, "spec.md")
    open(path, "w").write(text)
    result = subprocess.run([LINT, path], capture_output=True, text=True)
    return result.returncode, result.stdout


def lint_passes_the_documented_shape(base):
    status, out = lint(base, GOOD)
    assert status == 0 and "FAIL" not in out and "warn" not in out, out


def lint_names_every_missing_part(base):
    text = GOOD.replace("# SHOP-12: Require Compose v2\n", "").replace("Goal: The installer", "The installer")
    text = text.replace("## Out of scope\n- Podman.\n\n", "")
    text = text.replace(" — verify: tests/test_compose.py::plugin", "")
    status, out = lint(base, text)
    assert status == 1, out
    for problem in ("no title", "no 'Goal:' line", "no '## Out of scope' section", "criterion 3 has no 'verify:'"):
        assert problem in out, (problem, out)
    assert "criterion 2" not in out, f"a verify on a continuation line counts: {out}"
    status, out = lint(base, GOOD.replace("verify: tests/test_compose.py::plugin", "verify the plugin fixture"))
    assert status == 1 and "criterion 3: write its check as" in out, f"a verify without its colon says how to fix it: {out}"


def lint_takes_a_change_map_only_when_filled(base):
    for map_text in ("- Ways in: installer CLI — install.sh:40\n", "- Derived data: the Array<string> cache — cache.ts:9\n", "1. Ways in: installer CLI — install.sh:40\n",
                     "| Kind | Item |\n|---|---|\n| Ways in | installer CLI, install.sh:40 |\n"):
        status, out = lint(base, GOOD + "\n## Change map\n" + map_text)
        assert status == 0, f"a filled map passes as bullets, numbers or a table: {map_text!r} {out}"
    status, out = lint(base, GOOD + "\n## Change map\n\n")
    assert status == 1 and "'## Change map' is empty" in out, out
    for unfilled in ("- Ways in:\n", "- Ways in: <every entry point> — <file:line>\n"):
        status, out = lint(base, GOOD + "\n## Change map\n" + unfilled)
        assert status == 1 and "unfilled item" in out, (unfilled, out)


def lint_takes_decisions_only_when_filled(base):
    status, out = lint(base, HIGH + "\n## Decisions\n- Accept v2 by version string over probing flags, because v1 and v2 share flags.\n")
    assert status == 0, f"a filled Decisions section passes: {out}"
    status, out = lint(base, HIGH + "\n## Decisions\n\n")
    assert status == 1 and "'## Decisions' is empty" in out, out
    for unfilled in ("- <chosen option> over <rejected alternative>, because <reason>\n", "- Storage:\n",
                     "- <chosen> over postgres, because simpler.\n"):
        status, out = lint(base, HIGH + "\n## Decisions\n" + unfilled)
        assert status == 1 and "'## Decisions' has an unfilled item" in out, (unfilled, out)


def lint_demands_a_risk_line_with_a_reason(base):
    for broken, problem in ((GOOD.replace("Risk: standard — changes what the installer accepts; no auth, schema or public API\n", ""), "no 'Risk:' line"),
                            (GOOD.replace(" — changes what the installer accepts; no auth, schema or public API", ""), "no reason"),
                            (GOOD.replace("; no auth, schema or public API", "").replace("changes what the installer accepts", " "), "no reason"),
                            (GOOD.replace("Risk: standard", "Risk: medium"), "'medium' is not a tier"),
                            (GOOD.replace("Risk: standard", "Risk: standard-ish"), "no reason"),
                            (GOOD.replace("changes what the installer accepts; no auth, schema or public API",
                                          "<the signal or Change map item that decides it>"), "no reason"),
                            (GOOD.replace("\n## Acceptance", "Risk: high — schema\n\n## Acceptance"), "more than one 'Risk:' line")):
        status, out = lint(base, broken)
        assert status == 1 and problem in out, (problem, out)
    for tier in ("low", "standard", "high"):
        status, out = lint(base, GOOD.replace("Risk: standard", f"Risk: {tier}"))
        assert status == 0, (tier, out)
    status, out = lint(base, GOOD.replace("Risk: standard —", "Risk: standard -"))
    assert status == 0, f"a hyphen for the dash passes: {out}"


def lint_takes_decisions_at_any_tier(base):
    decisions = "\n## Decisions\n- Accept v2 by version string over probing flags, because v1 and v2 share flags.\n"
    for tier in ("low", "standard", "high"):
        status, out = lint(base, GOOD.replace("Risk: standard", f"Risk: {tier}") + decisions)
        assert status == 0 and "FAIL" not in out, (tier, out)
    low = GOOD.replace("Risk: standard", "Risk: low")
    for broken, problem in ((low.replace("Risk: low", "Risk: medium") + decisions, "'medium' is not a tier"),
                            (low + "\n## Decisions\n\n", "'## Decisions' is empty"),
                            (low + "\n## Decisions\n- <chosen> over postgres, because simpler.\n", "'## Decisions' has an unfilled item"),
                            (low.replace(" — verify: tests/test_compose.py::plugin", "") + decisions, "criterion 3 has no 'verify:'")):
        status, out = lint(base, broken)
        assert status == 1 and problem in out, (problem, out)


def docs_give_the_high_tier_without_the_decisions_heading(base):
    """The instructions say what triage and the lint do: the size rule leaves tests out, a Decisions heading moves no tier."""
    def read(rel):
        return open(os.path.join(KIT, rel), encoding="utf-8").read()
    research = "docs/research/review-testing-perspectives.md"
    texts = {rel: read(rel) for rel in ("instructions.md", "skills/kit-spec/SKILL.md", "skills/kit-spec/review-prompt.sh",
                                       "skills/kit-review/SKILL.md", "docs/framework.md", research)}
    texts["bin/triage docstring"] = ast.get_docstring(ast.parse(read("bin/triage")))
    texts["lint.py docstring and messages"] = read("skills/kit-spec/lint.py")
    texts = {name: " ".join(text.split()) for name, text in texts.items()}  # a sentence may wrap
    stale = re.compile(r"Decisions`? section\)? makes it high|\*\*High:\*\* a `## Decisions`|high for a Decisions section"
                       r"|Decisions`? section on a (tier below high|spec whose tier)|'## Decisions' means a one-way door")
    for name, text in texts.items():
        found = stale.search(text)
        assert not found, f"{name} still says a Decisions section makes the tier high: {found.group(0)!r}"
    for name in ("skills/kit-spec/SKILL.md", "skills/kit-spec/review-prompt.sh", "bin/triage docstring", research):
        sizes = re.findall(r"(?:more than |>)400[^.)]*", texts[name])
        assert sizes and all("outside test" in size for size in sizes), f"{name} gives the size rule without leaving tests out: {sizes}"


def lint_rejects_a_placeholder_verify(base):
    for placeholder in ("", "tests", "Manual", "TBD", "unit tests.", "none", "see above", "run the tests"):
        status, out = lint(base, GOOD.replace("verify: tests/test_compose.py::plugin", f"verify: {placeholder}"))
        assert status == 1 and "criterion 3: 'verify:" in out, (placeholder, out)


def lint_warns_outside_three_to_six_criteria(base):
    extra = "".join(f"{n}. Case {n} — verify: tests/test_compose.py::case_{n}\n" for n in range(4, 9))
    status, out = lint(base, GOOD.replace("\n## Out of scope", extra + "\n## Out of scope"))
    assert status == 0 and "warn 8 criteria" in out, out
    status, out = lint(base, GOOD.replace("3. The plugin form", "The plugin form"))
    assert status == 0 and "warn 2 criteria" in out, out
    six = "".join(f"{n}. Case {n} — verify: tests/test_compose.py::case_{n}\n" for n in range(4, 7))
    status, out = lint(base, GOOD.replace("\n## Out of scope", six + "\n## Out of scope"))
    assert status == 0 and "warn" not in out, out


def lint_exits_2_on_an_unreadable_spec(base):
    result = subprocess.run([LINT, os.path.join(base, "missing.md")], capture_output=True, text=True)
    assert result.returncode == 2 and "cannot read the spec" in result.stderr, result


def review_prompt_bundles_the_request_and_the_spec(base):
    repo = os.path.join(base, "shop")
    os.makedirs(repo)
    subprocess.run(["git", "init", "-q", "-b", "trunk"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"],
                   cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-q", "-b", "feature/compose"], cwd=repo, check=True)

    def prompt(request):
        return subprocess.run([REVIEW_PROMPT], cwd=repo, input=request, capture_output=True, text=True)

    missing = prompt("Support Compose v2 (#12)")
    assert missing.returncode == 2 and "no spec for this branch" in missing.stderr, missing.stderr
    spec = subprocess.run([SPEC_PATH], cwd=repo, capture_output=True, text=True).stdout.strip()
    open(spec, "w").write(GOOD)
    empty = prompt(" \n")
    assert empty.returncode == 2 and "pass the request" in empty.stderr, empty.stderr
    started = os.times()  # CPU time of the script, not wall time, which a loaded runner stretches
    long = prompt("Support Compose v2 (#12)\n" + "Comment: v1 is end of life, and the docs say so. " * 400)
    ended = os.times()
    cpu = ended.children_user + ended.children_system - started.children_user - started.children_system
    assert long.returncode == 0 and cpu < 3, f"bash 3.2 took minutes on a 20 KB request ({cpu:.1f}s of CPU)"
    full = prompt("Support Compose v2 (#12)\nComment: v1 is end of life.")
    assert full.returncode == 0, full.stderr
    request_at, spec_at = full.stdout.index("v1 is end of life"), full.stdout.index("Goal: The installer")
    assert full.stdout.index("misreads") < request_at < spec_at, full.stdout


RESULTS = []
for test in kit_home.selected((lint_passes_the_documented_shape, lint_names_every_missing_part, lint_rejects_a_placeholder_verify,
                               lint_warns_outside_three_to_six_criteria, lint_exits_2_on_an_unreadable_spec,
                               lint_takes_a_change_map_only_when_filled, lint_takes_decisions_only_when_filled,
                               lint_demands_a_risk_line_with_a_reason, lint_takes_decisions_at_any_tier,
                               docs_give_the_high_tier_without_the_decisions_heading,
                               review_prompt_bundles_the_request_and_the_spec)):
    base = tempfile.mkdtemp(prefix="agents-test-spec-")
    try:
        test(base)
        RESULTS.append((test.__name__, None))
    except Exception as error:  # noqa: BLE001 - report every failure, keep running the rest
        RESULTS.append((test.__name__, f"{type(error).__name__}: {error}"))
    finally:
        shutil.rmtree(base, ignore_errors=True)

shutil.rmtree(os.environ["TMPDIR"], ignore_errors=True)
for name, error in RESULTS:
    print(f"{'FAIL' if error else 'ok  '} {name}")
    if error:
        print(f"     {error}")
sys.exit(1 if any(error for _, error in RESULTS) else 0)
