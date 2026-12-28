"""Auto-extracted from app.py monolith split (blueprint: notifications).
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

bp = Blueprint('notifications', __name__)

ALARM_CATEGORIES = {'offline', 'dyinggasp', 'los', 'olt_offline', 'signal', 'signal_drop',
                    'offline_batch', 'dyinggasp_batch', 'los_batch', 'signal_drop_batch',
                    'olt_cpu_high', 'olt_mem_high', 'olt_temp_high', 'olt_backup_failed',
                    'odp_outage', 'outage', 'mikrotik_down', 'mikrotik_cpu', 'mikrotik_temp', 'snmp_down',
                    'snmp_port_down', 'snmp_port_flap', 'snmp_port_util', 'snmp_port_err', 'snmp_cpu', 'snmp_temp',
                    'snmp_optical', 'snmp_rule', 'flow_anomaly', 'snmp_status', 'snmp_routing', 'snmp_wifi', 'mt_security', 'job_stale', 'sync_partial', 'rx_anomaly', 'server_health', 'acs_service', 'down_detector'}


UNREGISTER_CATEGORIES = {'unconfig', 'unconfigured'}


def _incident_for(n):
    """Insiden terbaru untuk notifikasi gangguan ODP/ODC/JC/OTB (link dari lonceng)."""
    if n.category not in ('odp_outage', 'outage') or not n.target_id:
        return None
    try:
        from models import Incident
        inc = (Incident.query.filter_by(node_type=n.target_type, node_id=n.target_id)
               .order_by(Incident.id.desc()).first())
        return inc.id if inc else None
    except Exception:
        return None


def _notif_type(category):
    if category in ALARM_CATEGORIES:
        return 'alarm'
    if category in UNREGISTER_CATEGORIES:
        return 'unregister'
    return 'general'


@bp.route('/api/notifications', methods=['GET'])
@login_required
def get_notifications():
    """Get notifications for current user's role, optionally filtered by type."""
    limit = request.args.get('limit', 50, type=int)
    unread_only = request.args.get('unread', 'false') == 'true'
    notif_type = request.args.get('type', '')  # alarm | unregister | general

    query = Notification.query
    if unread_only:
        query = query.filter_by(is_read=False)

    # Filter by target roles if user is not admin
    if current_user.role and not current_user.role.has_permission('all_olt'):
        role_id = current_user.role_id
        query = query.filter(
            (Notification.target_roles == '') |
            (Notification.target_roles.contains(str(role_id)))
        )

    # Filter by type using category mapping
    if notif_type == 'alarm':
        query = query.filter(Notification.category.in_(ALARM_CATEGORIES))
    elif notif_type == 'unregister':
        query = query.filter(Notification.category.in_(UNREGISTER_CATEGORIES))
    elif notif_type == 'general':
        query = query.filter(~Notification.category.in_(ALARM_CATEGORIES | UNREGISTER_CATEGORIES))

    notifications = query.order_by(Notification.created_at.desc()).limit(limit).all()

    # Per-type unread counts (only active/non-resolved)
    base_unread = Notification.query.filter_by(is_read=False, resolved=False)
    alarm_unread = base_unread.filter(Notification.category.in_(ALARM_CATEGORIES)).count()
    unreg_unread = base_unread.filter(Notification.category.in_(UNREGISTER_CATEGORIES)).count()
    general_unread = base_unread.filter(~Notification.category.in_(ALARM_CATEGORIES | UNREGISTER_CATEGORIES)).count()
    unread_count = alarm_unread + unreg_unread + general_unread

    return jsonify({
        'notifications': [{
            'id': n.id, 'severity': n.severity, 'category': n.category,
            'type': _notif_type(n.category),
            'title': n.title, 'message': n.message, 'is_read': n.is_read,
            'acknowledged': n.acknowledged, 'acknowledged_by': n.acknowledged_by,
            'acknowledged_at': utc_iso(n.acknowledged_at),
            'resolved': n.resolved, 'resolved_at': utc_iso(n.resolved_at),
            'olt_id': n.olt_id, 'onu_id': n.onu_id,
            'target_type': n.target_type or '', 'target_id': n.target_id,
            'incident_id': _incident_for(n),
            'created_at': utc_iso(n.created_at),
        } for n in notifications],
        'unread_count': unread_count,
        'alarm_unread': alarm_unread,
        'unregister_unread': unreg_unread,
        'general_unread': general_unread,
    })


