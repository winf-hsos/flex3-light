#!/usr/bin/env bash
# Puts the project's keys for the AI services into secrets.json, asking for each one without showing
# it, so a key never stands on the screen, in a command line or in the shell history. Enter keeps a
# key as it is. Afterwards each key is tried with a harmless read request to its service (the list
# of models, the last transcript), and the server restarts to load them.
#
#   sudo bash keys.sh                 ask for the keys, check them, restart the server
#   sudo bash keys.sh --check         only check the keys that are there
#   options: --root /opt/flex3-light  --service flex3-light
set -euo pipefail

ROOT="/opt/flex3-light"
SERVICE="flex3-light"
ASK=1
while [ $# -gt 0 ]; do
    case "$1" in
        --root) ROOT="$2"; shift 2 ;;
        --service) SERVICE="$2"; shift 2 ;;
        --check) ASK=0; shift ;;
        -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option $1" >&2; exit 1 ;;
    esac
done

[ "$(id -u)" -eq 0 ] || { echo "Please run this with sudo." >&2; exit 1; }
SECRETS="$ROOT/secrets.json"
[ -f "$SECRETS" ] || { echo "$SECRETS is missing; run setup.sh first." >&2; exit 1; }

# getpass reads from the terminal itself, so the script can come in on stdin
python3 - "$SECRETS" "$ASK" <<'PY'
import getpass, json, sys, urllib.error, urllib.request

path, ask = sys.argv[1], sys.argv[2] == "1"
services = ("openai", "assemblyai", "elevenlabs")
with open(path, encoding="utf-8") as f:
    secrets = json.load(f)

if ask:
    for name in services:
        state = "set" if secrets.get(name) else "empty"
        value = getpass.getpass(f"{name} key ({state}, Enter keeps it): ").strip()
        if value:
            secrets[name] = value
    # writing into the existing file keeps its owner and its mode 600
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(secrets, indent=2) + "\n")
    print(f"written: {path}")

requests = {
    "openai": ("https://api.openai.com/v1/models", lambda k: {"Authorization": f"Bearer {k}"}),
    "assemblyai": ("https://api.assemblyai.com/v2/transcript?limit=1", lambda k: {"Authorization": k}),
    "elevenlabs": ("https://api.elevenlabs.io/v1/models", lambda k: {"xi-api-key": k}),
}
for name in services:
    key = secrets.get(name)
    if not key:
        print(f"  {name:<11} empty")
        continue
    url, headers = requests[name]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers(key)), timeout=15) as r:
            print(f"  {name:<11} ok ({r.status})")
    except urllib.error.HTTPError as e:
        hint = " - key rejected" if e.code in (401, 403) else ""
        print(f"  {name:<11} failed ({e.code}){hint}")
    except OSError as e:
        print(f"  {name:<11} not reachable ({e})")
PY

if [ "$ASK" -eq 1 ]; then
    systemctl restart "$SERVICE"
    echo "$SERVICE restarted"
fi
