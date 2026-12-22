#!/bin/sh
# Runs a Claude Code hook from this folder with a Python 3.10 or newer: the project's
# .venv first, then python3, python, or the Windows launcher. The hook's input arrives
# on stdin. Usage (from .claude/settings.json):  sh scripts/claude_hooks/run.sh <hook>
dir=${CLAUDE_PROJECT_DIR:-$(pwd)}
hook="$dir/scripts/claude_hooks/$1.py"

for py in "$dir/.venv/bin/python" "$dir/.venv/Scripts/python.exe"; do
    [ -x "$py" ] && exec "$py" "$hook"
done
for py in python3 python; do
    if command -v "$py" >/dev/null 2>&1 &&
        "$py" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        exec "$py" "$hook"
    fi
done
if command -v py >/dev/null 2>&1; then
    exec py -3 "$hook"
fi
echo "Claude Code hook $1: no Python 3.10 or newer found, so it did not run." >&2
exit 0
