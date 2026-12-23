#!/bin/bash
set -e
cd /opt/salfanet-nms
git config --global --add safe.directory /opt/salfanet-nms
echo "=== Pull ==="
# frontend/dist is COMMITTED. Discard any local changes to it (e.g. from an old
# server-side rebuild) so `git pull` cannot fail on "local changes would be
# overwritten".
git checkout -- frontend/dist 2>/dev/null || true
git clean -fdq frontend/dist 2>/dev/null || true
git pull origin main
# Paket Python (mis. upgrade keamanan Pillow) — idempoten, gagal tidak menghentikan update.
if [ -x .venv/bin/pip ]; then
    .venv/bin/pip install -q --disable-pip-version-check -r backend/requirements.txt || echo "WARN: pip install gagal"
fi
# This script runs as root, so files git just created/changed are owned by root.
# The web app (and its in-app "Apply Update" button) runs as the salfanet user
# and could then no longer update/delete them ("Permission denied"). Hand the
# tree back to the service user. Additive: skipped if the user does not exist.
if id salfanet >/dev/null 2>&1; then
    chown -R salfanet:salfanet /opt/salfanet-nms
fi
# Helper rute (halaman MikroTik → Rute server NMS ke pelanggan): pasang/perbarui
# salinan milik root + izin sudo khususnya. Script ini berjalan sebagai root.
if [ -f deploy/setup_routes.sh ] && id salfanet >/dev/null 2>&1; then
    bash deploy/setup_routes.sh || echo "WARN: setup_routes.sh gagal (rute dari web tidak aktif)"
fi
echo "=== Frontend ==="
# The committed dist is the source of truth: no Node/npm needed on the server.
# Build only if dist is missing, or when forced: FORCE_FRONTEND_BUILD=1 bash update_vps.sh
# The build goes to a temp dir and replaces dist only if it succeeds, so a
# failed build can never leave the web app without a frontend.
if [ -f frontend/dist/index.html ] && [ "${FORCE_FRONTEND_BUILD:-0}" != "1" ]; then
    echo "Using committed frontend/dist (no build needed)."
else
    echo "Building frontend (dist missing or FORCE_FRONTEND_BUILD=1)..."
    cd frontend
    NEW_DIST=$(mktemp -d "$PWD/.dist-new.XXXXXX")
    if npm ci --no-audit --no-fund && npm run build -- --outDir "$NEW_DIST" --emptyOutDir; then
        rm -rf .dist-old
        [ -d dist ] && mv dist .dist-old
        mv "$NEW_DIST" dist
        rm -rf .dist-old
        echo "Frontend build OK."
    else
        rm -rf "$NEW_DIST"
        echo "FRONTEND BUILD FAILED - keeping existing frontend/dist." >&2
        exit 1
    fi
    cd ..
fi
# ACS bawaan sudah dibuang: ingatkan bila server ini masih mendengar di port CWMP lama.
if pgrep -f 'salfanet-acs' >/dev/null 2>&1; then
    echo "PERHATIAN: ACS bawaan akan berhenti setelah restart. Pindahkan modem ke server Native ACS"
    echo "           (docs/PINDAH_ACS_TERPISAH.md)."
fi
echo "=== Restart ==="
systemctl restart salfanet-nms
sleep 5

echo "=== Update nginx (Cloudflare real_ip) ==="
# Update nginx config with Cloudflare real_ip support
cat > /etc/nginx/sites-available/salfanet-nms << 'NGINXEOF'
server {
    listen 80;
    server_name _;

    # Pengaman upload (restore backup, logo, dll.); default nginx hanya 1 MB.
    client_max_body_size 300m;

    # Cloudflare real IP — restore visitor IP from CF headers
    set_real_ip_from 173.245.48.0/20;
    set_real_ip_from 103.21.244.0/22;
    set_real_ip_from 103.22.200.0/22;
    set_real_ip_from 103.31.4.0/22;
    set_real_ip_from 141.101.64.0/18;
    set_real_ip_from 108.162.192.0/18;
    set_real_ip_from 190.93.240.0/20;
    set_real_ip_from 188.114.96.0/20;
    set_real_ip_from 197.234.240.0/22;
    set_real_ip_from 198.41.128.0/17;
    set_real_ip_from 162.158.0.0/15;
    set_real_ip_from 104.16.0.0/13;
    set_real_ip_from 104.24.0.0/14;
    set_real_ip_from 172.64.0.0/13;
    set_real_ip_from 131.0.72.0/22;
    real_ip_header CF-Connecting-IP;

    gzip on;
    gzip_types text/plain text/css application/json application/javascript text/xml;
    gzip_min_length 1000;

    location /spa/ {
        alias /opt/salfanet-nms/frontend/dist/;
        try_files $uri /spa/index.html;
        expires 1h;
    }
    location /spa/assets/ {
        alias /opt/salfanet-nms/frontend/dist/assets/;
        expires 1y;
        add_header Cache-Control "public, immutable";
    }
    location /static/ {
        alias /opt/salfanet-nms/backend/static/;
        expires 1h;
    }
    location /ws/ {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 86400;
        proxy_send_timeout 86400;
    }
    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
        proxy_connect_timeout 10s;
    }
}
NGINXEOF
nginx -t && systemctl reload nginx
echo "Nginx updated with Cloudflare real_ip"

