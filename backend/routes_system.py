"""Auto-extracted from app.py monolith split (blueprint: system).
Behavior-preserving move: route bodies are unchanged from the original app.py.
"""
from flask import Blueprint, request, jsonify, g, session, redirect
from flask_login import login_required, current_user
from datetime import datetime, timezone, timedelta
from functools import wraps
import logging, re, threading, os, json, time, hashlib, shutil, hmac

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from models import (
    db, User, Role, OLT, ONU, Template, TR069Profile, ONUCustomColumn, Fan,
    OLTSyncStatus, OLTCard, OLTUplink, ONUVlan, ONUType, SpeedProfile,
    WanIpProfile, OLTPort, AVAILABLE_PERMISSIONS, Notification, AlertRule,
    AlertHistory, BotConfig, FTTHOTB, FTTHODC, FTTHODP, FTTHODPPort,
    FTTHPonPort, FTTHFiberPath, SystemConfig, ActionLog, MetricHistory,
    TrafficLog, TrafficLogHourly, OLTConfigBackup,
)
from extensions import logger
from helpers import (
    utc_iso, log_action, permission_required, super_admin_required,
    check_rate_limit as _check_rate_limit,
    record_failed_login as _record_failed_login,
    clear_failed_logins as _clear_failed_logins,
)
from services_wa import get_nms_branding as _get_nms_branding
from services_sync import start_single_sync, start_sync_all

bp = Blueprint('system', __name__)

@bp.route('/api/customization/columns')
@login_required
def api_customization_columns():
    q = ONUCustomColumn.query
    columns = q.order_by(ONUCustomColumn.sort_order).all()
    if not columns:
        defaults = [
            ('OLT', 'olt_name'), ('Name', 'name'), ('Description', 'description'),
            ('PPPoE', 'pppoe'), ('ONU ID', 'onu_id_str'), ('Status', 'status'),
            ('RX OLT', 'rx_power'), ('RX ONU', 'onu_rx_power'), ('SN / MAC', 'serial_number'),
            ('Actual Type', 'actual_type'),
        ]
        for i, (name, key) in enumerate(defaults):
            col = ONUCustomColumn(column_name=name, column_key=key, sort_order=i,
                                  visible_desktop=True, visible_mobile=(i < 4))
            db.session.add(col)
        db.session.commit()
        columns = q.order_by(ONUCustomColumn.sort_order).all()
    return jsonify({
        'columns': [{
            'id': str(c.id), 'column_name': c.column_name, 'column_key': c.column_key,
            'visible_desktop': c.visible_desktop, 'visible_mobile': c.visible_mobile,
            'sort_order': c.sort_order,
        } for c in columns]
    })


@bp.route('/api/action-logs')
@permission_required('manage_users')
def api_action_logs():
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 50, type=int)
    category = request.args.get('category', '').strip()
    search = request.args.get('search', '').strip()
    user_filter = request.args.get('username', '').strip()
    ip_filter = request.args.get('ip', '').strip()

    q = ActionLog.query
    if ip_filter:
        q = q.filter(ActionLog.ip_address == ip_filter)
    if category:
        q = q.filter(ActionLog.category == category)
    if user_filter:
        q = q.filter(ActionLog.username.ilike(f'%{user_filter}%'))
    if search:
        like = f'%{search}%'
        q = q.filter(
            db.or_(
                ActionLog.action.ilike(like),
                ActionLog.target.ilike(like),
                ActionLog.detail.ilike(like),
                ActionLog.username.ilike(like),
                ActionLog.ip_address.ilike(like),
            )
        )
    total = q.count()
    per_page = max(1, min(per_page, 200))
    logs = q.order_by(ActionLog.id.desc()).offset((page - 1) * per_page).limit(per_page).all()

    categories = [r[0] for r in db.session.query(ActionLog.category).distinct().all() if r[0]]

    # Info ISP/ASN dari cache; IP yang belum dikenal dicari di latar (halaman
    # berikutnya / refresh 10 dtk sudah membawa hasilnya).
    import ip_info
    infos, missing = ip_info.cached([l.ip_address for l in logs])
    if missing:
        ip_info.ensure_async(missing)
    cfg = ip_info.get_config()

    return jsonify({
        'logs': [{
            'id': l.id,
            'username': l.username,
            'action': l.action,
            'category': l.category,
            'target': l.target,
            'detail': l.detail,
            'ip_address': l.ip_address,
            'ip_country': l.ip_country or '',
            'user_agent': l.user_agent or '',
            'ip_info': infos.get(l.ip_address),
            'created_at': utc_iso(l.created_at),
        } for l in logs],
        'ip_lookup': {'provider': cfg['provider'], 'has_token': cfg['has_token'],
                      'can_edit': bool(current_user.is_super_admin)},
        'total': total,
        'page': page,
        'per_page': per_page,
        'pages': (total + per_page - 1) // per_page,
        'categories': sorted(categories),
    })


