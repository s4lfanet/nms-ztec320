"""API eksternal Native ACS (setara NBI GenieACS): `/api/v1/acs/*`, autentikasi Bearer ApiToken.

Kemampuan token: `acs:read` (baca perangkat/parameter/tugas/tag) dan `acs:write` (tugas: refresh, reboot,
set parameter yang diizinkan; ubah tag). Pemilik token juga harus punya izin `view_onus` (baca) /
`genieacs_manage` + `configure_onu` (tulis), jadi mencabut izin user ikut memutus integrasi. Tidak ada
factory reset, tambah/hapus objek, atau nilai rahasia lewat API ini. Nilai parameter rahasia tidak pernah
disimpan ACS sehingga tidak pernah dikembalikan. Bentuk respons: {success, data, error, meta}."""
import hashlib
import json
import re
import time
from datetime import datetime, timezone

from flask import Blueprint, g, request
from sqlalchemy import func, or_

import acs_client
import acs_config
import onu_config
import routes_acs as ra
from helpers import log_action, utc_iso
from models import (AcsDevice, AcsDeviceLabel, AcsDeviceMap, AcsDeviceTag, AcsParameter, AcsTask, db)
from routes_api_v1 import _err, _ok, api_auth

bp = Blueprint('api_acs', __name__, url_prefix='/api/v1/acs')

MAX_SET = 20
TASK_NAMES = ('refresh', 'reboot', 'setParameterValues')


def _need(*perms):
    """Pemilik token harus punya semua izin ini (None bila lolos)."""
    u = g.api_user
    for p in perms:
        if not (u.is_super_admin or u.has_permission(p)):
            return _err(f'pemilik token tidak punya izin {p}', 403)
    return None


def _device(ref):
    """Perangkat dari id numerik, device_key, atau serial number (urutan itu)."""
    ref = (ref or '').strip()
    if ref.isdigit():
        d = db.session.get(AcsDevice, int(ref))
        if d:
            return d
    return (AcsDevice.query.filter_by(device_key=ref).first()
            or AcsDevice.query.filter_by(serial_number=ref).first())


def _dev_json(d, now, label=None, tags=None):
    return {
        'id': d.id, 'device_key': d.device_key, 'manufacturer': d.manufacturer, 'oui': d.oui,
        'product_class': d.product_class, 'serial_number': d.serial_number, 'mac_address': d.mac_address,
        'model_name': d.model_name, 'software_version': d.software_version, 'hardware_version': d.hardware_version,
        'data_model': d.data_model, 'ip': d.last_ip, 'online': ra._is_online(d, now),
        'last_inform_at': utc_iso(d.last_inform_at), 'first_seen_at': utc_iso(d.first_seen_at),
        'last_boot_at': utc_iso(d.last_boot_at), 'label': label, 'tags': tags or [],
    }


def _task_json(t):
    return ra._task_dict(t) | {'device_key': t.device_key}


def _wrap(resp):
    """Ubah respons Flask milik `routes_acs` menjadi bentuk v1."""
    code = 200
    if isinstance(resp, tuple):
        resp, code = resp[0], resp[1]
    body = resp.get_json() or {}
    if code >= 400 or not body.get('success'):
        return _err(body.get('message') or 'gagal', code if code >= 400 else 400)
    return _ok({k: body[k] for k in ('task', 'delivery', 'connection_request') if k in body})


@bp.route('/devices', methods=['GET'])
@api_auth('acs:read')
def devices():
    deny = _need('view_onus')
    if deny:
        return deny
    try:
        page = max(1, int(request.args.get('page', 1)))
        per_page = min(200, max(1, int(request.args.get('per_page', 50))))
    except ValueError:
        return _err('page/per_page harus angka')
    q = AcsDevice.query
    for arg, col in (('serial', AcsDevice.serial_number), ('model', AcsDevice.model_name),
                     ('manufacturer', AcsDevice.manufacturer), ('device_key', AcsDevice.device_key)):
        v = (request.args.get(arg) or '').strip()
        if v:
            q = q.filter(col == v)
    mac = re.sub(r'[^0-9a-f]', '', (request.args.get('mac') or '').lower())
    if mac:
        q = q.filter(func.replace(func.lower(AcsDevice.mac_address), ':', '') == mac)
    tag = (request.args.get('tag') or '').strip().lower()
    if tag:
        q = q.filter(AcsDevice.id.in_(db.session.query(AcsDeviceTag.device_id).filter(AcsDeviceTag.tag == tag)))
    term = (request.args.get('q') or '').strip()
    if term:
        like = f'%{term}%'
        q = q.filter(or_(AcsDevice.serial_number.ilike(like), AcsDevice.device_key.ilike(like),
                         AcsDevice.model_name.ilike(like), AcsDevice.last_ip.ilike(like)))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    online = request.args.get('online')
    if online in ('true', 'false'):
        from datetime import timedelta
        cut = now - timedelta(seconds=ra.ONLINE_WINDOW_S)
        q = q.filter(AcsDevice.last_inform_at >= cut) if online == 'true' else \
            q.filter(or_(AcsDevice.last_inform_at.is_(None), AcsDevice.last_inform_at < cut))
    total = q.count()
    rows = q.order_by(AcsDevice.last_inform_at.desc()).offset((page - 1) * per_page).limit(per_page).all()
    ids = [d.id for d in rows]
    labels = dict(db.session.query(AcsDeviceLabel.device_id, AcsDeviceLabel.label).filter(AcsDeviceLabel.device_id.in_(ids))) if ids else {}
    tags = ra.device_tags(ids)
    return _ok([_dev_json(d, now, labels.get(d.id), tags.get(d.id)) for d in rows],
               {'total': total, 'page': page, 'per_page': per_page})


