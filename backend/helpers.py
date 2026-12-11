"""Shared helper functions and decorators used across all route modules.

Extracted from app.py during modularization. These functions are imported
by route blueprints to avoid code duplication.
"""
from functools import wraps
from flask import request, jsonify, flash, redirect, url_for, current_app
from flask_login import current_user, login_required
from models import db, OLT, ActionLog, SystemConfig
from extensions import logger


def get_system_timezone():
    """Get the configured system timezone from SystemConfig.
    Defaults to 'Asia/Jakarta' if not set.
    Used by auto_backup, API responses, and logging for consistent local time.
    """
    try:
        cfg = SystemConfig.query.filter_by(key='timezone').first()
        if cfg and cfg.value:
            return cfg.value
    except Exception:
        pass
    return 'Asia/Jakarta'


def utc_iso(dt):
    """Serialize a datetime to ISO format with UTC suffix.
    SQLite strips timezone info, so naive datetimes need +00:00 appended
    so the browser interprets them correctly as UTC.
    The browser then converts to the user's local timezone for display."""
    if not dt:
        return None
    if dt.tzinfo is not None:
        return dt.isoformat()
    return dt.isoformat() + '+00:00'


def log_action(action, category='general', target='', detail='', username=None):
    """Record an action to the audit log.

    `username` mengganti nama dari sesi — untuk peristiwa tanpa login (mis. login gagal)."""
    try:
        uid = getattr(current_user, 'id', None) if current_user else None
        uname = getattr(current_user, 'username', '') if current_user else ''
        if username is not None:
            uname = username
        # IP asli lewat client_ip(): CF-Connecting-IP hanya dipercaya bila
        # permintaan datang dari proxy lokal (cloudflared/Nginx), bukan header
        # bebas dari klien — lihat client_ip.py.
        from client_ip import client_meta
        ip, country, ua = client_meta()
        entry = ActionLog(
            user_id=uid, username=(uname or '')[:80],
            action=action, category=category,
            target=str(target)[:200], detail=str(detail)[:2000],
            ip_address=ip or '', ip_country=country or '', user_agent=ua or '',
        )
        db.session.add(entry)
        # Flush first so the created_at default is assigned, then stamp the
        # tamper-evident chain hash (Fase 11). The previous row's hash becomes
        # this row's prev_hash — any later edit breaks the chain.
        db.session.flush()
        from audit_chain import compute_log_hash, GENESIS
        prev = ActionLog.query.filter(ActionLog.id < entry.id).order_by(ActionLog.id.desc()).first()
        prev_hash = prev.hash if prev and prev.hash else GENESIS
        entry.prev_hash = prev_hash
        entry.hash = compute_log_hash({
            'id': entry.id, 'user_id': entry.user_id, 'username': entry.username,
            'action': entry.action, 'category': entry.category, 'target': entry.target,
            'detail': entry.detail, 'ip_address': entry.ip_address,
            'created_at': entry.created_at,
        }, prev_hash)
        db.session.commit()
    except Exception:
        db.session.rollback()


PASSWORD_MIN_LENGTH = 8
_WEAK_PASSWORDS = {'admin123', 'password', 'password1', '12345678', '123456789',
                   'qwerty123', 'admin1234', 'salfanet'}


def validate_password(password):
    """Return an error message if the password is too weak, else None."""
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        return f'Password must be at least {PASSWORD_MIN_LENGTH} characters.'
    if password.lower() in _WEAK_PASSWORDS:
        return 'Password is too common. Choose a different one.'
    return None


def permission_required(perm):
    """Decorator that checks if current user has the given permission.
    Returns JSON 403 for API calls, redirects for HTML pages.
    Logs unauthorized access attempts."""
    def decorator(f):
        @wraps(f)
        @login_required
        def decorated_function(*args, **kwargs):
            if not current_user.has_permission(perm):
                # Log unauthorized access attempt
                logger.warning(
                    f'Unauthorized access: user={current_user.username} '
                    f'perm={perm} path={request.path} method={request.method}'
                )
                try:
                    log_action('unauthorized_access', 'security',
                               target=request.path,
                               detail=f'Required permission: {perm}')
                except Exception:
                    pass
                if request.path.startswith('/api/'):
                    return jsonify({'success': False, 'message': 'Permission denied'}), 403
                flash('You do not have permission to access this page.', 'danger')
                return redirect('/dashboard')
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def super_admin_required(f):
    """Decorator that checks if current user is a super admin."""
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        if not current_user.is_super_admin:
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'message': 'Super admin access required'}), 403
            return redirect('/')
        return f(*args, **kwargs)
    return decorated_function


# Login rate limiting
_login_attempts = {}
_LOGIN_MAX_ATTEMPTS = 5
_LOGIN_WINDOW_SECONDS = 300
_LOGIN_LOCK_SECONDS = 900

_redis_client = None
_redis_checked = False


def _get_redis():
    """Get Redis client for distributed rate limiting. Returns None if unavailable."""
    global _redis_client, _redis_checked
    if _redis_checked:
        return _redis_client
    _redis_checked = True
    try:
        import redis as _redis_mod
        import os
        url = os.environ.get('REDIS_URL', '')
        if url:
            _redis_client = _redis_mod.from_url(url, decode_responses=True)
            _redis_client.ping()
    except Exception:
        _redis_client = None
    return _redis_client


