"""Menu Native ACS (Phase 11): ringkasan, daftar tugas lintas perangkat, profil, pengaturan,
dan firmware per perangkat. Semua baca dari DB NMS kecuali status layanan & profil (API
internal layanan ACS). Tidak ada data tiruan: bila layanan tidak terjangkau, respons
menyatakannya (`service.reachable=false`)."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from flask import Blueprint, jsonify, request, send_file
from flask_login import current_user, login_required
from sqlalchemy import func

import acs_autorefresh
import acs_client
from helpers import log_action, permission_required, super_admin_required, utc_iso
from models import (AcsConfigChange, AcsDevice, AcsDeviceLabel, AcsDeviceMap, AcsDeviceTag, AcsFaultAck, AcsFile, AcsTask, ONU,
                    SystemConfig, db)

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
                    'files_base_url': files_base_url(),
                    'internal_url': acs_client.base_url()})


@bp.route('/api/acs/settings', methods=['PUT'])
@login_required
@super_admin_required
def put_settings():
    data = request.get_json(silent=True) or {}
    changes = {}
    if 'map_minutes' in data or not any(k in data for k in ('autorefresh_hours', 'files_base_url')):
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
    if 'files_base_url' in data:
        base, err = _clean_base_url(data.get('files_base_url'))
        if err:
            return jsonify({'success': False, 'message': err}), 400
        changes[FILES_BASE_KEY] = base
    for key, val in changes.items():
        row = SystemConfig.query.filter_by(key=key).first()
        if row is None:
            row = SystemConfig(key=key)
            db.session.add(row)
        row.value = str(val)
    db.session.commit()
    log_action('acs_settings', 'acs', target='Native ACS', detail=', '.join(f'{k}={v}' for k, v in changes.items()))
    return jsonify({'success': True, 'map_minutes': _cfg_int(*MAP_MINUTES), 'autorefresh_hours': acs_autorefresh.hours(),
                    'files_base_url': files_base_url()})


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
    file_size, file_note = 0, None
    if data.get('file_id') not in (None, ''):
        f = db.session.get(AcsFile, data['file_id']) if isinstance(data['file_id'], int) else None
        if f is None or f.file_type != FW_TYPE:
            return jsonify({'success': False, 'message': 'berkas firmware tidak ditemukan'}), 404
        data['url'] = file_url(f)
        file_size, file_note = f.size, f.filename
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
           'username': '', 'password': '', 'file_size': file_size, 'target_file_name': '', 'delay_seconds': 0}
    try:
        task = acs_client.create_task(d.device_key, req, created_by=current_user.username,
                                      idempotency_key=f'fw{device_id}-{key}')
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    log_action('acs_firmware', 'acs', target=d.device_key, detail=f'tugas #{task.get("id")} {file_note or urlparse(data["url"]).hostname}')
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



# ---------- Tag modem ----------

_TAG_RE = re.compile(r'^[a-z0-9][a-z0-9 ._-]{0,31}$')
MAX_TAGS = 20
BULK_MAX = 500


def _norm_tags(raw):
    """Daftar tag valid (huruf kecil, unik) atau (None, pesan galat)."""
    if not isinstance(raw, list):
        return None, 'tags harus berupa daftar'
    out = []
    for t in raw:
        v = re.sub(r'\s+', ' ', str(t or '')).strip().lower()
        if not v:
            continue
        if not _TAG_RE.match(v):
            return None, f'tag "{v[:32]}" tidak valid (1-32 karakter: huruf, angka, spasi, titik, minus, garis bawah)'
        if v not in out:
            out.append(v)
    if len(out) > MAX_TAGS:
        return None, f'maksimal {MAX_TAGS} tag per modem'
    return out, None


@bp.route('/api/acs/tags', methods=['GET'])
@login_required
@permission_required(_VIEW)
def tag_list():
    rows = (db.session.query(AcsDeviceTag.tag, func.count(AcsDeviceTag.id))
            .group_by(AcsDeviceTag.tag).order_by(AcsDeviceTag.tag).all())
    return jsonify({'success': True, 'tags': [{'tag': t, 'count': c} for t, c in rows]})


@bp.route('/api/acs/devices/<int:device_id>/tags', methods=['PUT'])
@login_required
@permission_required(_MANAGE)
def device_tags_put(device_id):
    """Ganti seluruh tag satu modem. Tidak mengubah apa pun di modem/OLT."""
    if db.session.get(AcsDevice, device_id) is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    tags, err = _norm_tags((request.get_json(silent=True) or {}).get('tags'))
    if err:
        return jsonify({'success': False, 'message': err}), 400
    AcsDeviceTag.query.filter_by(device_id=device_id).delete()
    for t in tags:
        db.session.add(AcsDeviceTag(device_id=device_id, tag=t, created_at=_now(), created_by=current_user.username))
    db.session.commit()
    log_action('acs_tags', 'acs', target=str(device_id), detail=', '.join(tags)[:200] or '-')
    return jsonify({'success': True, 'tags': tags})


@bp.route('/api/acs/tags/bulk', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def tags_bulk():
    """Tambah/hapus tag pada banyak modem sekaligus (maks 500)."""
    d = request.get_json(silent=True) or {}
    ids = d.get('device_ids')
    if not isinstance(ids, list) or not ids or len(ids) > BULK_MAX or not all(isinstance(i, int) for i in ids):
        return jsonify({'success': False, 'message': f'device_ids harus 1..{BULK_MAX} angka'}), 400
    add, e1 = _norm_tags(d.get('add') or [])
    rem, e2 = _norm_tags(d.get('remove') or [])
    if e1 or e2:
        return jsonify({'success': False, 'message': e1 or e2}), 400
    if not add and not rem:
        return jsonify({'success': False, 'message': 'isi add atau remove'}), 400
    valid = {i for (i,) in db.session.query(AcsDevice.id).filter(AcsDevice.id.in_(ids))}
    have = {}
    for did, tag in db.session.query(AcsDeviceTag.device_id, AcsDeviceTag.tag).filter(AcsDeviceTag.device_id.in_(valid)):
        have.setdefault(did, set()).add(tag)
    added = removed = skipped = 0
    for did in valid:
        cur = have.get(did, set())
        for t in add:
            if t in cur:
                continue
            if len(cur) >= MAX_TAGS:
                skipped += 1
                continue
            db.session.add(AcsDeviceTag(device_id=did, tag=t, created_at=_now(), created_by=current_user.username))
            cur.add(t)
            added += 1
        for t in rem:
            if t in cur:
                AcsDeviceTag.query.filter_by(device_id=did, tag=t).delete()
                cur.discard(t)
                removed += 1
    db.session.commit()
    log_action('acs_tags_bulk', 'acs', detail=f'+{add} -{rem} pada {len(valid)} modem'[:200])
    return jsonify({'success': True, 'devices': len(valid), 'added': added, 'removed': removed, 'skipped': skipped})


@bp.route('/api/acs/tag-rules', methods=['GET'])
@login_required
@permission_required(_VIEW)
def tag_rules_get():
    import acs_tagrules
    return jsonify({'success': True, 'rules': acs_tagrules.load(), 'fields': list(acs_tagrules.FIELDS),
                    'max': acs_tagrules.MAX_RULES})


@bp.route('/api/acs/tag-rules', methods=['PUT'])
@login_required
@permission_required(_MANAGE)
def tag_rules_put():
    """Simpan aturan tag otomatis (maks 30). Hanya menambah tag ke modem yang cocok; tidak menyentuh modem."""
    import acs_tagrules
    rules, err = acs_tagrules.validate((request.get_json(silent=True) or {}).get('rules'), _norm_tags)
    if err:
        return jsonify({'success': False, 'message': err}), 400
    acs_tagrules.save(rules)
    log_action('acs_tag_rules', 'acs', detail=f'{len(rules)} aturan')
    return jsonify({'success': True, 'rules': rules})


@bp.route('/api/acs/tag-rules/apply', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def tag_rules_apply():
    import acs_tagrules
    n = acs_tagrules.apply(max_tags=MAX_TAGS)
    log_action('acs_tag_rules_apply', 'acs', detail=f'{n} tag ditambahkan')
    return jsonify({'success': True, 'added': n})


# ---------- Fault ----------

@bp.route('/api/acs/faults', methods=['GET'])
@login_required
@permission_required(_VIEW)
def faults():
    """Fault = tugas ACS berstatus `failed` (kode/teks dari modem). `acked=1` menampilkan yang sudah ditandai ditangani.
    `groups` merangkum per kode fault supaya terlihat yang paling sering."""
    show_acked = request.args.get('acked') == '1'
    try:
        page = max(1, int(request.args.get('page', 1)))
        per_page = min(200, max(1, int(request.args.get('per_page', 50))))
    except ValueError:
        return jsonify({'success': False, 'message': 'page/per_page harus angka'}), 400
    acked_ids = db.session.query(AcsFaultAck.task_id)
    base = AcsTask.query.filter(AcsTask.status == 'failed')
    base = base.filter(AcsTask.id.in_(acked_ids)) if show_acked else base.filter(~AcsTask.id.in_(acked_ids))
    code = request.args.get('code')
    if code not in (None, ''):
        try:
            base = base.filter(AcsTask.fault_code == int(code))
        except ValueError:
            return jsonify({'success': False, 'message': 'code harus angka'}), 400
    total = base.count()
    groups = [{'fault_code': c, 'fault_string': s, 'count': n} for c, s, n in
              (base.with_entities(AcsTask.fault_code, func.max(AcsTask.fault_string), func.count(AcsTask.id))
               .group_by(AcsTask.fault_code).order_by(func.count(AcsTask.id).desc()).limit(20))]
    rows = base.order_by(AcsTask.id.desc()).offset((page - 1) * per_page).limit(per_page).all()
    keys = {t.device_key for t in rows}
    info = {}
    if keys:
        for dev, oid, oname, label in (db.session.query(AcsDevice, ONU.id, ONU.name, AcsDeviceLabel.label)
                                       .outerjoin(AcsDeviceMap, AcsDeviceMap.device_id == AcsDevice.id)
                                       .outerjoin(ONU, ONU.id == AcsDeviceMap.onu_id)
                                       .outerjoin(AcsDeviceLabel, AcsDeviceLabel.device_id == AcsDevice.id)
                                       .filter(AcsDevice.device_key.in_(keys))):
            info[dev.device_key] = {'device_id': dev.id, 'serial': dev.serial_number, 'model': dev.model_name,
                                    'name': oname or label}
    out = []
    for t in rows:
        r = _task_row(t)
        r.update(info.get(t.device_key, {}))
        out.append(r)
    return jsonify({'success': True, 'total': total, 'page': page, 'per_page': per_page, 'groups': groups,
                    'faults': out})


@bp.route('/api/acs/faults/ack', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def faults_ack():
    """Tandai fault ditangani: `task_ids` (maks 500) atau `all: true` (+ `code` opsional). Tugasnya tidak diubah."""
    d = request.get_json(silent=True) or {}
    q = AcsTask.query.filter(AcsTask.status == 'failed', ~AcsTask.id.in_(db.session.query(AcsFaultAck.task_id)))
    if d.get('all') is True:
        if d.get('code') not in (None, ''):
            try:
                q = q.filter(AcsTask.fault_code == int(d['code']))
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': 'code harus angka'}), 400
    else:
        ids = d.get('task_ids')
        if not isinstance(ids, list) or not ids or len(ids) > BULK_MAX or not all(isinstance(i, int) for i in ids):
            return jsonify({'success': False, 'message': f'task_ids harus 1..{BULK_MAX} angka atau all=true'}), 400
        q = q.filter(AcsTask.id.in_(ids))
    ids = [i for (i,) in q.with_entities(AcsTask.id).limit(5000)]
    for i in ids:
        db.session.add(AcsFaultAck(task_id=i, acked_at=_now(), acked_by=current_user.username))
    db.session.commit()
    log_action('acs_fault_ack', 'acs', detail=f'{len(ids)} fault ditandai ditangani')
    return jsonify({'success': True, 'acked': len(ids)})


# ---------- Repositori berkas firmware/konfigurasi ----------

FW_TYPE = '1 Firmware Upgrade Image'
FILE_TYPES = (FW_TYPE, '3 Vendor Configuration File')
FILES_BASE_KEY = 'acs_files_base_url'
MAX_FILE_MB = 256
MAX_FILES = 200


def _files_dir():
    return os.path.join(os.environ.get('NMS_DATA_DIR') or os.path.dirname(os.path.abspath(__file__)), 'instance', 'acs_files')


def _clean_base_url(raw):
    """URL dasar yang dapat dijangkau MODEM untuk mengunduh berkas ('' = pakai alamat NMS yang dibuka admin)."""
    v = str(raw or '').strip().rstrip('/')
    if not v:
        return '', None
    u = urlparse(v)
    if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.query or u.fragment \
            or len(v) > 200 or not re.match(r'^[\x21-\x7e]+$', v):
        return None, 'files_base_url harus http(s)://host[:port][/path] tanpa kredensial/query'
    return v, None


def files_base_url():
    row = SystemConfig.query.filter_by(key=FILES_BASE_KEY).first()
    return (row.value or '') if row else ''


def file_url(f):
    base = files_base_url() or request.url_root.rstrip('/')
    return f'{base}/acs-files/{f.id}/{f.token}/{f.filename}'


def _safe_name(name):
    base = os.path.basename(str(name or '').replace('\\', '/'))
    base = re.sub(r'[^A-Za-z0-9._-]', '_', base).lstrip('.')[:100]
    return base


def _file_dict(f, with_url):
    out = {'id': f.id, 'filename': f.filename, 'file_type': f.file_type, 'description': f.description, 'size': f.size,
           'sha256': f.sha256, 'downloads': f.downloads, 'last_download_at': utc_iso(f.last_download_at),
           'created_at': utc_iso(f.created_at), 'created_by': f.created_by}
    if with_url:
        out['url'] = file_url(f)
    return out


@bp.route('/api/acs/files', methods=['GET'])
@login_required
@permission_required(_VIEW)
def files_list():
    rows = AcsFile.query.order_by(AcsFile.id.desc()).limit(MAX_FILES).all()
    manage = current_user.has_permission(_MANAGE)
    return jsonify({'success': True, 'files': [_file_dict(f, manage) for f in rows], 'max_mb': MAX_FILE_MB,
                    'base_url': files_base_url() or request.url_root.rstrip('/')})


@bp.route('/api/acs/files', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def files_upload():
    """Unggah berkas (multipart: file, file_type, description). Ukuran dihitung saat menulis, bukan dari header."""
    if not current_user.has_permission('configure_onu'):
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    up = request.files.get('file')
    ftype = request.form.get('file_type') or FW_TYPE
    desc = (request.form.get('description') or '').strip()[:200] or None
    if up is None or ftype not in FILE_TYPES:
        return jsonify({'success': False, 'message': 'berkas dan file_type (firmware/konfigurasi) wajib'}), 400
    name = _safe_name(up.filename)
    if not name:
        return jsonify({'success': False, 'message': 'nama berkas tidak valid'}), 400
    if AcsFile.query.count() >= MAX_FILES:
        return jsonify({'success': False, 'message': f'maksimal {MAX_FILES} berkas; hapus yang tidak dipakai'}), 400
    os.makedirs(_files_dir(), exist_ok=True)
    tmp = os.path.join(_files_dir(), f'.up-{secrets.token_hex(8)}')
    h, size = hashlib.sha256(), 0
    try:
        with open(tmp, 'wb') as out:
            while True:
                chunk = up.stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_FILE_MB * 1024 * 1024:
                    raise ValueError(f'berkas lebih dari {MAX_FILE_MB} MB')
                h.update(chunk)
                out.write(chunk)
        if size == 0:
            raise ValueError('berkas kosong')
        f = AcsFile(filename=name, file_type=ftype, description=desc, size=size, sha256=h.hexdigest(),
                    token=secrets.token_urlsafe(24), created_at=_now(), created_by=current_user.username)
        db.session.add(f)
        db.session.flush()
        os.replace(tmp, os.path.join(_files_dir(), f'{f.id}.bin'))
        db.session.commit()
    except ValueError as e:
        db.session.rollback()
        if os.path.exists(tmp):
            os.remove(tmp)
        return jsonify({'success': False, 'message': str(e)}), 400
    except Exception:
        db.session.rollback()
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    log_action('acs_file_upload', 'acs', target=name, detail=f'{size} byte sha256={f.sha256[:12]}')
    return jsonify({'success': True, 'file': _file_dict(f, True)}), 201


# --- Unggah bertahap: potongan kecil (< batas body nginx bawaan 1 MB) agar jalan tanpa mengubah nginx ---
CHUNK_BYTES = 512 * 1024
CHUNK_TTL_S = 6 * 3600
_UID_RE = re.compile(r'^[0-9a-f]{24}$')


def _cu_paths(uid):
    d = _files_dir()
    return os.path.join(d, f'.cu-{uid}.json'), os.path.join(d, f'.cu-{uid}.part')


def _cu_load(uid):
    """Metadata unggahan milik user yang sedang login, atau (None, respons galat)."""
    if not _UID_RE.match(uid or ''):
        return None, (jsonify({'success': False, 'message': 'upload_id tidak valid'}), 400)
    meta_p, _ = _cu_paths(uid)
    try:
        with open(meta_p, encoding='utf-8') as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        return None, (jsonify({'success': False, 'message': 'unggahan tidak ditemukan atau kedaluwarsa'}), 404)
    if meta.get('user') != current_user.username:
        return None, (jsonify({'success': False, 'message': 'unggahan tidak ditemukan atau kedaluwarsa'}), 404)
    return meta, None


def _cu_drop(uid):
    for p in _cu_paths(uid):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def _cu_sweep():
    """Buang sisa unggahan yang ditinggalkan (tab ditutup di tengah jalan)."""
    d = _files_dir()
    now = time.time()
    for n in os.listdir(d):
        if n.startswith('.cu-'):
            try:
                if now - os.path.getmtime(os.path.join(d, n)) > CHUNK_TTL_S:
                    os.remove(os.path.join(d, n))
            except OSError:
                pass


def _cu_gate():
    if not current_user.has_permission('configure_onu'):
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    return None


@bp.route('/api/acs/files/chunked', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def files_chunk_start():
    deny = _cu_gate()
    if deny:
        return deny
    data = request.get_json(silent=True) or {}
    name = _safe_name(data.get('filename'))
    ftype = data.get('file_type') or FW_TYPE
    desc = str(data.get('description') or '').strip()[:200] or None
    try:
        size = int(data.get('size'))
    except (TypeError, ValueError):
        size = 0
    if not name or ftype not in FILE_TYPES:
        return jsonify({'success': False, 'message': 'filename dan file_type (firmware/konfigurasi) wajib'}), 400
    if size <= 0 or size > MAX_FILE_MB * 1024 * 1024:
        return jsonify({'success': False, 'message': f'ukuran berkas harus 1 byte sampai {MAX_FILE_MB} MB'}), 400
    if AcsFile.query.count() >= MAX_FILES:
        return jsonify({'success': False, 'message': f'maksimal {MAX_FILES} berkas; hapus yang tidak dipakai'}), 400
    os.makedirs(_files_dir(), exist_ok=True)
    _cu_sweep()
    uid = secrets.token_hex(12)
    meta_p, part_p = _cu_paths(uid)
    with open(part_p, 'wb'):
        pass
    with open(meta_p, 'w', encoding='utf-8') as fh:
        json.dump({'user': current_user.username, 'name': name, 'type': ftype, 'desc': desc, 'size': size}, fh)
    return jsonify({'success': True, 'upload_id': uid, 'chunk_bytes': CHUNK_BYTES}), 201


@bp.route('/api/acs/files/chunked/<uid>', methods=['PUT'])
@login_required
@permission_required(_MANAGE)
def files_chunk_put(uid):
    """Tambah satu potongan di akhir berkas. `offset` harus sama dengan jumlah byte yang sudah diterima (berurutan)."""
    deny = _cu_gate()
    if deny:
        return deny
    meta, err = _cu_load(uid)
    if err:
        return err
    _, part_p = _cu_paths(uid)
    got = os.path.getsize(part_p) if os.path.exists(part_p) else 0
    try:
        offset = int(request.args.get('offset', ''))
    except ValueError:
        offset = -1
    if offset != got:
        return jsonify({'success': False, 'message': 'offset tidak sesuai', 'received': got}), 409
    body = request.get_data(cache=False)
    if not body or len(body) > CHUNK_BYTES:
        return jsonify({'success': False, 'message': f'potongan harus 1 sampai {CHUNK_BYTES} byte'}), 400
    if got + len(body) > meta['size']:
        return jsonify({'success': False, 'message': 'melebihi ukuran yang dinyatakan'}), 400
    with open(part_p, 'ab') as out:
        out.write(body)
    return jsonify({'success': True, 'received': got + len(body)})


@bp.route('/api/acs/files/chunked/<uid>/finish', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def files_chunk_finish(uid):
    deny = _cu_gate()
    if deny:
        return deny
    meta, err = _cu_load(uid)
    if err:
        return err
    _, part_p = _cu_paths(uid)
    size = os.path.getsize(part_p) if os.path.exists(part_p) else 0
    if size != meta['size']:
        return jsonify({'success': False, 'message': f'berkas belum lengkap ({size}/{meta["size"]} byte)', 'received': size}), 409
    h = hashlib.sha256()
    with open(part_p, 'rb') as fh:
        for blk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(blk)
    try:
        f = AcsFile(filename=meta['name'], file_type=meta['type'], description=meta['desc'], size=size, sha256=h.hexdigest(),
                    token=secrets.token_urlsafe(24), created_at=_now(), created_by=current_user.username)
        db.session.add(f)
        db.session.flush()
        os.replace(part_p, os.path.join(_files_dir(), f'{f.id}.bin'))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    _cu_drop(uid)
    log_action('acs_file_upload', 'acs', target=meta['name'], detail=f'{size} byte sha256={f.sha256[:12]} (bertahap)')
    return jsonify({'success': True, 'file': _file_dict(f, True)}), 201


@bp.route('/api/acs/files/chunked/<uid>', methods=['DELETE'])
@login_required
@permission_required(_MANAGE)
def files_chunk_abort(uid):
    deny = _cu_gate()
    if deny:
        return deny
    meta, err = _cu_load(uid)
    if err:
        return err
    _cu_drop(uid)
    return jsonify({'success': True})


@bp.route('/api/acs/files/<int:file_id>', methods=['DELETE'])
@login_required
@permission_required(_MANAGE)
def files_delete(file_id):
    if not current_user.has_permission('configure_onu'):
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    f = db.session.get(AcsFile, file_id)
    if f is None:
        return jsonify({'success': False, 'message': 'berkas tidak ditemukan'}), 404
    name = f.filename
    db.session.delete(f)
    db.session.commit()
    try:
        os.remove(os.path.join(_files_dir(), f'{file_id}.bin'))
    except FileNotFoundError:
        pass
    log_action('acs_file_delete', 'acs', target=name)
    return jsonify({'success': True})


@bp.route('/acs-files/<int:file_id>/<token>/<name>', methods=['GET'])
def files_download(file_id, token, name):
    """Unduhan oleh MODEM (tanpa login): hanya sah dengan token acak per berkas. Salah token/nama → 404 yang sama."""
    f = db.session.get(AcsFile, file_id)
    if f is None or not hmac.compare_digest(f.token, token) or name != f.filename:
        return jsonify({'success': False, 'message': 'tidak ditemukan'}), 404
    path = os.path.join(_files_dir(), f'{file_id}.bin')
    if not os.path.isfile(path):
        return jsonify({'success': False, 'message': 'tidak ditemukan'}), 404
    rng = request.headers.get('Range', '')
    if not rng or rng.startswith('bytes=0-'):   # hitung unduhan sekali, bukan tiap potongan
        try:
            AcsFile.query.filter_by(id=file_id).update({'downloads': AcsFile.downloads + 1, 'last_download_at': _now()})
            db.session.commit()
        except Exception:
            db.session.rollback()
    resp = send_file(path, mimetype='application/octet-stream', as_attachment=True, download_name=f.filename,
                     conditional=True, max_age=0)
    resp.headers['Cache-Control'] = 'no-store'
    return resp
