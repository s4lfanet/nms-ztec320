"""Native ACS — data perangkat & pemetaan ONU ↔ ACS (Phase 7).

Membaca tabel `acs_*` (ditulis layanan `acs/`), mengelola pemetaan, dan (Phase 8)
meneruskan perintah ONU ke antrean tugas layanan ACS lewat `acs_client`.
"""
from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import func, or_

import hashlib
import re
import json
from datetime import datetime, timedelta, timezone
import time

import os

import acs_client
import acs_config
import acs_state
import onu_config
import acs_mapping
from helpers import log_action, permission_required, utc_iso
from models import (SystemConfig, AcsConfigChange, AcsDeviceCr, AcsDeviceLabel, AcsDevice, AcsDeviceEvent, AcsDeviceTag, AcsDeviceMap, AcsDeviceState, AcsMapHistory,
                    AcsParameter, AcsTask, ApiToken, ONU, db)

bp = Blueprint('acs', __name__)
_VIEW = 'view_onus'
_MANAGE = 'genieacs_manage'
FILTERS = ('all', 'mapped', 'unmapped', 'stale', 'manual', 'online', 'offline', 'silent')
# Perangkat dianggap online bila Inform terakhirnya lebih baru dari jendela ini (satu aturan
# untuk penanda di daftar, penyaring, dan halaman detail).
ONLINE_WINDOW_S = 7200


def _user():
    return getattr(current_user, 'username', None)


def _device_dict(d, m=None, onu=None):
    return {
        'id': d.id,
        'device_key': d.device_key,
        'manufacturer': d.manufacturer,
        'oui': d.oui,
        'product_class': d.product_class,
        'serial_number': d.serial_number,
        'mac_address': d.mac_address,
        'model_name': d.model_name,
        'software_version': d.software_version,
        'hardware_version': d.hardware_version,
        'data_model': d.data_model,
        'last_ip': d.last_ip,
        'inform_count': d.inform_count,
        'first_seen_at': utc_iso(d.first_seen_at),
        'last_inform_at': utc_iso(d.last_inform_at),
        'last_boot_at': utc_iso(d.last_boot_at),
        'profile': ({'key': d.profile_key, 'version': d.profile_version, 'status': d.profile_status}
                    if d.profile_key else None),
        'map': _map_dict(m, onu) if m else None,
    }


def _map_dict(m, onu=None):
    return {
        'onu_id': m.onu_id,
        'onu_name': onu.name if onu else None,
        'onu_serial': onu.serial_number if onu else None,
        'confidence': m.confidence,
        'reason': m.reason,
        'pinned': bool(m.pinned),
        'stale': bool(m.stale),
        'linked_at': utc_iso(m.linked_at),
        'linked_by': m.linked_by,
        'checked_at': utc_iso(m.checked_at),
    }


_SUMMARY_DOMAINS = {
    'optical.rx_power': ('rx_dbm', True), 'optical.tx_power': ('tx_dbm', True),
    'optical.temperature': ('temp_c', True), 'device.uptime': ('uptime_s', True),
    'wifi.clients_24': ('clients_24', True), 'wifi.clients_5': ('clients_5', True),
    'lan.hosts': ('lan_hosts', True),
    'wan.ip': ('wan_ip', False), 'wan.status': ('wan_status', False),
    'wifi.ssid_24': ('ssid_24', False), 'wifi.ssid_5': ('ssid_5', False),
    'wan.pppoe_username': ('pppoe_user', False),
}


def _num(v):
    try:
        return float(str(v).strip().split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def _is_online(d, now=None):
    if not d.last_inform_at:
        return False
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - d.last_inform_at).total_seconds() <= ONLINE_WINDOW_S


def device_tags(ids):
    """{device_id: [tag, ...]} untuk daftar id (satu query)."""
    out = {i: [] for i in ids}
    if ids:
        for did, tag in (db.session.query(AcsDeviceTag.device_id, AcsDeviceTag.tag)
                         .filter(AcsDeviceTag.device_id.in_(ids)).order_by(AcsDeviceTag.tag)):
            out[did].append(tag)
    return out


def _summaries(ids):
    """{device_id: ringkasan} dari nilai ternormalisasi (hanya yang valid). Satu query untuk semua."""
    out = {i: {} for i in ids}
    if not ids:
        return out
    rows = AcsDeviceState.query.filter(AcsDeviceState.device_id.in_(ids),
                                       AcsDeviceState.valid.is_(True),
                                       AcsDeviceState.domain.in_(list(_SUMMARY_DOMAINS))).all()
    for r in rows:
        key, numeric = _SUMMARY_DOMAINS[r.domain]
        out[r.device_id][key] = _num(r.value) if numeric else r.value
    return out