def check_rate_limit(ip):
    """Check if IP is rate-limited. Returns (allowed, retry_after_seconds).

    Uses Redis when available for distributed rate limiting across workers.
    Falls back to in-memory dict when Redis is unavailable.
    """
    import time
    r = _get_redis()
    if r:
        try:
            key = f'rate_limit:login:{ip}'
            count = r.incr(key)
            if count == 1:
                r.expire(key, _LOGIN_LOCK_SECONDS)
            if count > _LOGIN_MAX_ATTEMPTS:
                ttl = r.ttl(key)
                return False, max(ttl, 1)
            return True, 0
        except Exception:
            pass  # Fall back to in-memory

    now = time.time()
    attempts = _login_attempts.get(ip, [])
    attempts = [t for t in attempts if now - t < _LOGIN_WINDOW_SECONDS]
    if len(attempts) >= _LOGIN_MAX_ATTEMPTS:
        oldest = min(attempts)
        retry_after = int(_LOGIN_LOCK_SECONDS - (now - oldest))
        if retry_after > 0:
            return False, retry_after
        else:
            _login_attempts.pop(ip, None)
    return True, 0


def record_failed_login(ip):
    """Record a failed login attempt for rate limiting.

    Uses Redis when available, falls back to in-memory.
    """
    r = _get_redis()
    if r:
        try:
            key = f'rate_limit:login:{ip}'
            count = r.incr(key)
            if count == 1:
                r.expire(key, _LOGIN_LOCK_SECONDS)
            return
        except Exception:
            pass  # Fall back to in-memory

    import time
    now = time.time()
    if ip not in _login_attempts:
        _login_attempts[ip] = []
    _login_attempts[ip].append(now)
    now2 = time.time()
    _login_attempts[ip] = [t for t in _login_attempts[ip] if now2 - t < _LOGIN_WINDOW_SECONDS]


def clear_failed_logins(ip):
    """Clear failed login attempts after successful login."""
    r = _get_redis()
    if r:
        try:
            r.delete(f'rate_limit:login:{ip}')
            return
        except Exception:
            pass  # Fall back to in-memory

    _login_attempts.pop(ip, None)


def delete_onu_dependents(onu_ids):
    """Remove/release every row keyed to the given ONU ids.

    genieacs_device_map.onu_id is NOT NULL with an ORM backref, so a plain
    session.delete(onu) makes SQLAlchemy try to NULL it and the commit dies
    with IntegrityError — same for onu_link_states. ODP ports are released,
    history/link-state/RX-sample/genieacs-map rows are removed. Caller commits.
    """
    from models import (OnuLinkState, OnuStatusHistory, FTTHODPPort,
                        GenieacsDeviceMap, OnuRxSample, OnuRxHourly, PppoeSessionEvent, OnuAnomaly,
                        AcsDeviceMap, OnuConfigLock, OnuConfigOwner)
    ids = list(onu_ids)
    if not ids:
        return
    FTTHODPPort.query.filter(FTTHODPPort.onu_id.in_(ids)).update(
        {'onu_id': None, 'status': 'available'}, synchronize_session=False)
    OnuLinkState.query.filter(OnuLinkState.onu_id.in_(ids)).delete(synchronize_session=False)
    OnuStatusHistory.query.filter(OnuStatusHistory.onu_id.in_(ids)).delete(synchronize_session=False)
    OnuRxSample.query.filter(OnuRxSample.onu_id.in_(ids)).delete(synchronize_session=False)
    OnuRxHourly.query.filter(OnuRxHourly.onu_id.in_(ids)).delete(synchronize_session=False)
    OnuAnomaly.query.filter(OnuAnomaly.onu_id.in_(ids)).delete(synchronize_session=False)
    GenieacsDeviceMap.query.filter(GenieacsDeviceMap.onu_id.in_(ids)).delete(synchronize_session=False)
    # Tautan Native ACS ikut dihapus; riwayatnya (acs_map_history) sengaja dipertahankan.
    AcsDeviceMap.query.filter(AcsDeviceMap.onu_id.in_(ids)).delete(synchronize_session=False)
    OnuConfigLock.query.filter(OnuConfigLock.onu_id.in_(ids)).delete(synchronize_session=False)
    OnuConfigOwner.query.filter(OnuConfigOwner.onu_id.in_(ids)).delete(synchronize_session=False)
    PppoeSessionEvent.query.filter(PppoeSessionEvent.onu_id.in_(ids)).delete(synchronize_session=False)


def delete_onu_row(onu):
    """Delete an ONU row together with its dependent rows. Caller commits."""
    delete_onu_dependents([onu.id])
    db.session.delete(onu)


def onu_counts_by_olt(olt_ids=None):
    """Hitungan ONU per OLT langsung dari tabel ONU (sumber kebenaran yang sama dengan
    /api/all-onus). → {olt_id: {'total','online','los','dyinggasp','offline','other'}}.
    Kolom OLT.total_onu dkk. hanya salinan yang diisi saat sync, jadi bisa basi."""
    from models import ONU
    q = db.session.query(ONU.olt_id, ONU.status, db.func.count(ONU.id)).group_by(ONU.olt_id, ONU.status)
    if olt_ids is not None:
        q = q.filter(ONU.olt_id.in_(list(olt_ids)))
    out = {}
    for oid, st, n in q.all():
        c = out.setdefault(oid, {'total': 0, 'online': 0, 'los': 0, 'dyinggasp': 0, 'offline': 0, 'other': 0})
        c['total'] += n
        c[st if st in ('online', 'los', 'dyinggasp', 'offline') else 'other'] += n
    return out


def sync_olt_onu_counters(olt, counts=None):
    """Samakan kolom hitungan OLT dengan isi tabel ONU. Caller commit."""
    c = (counts if counts is not None else onu_counts_by_olt([olt.id])).get(
        olt.id, {'total': 0, 'online': 0, 'los': 0, 'dyinggasp': 0, 'offline': 0, 'other': 0})
    olt.total_onu, olt.online_onu, olt.los_onu = c['total'], c['online'], c['los']
    olt.dyinggasp_onu, olt.offline_onu, olt.other_onu = c['dyinggasp'], c['offline'], c['other']