@bp.route('/api/notifications/<int:notif_id>/read', methods=['POST'])
@login_required
def mark_notification_read(notif_id):
    """Mark a notification as read."""
    notif = db.session.get(Notification, notif_id)
    if not notif:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    notif.is_read = True
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/notifications/read-all', methods=['POST'])
@login_required
def mark_all_notifications_read():
    """Mark all notifications as read, optionally filtered by type."""
    notif_type = request.args.get('type', '')
    q = Notification.query.filter_by(is_read=False)
    if notif_type == 'alarm':
        q = q.filter(Notification.category.in_(ALARM_CATEGORIES))
    elif notif_type == 'unregister':
        q = q.filter(Notification.category.in_(UNREGISTER_CATEGORIES))
    elif notif_type == 'general':
        q = q.filter(~Notification.category.in_(ALARM_CATEGORIES | UNREGISTER_CATEGORIES))
    q.update({'is_read': True})
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/notifications/<int:notif_id>/acknowledge', methods=['POST'])
@login_required
def acknowledge_notification(notif_id):
    """Acknowledge a notification (mark as being handled)."""
    # Menandai "ditangani" terlihat oleh seluruh tim — akun lihat-saja (viewer/demo) tidak boleh
    if not any(current_user.has_permission(p) for p in ('receive_alerts', 'customization', 'configure_onu')):
        return jsonify({'success': False, 'message': 'Permission denied'}), 403
    notif = db.session.get(Notification, notif_id)
    if not notif:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    notif.acknowledged = True
    notif.acknowledged_by = current_user.username or current_user.email or 'unknown'
    notif.acknowledged_at = datetime.now(timezone.utc)
    notif.is_read = True
    db.session.commit()
    log_action('acknowledge', 'notification', notif.id, f'Acknowledged alert: {notif.title}')
    return jsonify({'success': True, 'acknowledged_by': notif.acknowledged_by})


@bp.route('/api/notifications/acknowledge-all', methods=['POST'])
@permission_required('customization')
def acknowledge_all_notifications():
    """Acknowledge all unread/unacknowledged notifications, optionally filtered by type."""
    notif_type = request.args.get('type', '')
    q = Notification.query.filter_by(acknowledged=False)
    if notif_type == 'alarm':
        q = q.filter(Notification.category.in_(ALARM_CATEGORIES))
    elif notif_type == 'unregister':
        q = q.filter(Notification.category.in_(UNREGISTER_CATEGORIES))
    elif notif_type == 'general':
        q = q.filter(~Notification.category.in_(ALARM_CATEGORIES | UNREGISTER_CATEGORIES))
    now = datetime.now(timezone.utc)
    username = current_user.username or current_user.email or 'unknown'
    count = 0
    for notif in q.all():
        notif.acknowledged = True
        notif.acknowledged_by = username
        notif.acknowledged_at = now
        notif.is_read = True
        count += 1
    db.session.commit()
    return jsonify({'success': True, 'count': count})


@bp.route('/api/notifications/<int:notif_id>', methods=['DELETE'])
@permission_required('customization')
def delete_notification(notif_id):
    """Delete a notification."""
    notif = db.session.get(Notification, notif_id)
    if not notif:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    db.session.delete(notif)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/notifications/clear', methods=['POST'])
@permission_required('customization')
def clear_notifications():
    """Clear all read notifications."""
    q = Notification.query.filter_by(is_read=True)
    q.delete()
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/alerts/history', methods=['GET'])
@login_required
def get_alert_history():
    """Get paginated alert history (AlertHistory table).
    Query params: page, per_page, alert_type, olt_id"""
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 30, type=int)
    alert_type = request.args.get('type', '').strip()
    olt_id = request.args.get('olt_id', type=int)

    query = AlertHistory.query

    if alert_type:
        query = query.filter_by(alert_type=alert_type)
    if olt_id:
        query = query.filter_by(olt_id=olt_id)

    # Join with OLT for name, and ONU for serial/name
    pagination = query.order_by(AlertHistory.last_alert_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False)

    results = []
    for h in pagination.items:
        olt_name = ''
        onu_info = ''
        onu = db.session.get(ONU, h.onu_id) if h.onu_id else None
        if onu:
            onu_info = onu.name or onu.serial_number or onu.onu_id_str or ''
        resolved_olt_id = h.olt_id or (onu.olt_id if onu else None)
        if resolved_olt_id:
            olt = db.session.get(OLT, resolved_olt_id)
            olt_name = olt.name if olt else ''

        results.append({
            'id': h.id,
            'alert_type': h.alert_type,
            'last_value': h.last_value,
            'last_alert_at': utc_iso(h.last_alert_at),
            'olt_id': resolved_olt_id,
            'olt_name': olt_name,
            'onu_id': h.onu_id,
            'onu_info': onu_info,
        })

    return jsonify({
        'history': results,
        'total': pagination.total,
        'pages': pagination.pages,
        'page': page,
    })