@bp.route('/devices/<ref>', methods=['GET'])
@api_auth('acs:read')
def device(ref):
    deny = _need('view_onus')
    if deny:
        return deny
    d = _device(ref)
    if d is None:
        return _err('perangkat tidak ditemukan', 404)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    lb = AcsDeviceLabel.query.filter_by(device_id=d.id).first()
    out = _dev_json(d, now, lb.label if lb else None, ra.device_tags([d.id])[d.id])
    m = AcsDeviceMap.query.filter_by(device_id=d.id).first()
    out['onu_id'] = m.onu_id if m and not m.stale else None
    prefixes = [p.strip() for p in (request.args.get('params') or '').split(',') if p.strip()]
    if prefixes:
        pq = AcsParameter.query.filter_by(device_id=d.id).filter(
            or_(*[AcsParameter.path.like(p.replace('%', '').replace('_', '\\_') + '%', escape='\\') for p in prefixes[:10]]))
        rows = pq.order_by(AcsParameter.path).limit(ra.PARAM_LIMIT).all()
        out['parameters'] = {p.path: {'value': None if p.secret else p.value, 'type': p.xsd_type,
                                      'writable': p.writable, 'secret': bool(p.secret),
                                      'updated_at': utc_iso(p.updated_at)} for p in rows}
    return _ok(out)


@bp.route('/devices/<ref>/tasks', methods=['GET'])
@api_auth('acs:read')
def device_tasks(ref):
    deny = _need('view_onus')
    if deny:
        return deny
    d = _device(ref)
    if d is None:
        return _err('perangkat tidak ditemukan', 404)
    rows = AcsTask.query.filter_by(device_key=d.device_key).order_by(AcsTask.id.desc()).limit(ra.TASK_LIMIT).all()
    return _ok([_task_json(t) for t in rows])


@bp.route('/tasks', methods=['GET'])
@api_auth('acs:read')
def tasks():
    deny = _need('view_onus')
    if deny:
        return deny
    try:
        limit = min(200, max(1, int(request.args.get('limit', 50))))
    except ValueError:
        return _err('limit harus angka')
    q = AcsTask.query
    st = (request.args.get('status') or '').strip()
    if st:
        q = q.filter(AcsTask.status == st)
    rows = q.order_by(AcsTask.id.desc()).limit(limit).all()
    return _ok([_task_json(t) for t in rows])


@bp.route('/tasks/<int:task_id>', methods=['GET'])
@api_auth('acs:read')
def task(task_id):
    deny = _need('view_onus')
    if deny:
        return deny
    t = db.session.get(AcsTask, task_id)
    return _ok(_task_json(t)) if t else _err('tugas tidak ditemukan', 404)


@bp.route('/tags', methods=['GET'])
@api_auth('acs:read')
def tags():
    deny = _need('view_onus')
    if deny:
        return deny
    rows = (db.session.query(AcsDeviceTag.tag, func.count(AcsDeviceTag.id))
            .group_by(AcsDeviceTag.tag).order_by(AcsDeviceTag.tag).all())
    return _ok([{'tag': t, 'count': c} for t, c in rows])


def _locked(d):
    """Respons galat bila modem tertaut ke ONU yang terkunci/tautan basi (sama dengan UI)."""
    m = AcsDeviceMap.query.filter_by(device_id=d.id).first()
    if m is None:
        return None
    if m.stale:
        return _err('tautan ACS basi — tinjau tautan sebelum mengirim perintah', 409)
    onu_config.resolve_pending(m.onu_id)
    lk = onu_config.current_lock(m.onu_id)
    db.session.commit()
    return _err('ONU sedang dikunci proses konfigurasi lain', 423) if lk else None


