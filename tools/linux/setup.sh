#!/usr/bin/env bash
# Sets up the FLEX3 Light server on a Linux machine (Ubuntu 22.04 or later): packages, a system user,
# code, Python environment, config, and systemd units that start the server at boot, restart it when
# it ends, take every new commit from GitHub once the server is idle, and back up the data daily.
#
# The Linux counterpart of tools/workstation/setup.ps1; both write the same config.json and start the
# same tools/workstation/run_server.py. Run it once with sudo; running it again is safe: it keeps the
# code checkout, the data and secrets.json, rewrites config.json and the units. The guide is
# docs/linux-server.md.
#
#   sudo bash setup.sh --url https://flex3.example.org
#   sudo bash setup.sh --url http://<server>:8765 --host 0.0.0.0 --backup-target /mnt/backup/flex3-light
set -euo pipefail

URL=""
ROOT="/opt/flex3-light"            # code, venv, config, secrets, logs, tools
DATA=""                            # the server's data folder; default /srv/flex3-light/data
HOST="127.0.0.1"                   # 127.0.0.1 behind a reverse proxy (Caddy), 0.0.0.0 to be reached directly
PORT=8765
SERVICE_USER="flex3"
REPO="https://github.com/winf-hsos/flex3-light.git"
REF="origin/main"
BACKUP_TARGET=""
NAME=""                            # shown in the app under its connection; default: kept, else the host name
PYTHON="python3"
TYPST_VERSION="0.15.1"             # fetched into <root>/tools when typst is not on the PATH
FFMPEG_VERSION=""                  # static build for <root>/tools/ffmpeg; default: the oldest BtbN still offers
APT=1

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [ $# -gt 0 ]; do
    case "$1" in
        --url) URL="$2"; shift 2 ;;
        --root) ROOT="$2"; shift 2 ;;
        --data) DATA="$2"; shift 2 ;;
        --host) HOST="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --user) SERVICE_USER="$2"; shift 2 ;;
        --repo) REPO="$2"; shift 2 ;;
        --ref) REF="$2"; shift 2 ;;
        --backup-target) BACKUP_TARGET="$2"; shift 2 ;;
        --name) NAME="$2"; shift 2 ;;
        --python) PYTHON="$2"; shift 2 ;;
        --typst-version) TYPST_VERSION="$2"; shift 2 ;;
        --ffmpeg-version) FFMPEG_VERSION="$2"; shift 2 ;;
        --no-apt) APT=0; shift ;;
        -h|--help) usage 0 ;;
        *) echo "unknown option $1" >&2; usage 1 ;;
    esac
done

step() { printf '\n\033[36m== %s\033[0m\n' "$1"; }
note() { printf '   %s\n' "$1"; }
warn() { printf '   \033[33m! %s\033[0m\n' "$1"; }