def _maint_node_name(w):
    if not w.node_type:
        return ''
    from ftth_topology import get_node
    n = get_node(w.node_type, w.node_id)
    return n.name if n else f'#{w.node_id}'


@bp.route('/api/maintenance', methods=['GET'])
@login_required
def get_maintenance_windows():
    """List maintenance windows."""
    from models import MaintenanceWindow
    query = MaintenanceWindow.query
    windows = query.order_by(MaintenanceWindow.start_time.desc()).limit(50).all()
    return jsonify({
        'windows': [{
            'id': w.id, 'olt_id': w.olt_id,
            'olt_name': w.olt.name if w.olt else 'All OLTs',
            'node_type': w.node_type or '',
            'node_id': w.node_id,
            'node_name': _maint_node_name(w),
            'start_time': utc_iso(w.start_time),
            'end_time': utc_iso(w.end_time),
            'reason': w.reason,
            'created_by': w.created_by,
            'is_active': w.start_time <= datetime.now(timezone.utc).replace(tzinfo=None) <= w.end_time,
        } for w in windows]
    })


@bp.route('/api/maintenance', methods=['POST'])
@login_required
@permission_required('customization')
def create_maintenance_window():
    """Create a maintenance window."""
    from models import MaintenanceWindow
    data = request.get_json() or {}
    start = data.get('start_time')
    end = data.get('end_time')
    if not start or not end:
        return jsonify({'success': False, 'message': 'start_time and end_time required'}), 400

    try:
        start_dt = datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone(timezone.utc).replace(tzinfo=None)
        end_dt = datetime.fromisoformat(end.replace('Z', '+00:00')).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:
        return jsonify({'success': False, 'message': 'Invalid datetime format'}), 400

    if end_dt <= start_dt:
        return jsonify({'success': False, 'message': 'Waktu selesai harus setelah waktu mulai'}), 400
    node_type = str(data.get('node_type') or '')
    node_id = data.get('node_id')
    if node_type:
        from ftth_topology import NODE_MODELS, get_node
        try:
            node_id = int(node_id)
        except (TypeError, ValueError):
            node_id = None
        if node_type not in NODE_MODELS or not node_id or get_node(node_type, node_id) is None:
            return jsonify({'success': False, 'message': 'Node FTTH tidak ditemukan'}), 400
    else:
        node_id = None

    window = MaintenanceWindow(
        node_type=node_type,
        node_id=node_id,
        olt_id=None if node_type else data.get('olt_id'),
        start_time=start_dt,
        end_time=end_dt,
        reason=data.get('reason', ''),
        created_by=current_user.username or '',
    )
    db.session.add(window)
    db.session.commit()
    log_action('create', 'maintenance', window.id, f'Maintenance: {window.reason}')
    return jsonify({'success': True, 'id': window.id})


@bp.route('/api/maintenance/<int:window_id>', methods=['DELETE'])
@login_required
@permission_required('customization')
def delete_maintenance_window(window_id):
    """Delete a maintenance window."""
    from models import MaintenanceWindow
    window = db.session.get(MaintenanceWindow, window_id)
    if not window:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    db.session.delete(window)
    db.session.commit()
    return jsonify({'success': True})


