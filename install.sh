#!/bin/sh
# Wire ~/.agents into the coding agents installed here. Safe to re-run.
#   ./install.sh            install, repair or upgrade
#   ./install.sh --doctor   only say what is missing
#   ./install.sh --yes      install missing programs with Homebrew without asking
exec python3 -B "$HOME/.agents/adapters/install.py" "$@"
