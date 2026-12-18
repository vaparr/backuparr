#!/bin/bash
# Starts backuparr.py with the same arguments, after checking that Python is usable.
here=$(dirname "$(realpath -s "$0")")

if ! python3 -c 'import sys, tomllib; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    message="Nothing was backed up: backuparr needs Python 3.11 or later (found: $(python3 --version 2>&1 | tail -1)). On Unraid, install or update a Python 3 plugin."
    echo "[ERROR] $message" >&2
    notify=/usr/local/emhttp/webGui/scripts/notify
    [ -x $notify ] && $notify -e "[Backuparr]" -s "[Backuparr Failed]" -d "$message" -i "alert"
    exit 1
fi

# exec: same process id, so stopping this script stops the backup (which then restarts a stopped container)
exec python3 "$here/backuparr.py" "$@"