def _offline_seconds(scope, logs, since, down_states, still_down):
    """Lama mati di dalam rentang [since, sekarang], dalam detik.

    Gangguan yang sudah berlangsung sebelum rentang dihitung sejak awal rentang;
    yang belum pulih dihitung sampai sekarang hanya bila perangkatnya memang masih
    mati (still_down). Catatan "pulih" bisa terlewat, dan gangguan tanpa akhir
    yang diketahui tidak boleh dihitung sebagai mati terus-menerus."""
    from models import UptimeLog
    since = since.replace(tzinfo=None)  # kolom changed_at menyimpan UTC tanpa zona
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    before = UptimeLog.query.filter(*scope, UptimeLog.changed_at < since) \
        .order_by(UptimeLog.changed_at.desc()).first()
    down_since = since if before and before.new_status in down_states else None
    total = 0.0
    for log in logs:
        at = log.changed_at.replace(tzinfo=None)
        if log.new_status in down_states:
            down_since = down_since or at
        elif log.new_status == 'online' and down_since:
            total += (at - down_since).total_seconds()
            down_since = None
    if down_since and still_down:
        total += max(0.0, (now - down_since).total_seconds())
    return total


@bp.route('/api/uptime/onu/<int:onu_id>', methods=['GET'])
@login_required
def get_onu_uptime(onu_id):
    """Get uptime statistics for an ONU.
    Query params: range (days, default 30)"""
    from models import UptimeLog
    days = request.args.get('range', 30, type=int)
    since = datetime.now(timezone.utc) - timedelta(days=days)

    scope = (UptimeLog.onu_id == onu_id,)
    logs = UptimeLog.query.filter(*scope, UptimeLog.changed_at >= since) \
        .order_by(UptimeLog.changed_at.asc()).all()

    total_seconds = days * 86400
    onu = db.session.get(ONU, onu_id)
    down_states = ('offline', 'dyinggasp', 'los')
    offline_seconds = _offline_seconds(scope, logs, since, down_states,
                                       bool(onu) and onu.status in down_states)
    uptime_pct = ((total_seconds - offline_seconds) / total_seconds * 100) if total_seconds > 0 else 100

    return jsonify({
        'onu_id': onu_id,
        'range_days': days,
        'uptime_pct': round(uptime_pct, 2),
        'total_incidents': len([l for l in logs if l.new_status != 'online']),
        'last_incident': utc_iso(logs[-1].changed_at) if logs else None,
    })


@bp.route('/api/uptime/olt/<int:olt_id>', methods=['GET'])
@login_required
def get_olt_uptime(olt_id):
    """Get uptime statistics for an OLT."""
    from models import UptimeLog
    days = request.args.get('range', 30, type=int)
    since = datetime.now(timezone.utc) - timedelta(days=days)

    scope = (UptimeLog.olt_id == olt_id, UptimeLog.onu_id.is_(None))  # OLT-level events only
    logs = UptimeLog.query.filter(*scope, UptimeLog.changed_at >= since) \
        .order_by(UptimeLog.changed_at.asc()).all()

    total_seconds = days * 86400
    olt = db.session.get(OLT, olt_id)
    offline_seconds = _offline_seconds(scope, logs, since, ('offline',), bool(olt) and not olt.is_online)
    uptime_pct = ((total_seconds - offline_seconds) / total_seconds * 100) if total_seconds > 0 else 100

    return jsonify({
        'olt_id': olt_id,
        'range_days': days,
        'uptime_pct': round(uptime_pct, 2),
        'total_incidents': len([l for l in logs if l.new_status == 'offline']),
    })