@bp.route('/api/ip-lookup/settings', methods=['GET', 'PUT'])
@super_admin_required
def ip_lookup_settings():
    """Penyedia info ISP untuk Log Aktivitas (token tidak pernah dikirim balik)."""
    import ip_info
    if request.method == 'PUT':
        data = request.get_json() or {}
        ip_info.save_config(data)
        db.session.commit()
        cfg = ip_info.get_config()
        log_action('ip_lookup_settings', 'system', target=cfg['provider'],
                   detail='Penyedia info IP diubah' + (' (token diperbarui)' if 'token' in data else ''))
    return jsonify({'success': True, **ip_info.get_config()})


@bp.route('/api/action-logs/verify')
@permission_required('manage_users')
def api_action_logs_verify():
    """Verify integrity of the tamper-evident audit chain (Fase 11)."""
    from audit_chain import verify_chain
    return jsonify(verify_chain())


@bp.route('/api/action-logs/archive', methods=['POST'])
@permission_required('manage_users')
def api_action_logs_archive():
    """Retention: export old logs to a compressed file, then remove them.

    Never a plain delete — rows are written to instance/backups/audit-log/
    first, and the chain tip is recorded so verification still anchors.
    """
    from audit_chain import archive_action_logs
    days = (request.get_json(silent=True) or {}).get('days', 90)
    try:
        days = max(1, int(days))
    except (TypeError, ValueError):
        days = 90
    result = archive_action_logs(days)
    log_action('audit_archive', 'user', target='action_logs',
               detail=f'Archived {result["archived"]} log(s) older than {days}d -> {result.get("file")}')
    return jsonify({'success': True, **result})


@bp.route('/api/customization/reset', methods=['POST'])
@permission_required('customization')
def reset_customization_columns():
    ONUCustomColumn.query.delete()
    defaults = [
        ('OLT', 'olt'), ('Name', 'name'), ('Description', 'description'),
        ('PPPoE', 'pppoe'), ('ONU ID', 'onu_id_str'), ('Status', 'status'),
        ('RX OLT', 'rx_power'), ('RX ONU', 'onu_rx_power'), ('SN / MAC', 'serial_number'),
        ('Actual Type', 'actual_type'), ('Action', 'action')
    ]
    for i, (name, key) in enumerate(defaults):
        col = ONUCustomColumn(column_name=name, column_key=key, sort_order=i)
        db.session.add(col)
    db.session.commit()
    log_action('customization_reset', 'general', target='columns', detail='Reset to default columns')
    return jsonify({'success': True})


@bp.route('/api/customization/column', methods=['POST'])
@permission_required('customization')
def save_custom_columns():
    data = request.get_json()
    columns = data.get('columns', [])
    ONUCustomColumn.query.delete()
    for i, col in enumerate(columns):
        c = ONUCustomColumn(
            column_name=col['name'], column_key=col['key'],
            visible_desktop=col.get('desktop', True),
            visible_mobile=col.get('mobile', False), sort_order=i
        )
        db.session.add(c)
    db.session.commit()
    log_action('customization_save', 'general', target='columns', detail=f'Saved {len(columns)} custom columns')
    return jsonify({'success': True})


@bp.route('/api/customization/signal-filter', methods=['GET'])
@login_required
def api_get_signal_filter():
    """Get signal filter thresholds."""
    rule = AlertRule.query.first()
    if not rule:
        return jsonify({'critical_threshold': -28.0, 'good_threshold': -26.0})
    # rx_threshold is the critical level; good_threshold is rx_threshold + rx_change_threshold
    critical = rule.rx_threshold
    good = rule.rx_threshold + rule.rx_change_threshold
    return jsonify({'critical_threshold': critical, 'good_threshold': good})


@bp.route('/api/customization/signal-filter', methods=['POST'])
@permission_required('customization')
def api_save_signal_filter():
    """Save signal filter thresholds."""
    data = request.get_json() or {}
    critical = float(data.get('critical_threshold', -28.0))
    good = float(data.get('good_threshold', -26.0))
    # Validate: critical must be less than good, both in valid range
    if critical >= good:
        return jsonify({'success': False, 'message': 'Critical threshold must be less than Good threshold'}), 400
    if critical < -40 or good > -10:
        return jsonify({'success': False, 'message': 'Thresholds must be between -40 and -10 dBm'}), 400

    rule = AlertRule.query.first()
    if not rule:
        rule = AlertRule(name='Default Alert Rule', enabled=True,
                         check_offline=True, check_dyinggasp=True, check_los=True, check_rx_power=True,
                         notify_bell=True)
        db.session.add(rule)
    rule.rx_threshold = critical
    rule.rx_change_threshold = round(good - critical, 1)
    db.session.commit()
    log_action('customization_save', 'general', target='signal-filter', detail=f'Critical={critical} Good={good}')
    return jsonify({'success': True})


