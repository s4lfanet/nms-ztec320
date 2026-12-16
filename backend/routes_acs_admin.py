"""Menu Native ACS (Phase 11): ringkasan, daftar tugas lintas perangkat, profil, pengaturan,
dan firmware per perangkat. Semua baca dari DB NMS kecuali status layanan & profil (API
internal layanan ACS). Tidak ada data tiruan: bila layanan tidak terjangkau, respons
menyatakannya (`service.reachable=false`)."""
import ipaddress
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import func

import acs_autorefresh
import acs_client
from helpers import log_action, permission_required, super_admin_required, utc_iso
from models import (AcsConfigChange, AcsDevice, AcsDeviceMap, AcsTask, ONU, SystemConfig, db)

bp = Blueprint('acs_admin', __name__)
_VIEW = 'view_onus'
_MANAGE = 'genieacs_manage'
TASK_STATUSES = ('queued', 'running', 'completed', 'failed', 'unknown', 'expired', 'cancelled')
FIRMWARE_CONFIRM = 'UPGRADE FIRMWARE'
MAP_MINUTES = ('acs_map_minutes', 10, 0, 1440)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _service():
    if not acs_client.configured():
        return {'configured': False, 'reachable': False}
    try:
        st = acs_client.status()
        return {'configured': True, 'reachable': True, 'status': st}
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        return {'configured': True, 'reachable': False, 'error': str(e)}


def _cfg_int(key, default, lo, hi):
    row = SystemConfig.query.filter_by(key=key).first()
    try:
        v = int(row.value) if row and row.value not in (None, '') else default
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


@bp.route('/api/acs/overview', methods=['GET'])
@login_required
@permission_required(_VIEW)
def overview():
    now = _now()
    total = db.session.query(func.count(AcsDevice.id)).scalar() or 0
    since = lambda h: db.session.query(func.count(AcsDevice.id)).filter(AcsDevice.last_inform_at >= now - timedelta(hours=h)).scalar() or 0  # noqa: E731
    mapped = db.session.query(func.count(AcsDeviceMap.id)).scalar() or 0
    stale_map = db.session.query(func.count(AcsDeviceMap.id)).filter(AcsDeviceMap.stale.is_(True)).scalar() or 0
    profiles = [{'key': k or None, 'status': s, 'count': n} for k, s, n in
                db.session.query(AcsDevice.profile_key, AcsDevice.profile_status, func.count(AcsDevice.id))
                .group_by(AcsDevice.profile_key, AcsDevice.profile_status).order_by(func.count(AcsDevice.id).desc())]
    models = [{'manufacturer': m, 'product_class': p, 'count': n} for m, p, n in
              db.session.query(AcsDevice.manufacturer, AcsDevice.product_class, func.count(AcsDevice.id))
              .group_by(AcsDevice.manufacturer, AcsDevice.product_class).order_by(func.count(AcsDevice.id).desc()).limit(10)]
    tasks24 = dict(db.session.query(AcsTask.status, func.count(AcsTask.id))
                   .filter(AcsTask.created_at >= now - timedelta(hours=24)).group_by(AcsTask.status))
    faults = (AcsTask.query.filter(AcsTask.status.in_(('failed', 'unknown')), AcsTask.created_at >= now - timedelta(days=7))
              .order_by(AcsTask.id.desc()).limit(10).all())
    pending_changes = db.session.query(func.count(AcsConfigChange.id)).filter(AcsConfigChange.status == 'pending').scalar() or 0
    return jsonify({
        'success': True, 'service': _service(),
        'devices': {'total': total, 'inform_1h': since(1), 'inform_24h': since(24), 'silent_24h': total - since(24),
                    'mapped': mapped, 'unmapped': total - mapped, 'stale_map': stale_map},
        'profiles': profiles, 'models': models,
        'tasks_24h': {s: tasks24.get(s, 0) for s in TASK_STATUSES},
        'recent_faults': [_task_row(t) for t in faults],
        'pending_changes': pending_changes,
    })


def _task_row(t, names=None):
    return {'id': t.id, 'device_key': t.device_key, 'rpc': t.rpc, 'status': t.status, 'attempts': t.attempts,
            'fault_code': t.fault_code, 'fault_string': t.fault_string, 'created_by': t.created_by,
            'created_at': utc_iso(t.created_at), 'finished_at': utc_iso(t.finished_at),
            'onu': (names or {}).get(t.device_key)}