[ "$(id -u)" -eq 0 ] || { echo "Please run this with sudo." >&2; exit 1; }
[[ "$URL" =~ ^https?://[^/]+ ]] || { echo "--url must start with http:// or https://" >&2; exit 1; }
URL="${URL%/}"
DATA="${DATA:-/srv/flex3-light/data}"
CODE="$ROOT/code"
VENV="$ROOT/venv"
LOGS="$ROOT/logs"
TOOLS="$ROOT/tools"
CONFIG="$ROOT/config.json"
SECRETS="$ROOT/secrets.json"
as_user() { runuser -u "$SERVICE_USER" -- "$@"; }

# ------------------------------------------------------------------ packages
step "Packages"
if [ "$APT" -eq 1 ]; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    # Noto Sans stands in for Segoe UI on the cards, fontconfig lets ffmpeg find it for the captions,
    # curl asks the server whether it is idle; the text recognition (RapidOCR) comes with pip
    apt-get install -y -qq git curl rsync fonts-noto-core fontconfig python3-venv xz-utils >/dev/null
    note "git, curl, rsync, fonts-noto-core, python3-venv"
else
    note "skipped (--no-apt)"
fi
for tool in git curl "$PYTHON"; do
    if command -v "$tool" >/dev/null; then note "$tool  $(command -v "$tool")"; else warn "$tool not found"; fi
done
command -v git >/dev/null || { echo "git is needed to fetch the code." >&2; exit 1; }
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
    || { echo "$PYTHON is older than 3.10; pass --python with a newer one." >&2; exit 1; }
note "$("$PYTHON" --version)"
if command -v nvidia-smi >/dev/null; then
    nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader | while read -r l; do note "$l"; done
else
    warn "No NVIDIA driver found: rendering uses x264 on the processor and takes a multiple of the time."
fi

# ------------------------------------------------------------------ user and folders
step "User and folders"
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$ROOT" --shell /usr/sbin/nologin "$SERVICE_USER"
    note "system user $SERVICE_USER created"
fi
mkdir -p "$ROOT" "$DATA" "$LOGS" "$TOOLS"
chown "$SERVICE_USER:$SERVICE_USER" "$ROOT" "$DATA" "$LOGS" "$TOOLS"
note "$ROOT  $DATA"

# ------------------------------------------------------------------ ffmpeg
# the render needs ffmpeg 7 or later (it passes filter scripts as -/filter_complex). Ubuntu's own
# package is taken where it is new enough (24.10 and later; 26.04 has 8.0), otherwise a static build
# goes into <root>/tools/ffmpeg (Ubuntu 22.04 has 4.4, 24.04 has 6.1). BtbN's GPL builds carry x264,
# libass and NVENC; BtbN keeps only the two newest release lines, so no version is pinned by default.
step "ffmpeg"
ffmpeg_major() { "$1" -hide_banner -version 2>/dev/null | sed -n '1s/^ffmpeg version n\{0,1\}\([0-9]*\).*/\1/p'; }
apt_major() { apt-cache policy ffmpeg 2>/dev/null | sed -n 's/^ *Candidate: \([0-9]*:\)\{0,1\}\([0-9]*\).*/\2/p'; }
FFMPEG_DIR=""
if [ -x "$TOOLS/ffmpeg/bin/ffmpeg" ]; then
    FFMPEG_DIR="$TOOLS/ffmpeg/bin"
elif command -v ffmpeg >/dev/null && [ "$(ffmpeg_major ffmpeg)" -ge 7 ] 2>/dev/null; then
    note "system ffmpeg $(ffmpeg_major ffmpeg) is new enough"
elif [ "$APT" -eq 1 ] && [ -z "$FFMPEG_VERSION" ] && [ "$(apt_major)" -ge 7 ] 2>/dev/null; then
    apt-get install -y -qq ffmpeg >/dev/null
    note "ffmpeg $(ffmpeg_major ffmpeg) from Ubuntu"
else
    if [ -z "$FFMPEG_VERSION" ]; then
        FFMPEG_VERSION="$(curl -fsSL https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/latest \
            | grep -o '"name": *"ffmpeg-n[0-9.]*-latest-linux64-gpl-[0-9.]*\.tar\.xz"' \
            | sed 's/.*-gpl-\([0-9.]*\)\.tar\.xz"/\1/' | sort -V | head -n 1 || true)"
    fi
    build="ffmpeg-n$FFMPEG_VERSION-latest-linux64-gpl-$FFMPEG_VERSION"
    [ -n "$FFMPEG_VERSION" ] && curl -fsSL "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/$build.tar.xz" -o "/tmp/$build.tar.xz" \
        || { echo "ffmpeg ${FFMPEG_VERSION:-(no build found)} could not be fetched; install ffmpeg 7 or later and run this again." >&2; exit 1; }
    rm -rf "$TOOLS/ffmpeg" && mkdir -p "$TOOLS/ffmpeg"
    tar -xJf "/tmp/$build.tar.xz" -C "$TOOLS/ffmpeg" --strip-components=1
    rm -f "/tmp/$build.tar.xz"
    FFMPEG_DIR="$TOOLS/ffmpeg/bin"
fi
if [ -n "$FFMPEG_DIR" ]; then note "$FFMPEG_DIR/ffmpeg  $(ffmpeg_major "$FFMPEG_DIR/ffmpeg")"; fi

# ------------------------------------------------------------------ typst
step "Typst"
TYPST="$(command -v typst || true)"
if [ -z "$TYPST" ] && [ -x "$TOOLS/typst" ]; then TYPST="$TOOLS/typst"; fi
if [ -z "$TYPST" ]; then
    archive="typst-x86_64-unknown-linux-musl.tar.xz"
    if curl -fsSL "https://github.com/typst/typst/releases/download/v$TYPST_VERSION/$archive" -o "/tmp/$archive"; then
        tar -xJf "/tmp/$archive" -C /tmp && install -m 755 "/tmp/typst-x86_64-unknown-linux-musl/typst" "$TOOLS/typst"
        rm -rf "/tmp/$archive" /tmp/typst-x86_64-unknown-linux-musl
        TYPST="$TOOLS/typst"
    else
        warn "Typst $TYPST_VERSION could not be fetched; without it the summary has no PDF."
    fi
fi
[ -n "$TYPST" ] && note "$TYPST  $("$TYPST" --version)"

# ------------------------------------------------------------------ code and environment
step "Code"
if [ ! -d "$CODE/.git" ]; then as_user git clone --quiet "$REPO" "$CODE"; fi
as_user git -C "$CODE" fetch --quiet --tags origin
as_user git -C "$CODE" checkout --quiet --detach "$REF"
note "at $(as_user git -C "$CODE" describe --tags --always)"

step "Python environment"
[ -x "$VENV/bin/python" ] || as_user "$PYTHON" -m venv "$VENV"
as_user "$VENV/bin/python" -m pip install --quiet --upgrade pip
as_user "$VENV/bin/python" -m pip install --quiet -r "$CODE/server/requirements.txt"
note "$VENV/bin/python"

# ------------------------------------------------------------------ config and secrets
step "Config"
if [ -z "$NAME" ] && [ -f "$CONFIG" ]; then                     # a name given before stays
    NAME="$("$VENV/bin/python" -c 'import json, sys; print(json.load(open(sys.argv[1])).get("name", ""))' "$CONFIG" || true)"
fi
"$VENV/bin/python" - "$CONFIG" "$DATA" "$SECRETS" "$HOST" "$PORT" "$URL" "$TOOLS" "$LOGS" "$NAME" "$FFMPEG_DIR" <<'PY'
import json, sys
config, data, secrets, host, port, url, tools, logs, name, ffmpeg_dir = sys.argv[1:]
path = [p for p in (ffmpeg_dir, tools) if p]          # in front of PATH: the fetched ffmpeg and typst
c = {"data": data, "secrets": secrets, "host": host, "port": int(port), "url": url, "path": path, "logs": logs}
if name:
    c["name"] = name
open(config, "w", encoding="utf-8").write(json.dumps(c, indent=2) + "\n")
PY
chown "$SERVICE_USER:$SERVICE_USER" "$CONFIG"
note "$CONFIG"
if [ ! -f "$SECRETS" ]; then
    echo '{"openai": "", "assemblyai": "", "elevenlabs": ""}' > "$SECRETS"
    warn "secrets.json created empty: put the project's keys in with: sudo bash $CODE/tools/linux/keys.sh --root $ROOT"
fi
chown "$SERVICE_USER:$SERVICE_USER" "$SECRETS"
chmod 600 "$SECRETS"
note "$SECRETS readable by $SERVICE_USER and root only"

# ------------------------------------------------------------------ systemd
step "systemd units"
cat > /etc/systemd/system/flex3-light.service <<EOF
[Unit]
Description=FLEX3 Light server
After=network-online.target
Wants=network-online.target

[Service]
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$CODE
ExecStart=$VENV/bin/python $CODE/tools/workstation/run_server.py --config $CONFIG
Restart=always
RestartSec=10
TimeoutStopSec=40
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/flex3-light-update.service <<EOF
[Unit]
Description=FLEX3 Light: take a new commit of $REF once the server is idle

[Service]
Type=oneshot
ExecStart=/bin/bash $CODE/tools/linux/update.sh --root $ROOT --user $SERVICE_USER --ref $REF --auto --wait-minutes 10
TimeoutStartSec=1h
EOF
cat > /etc/systemd/system/flex3-light-update.timer <<'EOF'
[Unit]
Description=FLEX3 Light: look for new code every quarter of an hour

[Timer]
OnBootSec=10min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
EOF
note "flex3-light.service, flex3-light-update.timer (every 15 minutes, log in $LOGS/update.log)"

if [ -n "$BACKUP_TARGET" ]; then
    cat > /etc/systemd/system/flex3-light-backup.service <<EOF
[Unit]
Description=FLEX3 Light: back up data, config and keys

[Service]
Type=oneshot
ExecStart=/bin/bash $CODE/tools/linux/backup.sh --root $ROOT --target $BACKUP_TARGET
TimeoutStartSec=6h
EOF
    cat > /etc/systemd/system/flex3-light-backup.timer <<'EOF'
[Unit]
Description=FLEX3 Light: daily backup at 03:00

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
    note "flex3-light-backup.timer, daily at 03:00 into $BACKUP_TARGET"
fi

systemctl daemon-reload
systemctl enable --quiet flex3-light.service flex3-light-update.timer
[ -n "$BACKUP_TARGET" ] && systemctl enable --quiet --now flex3-light-backup.timer
systemctl start flex3-light-update.timer

# ------------------------------------------------------------------ firewall
step "Firewall"
if [ "$HOST" = "0.0.0.0" ] && command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    ufw allow "$PORT/tcp" >/dev/null && note "ufw: TCP $PORT open"
elif [ "$HOST" = "0.0.0.0" ]; then
    note "no active ufw; TCP $PORT is open as far as this machine is concerned"
else
    note "the server listens on $HOST:$PORT only; a reverse proxy (Caddy) on 443 is reached from outside"
fi

# ------------------------------------------------------------------ start
step "Start"
systemctl restart flex3-light.service
status=""
for _ in $(seq 30); do
    sleep 2
    status="$(curl -fsS --max-time 5 "http://127.0.0.1:$PORT/status" || true)"
    [ -n "$status" ] && break
done
[ -n "$status" ] || { echo "The server does not answer on port $PORT. See $LOGS/server.log and journalctl -u flex3-light." >&2; exit 1; }
note "$status"
cat <<EOF

Next: a connection code for a lecturer (an existing user id from 'users' keeps their recordings):
  cd $CODE/server
  sudo -u $SERVICE_USER $VENV/bin/python -m flex3_light_server.admin --data $DATA --url $URL users
  sudo -u $SERVICE_USER $VENV/bin/python -m flex3_light_server.admin --data $DATA --url $URL invite <user id or name>
EOF