@bp.route('/api/customization/rx-colors', methods=['GET'])
@login_required
def api_get_rx_colors():
    """Get RX power color ranges."""
    import json as _json
    cfg = SystemConfig.query.filter_by(key='rx_color_ranges').first()
    if cfg and cfg.value:
        try:
            return jsonify({'ranges': _json.loads(cfg.value)})
        except Exception:
            pass
    # Default ranges
    return jsonify({'ranges': [
        {'min': -25, 'max': 0, 'color': 'green', 'label': 'Good'},
        {'min': -28, 'max': -25, 'color': 'yellow', 'label': 'Warning'},
        {'min': -99, 'max': -28, 'color': 'red', 'label': 'Critical'},
    ]})


@bp.route('/api/customization/rx-colors', methods=['POST'])
@permission_required('customization')
def api_save_rx_colors():
    """Save RX power color ranges."""
    import json as _json
    data = request.get_json() or {}
    ranges = data.get('ranges', [])
    if not isinstance(ranges, list) or len(ranges) == 0:
        return jsonify({'success': False, 'message': 'At least one range required'}), 400
    # Validate
    for r in ranges:
        if 'min' not in r or 'max' not in r or 'color' not in r:
            return jsonify({'success': False, 'message': 'Each range needs min, max, and color'}), 400
    cfg = SystemConfig.query.filter_by(key='rx_color_ranges').first()
    if cfg:
        cfg.value = _json.dumps(ranges)
    else:
        db.session.add(SystemConfig(key='rx_color_ranges', value=_json.dumps(ranges)))
    db.session.commit()
    log_action('customization_save', 'general', target='rx-colors', detail=f'Saved {len(ranges)} color ranges')
    return jsonify({'success': True})


_VPS_PATH = '/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/snap/bin:' + os.environ.get('PATH', '')


def _run_cmd(cmd, cwd=None, timeout=30):
    """Run a command with extended PATH (for systemd context)."""
    import subprocess as _sp, pwd
    env = os.environ.copy()
    env['PATH'] = _VPS_PATH
    # Use the actual user's home directory (systemd service may run as non-root)
    try:
        env['HOME'] = pwd.getpwuid(os.getuid()).pw_dir
    except Exception:
        env['HOME'] = env.get('HOME', '/root')
    return _sp.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)


@bp.route('/api/system/update/check', methods=['GET'])
@super_admin_required
def system_update_check():
    """Check if a newer version is available on GitHub.
    Runs git fetch + compares local vs remote HEAD."""
    # app_dir is backend/ — git auto-discovers the repo's .git at the
    # parent (root) directory, so fetch/pull/rev-parse from here still
    # operate on the whole repo.
    app_dir = os.path.dirname(os.path.abspath(__file__))
    try:
        # git fetch origin
        fetch = _run_cmd(['git', 'fetch', 'origin', 'main'], cwd=app_dir, timeout=30)
        if fetch.returncode != 0:
            return jsonify({'success': False, 'message': f'Git fetch failed: {fetch.stderr[:200]}'})
        # Get local HEAD
        local = _run_cmd(['git', 'rev-parse', 'HEAD'], cwd=app_dir, timeout=10)
        local_sha = local.stdout.strip()
        # Get remote HEAD
        remote = _run_cmd(['git', 'rev-parse', 'origin/main'], cwd=app_dir, timeout=10)
        remote_sha = remote.stdout.strip()
        # Get short log of incoming commits
        if local_sha != remote_sha:
            log = _run_cmd(['git', 'log', '--oneline', f'{local_sha}..{remote_sha}'], cwd=app_dir, timeout=10)
            commits = [l for l in log.stdout.strip().split('\n') if l]
        else:
            commits = []
        # Get current branch
        branch = _run_cmd(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], cwd=app_dir, timeout=10)
        current_branch = branch.stdout.strip()
        return jsonify({
            'success': True,
            'up_to_date': local_sha == remote_sha,
            'local_sha': local_sha[:8],
            'remote_sha': remote_sha[:8],
            'branch': current_branch,
            'commits': commits[:20],
        })
    except Exception as e:
        type_name = type(e).__name__
        return jsonify({'success': False, 'message': f'Check failed: {type_name}: {str(e)[:200]}'})


