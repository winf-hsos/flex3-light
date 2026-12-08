#!/usr/bin/env bash
# Sets up Caddy in front of the FLEX3 Light server (Ubuntu): TLS on 443, the server itself on
# 127.0.0.1:8765 as setup.sh leaves it. The certificate comes by ACME from the CA the university's
# computing centre gives access to (HARICA, with an EAB key per name), or with --letsencrypt from
# Let's Encrypt, which Caddy proves on 443 itself (TLS-ALPN) when port 80 is closed.
#
# Only 443 is opened in an active ufw. Port 80 would merely forward typed http:// addresses, which
# FLEX3 Light never uses, so it stays closed. The network's own firewall in front of the server is
# a separate matter for its operator (at the university: a port release ticket with the ITSC).
#
# The ACME access never goes into a command line or the repository: the script writes the key file
# /etc/caddy/acme.env (root only) with empty values, and the values are typed into it by hand. Caddy
# starts once all three are there. Running it again is safe: it keeps acme.env and saves a changed
# Caddyfile before it writes a new one. The guide is docs/linux-server.md.
#
#   sudo bash caddy.sh --name flex3.aul.hs-osnabrueck.de
#   sudo bash caddy.sh --name flex3.example.org --letsencrypt
set -euo pipefail

NAME=""
PORT=8765
LETSENCRYPT=0
ENV_FILE="/etc/caddy/acme.env"
CADDYFILE="/etc/caddy/Caddyfile"
DROPIN="/etc/systemd/system/caddy.service.d/acme.conf"

usage() { sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [ $# -gt 0 ]; do
    case "$1" in
        --name) NAME="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --letsencrypt) LETSENCRYPT=1; shift ;;
        -h|--help) usage 0 ;;
        *) echo "unknown option $1" >&2; usage 1 ;;
    esac
done

step() { printf '\n\033[36m== %s\033[0m\n' "$1"; }
note() { printf '   %s\n' "$1"; }
warn() { printf '   \033[33m! %s\033[0m\n' "$1"; }

[ "$(id -u)" -eq 0 ] || { echo "Please run this with sudo." >&2; exit 1; }
[[ "$NAME" =~ ^[a-z0-9.-]+\.[a-z]{2,}$ ]] || { echo "--name must be the server's DNS name, e.g. flex3.example.org" >&2; exit 1; }

step "Caddy"
if command -v caddy >/dev/null; then
    note "installed: $(caddy version | head -1)"
else
    # the package source Caddy's own documentation gives for Debian and Ubuntu
    apt-get update -q
    apt-get install -y -q debian-keyring debian-archive-keyring apt-transport-https curl gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
        | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
        > /etc/apt/sources.list.d/caddy-stable.list
    chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -q
    apt-get install -y -q caddy
    note "installed: $(caddy version | head -1)"
fi

step "Caddyfile"
new="$(mktemp)"
if [ "$LETSENCRYPT" -eq 1 ]; then
    cat > "$new" <<EOF
# Written by tools/linux/caddy.sh of FLEX3 Light. Certificates from Let's Encrypt (proved on 443 if 80 is closed).

$NAME {
	reverse_proxy 127.0.0.1:$PORT
}
EOF
else
    cat > "$new" <<EOF
# Written by tools/linux/caddy.sh of FLEX3 Light. Certificates by ACME from the CA in $ENV_FILE,
# which systemd hands to Caddy as environment variables (caddy.service.d/acme.conf).
{
	acme_ca {\$ACME_CA}
	acme_eab {
		key_id {\$ACME_EAB_KEY_ID}
		mac_key {\$ACME_EAB_MAC_KEY}
	}
}

$NAME {
	reverse_proxy 127.0.0.1:$PORT
}
EOF
fi
if [ -f "$CADDYFILE" ] && ! cmp -s "$new" "$CADDYFILE"; then
    cp "$CADDYFILE" "$CADDYFILE.$(date +%Y%m%d-%H%M%S).bak"
    note "the previous Caddyfile is saved beside it"
fi
install -m 644 "$new" "$CADDYFILE"
rm -f "$new"
note "$CADDYFILE: $NAME -> 127.0.0.1:$PORT"

ready=1
if [ "$LETSENCRYPT" -eq 0 ]; then
    step "ACME access"
    if [ ! -f "$ENV_FILE" ]; then
        cat > "$ENV_FILE" <<'EOF'
# ACME access for Caddy, from the computing centre's mail: the address of the ACME server, the key ID
# and the HMAC key, each after its = without quotes or spaces. Readable by root only.
# Then: sudo systemctl restart caddy
ACME_CA=
ACME_EAB_KEY_ID=
ACME_EAB_MAC_KEY=
EOF
        note "written: $ENV_FILE"
    fi
    chown root:root "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    mkdir -p "$(dirname "$DROPIN")"
    # the package starts Caddy with --environ, which writes every variable into the journal, the EAB
    # key included; started without it, the access stays in acme.env alone
    printf '[Service]\nEnvironmentFile=%s\nExecStart=\nExecStart=%s run --config %s\n' \
        "$ENV_FILE" "$(command -v caddy)" "$CADDYFILE" > "$DROPIN"
    systemctl daemon-reload
    for key in ACME_CA ACME_EAB_KEY_ID ACME_EAB_MAC_KEY; do
        grep -Eq "^$key=[^[:space:]]+" "$ENV_FILE" || { warn "$key is still empty in $ENV_FILE"; ready=0; }
    done
fi

step "Firewall"
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    ufw allow 443/tcp >/dev/null
    note "ufw: TCP 443 open (IPv4 and IPv6); 80 stays closed"
else
    note "no active ufw; 443 is open as far as this machine is concerned"
fi
note "a firewall in front of the server (the network's) must let 443 through as well"

step "Start"
if [ "$ready" -eq 0 ]; then
    systemctl disable --now caddy >/dev/null 2>&1 || true
    note "Caddy waits for the ACME access. Fill it in and run this script again:"
    note "  sudo nano $ENV_FILE"
    exit 0
fi
if [ "$LETSENCRYPT" -eq 0 ]; then
    ( set -a; . "$ENV_FILE"; set +a; caddy validate --config "$CADDYFILE" --adapter caddyfile >/dev/null )
else
    caddy validate --config "$CADDYFILE" --adapter caddyfile >/dev/null
fi
systemctl enable caddy >/dev/null 2>&1
systemctl restart caddy
note "Caddy runs; it fetches the certificate now. Follow it with:"
note "  journalctl -u caddy -f"
note "Then, from a computer in the VPN: https://$NAME/status"
