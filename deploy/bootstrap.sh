#!/usr/bin/env bash
#
# Shahrkavi server bootstrap - Ubuntu 22.04/24.04.
# Tested on Oracle Cloud Always Free VM.Standard.E2.1.Micro (1 OCPU / 1 GB RAM).
#
# Idempotent one-shot setup: system packages, swap file, application user,
# Python venv, GEHistoricalImagery binary, systemd service, Nginx site.
# Safe to re-run at any time.
#
# Usage:
#   sudo bash deploy/bootstrap.sh
#
# Environment overrides:
#   REPO_URL  Git remote to clone when /opt/shahrkavi is empty
#             (default: https://github.com/shahrkavi/shahrkavi.github.io.git)
#   APP_DIR   Install location (default: /opt/shahrkavi - must match the paths
#             in deploy/shahrkavi.service and deploy/nginx.conf)
#
# After it finishes, follow the "Next steps" printed at the end (DNS, HTTPS,
# Bing Maps key, optional traffic database).

set -euo pipefail

APP_USER="shahrkavi"
APP_GROUP="shahrkavi"
APP_DIR="${APP_DIR:-/opt/shahrkavi}"
REPO_URL="${REPO_URL:-https://github.com/shahrkavi/shahrkavi.github.io.git}"
GEH_VERSION="0.7.1"
GEH_ARCH="$(uname -m)"
case "$GEH_ARCH" in
    aarch64|arm64) GEH_ARCH="arm64" ;;
    *)              GEH_ARCH="x64" ;;
esac
GEH_URL="https://github.com/Mbucari/GEHistoricalImagery/releases/download/v${GEH_VERSION}/GEHistoricalImagery.${GEH_VERSION}-linux-${GEH_ARCH}.tar.gz"
SWAP_FILE="/swapfile-shahrkavi"
# Size resources from installed RAM instead of hardcoding values for one box.
TOTAL_MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$TOTAL_MEM_MB" -ge 8192 ]; then
    SWAP_SIZE="4G";  LIMIT_MEM="8G";  LIMIT_SWAP="2G"
elif [ "$TOTAL_MEM_MB" -ge 4096 ]; then
    SWAP_SIZE="3G";  LIMIT_MEM="2500M"; LIMIT_SWAP="1G"
elif [ "$TOTAL_MEM_MB" -ge 2048 ]; then
    SWAP_SIZE="2G";  LIMIT_MEM="1500M"; LIMIT_SWAP="768M"
else
    SWAP_SIZE="2G";  LIMIT_MEM="850M";  LIMIT_SWAP="512M"
fi

step() { printf '\n==> %s\n' "$*"; }

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: sudo bash $0" >&2
    exit 1
fi

step "1/9 System packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
    python3 python3-venv python3-pip nginx git curl ca-certificates \
    build-essential gdal-bin libgdal-dev libgeos-dev libproj-dev proj-bin

step "2/9 Swap file (${SWAP_SIZE}, vm.swappiness=10)"
if [ ! -f "$SWAP_FILE" ]; then
    fallocate -l "$SWAP_SIZE" "$SWAP_FILE"
    chmod 600 "$SWAP_FILE"
    mkswap "$SWAP_FILE"
fi
if ! swapon --show | grep -qF "$SWAP_FILE"; then
    swapon "$SWAP_FILE"
fi
grep -qF "$SWAP_FILE" /etc/fstab || echo "$SWAP_FILE none swap sw 0 0" >> /etc/fstab
grep -q '^vm.swappiness' /etc/sysctl.conf || echo 'vm.swappiness=10' >> /etc/sysctl.conf
sysctl -w vm.swappiness=10 >/dev/null

step "3/9 Application user and project directory"
if ! id -u "$APP_USER" >/dev/null 2>&1; then
    adduser --system --group --home "$APP_DIR" "$APP_USER"
fi
mkdir -p "$APP_DIR"
if [ ! -d "$APP_DIR/.git" ] && [ ! -f "$APP_DIR/fastapi/requirements.txt" ]; then
    git clone "$REPO_URL" "$APP_DIR"
fi
chown -R "$APP_USER:$APP_GROUP" "$APP_DIR"
# adduser creates the home as 750; nginx (www-data) must be able to traverse
# /opt/shahrkavi to serve front-page/ directly.
chmod 751 "$APP_DIR"

step "4/9 Python virtualenv and dependencies"
# Pick the newest available Python: requirements need >= 3.11 (meteostat 2.x)
# and Ubuntu 22.04 ships 3.10 - install python3.12 from deadsnakes there.
PYTHON_BIN="python3"
for v in python3.13 python3.12 python3.11; do
    if command -v "$v" >/dev/null 2>&1; then
        PYTHON_BIN="$v"
        break
    fi