@bp.route('/api/system/update/apply', methods=['POST'])
@super_admin_required
def system_update_apply():
    """Apply update from GitHub: git pull, (re)build frontend if needed, restart service."""
    app_dir = os.path.dirname(os.path.abspath(__file__))      # backend/ — git pull cwd
    repo_root = os.path.dirname(app_dir)                        # repo root — frontend/ lives here, not under backend/
    frontend_dir = os.path.join(repo_root, 'frontend')
    try:
        # Step 1: git pull
        before = _run_cmd(['git', 'rev-parse', 'HEAD'], cwd=app_dir, timeout=10).stdout.strip()
        pull = _run_cmd(['git', 'pull', 'origin', 'main'], cwd=app_dir, timeout=60)
        if pull.returncode != 0:
            return jsonify({'success': False, 'message': f'Git pull failed: {pull.stderr[:300]}'})
        pull_output = pull.stdout.strip()

        # Check if anything changed
        if 'Already up to date' in pull_output or 'Already up-to-date' in pull_output:
            return jsonify({'success': True, 'message': 'Already up to date. No changes needed.', 'restarted': False})

        # Step 1b: paket Python. Sebelumnya Apply Update tidak pernah menginstal ulang
        # requirements.txt, sehingga upgrade keamanan (mis. Pillow) tidak sampai ke
        # server. Hanya bila file itu berubah; gagal = dicatat, update tetap jalan.
        deps_step = 'unchanged'
        try:
            changed = _run_cmd(['git', 'diff', '--name-only', before, 'HEAD', '--', 'backend/requirements.txt'],
                               cwd=app_dir, timeout=10).stdout.strip() if before else ''
            if changed:
                import sys as _sys
                pip = _run_cmd([_sys.executable, '-m', 'pip', 'install', '-q', '--disable-pip-version-check',
                                '-r', os.path.join(app_dir, 'requirements.txt')], cwd=app_dir, timeout=300)
                deps_step = 'installed' if pip.returncode == 0 else f'failed: {(pip.stderr or pip.stdout)[-200:]}'
                if pip.returncode != 0:
                    logger.warning(f'[system_update] pip install failed: {(pip.stderr or pip.stdout)[-500:]}')
        except Exception as e:
            deps_step = f'failed: {e}'
            logger.warning(f'[system_update] dependency step failed: {e}')

        # Step 2: frontend/dist/ is committed to the repo, so `git pull` above
        # already brought in the current pre-built frontend — no need to
        # reinstall/rebuild with pnpm (which also risks corepack's
        # interactive download prompt hanging this request the first time
        # pnpm is used). Only fall back to building if dist is somehow
        # missing (e.g. a very old checkout, or dist was deleted locally).
        frontend_step = 'skipped (using pre-built frontend/dist/ from git pull)'
        if not os.path.isfile(os.path.join(frontend_dir, 'dist', 'index.html')):
            import subprocess as _sp
            env = os.environ.copy()
            env['PATH'] = _VPS_PATH
            env['COREPACK_ENABLE_DOWNLOAD_PROMPT'] = '0'
            try:
                install = _sp.run(['pnpm', 'install', '--no-frozen-lockfile'], cwd=frontend_dir,
                                   capture_output=True, text=True, timeout=120, env=env)
            except _sp.TimeoutExpired:
                return jsonify({'success': False, 'message': 'pnpm install timed out after 120s'})
            if install.returncode != 0:
                return jsonify({'success': False, 'message': f'pnpm install failed: {install.stderr[:300]}'})

            try:
                build = _sp.run(['pnpm', 'build'], cwd=frontend_dir,
                                 capture_output=True, text=True, timeout=120, env=env)
            except _sp.TimeoutExpired:
                return jsonify({'success': False, 'message': 'Frontend build timed out after 120s'})
            if build.returncode != 0:
                return jsonify({'success': False, 'message': f'Frontend build failed: {build.stderr[:300]}'})
            frontend_step = 'built with pnpm (dist/ was missing)'

        # Step 3: Restart service (systemd). The app runs as a non-root user
        # (salfanet), which can't restart its own systemd unit directly —
        # install-vps.sh grants it a narrowly-scoped NOPASSWD sudo rule for
        # exactly this one command.
        #
        # A plain `systemctl restart` here would be a *child of the very
        # service being restarted* — systemd tears down that whole process
        # tree as part of the restart, so this handler can get killed
        # mid-flight before it reads the subprocess's exit code, reporting
        # a false "restart failed" even though the restart genuinely
        # succeeded (confirmed by testing: journalctl showed the new
        # process started right on time despite the API returning an
        # error). `systemd-run --no-block` runs the restart in its own
        # separate transient scope, detached from this process tree, and
        # returns immediately once the restart is queued rather than
        # waiting for it — avoiding the race entirely.
        restart = _run_cmd([
            'sudo', '-n', '/usr/bin/systemd-run', '--no-block', '--unit=salfanet-nms-restart',
            '--', '/usr/bin/systemctl', 'restart', 'salfanet-nms',
        ], timeout=30)
        if restart.returncode != 0:
            return jsonify({'success': True, 'message': f'Update applied but service restart failed: {restart.stderr[:200]}. Please restart manually.', 'restarted': False})

        log_action('system_update', 'system', detail=f'Git pull + service restart (frontend: {frontend_step}, python deps: {deps_step}). Pull: {pull_output[:100]}')
        return jsonify({
            'success': True,
            'message': 'Update applied successfully. Service restarted.',
            'restarted': True,
            'pull_output': pull_output[:500],
        })
    except Exception as e:
        type_name = type(e).__name__
        return jsonify({'success': False, 'message': f'Update failed: {type_name}: {str(e)[:200]}'})