@bp.route('/api/acs/devices', methods=['GET'])
@login_required
@permission_required(_VIEW)
def list_devices():
    flt = request.args.get('filter', 'all')
    if flt not in FILTERS:
        return jsonify({'success': False, 'message': f'filter harus salah satu: {", ".join(FILTERS)}'}), 400
    try:
        page = max(1, int(request.args.get('page', 1)))
        per_page = min(200, max(1, int(request.args.get('per_page', 50))))
    except ValueError:
        return jsonify({'success': False, 'message': 'page/per_page harus angka'}), 400
    q = db.session.query(AcsDevice, AcsDeviceMap, ONU) \
        .outerjoin(AcsDeviceMap, AcsDeviceMap.device_id == AcsDevice.id) \
        .outerjoin(ONU, ONU.id == AcsDeviceMap.onu_id)
    if flt == 'mapped':
        q = q.filter(AcsDeviceMap.id.isnot(None))
    elif flt == 'unmapped':
        q = q.filter(AcsDeviceMap.id.is_(None))
    elif flt == 'stale':
        q = q.filter(AcsDeviceMap.stale.is_(True))
    elif flt == 'manual':
        q = q.filter(AcsDeviceMap.pinned.is_(True))
    elif flt == 'silent':
        # Modem diam: belum pernah Inform atau Inform terakhir lebih lama dari `days` hari (beda dari
        # `stale` = pemetaan ONU kedaluwarsa).
        try:
            days = min(365, max(1, int(request.args.get('days', 7))))
        except ValueError:
            return jsonify({'success': False, 'message': 'days harus angka'}), 400
        cut = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
        q = q.filter(or_(AcsDevice.last_inform_at.is_(None), AcsDevice.last_inform_at < cut))
    elif flt in ('online', 'offline'):
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=ONLINE_WINDOW_S)
        q = q.filter(AcsDevice.last_inform_at >= cutoff) if flt == 'online' else \
            q.filter(or_(AcsDevice.last_inform_at.is_(None), AcsDevice.last_inform_at < cutoff))
    tag = (request.args.get('tag') or '').strip().lower()
    if tag:
        q = q.filter(AcsDevice.id.in_(db.session.query(AcsDeviceTag.device_id).filter(AcsDeviceTag.tag == tag)))
    term = (request.args.get('q') or '').strip()
    if term:
        like = f'%{term}%'
        # MAC: cocokkan tanpa pemisah, jadi "aabb.ccdd", "AA-BB-CC" dan "aa:bb:cc" sama saja.
        mac_cond = []
        if re.fullmatch(r'[0-9A-Fa-f:.\- ]+', term):
            hexterm = re.sub(r'[^0-9a-f]', '', term.lower())
            if len(hexterm) >= 4:
                mac_cond.append(func.replace(func.lower(AcsDevice.mac_address), ':', '').like(f'%{hexterm}%'))
        q = q.filter(or_(*mac_cond, AcsDevice.serial_number.ilike(like), AcsDevice.device_key.ilike(like),
                         AcsDevice.manufacturer.ilike(like), AcsDevice.model_name.ilike(like),
                         AcsDevice.last_ip.ilike(like), ONU.name.ilike(like),
                         AcsDevice.id.in_(db.session.query(AcsDeviceLabel.device_id).filter(AcsDeviceLabel.label.ilike(like)))))
    total = q.count()
    order = {'model': (AcsDevice.model_name.asc(), AcsDevice.serial_number.asc()),
             'serial': (AcsDevice.serial_number.asc(),),
             'vendor': (AcsDevice.manufacturer.asc(), AcsDevice.model_name.asc())}.get(
        request.args.get('sort', ''), (AcsDevice.last_inform_at.desc(),))
    rows = q.order_by(*order).offset((page - 1) * per_page).limit(per_page).all()
    items = [_device_dict(d, m, o) for d, m, o in rows]
    sums = _summaries([d.id for d, _, _ in rows])
    labels = dict(db.session.query(AcsDeviceLabel.device_id, AcsDeviceLabel.label).filter(
        AcsDeviceLabel.device_id.in_([d.id for d, _, _ in rows])))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    tags = device_tags([d.id for d, _, _ in rows])
    for (d, _, _), it in zip(rows, items):
        it['tags'] = tags.get(d.id, [])
        it['online'] = _is_online(d, now)
        it['summary'] = sums.get(d.id, {})
        it['label'] = labels.get(d.id)
    # Klasifikasi & kandidat hanya untuk perangkat tanpa tautan di halaman ini.
    unmapped = [d for d, m, _ in rows if m is None]
    if unmapped:
        idx = acs_mapping.OnuIndex()
        params = acs_mapping._params_by_device([d.id for d in unmapped])
        names = dict(db.session.query(ONU.id, ONU.name))
        by_id = {it['id']: it for it in items}
        for d in unmapped:
            cls, _, cands = acs_mapping.evaluate(acs_mapping.device_evidence(d, params.get(d.id, [])), idx)
            by_id[d.id]['classification'] = cls
            by_id[d.id]['candidates'] = [dict(c, onu_name=names.get(c['onu_id'])) for c in cands[:5]]
    return jsonify({'success': True, 'total': total, 'page': page, 'per_page': per_page, 'devices': items})


ACTIONS = ('refresh', 'reboot', 'factory_reset')
FACTORY_CONFIRM = 'FACTORY RESET'
TASK_LIMIT = 20
PARAM_LIMIT = 2000


def _task_dict(t):
    # Payload tidak dikirim (bisa terenkripsi/berisi rahasia); cukup jenis & hasil.
    result = None
    if t.result:
        try:
            result = json.loads(t.result)
        except ValueError:
            result = None
    # Hasil GPV versi lama layanan ACS memuat daftar nilai (bisa berisi password WiFi);
    # nilai parameter hanya dibaca dari acs_parameters yang menyamarkan rahasia.
    if isinstance(result, dict) and 'params' in result:
        result = {k: v for k, v in result.items() if k != 'params'}
        result.setdefault('count', len(json.loads(t.result).get('params') or []))
    elif not isinstance(result, dict):
        result = None
    return {
        'id': t.id, 'rpc': t.rpc, 'status': t.status, 'attempts': t.attempts, 'max_attempts': t.max_attempts,
        'created_at': utc_iso(t.created_at), 'claimed_at': utc_iso(t.claimed_at), 'finished_at': utc_iso(t.finished_at),
        'fault_code': t.fault_code, 'fault_string': t.fault_string, 'created_by': t.created_by, 'result': result,
    }


PINS_KEY = 'acs_pinned_params'
MAX_PINS = 20
_PIN_RE = re.compile(r'^[A-Za-z0-9_.{}\-]{3,256}$')


def pinned_paths():
    """Daftar path parameter yang disematkan (global), urut sesuai pengaturan."""
    row = SystemConfig.query.filter_by(key=PINS_KEY).first()
    try:
        v = json.loads(row.value) if row and row.value else []
    except ValueError:
        return []
    return [x for x in v if isinstance(x, str)][:MAX_PINS]