done
echo "using: $($PYTHON_BIN --version 2>&1)"
if [ ! -x "$APP_DIR/venv/bin/pip" ] || ! "$APP_DIR/venv/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    rm -rf "$APP_DIR/venv"
    sudo -u "$APP_USER" "$PYTHON_BIN" -m venv "$APP_DIR/venv"
fi
sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install -r "$APP_DIR/fastapi/requirements.txt"

step "5/9 Runtime directories (cache, downloads, binary cache)"
sudo -u "$APP_USER" mkdir -p \
    "$APP_DIR/fastapi/cache" \
    "$APP_DIR/fastapi/downloads" \
    "$APP_DIR/fastapi/bin/cache"

step "6/9 GEHistoricalImagery v${GEH_VERSION} (linux-${GEH_ARCH})"
if [ -x "$APP_DIR/fastapi/bin/GEHistoricalImagery" ]; then
    echo "already installed: $APP_DIR/fastapi/bin/GEHistoricalImagery"
else
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    curl -fL "$GEH_URL" -o "$tmp/geh.tar.gz"
    tar -xzf "$tmp/geh.tar.gz" -C "$tmp"
    geh_bin="$(find "$tmp" -maxdepth 3 -type f -name 'GEHistoricalImagery' | head -n 1)"
    if [ -z "$geh_bin" ]; then
        echo "GEHistoricalImagery binary not found inside the archive" >&2
        exit 1
    fi
    install -m 755 -o "$APP_USER" -g "$APP_GROUP" "$geh_bin" "$APP_DIR/fastapi/bin/GEHistoricalImagery"
    rm -rf "$tmp"
    trap - EXIT
fi

step "7/9 Environment file (fastapi/.env)"
if [ ! -f "$APP_DIR/fastapi/.env" ]; then
    sudo -u "$APP_USER" cp "$APP_DIR/fastapi/.env.example" "$APP_DIR/fastapi/.env"
fi
chown "$APP_USER:$APP_GROUP" "$APP_DIR/fastapi/.env"
chmod 600 "$APP_DIR/fastapi/.env"

step "8/9 systemd service"
cp "$APP_DIR/deploy/shahrkavi.service" /etc/systemd/system/shahrkavi.service
# Per-box resource limits (derived from installed RAM in the header section).
mkdir -p /etc/systemd/system/shahrkavi.service.d
cat > /etc/systemd/system/shahrkavi.service.d/limits.conf <<EOF
[Service]
MemoryMax=$LIMIT_MEM
MemorySwapMax=$LIMIT_SWAP
EOF
echo "resource limits: MemoryMax=$LIMIT_MEM MemorySwapMax=$LIMIT_SWAP (RAM: ${TOTAL_MEM_MB}MB, swap: $SWAP_SIZE)"
systemctl daemon-reload
systemctl enable --now shahrkavi
ok=0
for _ in $(seq 1 20); do
    if curl -fsS http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
        ok=1
        break
    fi
    sleep 3
done
if [ "$ok" = 1 ]; then
    echo "healthz: OK"
else
    echo "healthz: FAILED - check: journalctl -u shahrkavi -n 50" >&2
fi

step "9/9 Nginx site"
cp "$APP_DIR/deploy/nginx.conf" /etc/nginx/sites-available/shahrkavi
ln -sf /etc/nginx/sites-available/shahrkavi /etc/nginx/sites-enabled/shahrkavi
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl enable nginx >/dev/null 2>&1 || true
systemctl reload nginx

cat <<'EOF'

Bootstrap complete.

Next steps:
  1. DNS: A records for shahrkavi.ir, www.shahrkavi.ir, data.shahrkavi.ir
     and doc.shahrkavi.ir pointing at this server's public IP.
  2. HTTPS (after DNS propagates):
       sudo apt install -y certbot python3-certbot-nginx
       sudo certbot --nginx -d shahrkavi.ir -d www.shahrkavi.ir \
         -d data.shahrkavi.ir -d doc.shahrkavi.ir
  3. Bing Maps key: set window.BING_MAPS_KEY in js/config.js and restrict
     the key to the production hostnames.
  4. Traffic database (optional): run it on the second Always Free instance
     - see deploy/traffic-README.md.

Oracle Cloud only: make sure the VCN security list allows ingress TCP
22/80/443 from 0.0.0.0/0, otherwise nothing here is reachable.
EOF
