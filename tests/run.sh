#!/bin/bash
# tests/run.sh [name...]: every test file, or only the named ones, as in `tests/run.sh hooks install`.
# One test alone: python3 tests/test_hooks.py <test>
cd "$(dirname "$0")" || exit 2
[ $# -gt 0 ] || { set -- test_*.py; set -- "${@#test_}"; set -- "${@%.py}"; }
for name in "$@"; do [ -f "test_$name.py" ] || { echo "no test file named $name"; exit 2; }; done
TMPDIR=$(mktemp -d "${TMPDIR:-/tmp}/kit-tests-XXXXXX") || exit 2
export TMPDIR
trap 'rm -rf "$TMPDIR"' EXIT
fail=0
for name in "$@"; do
  printf '\n== %s\n' "$name"
  python3 "test_$name.py" || { fail=1; echo "FAIL $name"; }
done
echo
[ $fail = 0 ] && echo "ALL PASSED" || echo "FAILURES ABOVE"
exit $fail
