"""Menu Native ACS (Phase 11): ringkasan, daftar tugas lintas perangkat, profil, pengaturan,
dan pengaturan. Semua baca dari DB NMS kecuali status layanan & profil (API
internal layanan ACS). Tidak ada data tiruan: bila layanan tidak terjangkau, respons
menyatakannya (`service.reachable=false`)."""
import re
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import func

import acs_client
import acs_remote
import acs_sync
import acs_tags
from helpers import log_action, permission_required, super_admin_required, utc_iso
from models import (AcsConfigChange, AcsDevice, AcsDeviceCr, AcsDeviceLabel, AcsDeviceMap, AcsDeviceTag, AcsFaultAck, AcsTask, ONU,
                    SystemConfig, db)

bp = Blueprint('acs_admin', __name__)
_VIEW = 'view_onus'
_MANAGE = 'genieacs_manage'
TASK_STATUSES = ('queued', 'running', 'completed', 'failed', 'unknown', 'expired', 'cancelled')
MAP_MINUTES = ('acs_map_minutes', 10, 0, 1440)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _needs_migration():
    """Data ACS lama ada di DB NMS tetapi server Native ACS terpisah belum diatur."""
    return not acs_client.configured() and db.session.query(AcsDevice.id).first() is not None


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
        'success': True, 'service': _service(), 'needs_migration': _needs_migration(),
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


@bp.route('/api/acs/settings', methods=['GET'])
@login_required
@permission_required(_VIEW)
def get_settings():
    return jsonify({'success': True, 'service': _service(), 'needs_migration': _needs_migration(),
                    'map_minutes': _cfg_int(*MAP_MINUTES),
                    'internal_url': acs_client.base_url()})


