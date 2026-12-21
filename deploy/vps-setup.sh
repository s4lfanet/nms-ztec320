#!/bin/bash
# ═══════════════════════════════════════════════════════
# Salfanet NMS — Ubuntu VPS Deployment Script
# Tested on: Ubuntu 22.04 / 24.04 LTS
# Usage: sudo bash deploy/vps-setup.sh [domain]
#
# This script deploys from the current source directory.
# For fresh VPS install from GitHub, use install-vps.sh instead.
# ═══════════════════════════════════════════════════════
set -e

APP_NAME="salfanet-nms"
APP_USER="salfanet"
APP_DIR="/opt/${APP_NAME}"
DOMAIN="${1:-}"

echo "═══════════════════════════════════════════════════"
echo "  Salfanet NMS VPS Deployment"
if [ -n "$DOMAIN" ]; then
    echo "  Domain: ${DOMAIN}"
else
    echo "  Mode: IP-based (no domain)"
fi
echo "═══════════════════════════════════════════════════"

# Must be root
if [ "$EUID" -ne 0 ]; then
    echo "[ERROR] Please run as root: sudo bash deploy/vps-setup.sh"
    exit 1
fi

# Fresh cloud VPS instances often run `unattended-upgrades` automatically
# right after boot, which holds the dpkg lock for a while — a plain
# `apt-get install` fails immediately in that window. -o DPkg::Lock::Timeout
# makes apt wait for the lock instead of failing.
apt_get() { apt-get -o DPkg::Lock::Timeout=300 "$@"; }

# ── 1. System packages ──
echo "[1/8] Installing system packages..."
apt_get update -qq
DEBIAN_FRONTEND=noninteractive apt_get install -y -qq \
    software-properties-common nginx certbot python3-certbot-nginx curl rsync

# Ensure a Python 3.10+ interpreter is available. Ubuntu's default `python3`
# varies a lot by release (3.8 on 20.04, 3.10 on 22.04, 3.12 on 24.04) — this
# app's deps (uvicorn>=0.34, fastapi>=0.115) don't support Python < 3.9, so
# relying on whatever `python3` happens to resolve to fails on older images.
PYTHON_BIN=""
for cand in python3.12 python3.13 python3.11 python3.10; do
    if command -v "$cand" &>/dev/null; then
        PYTHON_BIN="$cand"
        break
    fi
done
if [ -z "$PYTHON_BIN" ] && command -v python3 &>/dev/null; then
    _sys_minor=$(python3 -c 'import sys; print(sys.version_info[1])' 2>/dev/null || echo 0)
    if [ "$_sys_minor" -ge 10 ]; then
        PYTHON_BIN="python3"
    fi
fi
if [ -z "$PYTHON_BIN" ]; then
    echo "  System Python is too old (need 3.10+) — installing Python 3.12 via deadsnakes PPA..."
    # Add the PPA by fetching its signing key over plain HTTPS (443) instead of
    # `add-apt-repository`, which uses the classic hkp keyserver protocol
    # (port 11371) — that port is blocked on some networks/firewalls and
    # add-apt-repository then hangs indefinitely with no error output.
    DEBIAN_FRONTEND=noninteractive apt_get install -y -qq gnupg > /dev/null 2>&1
    mkdir -p /etc/apt/keyrings
    if timeout 20 curl -fsSL 'https://keyserver.ubuntu.com/pks/lookup?op=get&search=0xBA6932366A755776' -o /tmp/deadsnakes.asc \
        && gpg --dearmor -o /etc/apt/keyrings/deadsnakes.gpg /tmp/deadsnakes.asc; then
        CODENAME=$(lsb_release -cs 2>/dev/null || . /etc/os-release && echo "$VERSION_CODENAME")
        echo "deb [signed-by=/etc/apt/keyrings/deadsnakes.gpg] https://ppa.launchpadcontent.net/deadsnakes/ppa/ubuntu ${CODENAME} main" \
            > /etc/apt/sources.list.d/deadsnakes.list
        apt_get update -qq
        DEBIAN_FRONTEND=noninteractive apt_get install -y -qq python3.12 python3.12-venv python3.12-dev > /dev/null 2>&1 || true
    fi
    if command -v python3.12 &>/dev/null; then
        PYTHON_BIN="python3.12"
    else
        echo "[ERROR] Could not install Python 3.10+. Install it manually (e.g. via deadsnakes PPA) and re-run."
        exit 1
    fi