def _pinned_values(device_id):
    """Nilai terakhir parameter yang disematkan untuk satu modem; rahasia tidak pernah dikirim nilainya."""
    paths = pinned_paths()
    if not paths:
        return []
    have = {p.path: p for p in AcsParameter.query.filter(AcsParameter.device_id == device_id, AcsParameter.path.in_(paths))}
    out = []
    for path in paths:
        p = have.get(path)
        out.append({'path': path, 'value': None if p is None or p.secret else p.value,
                    'secret': bool(p and p.secret), 'known': p is not None,
                    'updated_at': utc_iso(p.updated_at) if p else None})
    return out


@bp.route('/api/acs/pins', methods=['GET'])
@login_required
@permission_required(_VIEW)
def pins_get():
    return jsonify({'success': True, 'pins': pinned_paths(), 'max': MAX_PINS})


@bp.route('/api/acs/pins', methods=['PUT'])
@login_required
@permission_required(_MANAGE)
def pins_put():
    """Ganti daftar parameter yang disematkan (tampil di ringkasan semua modem). Tidak mengubah modem."""
    raw = (request.get_json(silent=True) or {}).get('pins')
    if not isinstance(raw, list):
        return jsonify({'success': False, 'message': 'pins harus berupa daftar path'}), 400
    pins = []
    for x in raw:
        v = str(x or '').strip()
        if not v:
            continue
        if not _PIN_RE.match(v) or v.endswith('.') or acs_config.is_secret(v):
            return jsonify({'success': False, 'message': f'path "{v[:60]}" tidak valid atau rahasia (hanya parameter lengkap non-rahasia)'}), 400
        if v not in pins:
            pins.append(v)
    if len(pins) > MAX_PINS:
        return jsonify({'success': False, 'message': f'maksimal {MAX_PINS} parameter'}), 400
    row = SystemConfig.query.filter_by(key=PINS_KEY).first()
    if row is None:
        row = SystemConfig(key=PINS_KEY, value='')
        db.session.add(row)
    row.value = json.dumps(pins)
    db.session.commit()
    log_action('acs_pins', 'acs', detail=f'{len(pins)} parameter')
    return jsonify({'success': True, 'pins': pins})


# ── Akses NBI untuk aplikasi eksternal (mis. Salfanet Radius) ────────────────
NBI_TOKEN_NAME = 'nbi-radius'
NBI_USERNAME = 'radius'
NBI_ABILITIES = 'acs:read,acs:write'


def _nbi_token():
    return (ApiToken.query.filter_by(name=NBI_TOKEN_NAME, revoked=False).order_by(ApiToken.id.desc()).first())


def _nbi_payload(tok):
    owner = tok.user if tok else current_user
    missing = [p for p in (_VIEW, _MANAGE, 'configure_onu')
               if not (owner.is_super_admin or owner.has_permission(p))]
    return {'success': True, 'enabled': bool(tok and tok.is_valid()), 'username': NBI_USERNAME, 'path': '/api/v1/acs/nbi',
            'prefix': tok.prefix if tok else '', 'owner': owner.username if tok else '',
            'last_used_at': utc_iso(tok.last_used_at) if tok else None, 'last_used_ip': tok.last_used_ip if tok else '',
            'missing_perms': missing}


@bp.route('/api/acs/nbi-access', methods=['GET'])
@login_required
@permission_required(_MANAGE)
def nbi_access_get():
    return jsonify(_nbi_payload(_nbi_token()))