@bp.route('/api/acs/settings', methods=['PUT'])
@login_required
@super_admin_required
def put_settings():
    data = request.get_json(silent=True) or {}
    try:
        v = int(data.get('map_minutes'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': 'map_minutes harus angka'}), 400
    v = max(MAP_MINUTES[2], min(MAP_MINUTES[3], v))
    row = SystemConfig.query.filter_by(key=MAP_MINUTES[0]).first()
    if row is None:
        row = SystemConfig(key=MAP_MINUTES[0])
        db.session.add(row)
    row.value = str(v)
    db.session.commit()
    log_action('acs_settings', 'acs', target='Native ACS', detail=f'{MAP_MINUTES[0]}={v}')
    return jsonify({'success': True, 'map_minutes': _cfg_int(*MAP_MINUTES)})


# ---------- Kredensial Connection Request & label per modem ----------
@bp.route('/api/acs/devices/<int:device_id>/cr', methods=['GET', 'PUT', 'DELETE'])
@login_required
@permission_required(_VIEW)
def device_cr(device_id):
    """Kredensial Connection Request khusus modem ini (dicoba sebelum yang global). Password tidak pernah dikirim balik."""
    if db.session.get(AcsDevice, device_id) is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    row = AcsDeviceCr.query.filter_by(device_id=device_id).first()
    if request.method != 'GET':
        if not (current_user.has_permission(_MANAGE) and current_user.has_permission('configure_onu')):
            return jsonify({'success': False, 'message': 'butuh izin kelola ACS + configure_onu'}), 403
        if request.method == 'DELETE':
            if row:
                db.session.delete(row)
                db.session.commit()
            log_action('acs_cr_delete', 'acs', target=str(device_id))
            return jsonify({'success': True, 'username': '', 'has_password': False})
        d = request.get_json(silent=True) or {}
        user, pw = str(d.get('username') or '').strip(), d.get('password')
        if not user or len(user) > 128 or re.search(r'[\x00-\x1f"\\\\]', user):
            return jsonify({'success': False, 'message': 'username tidak valid'}), 400
        if pw is not None and (len(str(pw)) > 128 or re.search(r'[\x00-\x1f"\\\\]', str(pw))):
            return jsonify({'success': False, 'message': 'password tidak valid'}), 400
        if row is None:
            if not pw:
                return jsonify({'success': False, 'message': 'password wajib diisi'}), 400
            row = AcsDeviceCr(device_id=device_id, username=user)
            db.session.add(row)
        row.username = user
        if pw:
            row.password = str(pw)
        row.updated_at, row.updated_by = datetime.now(timezone.utc).replace(tzinfo=None), getattr(current_user, 'username', None)
        db.session.commit()
        log_action('acs_cr_set', 'acs', target=str(device_id), detail='kredensial Connection Request modem diperbarui')
    return jsonify({'success': True, 'username': row.username if row else '', 'has_password': bool(row and row._password_enc)})


@bp.route('/api/acs/devices/<int:device_id>/label', methods=['PUT'])
@login_required
@permission_required(_MANAGE)
def device_label(device_id):
    """Label modem (dipakai bila tidak tertaut ke ONU; kosong = hapus). Tidak mengubah apa pun di OLT/modem."""
    if db.session.get(AcsDevice, device_id) is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    label = str((request.get_json(silent=True) or {}).get('label') or '').strip()
    if len(label) > 100 or re.search(r'[\x00-\x1f]', label):
        return jsonify({'success': False, 'message': 'label maks 100 karakter tanpa karakter kontrol'}), 400
    row = AcsDeviceLabel.query.filter_by(device_id=device_id).first()
    if not label:
        if row:
            db.session.delete(row)
    else:
        if row is None:
            row = AcsDeviceLabel(device_id=device_id, label=label, updated_at=datetime.now(timezone.utc).replace(tzinfo=None))
            db.session.add(row)
        row.label, row.updated_by = label, getattr(current_user, 'username', None)
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.session.commit()
    log_action('acs_label', 'acs', target=str(device_id), detail=label[:100])
    return jsonify({'success': True, 'label': label or None})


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


def _to_acs(send):
    """Mode remote: kirim perubahan tag ke ACS dulu. Mengembalikan jawaban galat bila gagal."""
    if not acs_remote.active():
        return None
    try:
        with acs_sync._LOCK:
            acs_tags.push_pending()
            send()
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    return None


@bp.route('/api/acs/enrolment', methods=['GET'])
@login_required
@permission_required(_MANAGE)
def enrolment_list():
    """Modem baru yang menunggu persetujuan di Native ACS."""
    if not acs_client.configured():
        return jsonify({'success': True, 'policy': None, 'pending': []})
    try:
        data = acs_client.enrolment()
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    return jsonify({'success': True, 'policy': data.get('policy'), 'pending': data.get('pending') or []})


@bp.route('/api/acs/enrolment/<action>', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def enrolment_action(action):
    if action not in ('approve', 'dismiss'):
        return jsonify({'success': False, 'message': 'aksi tidak dikenal'}), 404
    key = str((request.get_json(silent=True) or {}).get('device_key') or '').strip()
    if not key or len(key) > 200:
        return jsonify({'success': False, 'message': 'device_key wajib diisi'}), 400
    try:
        if action == 'approve':
            acs_client.enrolment_approve(device_key=key, by=current_user.username)
        else:
            acs_client.enrolment_dismiss(key)
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), e.status
    log_action(f'acs_enrolment_{action}', 'acs', target=key)
    return jsonify({'success': True})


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
    d = db.session.get(AcsDevice, device_id)
    if d is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    tags, err = _norm_tags((request.get_json(silent=True) or {}).get('tags'))
    if err:
        return jsonify({'success': False, 'message': err}), 400
    failed = _to_acs(lambda: acs_tags.replace(d.device_key, tags))
    if failed:
        return failed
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
    keys = [k for (k,) in db.session.query(AcsDevice.device_key).filter(AcsDevice.id.in_(valid))]
    failed = _to_acs(lambda: acs_tags.change(keys, add, rem))
    if failed:
        return failed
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