_SECRET_KEY_RE = re.compile(r'(_enc$|password|passwd|secret|token|api_key|private|community)', re.I)


@bp.route('/api/system-config', methods=['GET'])
@login_required
def get_system_config():
    """Get system configuration (timezone, alert interval, etc)."""
    _SENSITIVE_KEYS = {'bot_token', 'wa_api_key'}
    is_admin = current_user.is_super_admin
    configs = SystemConfig.query.all()
    result = {}
    for c in configs:
        # audit 2026-11: juga kunci terenkripsi/rahasia lain (ciphertext tetap tidak perlu dikirim)
        if not is_admin and (c.key in _SENSITIVE_KEYS or _SECRET_KEY_RE.search(c.key)):
            result[c.key] = '***' if c.value else ''
        else:
            result[c.key] = c.value
    # Defaults
    if 'timezone' not in result:
        result['timezone'] = 'Asia/Jakarta'
    if 'alert_check_interval' not in result:
        result['alert_check_interval'] = '60'
    if 'nms_name' not in result:
        result['nms_name'] = 'Salfanet NMS'
    if 'base_url' not in result:
        result['base_url'] = 'https://salfanet.id'
    if 'admin_service_phone' not in result:
        result['admin_service_phone'] = '6285121111220'
    return jsonify({'success': True, 'config': result})


@bp.route('/api/system-config', methods=['PUT'])
@login_required
def update_system_config():
    """Update system configuration. Super admin can update all keys.
    Non-super-admin can only update alert_check_interval, timezone and the
    outage-correlation keys."""
    data = request.get_json() or {}
    allowed_keys = {'alert_check_interval', 'timezone',
                    'odp_outage_threshold', 'outage_correlation_enabled', 'outage_ratio_threshold',
                    'escalation_enabled', 'escalation_ack_minutes', 'escalation_ttr_hours'}
    if not current_user.is_super_admin:
        # audit 2026-11: pengaturan alert/eskalasi hanya untuk yang boleh membuka
        # Pengaturan Alert (izin customization), bukan semua akun (mis. akun demo).
        if not current_user.has_permission('customization'):
            return jsonify({'success': False, 'message': 'Permission denied: customization'}), 403
        for key in data:
            if key not in allowed_keys:
                return jsonify({'success': False, 'message': f'Permission denied: only super admin can update {key}'}), 403
    for key, value in data.items():
        config = SystemConfig.query.filter_by(key=key).first()
        if config:
            config.value = str(value)
        else:
            db.session.add(SystemConfig(key=key, value=str(value)))
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/system/backup-db', methods=['POST'])
@super_admin_required
def backup_database():
    """Create a database backup and optionally upload to remote storage.

    For SQLite: uses sqlite3.backup() API (safe online backup).
    For PostgreSQL: uses pg_dump if available, else copies via SQL.

    The backup is kept locally in instance/backups/ (same location the
    hourly db_backup.py cron writes to — pruned by the same retention
    policy) so a backup exists even when remote upload isn't configured.

    Optional env vars for remote upload:
    - BACKUP_REMOTE_SCP_TARGET: e.g. "user@backup-server:/path/to/backups/"
    - BACKUP_REMOTE_SCP_KEY: SSH key path (default: ~/.ssh/id_rsa)
    """
    import subprocess
    from flask import current_app
    from db_backup import create_db_backup, prune_old_db_backups

    # Prefer the actual live engine URL over app.config — they can diverge
    # (e.g. test fixtures that swap db.engines[None] to a temp file without
    # updating app.config['SQLALCHEMY_DATABASE_URI'], which stays pinned to
    # TestingConfig's "sqlite:///:memory:"), matching restore_database()'s
    # existing fallback below.
    try:
        db_uri = str(db.engine.url)
    except Exception:
        db_uri = current_app.config.get('SQLALCHEMY_DATABASE_URI', '')
    ok, backup_path, err = create_db_backup(db_uri)
    if not ok:
        return jsonify({'success': False, 'message': err}), 500
    backup_filename = os.path.basename(backup_path)
    backup_size = os.path.getsize(backup_path)

    # Optional salinan ke server lain (env BACKUP_REMOTE_SCP_TARGET); cron per jam juga mengunggah sekali sehari.
    from db_backup import remote_target, upload_remote
    remote_uploaded, remote_error = False, ''
    if remote_target():
        remote_uploaded, remote_error = upload_remote(backup_path)

    try:
        prune_old_db_backups(os.path.dirname(backup_path))
    except Exception:
        pass

    log_action('backup_database', 'system', detail=f'DB backup {backup_filename} ({backup_size} bytes)')
    return jsonify({
        'success': True,
        'filename': backup_filename,
        'size_bytes': backup_size,
        'integrity_check': 'ok',
        'remote_uploaded': remote_uploaded,
        'remote_error': remote_error,
    })