@bp.route('/api/unregistered-count', methods=['GET'])
@login_required
def unregistered_count():
    """Quick check for unregistered ONUs across all OLTs.
    Returns count + per-OLT breakdown. Also creates notifications if found."""
    olts = OLT.query.filter_by(monitoring_enabled=True).all()
    total_unreg = 0
    breakdown = []
    from snmp_collector import TelnetCollector, create_cli_collector
    from cache import cache_get, cache_set
    from sync_lock import is_sync_locked
    for olt in olts:
        if not olt.cli_enabled:
            continue
        try:
            # Frontend polls this endpoint every 60s per open tab — without
            # caching that's N telnet sessions/min per OLT. Cache the scan per
            # OLT (120s); sync's cache_clear('olt:{id}:*') already wipes this
            # key so a fresh registration shows up right after the next sync.
            _key = f'olt:{olt.id}:unregistered'
            cached = cache_get(_key)
            if cached is not None:
                unregistered = cached
            elif is_sync_locked(olt.id):
                # Sync in progress — don't compete for the OLT's CLI. No data
                # this round, so don't create/resolve notifications either.
                continue
            else:
                tc = create_cli_collector(olt)
                unregistered = tc.collect_unregistered_onus()
                cache_set(_key, unregistered, ttl=120)
            count = len(unregistered)
            if count > 0:
                total_unreg += count
                breakdown.append({'olt_id': olt.id, 'olt_name': olt.name, 'count': count})
                # Create or update notification (dedup by olt_id + category, not title)
                existing = Notification.query.filter_by(
                    olt_id=olt.id, category='unconfig', is_read=False
                ).first()
                title = f'⚠️ {count} ONU Belum Terdaftar — {olt.name}'
                message = f'{count} ONU(s) waiting for registration on OLT {olt.name}'
                if existing:
                    existing.title = title
                    existing.message = message
                else:
                    n = Notification(
                        olt_id=olt.id,
                        title=title,
                        message=message,
                        severity='warning',
                        category='unconfig'
                    )
                    db.session.add(n)
            else:
                # All ONUs registered — auto-resolve any existing unconfig notifications
                stale = Notification.query.filter_by(
                    olt_id=olt.id, category='unconfig', resolved=False
                ).all()
                for n in stale:
                    n.resolved = True
                    n.resolved_at = datetime.now(timezone.utc)
                    n.is_read = True
        except Exception as e:
            logger.warning(f"unregistered-count: OLT {olt.id} scan failed: {e}")
    db.session.commit()
    # Also count offline/dyinggasp/los ONUs from DB
    base_q = ONU.query.filter(ONU.status.in_(['offline', 'dyinggasp', 'los']))
    offline_count = base_q.filter(ONU.status == 'offline').count()
    dyinggasp_count = base_q.filter(ONU.status == 'dyinggasp').count()
    los_count = base_q.filter(ONU.status == 'los').count()
    offline_dyinggasp = offline_count + dyinggasp_count + los_count
    return jsonify({
        'unregistered': total_unreg,
        'breakdown': breakdown,
        'offline_dyinggasp': offline_dyinggasp,
        'offline_count': offline_count,
        'dyinggasp_count': dyinggasp_count,
        'los_count': los_count,
    })


@bp.route('/api/alert-rules', methods=['GET'])
@login_required
def get_alert_rules():
    """Get alert rules."""
    rules = AlertRule.query.all()
    return jsonify({'rules': [{
        'id': r.id, 'name': r.name, 'enabled': r.enabled,
        'check_offline': r.check_offline, 'check_dyinggasp': r.check_dyinggasp,
        'check_los': r.check_los, 'check_rx_power': r.check_rx_power,
        'rx_threshold': r.rx_threshold, 'rx_change_threshold': r.rx_change_threshold,
        'check_olt_offline': r.check_olt_offline, 'check_olt_cpu': r.check_olt_cpu,
        'check_olt_memory': r.check_olt_memory, 'check_olt_temperature': r.check_olt_temperature,
        'olt_cpu_threshold': r.olt_cpu_threshold, 'olt_memory_threshold': r.olt_memory_threshold,
        'olt_temp_threshold': r.olt_temp_threshold,
        'notify_bell': r.notify_bell, 'notify_telegram': r.notify_telegram,
        'notify_whatsapp': r.notify_whatsapp, 'notify_whatsapp_native': r.notify_whatsapp_native,
        'notify_push': getattr(r, 'notify_push', False),
        'target_roles': r.target_roles or '',
    } for r in rules]})


@bp.route('/api/alert-rules/<int:rule_id>', methods=['PUT'])
@permission_required('customization')
def update_alert_rule(rule_id):
    """Update an alert rule."""
    rule = db.session.get(AlertRule, rule_id)
    if not rule:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    data = request.get_json() or {}
    for field in ['name', 'enabled', 'check_offline', 'check_dyinggasp', 'check_los',
                  'check_rx_power', 'rx_threshold', 'rx_change_threshold',
                  'check_olt_offline', 'check_olt_cpu', 'check_olt_memory',
                  'check_olt_temperature', 'olt_cpu_threshold', 'olt_memory_threshold',
                  'olt_temp_threshold',
                  'notify_bell', 'notify_telegram', 'notify_whatsapp',
                  'notify_whatsapp_native', 'notify_push', 'target_roles']:
        if field in data:
            setattr(rule, field, data[field])
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/bot-config', methods=['GET'])
@permission_required('customization')
def get_bot_config():
    """Get bot configurations."""
    from services_wa import detect_wa_provider
    configs = BotConfig.query.all()
    out = []
    for c in configs:
        raw_token = c.bot_token or ''
        raw_key = c.api_key or ''
        masked_token = (raw_token[:6] + '...' if len(raw_token) > 6 else '***') if raw_token else ''
        masked_key = (raw_key[:6] + '...' if len(raw_key) > 6 else '***') if raw_key else ''
        item = {
            'id': c.id,
            'bot_type': c.bot_type,
            'enabled': c.enabled,
            'bot_token': masked_token if c.bot_type == 'telegram' else raw_token,
            'has_bot_token': bool(raw_token),
            'chat_id': c.chat_id or '',
            'api_url': c.api_url or '',
            'api_key': masked_key,
            'has_api_key': bool(raw_key),
            'phone_number': c.phone_number or '',
        }
        if c.bot_type == 'whatsapp':
            item['provider'] = detect_wa_provider(c.api_url or '', raw_token)
            item['sender'] = c.chat_id or ''
        out.append(item)
    return jsonify({'configs': out})


