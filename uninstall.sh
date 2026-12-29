#!/bin/sh
# Take out of the coding agents everything install.sh put in them. The kit itself, and your files in it, stay.
exec python3 -B "$HOME/.agents/adapters/install.py" --uninstall "$@"
