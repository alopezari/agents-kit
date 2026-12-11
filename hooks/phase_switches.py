#!/usr/bin/env python3
"""The flow phases the user switched off, for one branch, one repo or every repo.

The user switches a phase with the first line of a message, `phase off <phase> [branch|repo|global]` or
`phase on ...`, which prompt_approvals.py records here, or in Claude Code with `/flow off|on …`, which the kit's mod
runs through `phase_switches.py set`. The store is in ~/.agents/approvals, which guard_bash.py and
guard_files.py keep the agent out of: only the user switches a phase.

A repo is the path of its git common dir, so its worktrees share switches and a clone elsewhere doesn't; a renamed
branch keeps its switches. The narrowest switch set wins (branch over repo over global). A skip writes no stamp, so a
phase switched back on needs a real one again.

The same files hold how many re-check rounds the review runs after its first pass, set the same ways with
`review-rounds <0-9> [branch|repo|global]` or `/flow review-rounds …`, and read with `bin/phase review-rounds`.

A tree of its own beside them, `phases/roles/`, holds the roles with the same file names: main, the harness and model that does the work, and support, the
one that gives the second readings (bin/support-run). Set with `role main|support <harness>[:<model>[:<effort>]]
[branch|repo|global]` or `/flow role …`, cleared with `role main|support default [scope]`, read with `bin/phase roles`.
They are files of their own because an older kit's read() refuses a value other than on or off, and would then count
every phase as on; a tree of its own because a branch may be named anything a suffix could spell. `codex-review` and `claude-review` switch the support reading off only while support is that harness.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fcntl  # noqa: E402

import design_files  # noqa: E402
import review_stamp  # noqa: E402
from hooklog import log  # noqa: E402

PHASES = ("spec", "review", "validate", "verify", "ci", "follow-pr", "audit", "second-model", "claude-review", "codex-review")
SCOPES = ("branch", "repo", "global")
STORE = os.path.join(design_files.APPROVALS_DIR, "phases")
ROLES_STORE = os.path.join(STORE, "roles")
# A phase's former name, still taken from the user and read from switches stored under it.
FORMER_NAMES = {"self-review": "review"}
PHASE_LINE = re.compile(r"\A[ \t]*phase[ \t]+(off|on)(?=\s|\Z)(.*)", re.I)
ROUNDS = "review-rounds"
ROUNDS_LINE = re.compile(r"\A[ \t]*review-rounds(?=\s|\Z)(.*)", re.I)
DEFAULT_ROUNDS = 1
ROLES = ("main", "support")
ROLE_LINE = re.compile(r"\A[ \t]*role[ \t]+(main|support)(?=\s|\Z)(.*)", re.I)
ROLE_FORM = "role main|support <harness>[:<model>[:<effort>]]|default"
# Each harness with the model and effort a role takes when it leaves them out: the one place the kit names them.
# Antigravity's model ids carry the effort (gemini-4-neon-low … -xhigh), so it takes none.
HARNESSES = {"claude-code": ("opus", "medium"), "codex": ("gpt-6.1-sol", "high"), "antigravity": ("gemini-4-neon-high", None)}
DEFAULT_ROLES = {"main": "claude-code", "support": "antigravity"}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODEL_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
# The support reading's switch for one harness: while support is another, it switches nothing.
SUPPORT_ALIASES = {"codex-review": "codex", "claude-review": "claude-code"}
RENAMED = re.compile(r"Branch: renamed refs/heads/(.+) to refs/heads/")


class StoreError(Exception):
    pass


class Role(NamedTuple):
    harness: str
    model: str
    effort: Optional[str]
    scope: str  # where it was set, or "default"

    @property
    def spec(self):
        return ":".join(part for part in (self.harness, self.model, self.effort) if part)


def checkout(cwd, timeout=5):
    """(repo, branch, git common dir) of the checkout in cwd; branch is None when detached, all None outside a repo.
    Raises OSError or subprocess.SubprocessError when git can't answer."""
    deadline = time.monotonic() + timeout  # both calls share the caller's budget: the guard's runs out at 10 s
    env = {**os.environ, "LC_ALL": "C"}  # the "not a git repository" check reads English
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd,
                            capture_output=True, text=True, timeout=timeout, env=env)
    if common.returncode != 0:
        # Only "not a repository" means no repo: any other failure must not drop the repo's and branch's switches.
        if "not a git repository (or any of the parent directories)" in common.stderr:  # not a broken worktree
            return None, None, None
        raise OSError(f"git rev-parse failed in {cwd}: {common.stderr.strip()[-200:]}")
    repo = review_stamp.repo_name_of(common.stdout.strip())
    if repo in ("", ".", ".."):  # no name to show the user or to start the store's file names with
        raise OSError(f"can't name the repository of {cwd}")
    # The full ref: --short, like rev-parse --abbrev-ref, says heads/<branch> when a tag has the branch's name.
    head = subprocess.run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=cwd, capture_output=True, text=True,
                          timeout=max(deadline - time.monotonic(), 0.1), env=env)
    if head.returncode not in (0, 1):  # 1: detached
        raise OSError(f"git symbolic-ref failed in {cwd}: {head.stderr.strip()[-200:]}")
    ref = head.stdout.strip()
    return repo, ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else None, common.stdout.strip()