@bp.route('/devices/<ref>/tasks', methods=['POST'])
@api_auth('acs:write')
def create_task(ref):
    """Body: {"name": "refresh"|"reboot"} atau {"name": "setParameterValues", "parameterValues": [[path, nilai], ...]}."""
    deny = _need('genieacs_manage')
    if deny:
        return deny
    d = _device(ref)
    if d is None:
        return _err('perangkat tidak ditemukan', 404)
    data = request.get_json(silent=True) or {}
    name = data.get('name')
    if name not in TASK_NAMES:
        return _err(f'name harus salah satu: {", ".join(TASK_NAMES)}')
    who = f'api:{g.api_token.name}'[:100]
    scope = f'api{g.api_token.id}-{d.id}'
    if name == 'refresh':
        return _wrap(ra._dispatch_action(d, 'refresh', who, scope, f'API {d.device_key}'))
    lock = _locked(d)
    if lock:
        return lock
    if name == 'reboot':
        return _wrap(ra._dispatch_action(d, 'reboot', who, scope, f'API {d.device_key}'))
    deny = _need('configure_onu')
    if deny:
        return deny
    items = data.get('parameterValues')
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_SET:
        return _err(f'parameterValues harus daftar 1-{MAX_SET} pasang [path, nilai]')
    ps = {p.path: p for p in AcsParameter.query.filter_by(device_id=d.id)}
    edit = acs_config.editable_map(acs_config.build(d.id, d.data_model, ps))
    params, names = [], []
    for it in items:
        if not (isinstance(it, (list, tuple)) and len(it) >= 2 and isinstance(it[0], str)):
            return _err('tiap item harus berbentuk [path, nilai]')
        f = edit.get(it[0])
        if f is None:
            return _err(f'parameter tidak boleh diubah lewat API: {it[0]}')
        val, msg = acs_config.validate_value(f, it[1])
        if msg:
            return _err(msg)
        for n in [it[0]] + list(f.get('also') or []):
            params.append({'name': n, 'value': val, 'xsd_type': f['xsd']})
            if not f['secret']:
                names.append(n)
    bucket = int(time.time() // 60)
    sig = hashlib.sha1(json.dumps([[p['name'], p['value']] for p in params]).encode()).hexdigest()[:12]
    try:
        t = acs_client.create_task(d.device_key, {'rpc': 'SetParameterValues', 'params': params,
                                                  'parameter_key': f'nms-api-{bucket}'[:32]},
                                   created_by=who, idempotency_key=f'{scope}-set-{sig}-{bucket}')
        if names:
            acs_client.create_task(d.device_key, {'rpc': 'GetParameterValues', 'names': names},
                                   created_by=who, idempotency_key=f'{scope}-ver-{sig}-{bucket}')
    except acs_client.AcsUnavailable as e:
        return _err(str(e), 503)
    except acs_client.AcsRejected as e:
        return _err(str(e), 400)
    log_action('acs_api_set', 'acs', target=d.device_key, detail=f'{who}: {", ".join(i[0] for i in items)[:150]}')
    delivery, cr = ra._kick(d, who)
    return _ok({'task': t, 'delivery': delivery, 'connection_request': cr})


@bp.route('/devices/<ref>/tags', methods=['POST'])
@api_auth('acs:write')
def edit_tags(ref):
    """Body: {"add": [...], "remove": [...]}. Hanya mengubah label tag di NMS, tidak menyentuh modem."""
    deny = _need('genieacs_manage')
    if deny:
        return deny
    d = _device(ref)
    if d is None:
        return _err('perangkat tidak ditemukan', 404)
    import routes_acs_admin as adm
    data = request.get_json(silent=True) or {}
    add, e1 = adm._norm_tags(data.get('add') or [])
    rem, e2 = adm._norm_tags(data.get('remove') or [])
    if e1 or e2:
        return _err(e1 or e2)
    cur = [t.tag for t in AcsDeviceTag.query.filter_by(device_id=d.id)]
    new = [t for t in cur if t not in rem] + [t for t in add if t not in cur and t not in rem]
    if len(new) > adm.MAX_TAGS:
        return _err(f'maksimal {adm.MAX_TAGS} tag per modem')
    who = f'api:{g.api_token.name}'[:100]
    for t in rem:
        AcsDeviceTag.query.filter_by(device_id=d.id, tag=t).delete()
    for t in add:
        if t not in cur and t not in rem:
            db.session.add(AcsDeviceTag(device_id=d.id, tag=t, created_at=adm._now(), created_by=who))
    db.session.commit()
    log_action('acs_api_tags', 'acs', target=d.device_key, detail=f'{who}: +{len(add)} -{len(rem)}')
    return _ok({'tags': sorted(new)})