else
    DEBIAN_FRONTEND=noninteractive apt_get install -y -qq "${PYTHON_BIN}-venv" > /dev/null 2>&1 || true
fi
echo "  Python: $(${PYTHON_BIN} --version) (${PYTHON_BIN})"

# ── 2. Create app user ──
echo "[2/8] Creating application user..."
if ! id "${APP_USER}" &>/dev/null; then
    useradd --system --shell /bin/bash --home-dir "${APP_DIR}" "${APP_USER}"
fi
mkdir -p "${APP_DIR}"

# ── 3. Copy application files ──
echo "[3/8] Deploying application files..."
SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
rsync -a --exclude='.venv' --exclude='__pycache__' --exclude='node_modules' \
    --exclude='frontend/node_modules' --exclude='frontend/dist' \
    --exclude='instance/' --exclude='.git' \
    "${SCRIPT_DIR}/" "${APP_DIR}/"

# Copy built frontend
if [ -d "${SCRIPT_DIR}/frontend/dist" ]; then
    mkdir -p "${APP_DIR}/frontend/dist"
    rsync -a "${SCRIPT_DIR}/frontend/dist/" "${APP_DIR}/frontend/dist/"
else
    echo "  Frontend not built. Building now..."
    cd "${APP_DIR}/frontend"
    # corepack asks an interactive Y/n before downloading pnpm the first time —
    # in a non-interactive script with no stdin to answer, this hangs forever
    # with no error output. Disable the prompt and bound the download.
    export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
    timeout 60 corepack enable pnpm 2>/dev/null || npm install -g pnpm 2>/dev/null || true

    # Optional faster mirror for slow/regional connections to the default npm
    # registry — opt-in only, e.g.: PNPM_REGISTRY=https://registry.npmmirror.com
    _pnpm_install_args=(install --no-frozen-lockfile)
    if [ -n "${PNPM_REGISTRY:-}" ]; then
        echo "  Using pnpm registry: ${PNPM_REGISTRY}"
        _pnpm_install_args+=(--registry "${PNPM_REGISTRY}")
    fi

    # pnpm install can hang indefinitely on a slow/flaky connection with no
    # feedback — bound each attempt and retry instead of getting stuck silently.
    _pnpm_ok=0
    for _attempt in 1 2 3; do
        if timeout 180 pnpm "${_pnpm_install_args[@]}"; then
            _pnpm_ok=1
            break
        fi
        echo "  pnpm install attempt ${_attempt}/3 failed or timed out (slow network?), retrying..."
        sleep 5
    done
    if [ "$_pnpm_ok" -ne 1 ]; then
        echo "[ERROR] pnpm install failed after 3 attempts — check your network connection, or retry manually:"
        echo "         cd ${APP_DIR}/frontend && pnpm install"
        exit 1
    fi
    timeout 300 pnpm build
    cd "${APP_DIR}"
fi

# ── 4. Python virtual environment ──
echo "[4/8] Setting up Python environment..."
"${PYTHON_BIN}" -m venv "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/pip" install --quiet --upgrade pip
"${APP_DIR}/.venv/bin/pip" install --quiet -r "${APP_DIR}/backend/requirements.txt"