def repo_key(common):
    """The repo's name in the store: its directory name, plus a short hash of its git common dir's path, so two repos
    with one name keep their own switches and every worktree of one shares them."""
    real = os.path.realpath(common)
    return f"{review_stamp.repo_name_of(common)}-{hashlib.sha256(os.fsencode(real)).hexdigest()[:8]}"


def store_files(common, branch):
    """[(scope, path)] from the widest scope to the narrowest, for the scopes that apply to a branch of the repo whose
    git common dir is `common`."""
    files = [("global", os.path.join(STORE, "global.json"))]
    if common:
        key = repo_key(common)
        files.append(("repo", os.path.join(STORE, "repo", key + ".json")))
        if branch:
            files.append(("branch", os.path.join(STORE, "branch", key, review_stamp.branch_key(branch) + ".json")))
    return files


def followed_checkout(cwd, timeout):
    """(git common dir, branch) of the checkout in cwd, once a renamed branch has its earlier name's switches."""
    deadline = time.monotonic() + timeout
    _, branch, common = checkout(cwd, timeout)
    if branch:
        follow_rename(common, branch, deadline)
    return common, branch


def follow_rename(common, branch, deadline):
    """Move the switches of this branch's earlier name to it, the first time it is read or written after
    `git branch -m`: before then the guard may read it, so no stamp path can do this. Raises OSError or
    subprocess.SubprocessError when its reflog or the move fails."""
    if earlier_switches(common, branch, deadline):
        with open(os.path.join(STORE, ".lock"), "w") as lock:
            while True:  # not a blocking flock: the guard must answer within its budget, not wait on a writer
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise TimeoutError("the phase switch store stayed locked, so a renamed branch's switches "
                                           "couldn't be followed") from None
                    time.sleep(0.05)
            name = earlier_switches(common, branch, deadline)  # again: another process may have moved them
            if name:
                own = dict(store_files(common, branch))["branch"]
                for source in branch_switches(common, name):
                    target = roles_file(own) if source.startswith(ROLES_STORE + os.sep) else own
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    os.rename(source, target)
                    log("phase_switches", "phase-switch-rename", {"cwd": common},
                        f"moved {os.path.basename(source)} to the renamed branch {branch}")


def earlier_switches(common, branch, deadline):
    """This branch's newest earlier name that has switches or roles, or None when the branch has its own. A name that
    is a branch again keeps its files: a fallback read would hand them to whichever branch read them first."""
    if branch_switches(common, branch):
        return None
    for name in earlier_names(common, branch, deadline):
        if name != branch and branch_switches(common, name) and not branch_exists(common, name, deadline):
            return name
    return None


def earlier_names(common, branch, deadline):
    """Earlier names of this branch, newest first: git carries a branch's reflog across renames. Read from the file, as
    this runs on the guard's path, and through git only where refs live in a reftable, which has no such files."""
    if os.path.isdir(os.path.join(common, "reftable")):
        shown = subprocess.run(["git", "--git-dir", common, "reflog", "show", "--format=%gs", f"refs/heads/{branch}",
                                "--"], capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"},
                               timeout=time_left(deadline))
        if shown.returncode != 0 and "bad revision" not in shown.stderr:  # bad revision: no commit yet
            raise OSError(f"git reflog failed for branch {branch}: {shown.stderr.strip()[-200:]}")
        messages = shown.stdout.splitlines()
    else:
        try:
            with open(os.path.join(common, "logs", "refs", "heads", branch), errors="replace") as fh:
                messages = [line.partition("\t")[2] for line in fh][::-1]
        except FileNotFoundError:  # no commit yet, or core.logAllRefUpdates off: git kept no record of a rename
            return []
        except OSError as error:
            raise OSError(f"Couldn't read the reflog of branch {branch} to follow a rename: {error}") from error
        time_left(deadline)  # a read has no timeout of its own: one that outlasts the budget still ends it
    names = []
    for message in messages:
        if message.startswith("Branch: copied "):  # `git branch -c` copies the reflog: older names are the source's
            break
        renamed = RENAMED.match(message)
        if renamed:
            names.append(renamed.group(1))
    return names


