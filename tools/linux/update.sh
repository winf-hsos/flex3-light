#!/usr/bin/env bash
# Brings the FLEX3 Light server on a Linux machine to another commit or tag, without cutting off a
# lecture that is being joined or a pipeline step that is running. The Linux counterpart of
# tools/workstation/update.ps1.
#
# Fetches the code, waits until the server reports twice in a row that it is idle (GET /status:
# nothing assembling, nothing running, nothing queued), stops the service, checks out the new commit,
# installs the requirements and starts the service again. An upload in progress is no reason to wait:
# the app sends the missing parts again once the server answers.
#
# With --auto it is flex3-light-update.service, started every quarter of an hour by its timer: silent
# when there is nothing new, writing to logs/update.log only when it updates. A busy server is not
# waited for long, the next run tries again. Should the new code not answer, it goes back to the
# commit before by itself and notes the new one in update-failed.txt, so it is not tried again until
# a newer commit arrives.
#
#   sudo bash update.sh
#   sudo bash update.sh --ref v0.2.0
set -euo pipefail

ROOT="/opt/flex3-light"
SERVICE_USER="flex3"
REF="origin/main"
WAIT_MINUTES=120
FORCE=0
AUTO=0
while [ $# -gt 0 ]; do
    case "$1" in
        --root) ROOT="$2"; shift 2 ;;
        --user) SERVICE_USER="$2"; shift 2 ;;
        --ref) REF="$2"; shift 2 ;;
        --wait-minutes) WAIT_MINUTES="$2"; shift 2 ;;
        --force) FORCE=1; shift ;;
        --auto) AUTO=1; shift ;;
        *) echo "unknown option $1" >&2; exit 1 ;;
    esac
done
[ "$(id -u)" -eq 0 ] || { echo "Please run this with sudo." >&2; exit 1; }

SERVICE="flex3-light.service"
CODE="$ROOT/code"
PY="$ROOT/venv/bin/python"
FAILED="$ROOT/update-failed.txt"
PORT="$("$PY" -c 'import json, sys; print(json.load(open(sys.argv[1])).get("port", 8765))' "$ROOT/config.json")"
STATUS_URL="http://127.0.0.1:$PORT/status"
git_() { runuser -u "$SERVICE_USER" -- git -C "$CODE" "$@"; }
status() { curl -fsS --max-time 10 "$STATUS_URL" 2>/dev/null || true; }
field() { "$PY" -c 'import json, sys; print(json.loads(sys.argv[1]).get(sys.argv[2], ""))' "$1" "$2"; }

git_ fetch --quiet --tags origin
target="$(git_ rev-parse "$REF^{commit}")"
current="$(git_ rev-parse HEAD)"
if [ "$target" = "$current" ] && [ "$FORCE" -eq 0 ]; then
    [ "$AUTO" -eq 1 ] || echo "Already at $current."
    exit 0
fi
if [ "$AUTO" -eq 1 ] && [ -f "$FAILED" ] && [ "$(tr -d '[:space:]' < "$FAILED")" = "$target" ]; then exit 0; fi
if [ "$AUTO" -eq 1 ]; then
    exec >> "$ROOT/logs/update.log" 2>&1
    echo "$(date '+%Y-%m-%d %H:%M') automatic update"
fi
if [ -n "$(git_ status --porcelain --untracked-files=no)" ]; then
    echo "The checkout in $CODE has local changes; nothing is changed. Look at 'git -C $CODE status'." >&2
    exit 1
fi
from="$(git_ describe --tags --always HEAD)"
to="$(git_ describe --tags --always "$target")"
echo "Update $from -> $to"
git_ log --oneline "$current..$target" | tail -n 20 | sed 's/^/  /'

# ------------------------------------------------------------------ wait until idle
deadline=$(( $(date +%s) + WAIT_MINUTES * 60 ))
idle_once=0
while true; do
    s="$(status)"
    if [ -z "$s" ]; then echo "The server does not answer; going on."; break; fi
    if [ "$(field "$s" busy)" != "True" ]; then
        if [ "$idle_once" -eq 1 ]; then break; fi
        idle_once=1; sleep 15; continue
    fi
    idle_once=0
    if [ "$(date +%s)" -gt "$deadline" ]; then
        if [ "$FORCE" -eq 1 ]; then echo "Still busy after $WAIT_MINUTES minutes; restarting anyway (--force)."; break; fi
        echo "Still busy after $WAIT_MINUTES minutes (running: $(field "$s" active), queued: $(field "$s" queued)," \
             "assembling: $(field "$s" assembling)). Nothing changed." >&2
        exit 1
    fi
    echo "$(date +%H:%M) busy: running $(field "$s" active), queued $(field "$s" queued), assembling $(field "$s" assembling); waiting"
    sleep 30
done

# ------------------------------------------------------------------ swap the code
# prints the status of the server on the commit, or nothing if it does not answer
switch_code() {
    local commit="$1" ok=1 s=""
    systemctl stop "$SERVICE"
    if git_ checkout --quiet --detach "$commit"; then
        runuser -u "$SERVICE_USER" -- "$PY" -m pip install --quiet -r "$CODE/server/requirements.txt" \
            || echo "pip install failed; starting anyway." >&2
    else
        ok=0
    fi
    systemctl start "$SERVICE"
    [ "$ok" -eq 1 ] || { echo "git checkout failed; the server runs the old code again." >&2; exit 1; }
    for _ in $(seq 30); do
        sleep 2
        s="$(status)"
        [ -n "$s" ] && break
    done
    printf '%s' "$s"
}

s="$(switch_code "$target")"
if [ -z "$s" ] && [ "$AUTO" -eq 1 ]; then
    echo "The server does not answer on $to; back to $from."
    echo "$target" > "$FAILED"
    switch_code "$current" > /dev/null
    echo "The update to $to did not start (see $ROOT/logs/server.log); the server runs $from again." >&2
    exit 1
fi
if [ -z "$s" ]; then
    echo "The server does not answer after the update. See $ROOT/logs/server.log; back with --ref $current." >&2
    exit 1
fi
rm -f "$FAILED"
echo "Running $(field "$s" version). Back to the version before: update.sh --ref $current"