@bp.route('/api/system/health', methods=['GET'])
@super_admin_required
def system_health():
    """Status job latar belakang + backup (DB, salinan luar, konfigurasi OLT)."""
    import job_health, backup_health, server_health
    try:
        server = server_health.status()
    except Exception as e:   # pembacaan server tidak boleh merusak kartu job/backup
        server = {'error': str(e)}
    try:
        import process_stats
        process = process_stats.snapshot()
    except Exception as e:
        process = {'available': False, 'error': str(e)}
    return jsonify({'success': True, 'jobs': job_health.status(), 'backup': backup_health.status(),
                    'server': server, 'process': process})


@bp.route('/api/system/self-check', methods=['GET'])
@super_admin_required
def system_self_check():
    """Tes koneksi NMS: database, WebSocket, pekerjaan latar; `?olts=1` juga cek port CLI tiap OLT."""
    import self_check
    return jsonify({'success': True, **self_check.run(include_olts=request.args.get('olts') == '1')})


@bp.route('/api/system/server-thresholds', methods=['PUT'])
@super_admin_required
def set_server_thresholds():
    """Atur ambang peringatan/kritis CPU, RAM, disk, load server + alert (dijepit ke batas aman)."""
    import server_health
    data = request.get_json(silent=True) or {}
    ok, msg, cfg = server_health.save_thresholds(data)
    if not ok:
        return jsonify({'success': False, 'message': msg}), 400
    log_action('server_thresholds', 'system', target='server', detail=str({k: data[k] for k in data if k in cfg}))
    return jsonify({'success': True, 'thresholds': cfg})


@bp.route('/api/system/backup-auto', methods=['PUT'])
@super_admin_required
def set_backup_auto():
    """Nyalakan/matikan backup database otomatis per jam. Backup manual tetap bisa."""
    import backup_health
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get('enabled'), bool):
        return jsonify({'success': False, 'message': 'enabled harus true/false'}), 400
    backup_health.set_auto(data['enabled'])
    return jsonify({'success': True, 'auto_enabled': backup_health.auto_enabled()})


@bp.route('/api/system/backups/<filename>', methods=['GET'])
@super_admin_required
def download_db_backup(filename):
    import backup_health
    from flask import send_file
    path = backup_health.safe_backup_path(filename)
    if not path:
        return jsonify({'success': False, 'message': 'Backup tidak ditemukan'}), 404
    log_action('download_db_backup', 'system', detail=filename)
    return send_file(path, as_attachment=True, download_name=filename)


@bp.route('/api/system/backups/<filename>', methods=['DELETE'])
@super_admin_required
def delete_db_backup(filename):
    """Hapus satu backup lokal agar disk tidak penuh. Salinan luar server (scp) tidak disentuh."""
    import backup_health
    freed = backup_health.delete_backup(filename)
    if freed is None:
        return jsonify({'success': False, 'message': 'Backup tidak ditemukan'}), 404
    log_action('delete_db_backup', 'system', detail=filename)
    return jsonify({'success': True, 'freed_bytes': freed})


@bp.route('/api/system/backups/cleanup', methods=['POST'])
@super_admin_required
def cleanup_db_backups():
    """Hapus semua backup lokal kecuali `keep` yang terbaru."""
    import backup_health
    keep = (request.get_json(silent=True) or {}).get('keep')
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 100:
        return jsonify({'success': False, 'message': 'keep harus bilangan bulat 1–100'}), 400
    n, freed = backup_health.cleanup_backups(keep)
    log_action('cleanup_db_backups', 'system', detail=f'keep={keep} deleted={n} freed={freed}')
    return jsonify({'success': True, 'deleted': n, 'freed_bytes': freed})