def time_left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("ran out of time following a branch rename")
    return left


def branch_exists(common, name, deadline):
    shown = subprocess.run(["git", "--git-dir", common, "show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
                           capture_output=True, text=True, timeout=time_left(deadline))
    if shown.returncode not in (0, 1):
        raise OSError(f"git show-ref failed for branch {name}: {shown.stderr.strip()[-200:]}")
    return shown.returncode == 0


def read(path):
    try:
        with open(path) as fh:
            switches = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as error:
        raise StoreError(f"Couldn't read the phase switches in {path}: {error}") from error
    if not isinstance(switches, dict) or any(not valid_switch(k, v) for k, v in switches.items()):
        raise StoreError(f"Couldn't read the phase switches in {path}: expected {{phase: \"on\" | \"off\"}}, and "
                         f"{ROUNDS} a number from 0 to 9")
    return switches


def roles_file(path):
    """The roles file of the scope whose switch file is at path."""
    return os.path.join(ROLES_STORE, os.path.relpath(path, STORE))


def read_roles(path):
    """{role: "<harness>[:<model>[:<effort>]]"} stored at path, leaving out an entry this kit can't run (one a newer kit
    wrote, as the phases do): the role then comes from a wider scope. Raises StoreError when the file can't be read."""
    usable = {}
    for role, text in stored_roles(path).items():
        try:
            if role not in ROLES or not isinstance(text, str):
                raise ValueError("not a role this kit knows")
            role_from(role, text, "")
            usable[role] = text
        except ValueError:
            pass  # not logged: every status-line refresh reads it
    return usable


def stored_roles(path):
    """Everything stored at path, what read_roles() leaves out included, so a write keeps a newer kit's entries.
    Raises StoreError when the file can't be read."""
    try:
        with open(path) as fh:
            stored = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as error:
        raise StoreError(f"Couldn't read the roles in {path}: {error}") from error
    if not isinstance(stored, dict):
        raise StoreError(f"Couldn't read the roles in {path}: expected {{\"main\" | \"support\": "
                         "\"<harness>[:<model>[:<effort>]]\"}")
    return stored


def role_from(role, text, scope):
    """The Role that `text`, `<harness>[:<model>[:<effort>]]`, names for `role`, set in `scope`. Raises ValueError
    saying what is wrong."""
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"`{text}` has more parts than <harness>:<model>:<effort>")
    harness, model, effort = parts + [None] * (3 - len(parts))
    if harness not in HARNESSES:
        raise ValueError(f"Unknown harness `{harness}`; the harnesses are {', '.join(HARNESSES)}")
    if role == "main" and harness == "antigravity":
        raise ValueError("Antigravity can't be the main role: it has no kit adapter yet (instructions, hooks and guards)")
    if model is not None and not MODEL_ID.fullmatch(model):
        raise ValueError(f"`{model}` isn't a model id: lowercase letters, digits, dots, dashes and underscores")
    default_model, default_effort = HARNESSES[harness]
    if effort is not None and default_effort is None:
        raise ValueError(f"{harness} takes no effort: its model ids carry it, as {default_model} does")
    if effort is not None and effort not in EFFORTS:
        raise ValueError(f"Unknown effort `{effort}`; the efforts are {', '.join(EFFORTS)}")
    return Role(harness, model or default_model, effort or default_effort, scope)


def valid_switch(key, value):
    if key == ROUNDS:
        return type(value) is int and 0 <= value <= 9  # bool is an int subclass: true isn't a count
    return value in ("on", "off")


def phases_off(cwd, timeout=5):
    """{phase: why it is off} for the checkout in cwd. Raises StoreError when a switch file can't be read."""
    return phases_off_in(*followed_checkout(cwd, timeout))


