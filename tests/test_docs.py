#!/usr/bin/env python3
"""bin/docs renders docs/framework.md whole: every table in it stays one table, and only the files in bin/ are tools."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import importlib.machinery
import importlib.util
import os
import re
import shutil
import sys
import tempfile

sys.dont_write_bytecode = True  # loading bin/docs would leave bin/__pycache__ behind
_loader = importlib.machinery.SourceFileLoader("docs", os.path.expanduser("~/.agents/bin/docs"))
docs = importlib.util.module_from_spec(importlib.util.spec_from_loader("docs", _loader))
_loader.exec_module(docs)

lines = docs.render().splitlines()
SEPARATOR = re.compile(r"^\|[-:| ]+\|$")
# A blank line ends a markdown table: a row after it, with no header separator below it, renders as a paragraph.
split = [f"line {n + 3}: {lines[n + 2][:60]}" for n in range(len(lines) - 2)
         if lines[n].startswith("|") and lines[n + 1] == "" and lines[n + 2].startswith("|")
         and not (n + 3 < len(lines) and SEPARATOR.match(lines[n + 3]))]
print(("FAIL a blank line splits a table in docs/framework.md:\n     " + "\n     ".join(split)) if split
      else "ok   no blank line splits a table in docs/framework.md")

# A header line that starts like a usage line (`~/…`, `name <arg>`) ends the summary there: bin/evidence lost its end.
cut = [f"{name}: …{summary[-50:]}" for name, summary, _ in docs.tools() if not summary.endswith((".", ")", "`", ":"))]
print(("FAIL a tool's summary stops mid-sentence in docs/framework.md:\n     " + "\n     ".join(cut)) if cut
      else "ok   every tool's summary ends where a sentence does")

# A stray bin/__pycache__ (a test that imported a tool) crashed the tools table with IsADirectoryError.
kit, docs.KIT = docs.KIT, tempfile.mkdtemp(prefix="agents-test-docs-")
os.makedirs(os.path.join(docs.KIT, "bin", "__pycache__"))
with open(os.path.join(docs.KIT, "bin", "a-script"), "w") as fh:
    fh.write("#!/bin/bash\n# Does one thing.\n")
try:
    listed = [row[0] for row in docs.tools()]
    stray = None if listed == ["a-script"] else f"listed {listed}"
except OSError as error:
    stray = f"{type(error).__name__}: {error}"
finally:
    shutil.rmtree(docs.KIT)
    docs.KIT = kit
print(f"FAIL a folder in bin/ breaks the tools table: {stray}" if stray else "ok   a folder in bin/ is not a tool")

# A green verify leaves one of three stamps. A skill line that asks only for `--kind verify` runs verify again on a change
# that already has its verdict, and never says which test runs the agent still owes.
one_kind = []
for skill in sorted(os.listdir(os.path.join(docs.KIT, "skills"))):
    path = os.path.join(docs.KIT, "skills", skill, "SKILL.md")
    if os.path.isfile(path):
        with open(path) as fh:
            one_kind += [f"skills/{skill}/SKILL.md:{n}" for n, line in enumerate(fh, 1) if "--kind verify`" in line
                         and not ("--kind verify-empty`" in line and "--kind verify-partial`" in line and "`not run:`" in line)]
print(("FAIL a skill checks the verify stamp without the stamps of a pass that checked nothing or didn't run every check, "
       "or without naming the `not run:` lines:\n     " + "\n     ".join(one_kind)) if one_kind
      else "ok   every skill that checks the verify stamp knows its three kinds")
described = "\n".join(lines)
unnamed = [said for said in ("`not run:` for a related test run that gave no verdict", "\"verify didn't run every check\"",
                             "a missing test runner with related tests to run is reported as `not run:`") if said not in described]
print(("FAIL docs/framework.md doesn't say:\n     " + "\n     ".join(unnamed)) if unnamed
      else "ok   docs/framework.md names the `not run:` line and the pass that didn't run every check")
sys.exit(1 if split or cut or stray or one_kind or unnamed else 0)