@bp.route('/api/acs/nbi-access', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def nbi_access_set():
    """Aktifkan/nonaktifkan/buat ulang akses NBI. Kata sandi (token) hanya dikembalikan sekali, saat dibuat."""
    enabled = bool((request.get_json(silent=True) or {}).get('enabled'))
    for old in ApiToken.query.filter_by(name=NBI_TOKEN_NAME, revoked=False).all():
        old.revoked = True
    password = None
    tok = None
    if enabled:
        password = ApiToken.generate_token()
        tok = ApiToken(name=NBI_TOKEN_NAME, token_hash=ApiToken.hash_token(password), prefix=password[:12],
                       user_id=current_user.id, abilities=NBI_ABILITIES)
        db.session.add(tok)
    db.session.commit()
    log_action('acs_nbi_access', 'acs', detail='aktif/dibuat ulang' if enabled else 'dinonaktifkan')
    out = _nbi_payload(tok)
    if password:
        out['password'] = password
    return jsonify(out)


# ── ACS di server terpisah (mode remote) ─────────────────────────────────────
def _remote_payload():
    import acs_remote
    url, tok = acs_remote.load()
    env = bool(os.environ.get('ACS_INTERNAL_TOKEN', '').strip())
    import acs_sync
    return {'success': True, 'url': url, 'token_set': bool(tok), 'env_override': env,
            'active': bool(url and tok) and not env, 'sync': acs_sync.status()}


@bp.route('/api/acs/remote', methods=['GET'])
@login_required
@permission_required(_MANAGE)
def remote_get():
    return jsonify(_remote_payload())


@bp.route('/api/acs/remote', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def remote_set():
    """Simpan URL + token ACS terpisah. Token kosong = pertahankan yang lama; `clear` = hapus (kembali ke ACS lokal)."""
    import acs_remote
    d = request.get_json(silent=True) or {}
    try:
        if d.get('clear'):
            acs_remote.clear()
        else:
            token = (d.get('token') or '').strip()
            if token and len(token) < 24:
                return jsonify({'success': False, 'error': 'token minimal 24 karakter'}), 400
            acs_remote.save(url=d.get('url', ''), token=token if token else None)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    log_action('acs_remote', 'acs', detail='dihapus' if d.get('clear') else 'diatur')
    if not d.get('clear') and acs_remote.active():
        import acs_sync
        acs_sync.run_cycle()  # salin pertama langsung setelah disimpan
    return jsonify(_remote_payload())


@bp.route('/api/acs/remote/migrate', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def remote_migrate():
    """Salin data ACS lokal NMS ke ACS terpisah (idempoten; data lokal tidak diubah)."""
    import acs_migrate
    res = acs_migrate.run()
    log_action('acs_remote_migrate', 'acs', detail='ok' if res.get('ok') else 'gagal')
    res['success'] = bool(res.get('ok'))
    return jsonify(res)


@bp.route('/api/acs/remote/test', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def remote_test():
    """Uji koneksi. Memakai URL/token dari body; token kosong = token tersimpan."""
    import acs_remote
    d = request.get_json(silent=True) or {}
    saved_url, saved_tok = acs_remote.load()
    try:
        url = acs_remote.normalize_url(d.get('url') or saved_url)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    token = (d.get('token') or '').strip() or saved_tok
    if not token:
        return jsonify({'success': False, 'error': 'token belum diisi'}), 400
    try:
        info = acs_client.probe(url, token)
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        return jsonify({'success': False, 'error': str(e)}), 200
    return jsonify({'success': True, 'info': info})


@bp.route('/api/acs/silent', methods=['GET'])
@login_required
@permission_required(_VIEW)
def silent_report():
    """Laporan modem diam: jumlah modem per lama tidak Inform (satu query) + yang belum pernah Inform."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    edges = (1, 3, 7, 30)
    cols = [func.sum(db.case((AcsDevice.last_inform_at < now - timedelta(days=d), 1), else_=0)) for d in edges]
    never, total, *rest = db.session.query(
        func.sum(db.case((AcsDevice.last_inform_at.is_(None), 1), else_=0)), func.count(AcsDevice.id), *cols).one()
    never = int(never or 0)
    buckets = [{'days': d, 'count': int(c or 0) + never} for d, c in zip(edges, rest)]
    return jsonify({'success': True, 'total': int(total or 0), 'never': never, 'buckets': buckets})


def _device_extras(d):
    """Parameter, peristiwa, tugas, dan nilai ternormalisasi satu perangkat (dipakai panel ONU & halaman perangkat)."""
    params = AcsParameter.query.filter_by(device_id=d.id).order_by(AcsParameter.path).limit(PARAM_LIMIT).all()
    ev = AcsDeviceEvent.query.filter_by(device_id=d.id).order_by(AcsDeviceEvent.id.desc()).limit(20).all()
    tasks = AcsTask.query.filter_by(device_key=d.device_key).order_by(AcsTask.id.desc()).limit(TASK_LIMIT).all()
    return {
        'params': [{'path': p.path, 'value': '***' if p.secret else p.value, 'type': p.xsd_type,
                    'secret': bool(p.secret), 'updated_at': utc_iso(p.updated_at)} for p in params],
        'params_truncated': len(params) >= PARAM_LIMIT,
        'events': [{'code': e.code, 'command_key': e.command_key, 'detail': e.detail, 'at': utc_iso(e.at)} for e in ev],
        'tasks': [_task_dict(t) for t in tasks],
        'state': acs_state.device_state(d.id),
    }


@bp.route('/api/acs/devices/<int:device_id>', methods=['GET'])
@login_required
@permission_required(_VIEW)
def device_detail(device_id):
    """Halaman perangkat Native ACS yang berdiri sendiri — tidak butuh ONU tertaut."""
    d = db.session.get(AcsDevice, device_id)
    if d is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    m = AcsDeviceMap.query.filter_by(device_id=d.id).first()
    onu = db.session.get(ONU, m.onu_id) if m else None
    if m is not None and onu is None:   # tautan menunjuk ONU yang sudah dihapus → perlakukan sebagai belum tertaut
        m = None
    dev = _device_dict(d, m, onu)
    dev['online'] = _is_online(d)
    dev['summary'] = _summaries([d.id]).get(d.id, {})
    lb = AcsDeviceLabel.query.filter_by(device_id=d.id).first()
    dev['label'] = lb.label if lb else None
    dev['tags'] = device_tags([d.id])[d.id]
    out = {'success': True, 'service_configured': acs_client.configured(), 'device': dev, 'candidates': []}
    out.update(_device_extras(d))
    out['pinned'] = _pinned_values(d.id)
    if m is None:
        idx = acs_mapping.OnuIndex()
        params = acs_mapping._params_by_device([d.id])
        cls, _, cands = acs_mapping.evaluate(acs_mapping.device_evidence(d, params.get(d.id, [])), idx)
        names = dict(db.session.query(ONU.id, ONU.name))
        out['classification'] = cls
        out['onu_candidates'] = [dict(c, onu_name=names.get(c['onu_id'])) for c in cands[:5]]
    else:
        out['olt'] = {'onu_rx_power': onu.onu_rx_power if onu.status == 'online' else None,
                      'status': onu.status, 'last_seen': utc_iso(onu.last_seen)}
    return jsonify(out)


@bp.route('/api/onu/<int:onu_id>/acs', methods=['GET'])
@login_required
@permission_required(_VIEW)
def onu_acs(onu_id):
    onu = db.session.get(ONU, onu_id)
    if onu is None:
        return jsonify({'success': False, 'message': 'ONU tidak ditemukan'}), 404
    # Panel hanya relevan bila Native ACS pernah menerima perangkat.
    enabled = db.session.query(AcsDevice.id).first() is not None
    out = {'success': True, 'enabled': enabled, 'service_configured': acs_client.configured(),
           'device': None, 'candidates': [], 'params': [], 'events': [], 'tasks': []}
    if not enabled:
        return jsonify(out)
    m = AcsDeviceMap.query.filter_by(onu_id=onu_id).first()
    if not m:
        out['candidates'] = acs_mapping.candidates_for_onu(onu_id)
        return jsonify(out)
    d = db.session.get(AcsDevice, m.device_id)
    out['device'] = _device_dict(d, m, onu)
    out.update(_device_extras(d))
    out['config'] = _config_view(onu_id, d)
    # Pembanding dari OLT — sumber berbeda, ditampilkan terpisah (tidak menimpa nilai ACS).
    out['olt'] = {'onu_rx_power': onu.onu_rx_power if onu.status == 'online' else None,
                  'status': onu.status, 'last_seen': utc_iso(onu.last_seen)}
    return jsonify(out)


def _mapped_device(onu_id):
    m = AcsDeviceMap.query.filter_by(onu_id=onu_id).first()
    if m is None:
        return None, None, ('ONU belum tertaut ke perangkat Native ACS', 404)
    if m.stale:
        return None, None, ('tautan ACS basi (bukti tidak lagi cocok) — tinjau tautan sebelum mengirim perintah', 409)
    return m, db.session.get(AcsDevice, m.device_id), None



def _refresh_roots(d, root):
    """Akar GPV untuk "Ambil parameter": dari profil vendor (lebih kecil dari seluruh pohon,
    yang di modem nyata bisa ribuan parameter); profil tak dikenal/tanpa refresh → akar."""
    prof = acs_client.profile(d.profile_key) if d.profile_key else None
    roots = [r for r in (prof or {}).get('refresh') or [] if isinstance(r, str) and r.startswith(root)]
    return roots[:16] or [root]

def _kick(d, user):
    """Connection Request setelah tugas dibuat (best-effort). Gagal/mati → tugas tetap antre
    sampai Inform berikutnya. Return (delivery, info)."""
    cr = AcsDeviceCr.query.filter_by(device_id=d.id).first()
    creds = [{'username': cr.username, 'password': cr.password}] if cr and cr.username else None
    try:
        r = acs_client.connection_request(d.id, by=user, credentials=creds)
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        return 'next_inform', {'status': 'unavailable', 'detail': str(e)}
    info = {'status': r.get('status'), 'detail': r.get('detail')}
    return ('connection_request' if r.get('status') == 'sent' else 'next_inform'), info


def _dispatch_action(d, action, user, scope, target):
    """Buat tugas ACS (refresh/reboot/factory_reset) lalu Connection Request. `scope` membuat kunci idempoten."""
    if action == 'refresh':
        root = {'tr098': 'InternetGatewayDevice.', 'tr181': 'Device.'}.get(d.data_model or '')
        if not root:
            return jsonify({'success': False, 'message': 'data model perangkat belum diketahui'}), 409
        try:
            names = _refresh_roots(d, root)
        except acs_client.AcsUnavailable as e:
            return jsonify({'success': False, 'message': str(e)}), 503
        req = {'rpc': 'GetParameterValues', 'names': names}
    elif action == 'reboot':
        req = {'rpc': 'Reboot', 'command_key': f'nms-{int(time.time())}'}
    else:
        req = {'rpc': 'FactoryReset'}
    # Klik ganda dalam menit yang sama tidak membuat tugas kedua.
    idem = f'{scope}-{action}-{int(time.time() // 60)}'
    try:
        task = acs_client.create_task(d.device_key, req, created_by=user, idempotency_key=idem)
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    log_action(f'acs_{action}', 'acs', target=target,
               detail=f'{d.device_key} tugas #{task.get("id")}')
    delivery, cr = _kick(d, user)
    return jsonify({'success': True, 'task': task, 'delivery': delivery, 'connection_request': cr})


@bp.route('/api/onu/<int:onu_id>/acs/action', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def onu_acs_action(onu_id):
    data = request.get_json(silent=True) or {}
    action = data.get('action')
    if action not in ACTIONS:
        return jsonify({'success': False, 'message': f'aksi harus salah satu: {", ".join(ACTIONS)}'}), 400
    if action == 'factory_reset' and data.get('confirm') != FACTORY_CONFIRM:
        return jsonify({'success': False, 'message': f'factory reset butuh konfirmasi "{FACTORY_CONFIRM}"'}), 400
    _, d, err = _mapped_device(onu_id)
    if err:
        return jsonify({'success': False, 'message': err[0]}), err[1]
    user = _user() or 'nms'
    if action != 'refresh':
        onu_config.resolve_pending(onu_id)
        lk = onu_config.current_lock(onu_id)
        db.session.commit()
        if lk:
            return onu_config.locked_response(lk)
    return _dispatch_action(d, action, user, f'onu{onu_id}', f'ONU {onu_id} ({onu_name(onu_id)})')


@bp.route('/api/onu/<int:onu_id>/acs/tasks/<int:task_id>/cancel', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def onu_acs_cancel(onu_id, task_id):
    _, d, err = _mapped_device(onu_id)
    if err:
        return jsonify({'success': False, 'message': err[0]}), err[1]
    t = db.session.get(AcsTask, task_id)
    if t is None or t.device_key != d.device_key:
        return jsonify({'success': False, 'message': 'tugas tidak ditemukan untuk ONU ini'}), 404
    try:
        task = acs_client.cancel_task(task_id, by=_user())
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        code = 409 if e.status == 409 else 400
        return jsonify({'success': False, 'message': str(e)}), code
    log_action('acs_task_cancel', 'acs', target=f'ONU {onu_id}', detail=f'tugas #{task_id}')
    return jsonify({'success': True, 'task': task})


@bp.route('/api/acs/devices/<int:device_id>/action', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def device_action(device_id):
    data = request.get_json(silent=True) or {}
    action = data.get('action')
    if action not in ACTIONS:
        return jsonify({'success': False, 'message': f'aksi harus salah satu: {", ".join(ACTIONS)}'}), 400
    if action == 'factory_reset' and data.get('confirm') != FACTORY_CONFIRM:
        return jsonify({'success': False, 'message': f'factory reset butuh konfirmasi "{FACTORY_CONFIRM}"'}), 400
    d = db.session.get(AcsDevice, device_id)
    if d is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    m = AcsDeviceMap.query.filter_by(device_id=d.id).first()
    if m is not None:
        if m.stale:
            return jsonify({'success': False, 'message': 'tautan ACS basi (bukti tidak lagi cocok) — tinjau tautan sebelum mengirim perintah'}), 409
        if action != 'refresh':  # kunci konfigurasi ONU berlaku juga dari halaman perangkat
            onu_config.resolve_pending(m.onu_id)
            lk = onu_config.current_lock(m.onu_id)
            db.session.commit()
            if lk:
                return onu_config.locked_response(lk)
    return _dispatch_action(d, action, _user() or 'nms', f'dev{d.id}', f'ACS {d.device_key}')


@bp.route('/api/acs/devices/<int:device_id>/tasks/<int:task_id>/cancel', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def device_cancel_task(device_id, task_id):
    d = db.session.get(AcsDevice, device_id)
    t = db.session.get(AcsTask, task_id)
    if d is None or t is None or t.device_key != d.device_key:
        return jsonify({'success': False, 'message': 'tugas tidak ditemukan untuk perangkat ini'}), 404
    try:
        task = acs_client.cancel_task(task_id, by=_user())
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), (409 if e.status == 409 else 400)
    log_action('acs_task_cancel', 'acs', target=f'ACS {d.device_key}', detail=f'tugas #{task_id}')
    return jsonify({'success': True, 'task': task})


CONFIG_CONFIRM = 'UBAH KONFIGURASI'
DELETE_CONFIRM = 'HAPUS OBJEK'


@bp.route('/api/acs/devices/<int:device_id>/config', methods=['GET'])
@login_required
@permission_required(_VIEW)
def device_config(device_id):
    """Bagian konfigurasi (WiFi, WAN/VLAN/PPPoE, admin web, LAN, manajemen) + host LAN, dari data modem."""
    d = db.session.get(AcsDevice, device_id)
    if d is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    ps = {p.path: p for p in AcsParameter.query.filter_by(device_id=d.id)}
    return jsonify({'success': True, 'sections': acs_config.build(d.id, d.data_model, ps),
                    'hosts': acs_config.hosts(d.id, d.data_model, ps),
                    'can_edit': current_user.has_permission('configure_onu')})


@bp.route('/api/acs/devices/<int:device_id>/config', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def device_config_apply(device_id):
    """Ubah parameter (`set`), tambah (`add`) atau hapus (`delete`) objek lewat antrean tugas ACS.
    Hanya parameter yang dilaporkan modem dan ada di daftar bagian `acs_config` yang diterima."""
    if not current_user.has_permission('configure_onu'):
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    d = db.session.get(AcsDevice, device_id)
    if d is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    data = request.get_json(silent=True) or {}
    if data.get('confirm') != CONFIG_CONFIRM:
        return jsonify({'success': False, 'message': f'butuh konfirmasi "{CONFIG_CONFIRM}"'}), 400
    sets, adds, dels = data.get('set') or [], data.get('add') or [], data.get('delete') or []
    if not isinstance(sets, list) or not isinstance(adds, list) or not isinstance(dels, list):
        return jsonify({'success': False, 'message': 'set/add/delete harus berupa daftar'}), 400
    if not (sets or adds or dels):
        return jsonify({'success': False, 'message': 'tidak ada perubahan'}), 400
    if len(sets) + len(adds) + len(dels) > 40:
        return jsonify({'success': False, 'message': 'maksimal 40 perubahan sekali kirim'}), 400
    if dels and data.get('confirm_delete') != DELETE_CONFIRM:
        return jsonify({'success': False, 'message': f'hapus objek butuh konfirmasi "{DELETE_CONFIRM}"'}), 400
    m = AcsDeviceMap.query.filter_by(device_id=d.id).first()
    if m is not None:
        if m.stale:
            return jsonify({'success': False, 'message': 'tautan ACS basi — tinjau tautan sebelum mengubah konfigurasi'}), 409
        onu_config.resolve_pending(m.onu_id)
        lk = onu_config.current_lock(m.onu_id)
        db.session.commit()
        if lk:
            return onu_config.locked_response(lk)
    ps = {p.path: p for p in AcsParameter.query.filter_by(device_id=d.id)}
    edit = acs_config.editable_map(acs_config.build(d.id, d.data_model, ps))
    params, names = [], []
    for it in sets:
        name = it.get('name') if isinstance(it, dict) else None
        f = edit.get(name)
        if f is None:
            return jsonify({'success': False, 'message': f'parameter tidak boleh diubah: {name}'}), 400
        val, msg = acs_config.validate_value(f, it.get('value'))
        if msg:
            return jsonify({'success': False, 'message': msg}), 400
        for n in [name] + list(f.get('also') or []):
            params.append({'name': n, 'value': val, 'xsd_type': f['xsd']})
            if not f['secret']:
                names.append(n)
    for obj in adds:
        if not isinstance(obj, str) or not acs_config.addable(obj):
            return jsonify({'success': False, 'message': f'objek tidak boleh ditambah: {obj}'}), 400
    for obj in dels:
        if not isinstance(obj, str) or not acs_config.deletable(obj, ps):
            return jsonify({'success': False, 'message': f'objek tidak boleh dihapus: {obj}'}), 400
    user = _user() or 'nms'
    sig = hashlib.sha1(json.dumps([[p['name'], p['value']] for p in params] + adds + dels).encode()).hexdigest()[:12]
    bucket = int(time.time() // 60)
    created = []
    try:
        if params:
            t = acs_client.create_task(d.device_key, {'rpc': 'SetParameterValues', 'params': params,
                                                      'parameter_key': f'nms-cfg-{bucket}'[:32]},
                                       created_by=user, idempotency_key=f'dcfg{d.id}-{sig}-set-{bucket}')
            created.append(t.get('id'))
            if names:
                created.append(acs_client.create_task(
                    d.device_key, {'rpc': 'GetParameterValues', 'names': names},
                    created_by=user, idempotency_key=f'dcfg{d.id}-{sig}-ver-{bucket}').get('id'))
        for i, obj in enumerate(adds):
            created.append(acs_client.create_task(
                d.device_key, {'rpc': 'AddObject', 'object': obj, 'parameter_key': f'nms-add-{bucket}'[:32]},
                created_by=user, idempotency_key=f'dcfg{d.id}-{sig}-add{i}-{bucket}').get('id'))
        for i, obj in enumerate(dels):
            created.append(acs_client.create_task(
                d.device_key, {'rpc': 'DeleteObject', 'object': obj, 'parameter_key': f'nms-del-{bucket}'[:32]},
                created_by=user, idempotency_key=f'dcfg{d.id}-{sig}-del{i}-{bucket}').get('id'))
        if adds or dels:  # baca ulang agar instans baru/terhapus tampil
            root = {'tr098': 'InternetGatewayDevice.', 'tr181': 'Device.'}.get(d.data_model or '')
            if root:
                created.append(acs_client.create_task(
                    d.device_key, {'rpc': 'GetParameterValues', 'names': _refresh_roots(d, root)},
                    created_by=user, idempotency_key=f'dcfg{d.id}-{sig}-refresh-{bucket}').get('id'))
    except acs_client.AcsUnavailable as e:
        return jsonify({'success': False, 'message': str(e)}), 503
    except acs_client.AcsRejected as e:
        return jsonify({'success': False, 'message': str(e)}), 400
    # Log tanpa nilai (bisa berisi rahasia): hanya nama parameter/objek.
    log_action('acs_device_config', 'acs', target=f'ACS {d.device_key}',
               detail=json.dumps({'set': [p['name'] for p in params], 'add': adds, 'delete': dels,
                                  'tasks': created}, ensure_ascii=False))
    delivery, cr = _kick(d, user)
    return jsonify({'success': True, 'tasks': created, 'delivery': delivery, 'connection_request': cr})


def onu_name(onu_id):
    o = db.session.get(ONU, onu_id)
    return o.name if o else '-'


@bp.route('/api/acs/map', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def map_manual():
    data = request.get_json(silent=True) or {}
    try:
        device_id, onu_id = int(data.get('device_id')), int(data.get('onu_id'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'message': 'device_id dan onu_id wajib (angka)'}), 400
    try:
        m = acs_mapping.manual_link(device_id, onu_id, _user(), replace=bool(data.get('replace')))
    except LookupError as e:
        return jsonify({'success': False, 'message': str(e)}), 404
    except acs_mapping.MapConflict as e:
        return jsonify({'success': False, 'message': str(e)}), 409
    d = db.session.get(AcsDevice, device_id)
    log_action('acs_map_link', 'acs', target=f'ONU {onu_id}', detail=f'{d.device_key} (manual)')
    return jsonify({'success': True, 'map': _map_dict(m, db.session.get(ONU, onu_id))})


@bp.route('/api/acs/map/<int:onu_id>', methods=['DELETE'])
@login_required
@permission_required(_MANAGE)
def map_unlink(onu_id):
    if not acs_mapping.unlink(onu_id, _user()):
        return jsonify({'success': False, 'message': 'ONU tidak punya tautan ACS'}), 404
    log_action('acs_map_unlink', 'acs', target=f'ONU {onu_id}')
    return jsonify({'success': True})


@bp.route('/api/acs/reconcile', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def reconcile_now():
    stats = acs_mapping.reconcile_all(by_user=_user())
    log_action('acs_map_reconcile', 'acs', detail=str(stats))
    return jsonify({'success': True, 'stats': stats})


@bp.route('/api/acs/map-history', methods=['GET'])
@login_required
@permission_required(_VIEW)
def map_history():
    q = AcsMapHistory.query
    if request.args.get('onu_id', '').isdigit():
        q = q.filter_by(onu_id=int(request.args['onu_id']))
    if request.args.get('device_key'):
        q = q.filter_by(device_key=request.args['device_key'])
    rows = q.order_by(AcsMapHistory.id.desc()).limit(200).all()
    return jsonify({'success': True, 'history': [{
        'onu_id': h.onu_id, 'device_key': h.device_key, 'action': h.action, 'confidence': h.confidence,
        'by_user': h.by_user, 'note': h.note, 'at': utc_iso(h.at)} for h in rows]})


# ---------------------------------------------------------------- Phase 9: ubah konfigurasi via ACS

PPPOE_CONFIRM = 'UBAH PPPOE'
CHANGE_LIMIT = 10


def _config_view(onu_id, d):
    onu_config.resolve_pending(onu_id)
    lk = onu_config.current_lock(onu_id)
    db.session.commit()
    w = onu_config.wlans(d.id, d.data_model)
    pp = onu_config.pppoe(d.id, d.data_model)
    changes = (AcsConfigChange.query.filter_by(onu_id=onu_id).order_by(AcsConfigChange.id.desc())
               .limit(CHANGE_LIMIT).all())
    return {
        'wlans': [{'key': x['key'], 'ssid': x['ssid'], 'band': x['band'],
                   'can_set_password': bool(x['passphrase_path'])} for x in w],
        'pppoe': {'username': pp['username']} if pp else None,
        'owners': onu_config.owners(onu_id),
        'lock': onu_config.lock_dict(lk),
        'changes': [onu_config.change_dict(c) for c in changes],
    }


@bp.route('/api/onu/<int:onu_id>/acs/config', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def onu_acs_config(onu_id):
    """Ubah WiFi / PPPoE lewat Native ACS: SPV lalu GPV baca-ulang (diverifikasi saat dibaca)."""
    if not current_user.has_permission('configure_onu'):
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    data = request.get_json(silent=True) or {}
    domain = data.get('domain')
    if domain not in ('wifi', 'wan'):
        return jsonify({'success': False, 'message': 'domain harus wifi atau wan'}), 400
    _, d, err = _mapped_device(onu_id)
    if err:
        return jsonify({'success': False, 'message': err[0]}), err[1]
    ssid_type = 'string'
    params, expected, previous, secrets_n = [], {}, {}, 0
    if domain == 'wifi':
        ssid, pw = data.get('ssid'), data.get('password')
        ssid = ssid if isinstance(ssid, str) and ssid != '' else None
        pw = pw if isinstance(pw, str) and pw != '' else None
        msg = onu_config.validate_wifi(ssid, pw)
        if msg:
            return jsonify({'success': False, 'message': msg}), 400
        w = next((x for x in onu_config.wlans(d.id, d.data_model) if x['key'] == data.get('key')), None)
        if w is None:
            return jsonify({'success': False, 'message': 'WLAN tidak dikenal — jalankan "Ambil parameter" dulu'}), 409
        if ssid is not None and ssid != w['ssid']:
            params.append({'name': w['key'], 'value': ssid, 'xsd_type': ssid_type})
            expected[w['key']], previous[w['key']] = ssid, w['ssid']
        if pw is not None:
            if not w['passphrase_path']:
                return jsonify({'success': False, 'message': 'path password WLAN ini belum dilaporkan modem'}), 409
            params.append({'name': w['passphrase_path'], 'value': pw, 'xsd_type': 'string'})
            secrets_n += 1
    else:
        if data.get('confirm') != PPPOE_CONFIRM:
            return jsonify({'success': False, 'message': f'ubah PPPoE butuh konfirmasi "{PPPOE_CONFIRM}"'}), 400
        user_v, pw = data.get('username'), data.get('password')
        user_v = user_v if isinstance(user_v, str) and user_v != '' else None
        pw = pw if isinstance(pw, str) and pw != '' else None
        msg = onu_config.validate_pppoe(user_v, pw)
        if msg:
            return jsonify({'success': False, 'message': msg}), 400
        pp = onu_config.pppoe(d.id, d.data_model)
        if pp is None:
            return jsonify({'success': False, 'message': 'koneksi PPPoE belum dilaporkan modem — jalankan "Ambil parameter" dulu'}), 409
        if user_v is not None and user_v != pp['username']:
            params.append({'name': pp['username_path'], 'value': user_v, 'xsd_type': 'string'})
            expected[pp['username_path']], previous[pp['username_path']] = user_v, pp['username']
        if pw is not None:
            params.append({'name': pp['password_path'], 'value': pw, 'xsd_type': 'string'})
            secrets_n += 1
    if not params:
        return jsonify({'success': False, 'message': 'tidak ada perubahan'}), 400
    conflict = onu_config.owner_conflict(onu_id, domain, 'acs', bool(data.get('override_owner')))
    if conflict:
        return conflict
    # Kunci dulu (acquire juga merapikan perubahan lama), baru catat perubahan baru.
    try:
        lk = onu_config.acquire(onu_id, 'acs', f'ubah {domain}',
                                onu_config.acs_lock_ttl(acs_state.inform_interval(d.id)))
    except onu_config.Locked as e:
        db.session.rollback()
        return onu_config.locked_response(e.lock)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    ch = AcsConfigChange(onu_id=onu_id, device_id=d.id, domain=domain, expected=json.dumps(expected),
                         previous=json.dumps(previous), secrets=secrets_n, status='pending',
                         created_by=_user(), created_at=now)
    db.session.add(ch)
    db.session.flush()
    lk.ref = ch.id
    # Commit SEBELUM memanggil layanan ACS: dengan SQLite, transaksi tulis yang terbuka akan
    # menahan penulisan tugas oleh layanan ACS (saling tunggu sampai timeout).
    db.session.commit()
    user = _user() or 'nms'
    try:
        spv = acs_client.create_task(d.device_key, {'rpc': 'SetParameterValues', 'params': params,
                                                    'parameter_key': f'nms-cfg-{ch.id}'},
                                     created_by=user, idempotency_key=f'cfg{ch.id}-spv')
        ch.spv_task_id = spv.get('id')
        db.session.commit()
        if expected:
            ver = acs_client.create_task(d.device_key, {'rpc': 'GetParameterValues', 'names': list(expected)},
                                         created_by=user, idempotency_key=f'cfg{ch.id}-verify')
            ch.verify_task_id = ver.get('id')
            db.session.commit()
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        db.session.rollback()
        code = 503 if isinstance(e, acs_client.AcsUnavailable) else 400
        if ch.spv_task_id is None:
            # Belum ada yang terkirim: batalkan catatan & lepas kunci.
            onu_config.release(onu_id, 'acs', ref=ch.id)
            db.session.delete(ch)
        else:
            # SPV sudah antre tapi tugas baca-ulang gagal dibuat → hasil 'unknown' setelah SPV selesai.
            ch.detail = 'tugas baca-ulang gagal dibuat'
        db.session.commit()
        return jsonify({'success': False, 'message': str(e)}), code
    # Detail log tanpa nilai rahasia.
    log_action(f'acs_config_{domain}', 'acs', target=f'ONU {onu_id} ({onu_name(onu_id)})',
               detail=json.dumps({'changes': list(expected) + [f'{secrets_n} nilai rahasia'] * bool(secrets_n),
                                  'task': ch.spv_task_id}, ensure_ascii=False))
    delivery, cr = _kick(d, user)
    return jsonify({'success': True, 'change': onu_config.change_dict(ch), 'delivery': delivery,
                    'connection_request': cr})