def phases_off_in(common, branch):
    state = {}
    for scope, path in store_files(common, branch):
        switches = read(path)
        # Within one file the current name wins over the former one; across files the narrowest scope still does.
        switches = {**{FORMER_NAMES[k]: v for k, v in switches.items() if k in FORMER_NAMES}, **switches}
        # A phase a newer kit added isn't an error: an older hook running beside it must not hold every gate.
        state.update({phase: (value, scope) for phase, value in switches.items() if phase in PHASES})
    return {phase: scope for phase, (value, scope) in state.items() if value == "off"}


def review_rounds(cwd, timeout=5):
    """(re-check rounds after the review's first pass, the scope that set them or "default"). Raises StoreError
    when a switch file can't be read."""
    return review_rounds_in(*followed_checkout(cwd, timeout))


def review_rounds_in(common, branch):
    rounds = DEFAULT_ROUNDS, "default"
    for scope, path in store_files(common, branch):
        switches = read(path)
        if ROUNDS in switches:
            rounds = switches[ROUNDS], scope
    return rounds


def roles(cwd, timeout=5):
    """{role: Role} in effect for the checkout in cwd. Raises StoreError when a roles file can't be read."""
    return roles_in(*followed_checkout(cwd, timeout))


def roles_in(common, branch):
    found = {role: role_from(role, DEFAULT_ROLES[role], "default") for role in ROLES}
    for scope, path in store_files(common, branch):
        for role, text in read_roles(roles_file(path)).items():
            found[role] = role_from(role, text, scope)
    return found


def roles_naming(harness):
    """([(role, scope)], [why a file couldn't be read]): every role naming `harness` in any scope, whichever checkout
    it applies to, and the defaults. A scope is `default`, `global`, `repo <name>` or `branch <name> in <repo>`."""
    found = [(role, "default") for role in ROLES if DEFAULT_ROLES[role].split(":")[0] == harness]
    unreadable = []

    def listed(path):
        try:
            return sorted(os.listdir(path))
        except FileNotFoundError:
            return []
        except OSError as error:
            unreadable.append(f"Couldn't read the roles in {path}: {error}")
            return []
    files = [("global", os.path.join(ROLES_STORE, "global.json"))]
    # A repo key is the repo's name, a dash and 8 hex digits (repo_key); a branch's file is its branch_key.
    files += [(f"repo {name[:-len('.json')].rsplit('-', 1)[0]}", os.path.join(ROLES_STORE, "repo", name))
              for name in listed(os.path.join(ROLES_STORE, "repo")) if name.endswith(".json")]
    # Only a repo's folder holds branch files: Finder leaves a .DS_Store beside them.
    for key in (key for key in listed(os.path.join(ROLES_STORE, "branch"))
                if os.path.isdir(os.path.join(ROLES_STORE, "branch", key))):
        files += [(f"branch {name[:-len('.json')].replace('~', '/')} in {key.rsplit('-', 1)[0]}",
                   os.path.join(ROLES_STORE, "branch", key, name))
                  for name in listed(os.path.join(ROLES_STORE, "branch", key)) if name.endswith(".json")]
    for scope, path in files:
        try:
            stored = read_roles(path)
        except StoreError as error:
            unreadable.append(str(error))
            continue
        found += [(role, scope) for role in ROLES if stored.get(role, "").split(":")[0] == harness]
    return found, unreadable


def phases_and_roles(cwd, timeout=5):
    """(phases off, roles, None) for the checkout in cwd, from one look at git, or (phases off, None, why) when only the
    roles can't be read. Raises StoreError when a switch file can't be read."""
    common, branch = followed_checkout(cwd, timeout)
    off = phases_off_in(common, branch)
    try:
        return off, roles_in(common, branch), None
    except StoreError as error:
        return off, None, str(error)


def inactive(phase, support):
    """Why the switch `phase` switches nothing while `support` is the support role, or None when it does."""
    harness = SUPPORT_ALIASES.get(phase)
    return f"inactive: support is {support.harness}" if support and harness and harness != support.harness else None


def support_reading_off(off, support):
    """The switches in `off` that turn the support reading off while `support` is the support role. With support
    unknown (None), every reviewer switch counts: a reading the user may have kept off stays off."""
    return [phase for phase in PHASES if phase in off and (phase == "second-model" or phase in SUPPORT_ALIASES and (
        support is None or SUPPORT_ALIASES[phase] == support.harness))]


