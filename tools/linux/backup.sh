#!/usr/bin/env bash
# Copies the FLEX3 Light server's data, config and keys to a backup target: a folder on another disk
# or, as rsync writes it, user@host:/path. The Linux counterpart of tools/workstation/backup.ps1.
#
# Run daily by flex3-light-backup.timer (setup.sh --backup-target). The copy only adds and updates, it
# never deletes: a recording deleted on the server stays in the backup until someone removes it there.
# accounts.sqlite is copied through SQLite's own backup, so a write during the copy cannot tear it.
# The log is backup.log in the logs folder.
#
#   sudo bash backup.sh --target /mnt/backup/flex3-light
set -uo pipefail

ROOT="/opt/flex3-light"
TARGET=""
while [ $# -gt 0 ]; do
    case "$1" in
        --root) ROOT="$2"; shift 2 ;;
        --target) TARGET="$2"; shift 2 ;;
        *) echo "unknown option $1" >&2; exit 1 ;;
    esac
done
[ -n "$TARGET" ] || { echo "--target is missing" >&2; exit 1; }
PY="$ROOT/venv/bin/python"
read -r DATA LOGS < <("$PY" -c 'import json, sys; c = json.load(open(sys.argv[1])); print(c["data"], c.get("logs") or sys.argv[2])' \
    "$ROOT/config.json" "$ROOT/logs")
LOG="$LOGS/backup.log"
TARGET="${TARGET%/}"

case "$TARGET" in *:*) ;; *) mkdir -p "$TARGET/data" "$TARGET/config" ;; esac
rsync -a --exclude logs --exclude 'accounts.sqlite*' "$DATA/" "$TARGET/data/" >> "$LOG" 2>&1
copied=$?
rsync -a "$ROOT/config.json" "$ROOT/secrets.json" "$TARGET/config/" >> "$LOG" 2>&1 || copied=$?

snapshot="$(mktemp --suffix=.sqlite)"
"$PY" -c 'import sqlite3, sys; s = sqlite3.connect(sys.argv[1]); d = sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()' \
    "$DATA/accounts.sqlite" "$snapshot" \
    && rsync -a "$snapshot" "$TARGET/data/accounts.sqlite" >> "$LOG" 2>&1
accounts=$?
rm -f "$snapshot"

echo "$(date '+%Y-%m-%d %H:%M') rsync $copied, accounts $accounts" >> "$LOG"
[ "$copied" -eq 0 ] && [ "$accounts" -eq 0 ]