# ── 5. Create instance directory & .env ──
# config.py resolves .env relative to its own file (backend/config.py), so
# .env (and instance/) must live under backend/, not the repo root.
echo "[5/8] Creating configuration..."
mkdir -p "${APP_DIR}/backend/instance"
if [ ! -f "${APP_DIR}/backend/.env" ]; then
    cp "${APP_DIR}/backend/.env.example" "${APP_DIR}/backend/.env"
    # .env.example defaults to FLASK_ENV=development (debugger + insecure
    # cookies) — wrong for a VPS deploy, so force production here.
    SECRET_KEY=$("${PYTHON_BIN}" -c "import secrets; print(secrets.token_hex(32))")
    INTERNAL_API_KEY=$("${PYTHON_BIN}" -c "import secrets; print(secrets.token_hex(32))")
    CREDENTIAL_ENCRYPTION_KEY=$("${PYTHON_BIN}" -c "import secrets; print(secrets.token_hex(32))")
    # A "Secure" session cookie is only ever sent by the browser back over
    # HTTPS — this script only sets up plain HTTP (port 80) by default, so
    # SESSION_COOKIE_SECURE=1 here would silently break every login. Only
    # turn it on once HTTPS is actually in place (certbot --nginx -d ...).
    sed -i \
        -e "s/^SECRET_KEY=.*/SECRET_KEY=${SECRET_KEY}/" \
        -e "s/^INTERNAL_API_KEY=.*/INTERNAL_API_KEY=${INTERNAL_API_KEY}/" \
        -e "s/^CREDENTIAL_ENCRYPTION_KEY=.*/CREDENTIAL_ENCRYPTION_KEY=${CREDENTIAL_ENCRYPTION_KEY}/" \
        -e "s/^FLASK_ENV=.*/FLASK_ENV=production/" \
        -e "s/^SESSION_COOKIE_SECURE=.*/SESSION_COOKIE_SECURE=0/" \
        "${APP_DIR}/backend/.env"
    echo "  Created backend/.env (FLASK_ENV=production) with generated SECRET_KEY, INTERNAL_API_KEY, CREDENTIAL_ENCRYPTION_KEY"
    echo "  Note: SESSION_COOKIE_SECURE=0 (HTTP-only by default) — after enabling HTTPS,"
    echo "        set it to 1 in ${APP_DIR}/backend/.env and restart the service."
fi

# Set permissions
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"
chmod 600 "${APP_DIR}/backend/.env"

# ── 6. Systemd service ──
echo "[6/8] Installing systemd service..."
cat > /etc/systemd/system/${APP_NAME}.service << EOF
[Unit]
Description=Salfanet NMS - FTTH & Network Monitoring
After=network.target

[Service]
Type=simple
User=${APP_USER}
Group=${APP_USER}
WorkingDirectory=${APP_DIR}/backend
Environment="PATH=${APP_DIR}/.venv/bin"
ExecStart=${APP_DIR}/.venv/bin/python run_server.py --host 0.0.0.0 --port 5000 --ws-port 8765 --ws-host 127.0.0.1
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal
SyslogIdentifier=${APP_NAME}

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${APP_NAME}"

# The app runs as the non-root ${APP_USER} user and needs to restart its own
# service after a self-update (System Update page / POST /api/system/update/apply)
# — grant exactly that one command, nothing broader.
cat > /etc/sudoers.d/${APP_NAME}-restart << EOF
${APP_USER} ALL=(root) NOPASSWD: /usr/bin/systemd-run --no-block --unit=${APP_NAME}-restart -- /usr/bin/systemctl restart ${APP_NAME}
EOF
chmod 440 /etc/sudoers.d/${APP_NAME}-restart
visudo -cf /etc/sudoers.d/${APP_NAME}-restart > /dev/null || rm -f /etc/sudoers.d/${APP_NAME}-restart
# Helper rute server NMS → jaringan pelanggan PPPoE (diatur dari web).
APP_NAME="${APP_NAME}" APP_USER="${APP_USER}" bash "${APP_DIR}/deploy/setup_routes.sh" || true

# ── 7. Nginx reverse proxy ──
echo "[7/8] Configuring Nginx..."
SERVER_NAME="${DOMAIN:-_}"