@bp.route('/api/bot-config/<string:bot_type>', methods=['PUT'])
@permission_required('customization')
def update_bot_config(bot_type):
    """Update or create bot configuration."""
    config = BotConfig.query.filter_by(bot_type=bot_type).first()
    if not config:
        config = BotConfig(bot_type=bot_type)
        db.session.add(config)

    data = request.get_json() or {}
    # For whatsapp gateway: allow 'provider' (stored in bot_token) and 'sender' (stored in chat_id)
    if bot_type == 'whatsapp':
        if 'provider' in data:
            config.bot_token = str(data['provider'] or '').strip()
        if 'sender' in data and 'chat_id' not in data:
            config.chat_id = str(data['sender'] or '').strip()

    for field in ['enabled', 'bot_token', 'chat_id', 'api_url', 'api_key', 'phone_number']:
        if field in data:
            if bot_type == 'whatsapp' and field == 'bot_token' and 'provider' in data:
                continue
            val = data[field]
            # Don't overwrite secrets with masked placeholder ('...' or '***')
            if field in ('bot_token', 'api_key') and val and ('...' in str(val) or str(val) == '***'):
                continue
            setattr(config, field, val)

    # When enabling a notification channel, automatically enable its flag on active AlertRules
    # so users don't miss alerts because notify_whatsapp was still False by default.
    if data.get('enabled') is True:
        rule_flag = {
            'telegram': 'notify_telegram',
            'whatsapp': 'notify_whatsapp',
            'whatsapp_native': 'notify_whatsapp_native',
        }.get(bot_type)
        if rule_flag:
            for rule in AlertRule.query.all():
                setattr(rule, rule_flag, True)

    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/alert-rules/recheck', methods=['POST'])