def _live_sqlite_path():
    """Path file DB SQLite yang sedang dipakai, atau None (bukan SQLite / in-memory)."""
    try:
        db_uri = str(db.engine.url)
    except Exception:
        from flask import current_app
        db_uri = current_app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if 'sqlite' not in db_uri:
        return None, 'Restore only supported for SQLite databases'
    path = db_uri.replace('sqlite:///', '')
    if path == ':memory:' or not os.path.exists(path):
        return None, 'Cannot resolve database file path for restore'
    return path, ''


def _restore_sqlite_from_file(src_path, db_path, label):
    """Pulihkan DB SQLite dari `src_path` (file ini TIDAK dihapus).
    Urutan: cek integritas → cek skema → salinan pengaman (db + '.pre_restore_<waktu>') → timpa →
    verifikasi → auto-rollback bila hasilnya rusak. → (dict respons, kode http)."""
    import sqlite3
    try:
        chk = sqlite3.connect(src_path)
        result = chk.execute('PRAGMA integrity_check').fetchone()
        if result[0] != 'ok':
            chk.close()
            return {'success': False, 'message': f'Uploaded file integrity check failed: {result[0]}'}, 400
        backup_tables = {r[0] for r in chk.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}
        chk.close()

        cur_db = sqlite3.connect(db_path)
        current_tables = {r[0] for r in cur_db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}
        cur_db.close()
        missing = current_tables - backup_tables
        if missing:
            return {'success': False,
                    'message': f'Schema mismatch: backup is missing tables: {sorted(missing)[:10]}'}, 400

        pre = db_path + f'.pre_restore_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        src = sqlite3.connect(db_path)
        safety = sqlite3.connect(pre)
        src.backup(safety)
        safety.close()
        src.close()
        os.chmod(pre, 0o600)

        db.session.remove()
        db.engine.dispose()
        shutil.copy2(src_path, db_path)

        post = sqlite3.connect(db_path)
        post_result = post.execute('PRAGMA integrity_check').fetchone()
        post.close()
        if post_result[0] != 'ok':
            try:
                shutil.copy2(pre, db_path)
                log_action('restore_database', 'system',
                           detail=f'Restore FAILED verification, rolled back to {os.path.basename(pre)}')
                return {'success': False,
                        'message': 'Restored DB failed integrity check, auto-rolled back to pre-restore backup',
                        'rolled_back': True, 'pre_restore_backup': os.path.basename(pre)}, 500
            except Exception as rollback_err:
                return {'success': False,
                        'message': f'Restore failed verification AND rollback failed: {rollback_err}. '
                                   f'Pre-restore backup at: {os.path.basename(pre)}',
                        'rolled_back': False, 'pre_restore_backup': os.path.basename(pre)}, 500

        log_action('restore_database', 'system',
                   detail=f'Restored from {label}, pre-restore backup: {os.path.basename(pre)}')
        return {'success': True, 'message': f'Database restored from {label}',
                'pre_restore_backup': os.path.basename(pre), 'integrity_check': 'ok'}, 200
    except Exception as e:
        return {'success': False, 'message': f'Restore failed: {e}'}, 500


def _restart_service_soon(delay=2.0):
    """Restart layanan sebentar lagi (setelah respons terkirim) agar migrasi skema memeriksa DB hasil restore.
    Pola sama dengan Apply Update: systemd-run di scope terpisah. → True bila dijadwalkan."""
    if not os.path.exists('/usr/bin/systemd-run'):
        return False

    def _go():
        time.sleep(delay)
        try:
            import subprocess
            subprocess.run(['sudo', '-n', '/usr/bin/systemd-run', '--no-block', '--unit=salfanet-nms-restart',
                            '--', '/usr/bin/systemctl', 'restart', 'salfanet-nms'],
                           capture_output=True, timeout=30)
        except Exception as e:
            logger.warning('restart after restore failed: %s', e)
    threading.Thread(target=_go, daemon=True).start()
    return True


@bp.route('/api/system/restore-db', methods=['POST'])
@super_admin_required
def restore_database():
    """Restore database from an uploaded backup file (.db, multipart).
    The current database is backed up before restore (safety net). SQLite only."""
    import tempfile
    db_path, err = _live_sqlite_path()
    if not db_path:
        return jsonify({'success': False, 'message': err}), (400 if 'only supported' in err else 500)
    if 'backup_file' not in request.files:
        return jsonify({'success': False, 'message': 'No backup file uploaded'}), 400
    upload = request.files['backup_file']
    if not upload.filename:
        return jsonify({'success': False, 'message': 'Empty filename'}), 400
    tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False, dir=tempfile.gettempdir())
    upload_path = tmp.name
    tmp.close()
    os.chmod(upload_path, 0o600)
    upload.save(upload_path)
    try:
        body, code = _restore_sqlite_from_file(upload_path, db_path, upload.filename)
        if body.get('success') and request.form.get('restart') == '1':
            body['restarting'] = _restart_service_soon()
        return jsonify(body), code
    finally:
        try:
            os.remove(upload_path)
        except Exception:
            pass