@bp.route('/api/acs/tasks', methods=['GET'])
@login_required
@permission_required(_VIEW)
def tasks():
    status = request.args.get('status') or ''
    if status and status not in TASK_STATUSES:
        return jsonify({'success': False, 'message': 'status tidak dikenal'}), 400
    try:
        page = max(1, int(request.args.get('page', 1)))
        per_page = min(200, max(1, int(request.args.get('per_page', 50))))
    except ValueError:
        return jsonify({'success': False, 'message': 'page/per_page harus angka'}), 400
    q = AcsTask.query
    if status:
        q = q.filter(AcsTask.status == status)
    rpc = request.args.get('rpc') or ''
    if rpc:
        q = q.filter(AcsTask.rpc == rpc[:40])
    total = q.count()
    rows = q.order_by(AcsTask.id.desc()).offset((page - 1) * per_page).limit(per_page).all()
    keys = {t.device_key for t in rows}
    names = {}
    if keys:
        for key, oid, name in (db.session.query(AcsDevice.device_key, ONU.id, ONU.name)
                               .join(AcsDeviceMap, AcsDeviceMap.device_id == AcsDevice.id)
                               .join(ONU, ONU.id == AcsDeviceMap.onu_id).filter(AcsDevice.device_key.in_(keys))):
            names[key] = {'id': oid, 'name': name}
    return jsonify({'success': True, 'total': total, 'page': page, 'per_page': per_page,
                    'tasks': [_task_row(t, names) for t in rows]})


@bp.route('/api/acs/profiles', methods=['GET'])
@login_required
@permission_required(_VIEW)
def profiles():
    counts = dict(db.session.query(AcsDevice.profile_key, func.count(AcsDevice.id)).group_by(AcsDevice.profile_key))
    try:
        items = acs_client.profiles().get('profiles', [])
        reachable = True
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        return jsonify({'success': True, 'reachable': False, 'message': str(e),
                        'profiles': [{'key': k, 'devices': n} for k, n in counts.items() if k]})
    for p in items:
        p['devices'] = counts.get(p['key'], 0)
    return jsonify({'success': True, 'reachable': reachable, 'profiles': items})


@bp.route('/api/acs/settings', methods=['GET'])
@login_required
@permission_required(_VIEW)
def get_settings():
    return jsonify({'success': True, 'service': _service(),
                    'map_minutes': _cfg_int(*MAP_MINUTES),
                    'autorefresh_hours': acs_autorefresh.hours(),
                    'internal_url': acs_client.base_url()})


@bp.route('/api/acs/settings', methods=['PUT'])
@login_required
@super_admin_required
def put_settings():
    data = request.get_json(silent=True) or {}
    changes = {}
    if 'map_minutes' in data or 'autorefresh_hours' not in data:
        try:
            v = int(data.get('map_minutes'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'map_minutes harus angka'}), 400
        changes[MAP_MINUTES[0]] = max(MAP_MINUTES[2], min(MAP_MINUTES[3], v))
    if 'autorefresh_hours' in data:
        try:
            h = int(data.get('autorefresh_hours'))
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'autorefresh_hours harus angka'}), 400
        lo, hi = acs_autorefresh.SETTING[2], acs_autorefresh.SETTING[3]
        changes[acs_autorefresh.SETTING[0]] = max(lo, min(hi, h))
    for key, val in changes.items():
        row = SystemConfig.query.filter_by(key=key).first()
        if row is None:
            row = SystemConfig(key=key)
            db.session.add(row)
        row.value = str(val)
    db.session.commit()
    log_action('acs_settings', 'acs', target='Native ACS', detail=', '.join(f'{k}={v}' for k, v in changes.items()))
    return jsonify({'success': True, 'map_minutes': _cfg_int(*MAP_MINUTES), 'autorefresh_hours': acs_autorefresh.hours()})


_URL_OK = re.compile(r'^[\x21-\x7e]+$')


def validate_firmware_url(url):
    if not isinstance(url, str) or not 8 <= len(url) <= 512 or not _URL_OK.match(url):
        return 'URL firmware tidak valid'
    u = urlparse(url)
    if u.scheme not in ('http', 'https') or not u.hostname:
        return 'URL firmware harus http(s)'
    if u.username or u.password:
        return 'jangan menaruh kredensial di URL'
    host = u.hostname.lower()
    if host == 'localhost' or host.endswith('.localhost'):
        return 'host firmware tidak boleh localhost'
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    # Modem tidak mungkin mengambil firmware dari dirinya sendiri / alamat khusus.
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return 'alamat host firmware tidak valid (loopback/link-local/multicast)'
    return None