cat > /etc/nginx/sites-available/${APP_NAME} << NGINXEOF
server {
    listen 80;
    server_name ${SERVER_NAME};

    # Upload firmware/berkas Native ACS (Native ACS → Berkas). UI sudah mengunggah per potongan,
    # batas ini hanya pengaman untuk unggah langsung (default nginx 1 MB).
    client_max_body_size 300m;

    gzip on;
    gzip_types text/plain text/css application/json application/javascript text/xml;
    gzip_min_length 1000;

    location /spa/ {
        alias ${APP_DIR}/frontend/dist/;
        try_files \$uri /spa/index.html;
        expires 1h;
    }

    location /spa/assets/ {
        alias ${APP_DIR}/frontend/dist/assets/;
        expires 1y;
        add_header Cache-Control "public, immutable";
    }

    location /static/ {
        alias ${APP_DIR}/backend/static/;
        expires 1h;
    }

    # WebSocket — proxy to FastAPI (port 8765)
    location /ws/ {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host \$host;
        proxy_read_timeout 86400;
    }

    # API and app — proxy to Flask (port 5000)
    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
        proxy_connect_timeout 10s;
    }
}
NGINXEOF

ln -sf /etc/nginx/sites-available/${APP_NAME} /etc/nginx/sites-enabled/${APP_NAME}
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx
systemctl enable nginx

# ── 8. Start services ──
echo "[8/8] Starting services..."
systemctl restart "${APP_NAME}"
sleep 5

# ── 9. Setup cron jobs (db backup + OLT config backup + auto-sync + traffic poller) ──
echo "[9/9] Setting up cron jobs..."
DB_BACKUP_CRON="0 * * * * cd ${APP_DIR}/backend && ${APP_DIR}/.venv/bin/python3 db_backup.py >> /var/log/salfanet-db-backup.log 2>&1"
BACKUP_CRON="0 * * * * cd ${APP_DIR}/backend && ${APP_DIR}/.venv/bin/python3 auto_backup.py >> /var/log/salfanet-backup.log 2>&1"
SYNC_CRON="*/5 * * * * cd ${APP_DIR}/backend && ${APP_DIR}/.venv/bin/python3 auto_sync.py >> /var/log/salfanet-sync.log 2>&1"
TRAFFIC_CRON="*/5 * * * * cd ${APP_DIR}/backend && ${APP_DIR}/.venv/bin/python3 traffic_poller.py >> /var/log/salfanet-traffic.log 2>&1"
# Write to a temp file and verify afterward, rather than piping straight
# into `crontab -` — a bare pipe can silently install an EMPTY crontab if
# the subshell is interrupted (e.g. a flaky SSH session mid-install),
# leaving auto-sync/backups permanently not running with no error anywhere.
# Retries once, then falls through to a loud failure message instead.
CRON_TMP=$(mktemp)
CRON_COUNT=0
for attempt in 1 2; do
    { crontab -l 2>/dev/null | grep -v 'db_backup\.py\|auto_backup\|auto_sync\|traffic_poller\|salfanet-nms' || true; echo "$DB_BACKUP_CRON"; echo "$BACKUP_CRON"; echo "$SYNC_CRON"; echo "$TRAFFIC_CRON"; } > "$CRON_TMP"
    crontab "$CRON_TMP" || true
    CRON_COUNT=$(crontab -l 2>/dev/null | grep -c 'auto_sync\.py\|auto_backup\.py\|db_backup\.py\|traffic_poller\.py' || true)
    [ "$CRON_COUNT" -ge 4 ] && break
    echo "  ⚠️  Cron install looked incomplete ($CRON_COUNT/4 jobs) — retrying..."
done
rm -f "$CRON_TMP"
touch /var/log/salfanet-db-backup.log /var/log/salfanet-backup.log /var/log/salfanet-sync.log /var/log/salfanet-traffic.log
chown ${APP_USER}:${APP_USER} /var/log/salfanet-db-backup.log /var/log/salfanet-backup.log /var/log/salfanet-sync.log /var/log/salfanet-traffic.log 2>/dev/null || true

# Cron logs above are appended to forever with no rotation otherwise.
cat > /etc/logrotate.d/${APP_NAME} << LOGROTATE_EOF
/var/log/salfanet-*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    su ${APP_USER} ${APP_USER}
}
LOGROTATE_EOF

if [ "$CRON_COUNT" -ge 4 ]; then
    echo "  ✅ DB backup cron: hourly (backend/instance/backups/, 24 hourly + 7 daily retention)"
    echo "  ✅ OLT config backup cron: hourly"
    echo "  ✅ Auto-sync cron: every 5 minutes"
    echo "  ✅ Traffic poller cron: every 5 minutes"