def describe_roles(found):
    return ", ".join(f"{role} {found[role].spec} ({found[role].scope})" for role in ROLES)


def phases_off_or_error(cwd, timeout=5):
    """(phases off, None), or ({}, a sentence saying why) when the switches can't be read: then every phase is on."""
    try:
        return phases_off(cwd, timeout), None
    except (StoreError, OSError, subprocess.SubprocessError, ValueError) as error:
        return {}, f"{error}, so every phase counts as on: tell the user"


def describe(off, support=None):
    """The phases off, each with its scope, and a reviewer switch that switches nothing marked inactive."""
    return ", ".join(f"{phase} ({off[phase]})" + (f" ({inactive(phase, support)})" if inactive(phase, support) else "")
                     for phase in PHASES if phase in off) or "none"


def apply_phase_line(prompt, cwd):
    """Record the switch the message's first line asks for. Returns what to tell the agent, or None when the
    message doesn't open with a phase, review-rounds or role line."""
    role = ROLE_LINE.match(prompt)
    if role:
        done, said, hint = set_role(role.group(1).lower(), role.group(2).lower().split(), cwd,
                                    f"`{ROLE_FORM} [branch|repo|global]`")
        then = "Confirm it to the user in one line." if done and not hint else f"Tell the user; {hint}"
        return f"The user's `role` line: {said} {then}"
    rounds = ROUNDS_LINE.match(prompt)
    if rounds:
        switched, said, hint = switch(ROUNDS, rounds.group(1).lower().split(), cwd,
                                      f"`{ROUNDS} <0-9> [branch|repo|global]`")
        then = ("Confirm it to the user in one line; the review runs that many re-checks." if switched and not hint else
                f"Tell the user; {hint}")
        return f"The user's `{ROUNDS}` line: {said} {then}"
    line = PHASE_LINE.match(prompt)
    if not line:
        return None
    action, words = line.group(1).lower(), line.group(2).lower().split()
    switched, said, hint = switch(action, words, cwd, f"`phase {action} <phase> [branch|repo|global]`")
    then = ("Confirm it to the user in one line, and skip the steps of the phases off." if switched else
            f"Tell the user; {hint}")
    return f"The user's `phase {action}` line: {said} {then}"


class Refused(Exception):
    """A write to the store that didn't happen: what happened, and what the user can do."""
    def __init__(self, said, hint):
        super().__init__(said)
        self.said, self.hint = said, hint


