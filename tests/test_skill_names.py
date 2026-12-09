#!/usr/bin/env python3
"""The kit's own skills go by their kit- names, nothing the agent reads still sends it to a former or retired one, and
no skill or instructions.md line names a provider's CLI or model: the second reading goes through bin/support-run."""
import kit_home  # noqa: F401  (first: refuses to test another checkout)
import glob
import os
import re
import sys

KIT = os.path.realpath(os.path.expanduser("~/.agents"))
SKILLS = ("kit-spec", "kit-review", "kit-validate", "kit-follow-pr", "kit-ship", "kit-write-pr-description")
# Merged into kit-ship, which opens the pull request now.
RETIRED = re.compile(r"\b(?:kit-)?create-pr\b")
SHIP_SECTIONS = ("## Deploy", "## Smoke checks", "## Rollback", "## Installed on this machine")
FORMER = r"(?:spec|self-review|validate|create-pr|follow-pr|ship|write-pr-description)"
# `spec` skill, the self-review or validate skills, run `spec`, /spec, skills/spec/, ../spec/: phase names alone stay unprefixed.
SENDS_TO_FORMER = re.compile(rf"(?<![\w/-])`?{FORMER}`?(?:(?:,| and| or) `?{FORMER}`?)* skills?\b|\brun `{FORMER}`|`/{FORMER}\b|(?:skills|\.\.)/{FORMER}(?![\w-])")
# The review's former name, kept on purpose: the stamp file, the phase alias, old reports' header.
KEPT = re.compile(r"self-review\.stamp|FORMER_NAMES|\(Self-review\|Review\)|\"Self-review\" heads")
# The second reading runs whatever support role the user set, through bin/support-run, which holds each provider's
# command and default model: a provider CLI or model id in the agent's text is what went stale when one was cancelled.
PROVIDER_CALL = re.compile(r"codex exec|claude (?:-p|--print)\b|\bagy |gpt-\d|gemini-\d")

# The check itself: each provider call or model id must be caught, and the kit's own words must not be.
for sample in ['codex exec "$prompt"', 'claude -p "$p"', "claude --print <<<x", "agy --mode plan -p x", "-m gpt-6.1-sol",
               "--model gemini-4-neon-high", 'a | claude -p --model opus \\\n  --tools Read']:
    assert PROVIDER_CALL.search(sample), f"provider call not caught: {sample!r}"
for sample in ["pipe it into `~/.agents/bin/support-run`", "the support role (`phase roles`)", "claude-code", "codex-review",
               "an agyle reading", "the claude-review switch"]:
    assert not PROVIDER_CALL.search(sample), f"the kit's own words counted as a provider call: {sample!r}"
READ_BY_THE_AGENT = ["instructions.md", "README.md", "skills/kit-*/**/*", "hooks/*.py", "bin/*", "mods/kit/hooks/*.js", "deps.txt"]

failed = False
for skill in SKILLS:
    path = os.path.join(KIT, "skills", skill, "SKILL.md")
    name = re.search(r"^name: (.+)$", open(path).read(), re.M) if os.path.exists(path) else None
    ok = bool(name) and name.group(1).strip() == skill
    failed |= not ok
    print(f"{'ok  ' if ok else 'FAIL'} skills/{skill}/SKILL.md is named {name.group(1).strip() if name else '(missing)'}")

stale = []
for pattern in READ_BY_THE_AGENT:
    for path in glob.glob(os.path.join(KIT, pattern), recursive=True):
        if not os.path.isfile(path) or "node_modules" in path:
            continue
        try:
            lines = open(path).read().splitlines()
        except UnicodeDecodeError:
            continue
        stale += [f"{os.path.relpath(path, KIT)}:{n}: {line.strip()[:120]}" for n, line in enumerate(lines, 1)
                  if SENDS_TO_FORMER.search(line) or RETIRED.search(line) or ("self-review" in line.lower() and not KEPT.search(line))]
ship = open(os.path.join(KIT, "skills", "kit-ship", "SKILL.md")).read()
missing = [section for section in SHIP_SECTIONS if f"`{section}`" not in ship]
failed |= bool(missing)
print(f"FAIL kit-ship doesn't name the ship.md sections {missing}" if missing else "ok   kit-ship names the four ship.md sections")
failed |= bool(stale)
print(("FAIL a former skill name is still read by the agent:\n     " + "\n     ".join(stale)) if stale
      else "ok   no instruction, message or path names a former skill")


provider = []
for path in glob.glob(os.path.join(KIT, "skills", "**", "*"), recursive=True) + [os.path.join(KIT, "instructions.md")]:
    if not os.path.isfile(path):
        continue
    try:
        lines = open(path).read().splitlines()
    except UnicodeDecodeError:
        continue
    provider += [f"{os.path.relpath(path, KIT)}:{n}: {line.strip()[:120]}" for n, line in enumerate(lines, 1)
                 if PROVIDER_CALL.search(line)]
failed |= bool(provider)
print(("FAIL a skill or instructions.md names a provider's CLI or model instead of bin/support-run:\n     "
       + "\n     ".join(provider)) if provider else "ok   no skill or instructions.md line names a provider's CLI or model")
sys.exit(1 if failed else 0)