@bp.route('/api/acs/devices/<int:device_id>/firmware', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def firmware(device_id):
    if not current_user.has_permission('configure_onu'):
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    data = request.get_json(silent=True) or {}
    if data.get('confirm') != FIRMWARE_CONFIRM:
        return jsonify({'success': False, 'message': f'upgrade firmware butuh konfirmasi "{FIRMWARE_CONFIRM}"'}), 400
    msg = validate_firmware_url(data.get('url'))
    if msg:
        return jsonify({'success': False, 'message': msg}), 400
    d = db.session.get(AcsDevice, device_id)
    if d is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    import onu_config
    m = AcsDeviceMap.query.filter_by(device_id=device_id).first()
    if m:
        onu_config.resolve_pending(m.onu_id)
        lk = onu_config.current_lock(m.onu_id)
        db.session.commit()
        if lk:
            return onu_config.locked_response(lk)
    key = f'nms-fw-{int(_now().timestamp())}'
    req = {'rpc': 'Download', 'command_key': key, 'file_type': '1 Firmware Upgrade Image', 'url': data['url'],
           'username': '', 'password': '', 'file_size': 0, 'target_file_name': '', 'delay_seconds': 0}
    try:
        task = acs_client.create_task(d.device_key, req, created_by=current_user.username,
                                      idempotency_key=f'fw{device_id}-{key}')
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    log_action('acs_firmware', 'acs', target=d.device_key, detail=f'tugas #{task.get("id")} {urlparse(data["url"]).hostname}')
    from routes_acs import _kick
    delivery, cr = _kick(d, current_user.username)
    return jsonify({'success': True, 'task': task, 'delivery': delivery, 'connection_request': cr})


# ------------------------------------------------------------------ pendaftaran (Phase 13)

_IDENT = re.compile(r'^[A-Za-z0-9._:/ -]{1,64}$')


@bp.route('/api/acs/enrolment', methods=['GET'])
@login_required
@permission_required(_MANAGE)
def enrolment():
    """Kebijakan pendaftaran + perangkat yang ditolak `known_only` dan menunggu persetujuan."""
    try:
        r = acs_client.enrolment()
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        return jsonify({'success': False, 'message': str(e), 'policy': None, 'pending': []}), 503
    return jsonify({'success': True, 'policy': r.get('policy'), 'pending': r.get('pending') or []})


@bp.route('/api/acs/enrolment/approve', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def enrolment_approve():
    """Setujui entri daftar tunggu (`device_key`) atau daftarkan lebih dulu (`oui`+`serial_number`)."""
    data = request.get_json(silent=True) or {}
    key = (data.get('device_key') or '').strip()
    ident = {k: (data.get(k) or '').strip() for k in ('oui', 'product_class', 'serial_number', 'manufacturer')}
    if not key:
        if not ident['oui'] or not ident['serial_number']:
            return jsonify({'success': False, 'message': 'isi OUI dan serial number'}), 400
        bad = [k for k in ('oui', 'product_class', 'serial_number') if ident[k] and not _IDENT.match(ident[k])]
        if bad:
            return jsonify({'success': False, 'message': f'format tidak valid: {", ".join(bad)}'}), 400
    try:
        r = acs_client.enrolment_approve(device_key=key or None, by=current_user.username,
                                         **({} if key else ident))
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    log_action('acs_enrolment_approve', 'acs', target=r.get('device_key'),
               detail='baru' if r.get('created') else 'sudah terdaftar')
    return jsonify({'success': True, **r})


@bp.route('/api/acs/enrolment/dismiss', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def enrolment_dismiss():
    key = ((request.get_json(silent=True) or {}).get('device_key') or '').strip()
    if not key:
        return jsonify({'success': False, 'message': 'device_key wajib'}), 400
    try:
        r = acs_client.enrolment_dismiss(key)
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    log_action('acs_enrolment_dismiss', 'acs', target=key)
    return jsonify({'success': True, 'removed': bool(r.get('removed'))})


# ------------------------------------------------------------------ layanan (Phase 15)

def _service_payload():
    import acs_supervisor
    cfg = acs_supervisor.settings()
    return {'success': True, 'external': acs_supervisor.external_mode(),
            'settings': {'enabled': cfg['acs_enabled'], 'cwmp_bind_ip': cfg['acs_cwmp_bind_ip'],
                         'cwmp_port': cfg['acs_cwmp_port'], 'internal_port': cfg['acs_internal_port'],
                         'cwmp_username': cfg['acs_cwmp_username'], 'has_cwmp_password': cfg['has_cwmp_password'],
                         'enrolment': cfg['acs_enrolment'], 'informs_per_min': cfg['acs_informs_per_min'],
                         'cr_username': cfg['acs_cr_username'], 'has_cr_password': cfg['has_cr_password'],
                         'cr_allow_cidrs': cfg['acs_cr_allow_cidrs']},
            'supervisor': acs_supervisor.SUPERVISOR.status()}


@bp.route('/api/acs/service', methods=['GET'])
@login_required
@super_admin_required
def service_get():
    """Pengaturan & status proses ACS yang dijalankan NMS. Kata sandi tidak pernah dikirim."""
    return jsonify(_service_payload())


@bp.route('/api/acs/service', methods=['PUT'])
@login_required
@super_admin_required
def service_put():
    import acs_supervisor
    data = request.get_json(silent=True) or {}
    changes, errors = acs_supervisor.validate(data, acs_supervisor.settings())
    if errors:
        return jsonify({'success': False, 'message': '; '.join(errors)}), 400
    acs_supervisor.save(changes)
    # Detail log tanpa nilai rahasia.
    log_action('acs_service_settings', 'acs', detail=', '.join(sorted(
        k.replace('_enc', '') + ('=***' if k.endswith('_enc') else f'={v}') for k, v in changes.items())) or '-')
    return jsonify(_service_payload())


@bp.route('/api/acs/service/restart', methods=['POST'])
@login_required
@super_admin_required
def service_restart():
    import acs_supervisor
    acs_supervisor.SUPERVISOR.restart()
    log_action('acs_service_restart', 'acs')
    return jsonify({'success': True})