echo "=== Setup cron jobs (auto-backup + auto-sync + traffic poller) ==="
BACKUP_CRON="0 * * * * cd /opt/salfanet-nms/backend && /opt/salfanet-nms/.venv/bin/python3 auto_backup.py >> /var/log/salfanet-backup.log 2>&1"
DB_BACKUP_CRON="0 * * * * cd /opt/salfanet-nms/backend && /opt/salfanet-nms/.venv/bin/python3 db_backup.py >> /var/log/salfanet-db-backup.log 2>&1"
SYNC_CRON="*/5 * * * * cd /opt/salfanet-nms/backend && /opt/salfanet-nms/.venv/bin/python3 auto_sync.py >> /var/log/salfanet-sync.log 2>&1"
TRAFFIC_CRON="*/5 * * * * cd /opt/salfanet-nms/backend && /opt/salfanet-nms/.venv/bin/python3 traffic_poller.py >> /var/log/salfanet-traffic.log 2>&1"
# Write to a temp file and verify afterward, rather than piping straight
# into `crontab -` — a bare pipe can silently install an EMPTY crontab if
# the subshell is interrupted (e.g. a flaky SSH session mid-update),
# leaving auto-sync/backups permanently not running with no error anywhere.
# Retries once, then falls through to a loud failure message instead.
CRON_TMP=$(mktemp)
CRON_COUNT=0
for attempt in 1 2; do
    { crontab -l 2>/dev/null | grep -v 'db_backup\.py\|auto_backup\|auto_sync\|traffic_poller\|salfanet-nms' || true; echo "$DB_BACKUP_CRON"; echo "$BACKUP_CRON"; echo "$SYNC_CRON"; echo "$TRAFFIC_CRON"; } > "$CRON_TMP"
    crontab "$CRON_TMP" || true
    CRON_COUNT=$(crontab -l 2>/dev/null | grep -c 'auto_sync\.py\|auto_backup\.py\|db_backup\.py\|traffic_poller\.py' || true)
    [ "$CRON_COUNT" -ge 4 ] && break
    echo "Cron install looked incomplete ($CRON_COUNT/4 jobs) — retrying..."
done
rm -f "$CRON_TMP"
touch /var/log/salfanet-db-backup.log /var/log/salfanet-backup.log /var/log/salfanet-sync.log /var/log/salfanet-traffic.log
chown salfanet:salfanet /var/log/salfanet-db-backup.log /var/log/salfanet-backup.log /var/log/salfanet-sync.log /var/log/salfanet-traffic.log 2>/dev/null || true
if [ "$CRON_COUNT" -ge 4 ]; then
    echo "Cron: db_backup set to run hourly"
    echo "Cron: auto_backup set to run hourly"
    echo "Cron: auto_sync set to run every 5 minutes"
    echo "Cron: traffic_poller set to run every 5 minutes"
else
    echo "FAILED to install cron jobs ($CRON_COUNT/4 found) — auto-sync/backups will NOT run automatically."
    echo "Fix manually: crontab -e (as root) and add:"
    echo "  $DB_BACKUP_CRON"
    echo "  $BACKUP_CRON"
    echo "  $SYNC_CRON"
    echo "  $TRAFFIC_CRON"
fi

echo "=== Verify ==="
systemctl is-active salfanet-nms && echo "Service: ACTIVE" || echo "Service: FAILED"
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://127.0.0.1:80/
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://127.0.0.1:5000/
curl -s -w "\nHTTP %{http_code}\n" http://127.0.0.1:8765/health
echo "=== DONE ==="