else
    echo "  ❌ FAILED to install cron jobs ($CRON_COUNT/4 found) — auto-sync/backups will NOT run automatically."
    echo "     Fix manually: crontab -e (as root) and add these 4 lines:"
    echo "       $DB_BACKUP_CRON"
    echo "       $BACKUP_CRON"
    echo "       $SYNC_CRON"
    echo "       $TRAFFIC_CRON"
fi
echo "  ✅ Log rotation: daily, 14 days retention"

# Verify
SERVER_IP=$(hostname -I | awk '{print $1}')
FAIL=0

if [ "$CRON_COUNT" -lt 4 ]; then
    FAIL=1
fi

if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:5000/ 2>/dev/null | grep -q "200\|302"; then
    echo "  ✅ Flask (port 5000): OK"
else
    echo "  ❌ Flask (port 5000): FAILED"
    FAIL=1
fi

if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8765/health 2>/dev/null | grep -q "200"; then
    echo "  ✅ FastAPI WebSocket (port 8765): OK"
else
    echo "  ❌ FastAPI WebSocket (port 8765): FAILED"
    FAIL=1
fi

if curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:80/ 2>/dev/null | grep -q "200\|302"; then
    echo "  ✅ Nginx (port 80): OK"
else
    echo "  ❌ Nginx (port 80): FAILED"
    FAIL=1
fi

echo ""
echo "═══════════════════════════════════════════════════"
if [ "$FAIL" -eq 0 ]; then
    echo "  ✅ Deployment Complete!"
else
    echo "  ⚠️  Deployment completed with warnings"
    echo "  Check: journalctl -u ${APP_NAME} -f"
fi
echo "═══════════════════════════════════════════════════"
echo ""
if [ -n "$DOMAIN" ]; then
    echo "  App:     http://${DOMAIN}"
else
    echo "  App:     http://${SERVER_IP}"
fi
echo "  Login:   admin / admin123"
echo ""
echo "  Manage:"
echo "    systemctl status ${APP_NAME}"
echo "    systemctl restart ${APP_NAME}"
echo "    journalctl -u ${APP_NAME} -f"
echo ""
echo "  Config:  ${APP_DIR}/backend/.env"
echo ""
# ── Native ACS (TR-069) ──
# ACS berjalan sebagai proses anak NMS; biner diunduh otomatis saat layanan diaktifkan
# (Native ACS → Pengaturan). Cek prasyaratnya sekarang agar tidak baru ketahuan nanti.
echo ""
echo "  Native ACS (TR-069):"
_ACS_ARCH=$(uname -m)
if [ "$_ACS_ARCH" = "x86_64" ] || [ "$_ACS_ARCH" = "amd64" ]; then
    echo "    ✅ Arsitektur ${_ACS_ARCH}: biner rilis tersedia"
else
    echo "    ⚠️  Arsitektur ${_ACS_ARCH}: biner rilis hanya untuk x86_64. Bangun sendiri"
    echo "       (cd ${APP_DIR}/acs && cargo build --release) atau set ACS_BINARY di environment service."
fi
if curl -s -m 8 -o /dev/null -I https://github.com 2>/dev/null; then
    echo "    ✅ GitHub dapat dijangkau (biner ACS diunduh otomatis)"
else
    echo "    ⚠️  GitHub tidak dapat dijangkau dari server ini — biner ACS tidak bisa diunduh otomatis."
fi
echo "    Aktifkan di: Native ACS → Pengaturan → Layanan. URL ACS untuk modem:"
echo "      http://${SERVER_IP}:7547/   (port CWMP bisa diubah di Pengaturan)"
echo "    Buka port 7547/tcp HANYA untuk jaringan manajemen modem, mis. bila memakai ufw:"
echo "      ufw allow from <jaringan-modem> to any port 7547 proto tcp"
echo "    Firmware: unggah di Native ACS → Berkas (otomatis per potongan, tanpa ubah nginx)."
echo ""
if [ -n "$DOMAIN" ]; then
    echo "  HTTPS:   sudo certbot --nginx -d ${DOMAIN}"
fi
echo ""