@bp.route('/api/system/restore-from-backup', methods=['POST'])
@super_admin_required
def restore_from_backup():
    """Pulihkan dari backup yang tersimpan di server (nms_db_backup_*.db).
    Wajib body {filename, confirm: 'RESTORE'}; layanan di-restart otomatis setelahnya."""
    import backup_health, tempfile
    data = request.get_json(silent=True) or {}
    if data.get('confirm') != 'RESTORE':
        return jsonify({'success': False, 'message': 'Konfirmasi tidak cocok: ketik RESTORE'}), 400
    path = backup_health.safe_backup_path(data.get('filename'))
    if not path or not path.endswith('.db'):
        return jsonify({'success': False, 'message': 'Backup tidak ditemukan (hanya berkas .db SQLite)'}), 404
    db_path, err = _live_sqlite_path()
    if not db_path:
        return jsonify({'success': False, 'message': err}), 400
    # salin dulu ke temp: backup asli tak tersentuh walau restore gagal di tengah
    fd, tmp = tempfile.mkstemp(suffix='.db', dir=tempfile.gettempdir())
    os.close(fd)
    try:
        shutil.copy2(path, tmp)
        os.chmod(tmp, 0o600)
        body, code = _restore_sqlite_from_file(tmp, db_path, data['filename'])
        if body.get('success'):
            body['restarting'] = _restart_service_soon()
        return jsonify(body), code
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


@bp.route('/api/ws-token', methods=['GET'])
@login_required
def ws_token():
    """Return ephemeral HMAC-signed WebSocket auth token for authenticated users.

    Token format: {user_id}.{expiry}.{hmac_signature}
    The WebSocket server verifies the signature and expiry — no SECRET_KEY exposed.
    """
    secret = os.environ.get('INTERNAL_API_KEY', '')
    if not secret:
        _is_production = os.environ.get('FLASK_ENV', 'development') == 'production'
        if _is_production:
            raise RuntimeError(
                "INTERNAL_API_KEY must be explicitly configured in production. "
                "Set it in your .env file or environment variables."
            )
        logger.warning('INTERNAL_API_KEY not set — using ephemeral key for development')
        import secrets as _secrets
        secret = _secrets.token_hex(32)
    expiry = int(time.time()) + 300  # 5-minute TTL — allows reconnects without re-fetch
    payload = f"{current_user.id}.{expiry}"
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    token = f"{payload}.{sig}"
    return jsonify({'token': token})


# ─── Penerima SNMP trap (trap_receiver.py) ───────────────────────────────────

@bp.route('/api/traps/status', methods=['GET'])
@permission_required('settings_ip_olts')
def traps_status():
    """Status penerima trap + pengaturan + 50 trap terakhir. Community tidak pernah dikirim."""
    import json as _json
    import trap_receiver
    from models import SnmpTrapLog, OLT
    cfg = trap_receiver.get_settings()
    names = {o.id: o.name for o in OLT.query.with_entities(OLT.id, OLT.name).all()}
    rows = SnmpTrapLog.query.order_by(SnmpTrapLog.id.desc()).limit(50).all()
    log = []
    for r in rows:
        try:
            vb = _json.loads(r.varbinds or '[]')
        except ValueError:
            vb = []
        log.append({'id': r.id, 'at': utc_iso(r.received_at), 'source_ip': r.source_ip,
                    'olt': names.get(r.olt_id) if r.olt_id else None, 'version': r.version,
                    'trap_oid': r.trap_oid, 'event': r.event, 'label': r.label, 'resync': bool(r.resync),
                    'varbinds': vb})
    return jsonify({'success': True, 'status': trap_receiver.status(), 'log': log,
                    'settings': {**{k: cfg[k] for k in trap_receiver.DEFAULTS},
                                 'trap_allowed_sources': cfg['trap_allowed_sources'],
                                 'has_community': bool(cfg['trap_community'])},
                    'limits': trap_receiver.LIMITS})


@bp.route('/api/traps/settings', methods=['PUT'])
@permission_required('settings_ip_olts')
def traps_settings():
    import trap_receiver
    data = request.get_json(silent=True) or {}
    ok, msg = trap_receiver.save_settings(data)
    if not ok:
        return jsonify({'success': False, 'message': msg}), 400
    log_action('trap_settings', 'system', target='trap-receiver',
               detail=str({k: ('***' if k == 'trap_community' else v) for k, v in data.items()}))
    return jsonify({'success': True})