def write_scope(scope, cwd, doing, undone, reader, change, file_of=lambda path: path):
    """Apply change() to the contents reader() gives of `scope`'s file for the checkout in cwd (file_of() of its switch
    file), under the store's lock,
    and drop bin/phase's cached label. Returns (repo, branch, git common dir, the StoreError following a rename raised
    or None); raises Refused, saying it couldn't `doing` and `undone`, when the scope doesn't apply or the write fails."""
    try:
        repo, branch, common = checkout(cwd)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise Refused(f"Couldn't {doing}, git failed: {error}. {undone}.", "try again once git works there.") from error
    quiet = undone[0].lower() + undone[1:]
    if scope != "global" and not repo:
        raise Refused(f"Can't {doing} for the {scope}: {cwd} isn't in a git repository, so {quiet}.",
                      "the global scope works anywhere.")
    if scope == "branch" and not branch:
        raise Refused(f"Can't {doing} for this branch: HEAD in {cwd} is on no branch, so {quiet}.",
                      "the repo or global scope works there.")
    unfollowed = None
    try:
        if branch:  # before the write reads its file: a renamed branch keeps what its earlier name had
            follow_rename(common, branch, time.monotonic() + 5)
    except (OSError, subprocess.SubprocessError) as error:
        if scope == "branch":  # only the branch's own file depends on its earlier name
            raise Refused(f"Couldn't {doing}: {error}. {undone}.", "try again once that is fixed.") from error
        unfollowed = StoreError(str(error))
    path = file_of(dict(store_files(common, branch))[scope])
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Two sessions switching at once: the lock keeps one from writing back what it read before the other wrote.
        with open(os.path.join(STORE, ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            contents = reader(path)
            change(contents)
            fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
            with os.fdopen(fd, "w") as fh:
                json.dump(contents, fh, indent=1, sort_keys=True)
            os.replace(temporary, path)
    except (OSError, StoreError) as error:
        raise Refused(f"Couldn't {doing}: {error}. {undone}.", "fix or delete the file the error names.") from error
    if branch:  # bin/phase's cached label; other checkouts' age out within its 15 s
        try:
            os.remove(review_stamp.phase_cache(common, branch))
        except OSError:
            pass
    return repo, branch, common, unfollowed


def scope_name(scope, repo, branch):
    return {"branch": f"branch {branch} of {repo}", "repo": f"every branch of {repo}", "global": "every repo"}[scope]


def switch(action, words, cwd, form):
    """Record `<action> <words>` for the checkout in cwd, asked in `form`: (whether it was recorded, what happened,
    and when it wasn't, or a review-rounds value was but doesn't apply yet, what the user can do). The action is off,
    on or review-rounds."""
    if not 1 <= len(words) <= 2:
        return False, f"Not {form}: nothing was switched.", \
            f"the form is {form}, branch when left out." if action == ROUNDS else f"the phases are {', '.join(PHASES)}."
    phase, scope = words[0], words[1] if len(words) == 2 else "branch"
    phase = FORMER_NAMES.get(phase, phase)
    if action == ROUNDS:
        if not re.fullmatch(r"[0-9]", phase):  # not isdigit(), which takes "²"
            return False, f"`{phase}` isn't a number of re-check rounds from 0 to 9: nothing was switched.", \
                f"the form is {form}, branch when left out."
        key, value, what = ROUNDS, int(phase), f"{ROUNDS} to {phase}"
    elif phase not in PHASES:
        return False, f"Unknown phase `{phase}`: nothing was switched.", f"the phases are {', '.join(PHASES)}."
    else:
        key, value, what = phase, action, f"{phase} {action}"
    if scope not in SCOPES:
        return False, f"Unknown scope `{scope}`: nothing was switched.", f"the form is {form}, branch when left out."

    def change(switches):
        switches[key] = value
        for former in (f for f, current in FORMER_NAMES.items() if current == key):
            switches.pop(former, None)
    try:
        repo, branch, common, unfollowed = write_scope(scope, cwd, f"switch {what}", "Nothing was switched", read, change)
    except Refused as refused:
        return False, refused.said, refused.hint
    where = scope_name(scope, repo, branch)
    try:
        if unfollowed:
            raise unfollowed
        off = phases_off_in(common, branch)
        rounds, set_in = review_rounds_in(common, branch)
    except StoreError as error:
        problem = str(error)[0].lower() + str(error)[1:]
        if action == ROUNDS:  # the review reads an unreadable store as the default, not as the value just saved
            return True, (f"Saved {what} for {where}, but {problem}, so the review runs {DEFAULT_ROUNDS} re-check "
                          "round (the default) here until that file is fixed or deleted."), \
                "fix or delete the file the error names, and the saved value applies."
        return True, (f"Switched {what} for {where}, but {problem}, so every phase counts as on here until that file "
                      "is fixed or deleted."), None
    if action == ROUNDS:
        still = " A narrower setting overrides it here." if set_in != scope else ""
        return True, f"Switched {what} for {where}.{still} Review re-check rounds here now: {rounds} ({set_in}).", None
    still = (" A narrower switch keeps it on here." if action == "off" and phase not in off else
             " A narrower switch keeps it off here." if action == "on" and phase in off else "")
    try:
        support = roles_in(common, branch)["support"]
    except StoreError as error:
        support = None
        if phase in SUPPORT_ALIASES:
            still += f" The support role can't be read ({error}), so {phase} may switch nothing."
    note = inactive(phase, support) if phase in off else None
    if note:  # an alias the support role makes inactive: the agent must not skip a reading that still runs
        runs = ", so the support reading still runs" if not support_reading_off(off, support) else ""
        still += f" It switches nothing here ({note}){runs}."
    return True, f"Switched {phase} {action} for {where}.{still} Phases off here now: {describe(off, support)}.", None


def set_role(role, words, cwd, form):
    """Record `<harness spec>|default [scope]` as `role` for the checkout in cwd, asked in `form`: (whether it was
    recorded, what happened, and what the user can do next, or None)."""
    if not role:
        return False, f"Not {form}: nothing was set.", f"the form is {form}, branch when left out."
    if role not in ROLES:
        return False, f"Unknown role `{role}`: nothing was set.", f"the roles are {', '.join(ROLES)}."
    if not 1 <= len(words) <= 2:
        return False, f"Not {form}: nothing was set.", f"the form is {form}, branch when left out."
    text, scope = words[0], words[1] if len(words) == 2 else "branch"
    try:
        given = None if text == "default" else role_from(role, text, scope)
    except ValueError as error:
        return False, f"{error}: nothing was set.", f"the form is {form}, branch when left out."
    if scope not in SCOPES:
        return False, f"Unknown scope `{scope}`: nothing was set.", f"the form is {form}, branch when left out."

    def change(stored):
        if given:
            stored[role] = text
        else:
            stored.pop(role, None)
    try:
        repo, branch, common, unfollowed = write_scope(scope, cwd, f"set the {role} role", "Nothing was set", stored_roles,
                                                       change, roles_file)
    except Refused as refused:
        return False, refused.said, refused.hint
    where = scope_name(scope, repo, branch)
    done = f"Set the {role} role to {given.spec} for {where}" if given else f"Cleared the {role} role for {where}"
    try:
        if unfollowed:
            raise unfollowed
        now = roles_in(common, branch)
    except StoreError as error:
        return True, f"{done}, but {str(error)[0].lower() + str(error)[1:]}.", \
            "fix or delete the file the error names: until then the roles can't be read here."
    still = " A narrower setting overrides it here." if given and now[role].scope != scope else ""
    return True, f"{done}.{still} Roles here now: {describe_roles(now)}.", None


REFUSED = 3  # not 1: Python exits 1 on a crash, which may come after the write


def branch_switches(common, branch):
    """The files holding a branch's own switches and roles, empty when it has neither. Raises OSError when it can't
    tell."""
    path = dict(store_files(common, branch))["branch"]
    found = []
    for candidate in (path, roles_file(path)):
        try:
            os.stat(candidate)  # not os.path.exists, which says no when the store can't be searched
            found.append(candidate)
        except FileNotFoundError:
            pass
    return found


def forget_branch(common, branch):
    """Remove a deleted branch's switches and roles, and bin/phase's cached label for it with its refresh lock, so a new
    branch of that name starts with every phase on and gets its own label at once. True when it had either. Raises
    OSError."""
    for path in (review_stamp.phase_cache(common, branch), review_stamp.phase_lock(common, branch)):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
    path, had = dict(store_files(common, branch))["branch"], False
    try:
        with open(os.path.join(STORE, ".lock"), "w") as lock:  # not under a switch() writing it back
            fcntl.flock(lock, fcntl.LOCK_EX)
            for each in (path, roles_file(path)):
                try:
                    os.remove(each)
                    had = True
                except FileNotFoundError:
                    pass
    except FileNotFoundError:  # no store
        return False
    return had


def main():
    """`set <off|on> <phase> [branch|repo|global]`, `set review-rounds <0-9> [branch|repo|global]` or `set role
    <main|support> <harness spec|default> [branch|repo|global]`, a scope also as `--repo`: the /flow command's way in. The shell guard keeps the agent from running it; the mod runs it only for a
    command the user typed."""
    if sys.argv[1:2] != ["set"] or len(sys.argv) < 3:
        print("usage: phase_switches.py set <off|on> <phase> | review-rounds <0-9> | role <main|support> "
              "<harness>[:<model>[:<effort>]]|default [branch|repo|global|--repo|--global]", file=sys.stderr)
        return 2
    action = sys.argv[2].lower()
    words = [word[2:] if word[2:] in SCOPES and word.startswith("--") else word for word in map(str.lower, sys.argv[3:])]
    if action not in ("off", "on", ROUNDS, "role"):
        print(f"`{action}` must be off, on, {ROUNDS} or role: nothing was switched.")
        return REFUSED
    cwd = os.getcwd()
    if action == "role":
        switched, said, hint = set_role(words[0] if words else "", words[1:], cwd, f"`/flow {ROLE_FORM} [--repo|--global]`")
    else:
        form = (f"`/flow {ROUNDS} <0-9> [--repo|--global]`" if action == ROUNDS else
                f"`/flow {action} <phase> [--repo|--global]`")
        switched, said, hint = switch(action, words, cwd, form)
    if switched:
        log("phase_switches", "phase-switch", {"cwd": cwd}, "/flow: " + said)
    print(f"{said} {hint[0].upper() + hint[1:]}" if hint else said)  # a switch that took can still carry a caveat
    return 0 if switched else REFUSED


if __name__ == "__main__":
    sys.exit(main())