@permission_required('customization')
def recheck_alerts():
    """Manually trigger alert re-check now."""
    from alerts import _check_onus_for_tenant
    try:
        _check_onus_for_tenant(force_send=True)
        unread = Notification.query.filter_by(is_read=False).count()
        return jsonify({'success': True, 'message': f'Re-check complete. {unread} unread notifications. Alerts sent to enabled channels.'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@bp.route('/api/bot-config/telegram/test', methods=['POST'])
@permission_required('customization')
def test_telegram():
    """Send test message via Telegram."""
    config = BotConfig.query.filter_by(bot_type='telegram').first()
    if not config or not config.enabled:
        return jsonify({'success': False, 'message': 'Telegram not configured or disabled'})
    if not config.bot_token or not config.chat_id:
        return jsonify({'success': False, 'message': 'Bot token and chat ID are required'})
    try:
        import urllib.request as _urllib
        url = f"https://api.telegram.org/bot{config.bot_token}/sendMessage"
        payload = json.dumps({
            'chat_id': config.chat_id,
            'text': '🔔 *FiberNMS Test Message*\n\nThis is a test notification from FiberNMS.\nIf you see this, your Telegram bot is configured correctly!',
            'parse_mode': 'Markdown',
        }).encode('utf-8')
        req = _urllib.Request(url, data=payload, headers={'Content-Type': 'application/json'})
        resp = _urllib.urlopen(req, timeout=10)
        if resp.status == 200:
            return jsonify({'success': True, 'message': 'Test message sent!'})
        return jsonify({'success': False, 'message': f'HTTP {resp.status}'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})


@bp.route('/api/bot-config/whatsapp/test', methods=['POST'])
@permission_required('customization')
def test_whatsapp():
    """Send test message via WhatsApp gateway (supports DB config + optional unsaved form overrides)."""
    from services_wa import send_whatsapp_gateway
    config = BotConfig.query.filter_by(bot_type='whatsapp').first()
    body = request.get_json(silent=True) or {}

    api_url = (body.get('api_url') if 'api_url' in body else (config.api_url if config else '')) or ''
    phone = (body.get('phone_number') if 'phone_number' in body else (config.phone_number if config else '')) or ''
    sender = (body.get('sender') if 'sender' in body else (body.get('chat_id') if 'chat_id' in body else (config.chat_id if config else ''))) or ''
    provider = (body.get('provider') if 'provider' in body else (config.bot_token if config else '')) or ''

    raw_key_in = body.get('api_key', '')
    if raw_key_in and '...' not in str(raw_key_in) and str(raw_key_in) != '***':
        api_key = str(raw_key_in)
    else:
        api_key = (config.api_key if config else '') or ''

    if not api_url or not phone:
        return jsonify({'success': False, 'message': 'API URL dan nomor telepon tujuan wajib diisi'})

    test_msg = (
        '🔔 *Salfanet NMS — Test Notifikasi*\n\n'
        'Pesan ini dikirim untuk menguji koneksi WhatsApp Gateway pada Salfanet NMS.\n'
        'Jika pesan ini diterima, konfigurasi WhatsApp Gateway sudah berfungsi dengan baik!'
    )
    ok, detail = send_whatsapp_gateway({
        'api_url': api_url,
        'api_key': api_key,
        'phone_number': phone,
        'sender': sender,
        'provider': provider,
    }, test_msg)
    if ok:
        return jsonify({'success': True, 'message': f'Pesan test berhasil dikirim! ({detail})'})
    return jsonify({'success': False, 'message': f'Gagal mengirim pesan test: {detail}'})


# ─── Web Push (VAPID) — Fase 14 ───

@bp.route('/api/push/vapid-key', methods=['GET'])
@login_required
def get_push_vapid_key():
    """Return the VAPID public key (applicationServerKey) for pushManager.subscribe."""
    from push_service import get_vapid_public_key
    key = get_vapid_public_key()
    if not key:
        return jsonify({'success': False, 'message': 'VAPID key unavailable'}), 500
    return jsonify({'success': True, 'public_key': key})


@bp.route('/api/push/subscribe', methods=['POST'])
@login_required
def push_subscribe():
    """Register/refresh a browser push subscription for the current user."""
    from models import PushSubscription
    data = request.get_json(silent=True) or {}
    endpoint = (data.get('endpoint') or '').strip()
    keys = data.get('keys') or {}
    if not endpoint.startswith('https://') or not keys.get('p256dh') or not keys.get('auth'):
        return jsonify({'success': False, 'message': 'Invalid subscription payload'}), 400
    sub = PushSubscription.query.filter_by(endpoint=endpoint).first()
    if not sub:
        sub = PushSubscription(endpoint=endpoint)
        db.session.add(sub)
    sub.user_id = current_user.id
    sub.p256dh = str(keys['p256dh'])[:200]
    sub.auth = str(keys['auth'])[:100]
    sub.user_agent = (request.user_agent.string or '')[:300]
    sub.last_seen_at = datetime.now(timezone.utc)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/push/unsubscribe', methods=['POST'])
@login_required
def push_unsubscribe():
    """Remove a browser push subscription."""
    from models import PushSubscription
    endpoint = ((request.get_json(silent=True) or {}).get('endpoint') or '').strip()
    if endpoint:
        PushSubscription.query.filter_by(endpoint=endpoint, user_id=current_user.id).delete()
        db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/push/test', methods=['POST'])
@login_required
def push_test():
    """Send a test push notification to the current user's subscriptions."""
    from push_service import send_push_to_all
    result = send_push_to_all({
        'title': 'Salfanet NMS — Test Push',
        'body': 'Notifikasi Web Push berhasil! Anda akan menerima alert lewat channel ini.',
        'url': '/dashboard',
        'tag': 'push-test',
    }, user_id=current_user.id)
    if result['sent'] > 0:
        return jsonify({'success': True, **result})
    return jsonify({'success': False, 'message': 'No subscription or send failed', **result}), 400
