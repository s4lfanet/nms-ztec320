"""API provisioning otomatis Native ACS (lihat acs_provision.py). Aturan baru selalu mulai `dry_run`;
`apply` butuh konfirmasi eksplisit. Nilai rahasia tidak pernah dikembalikan."""
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import func

import acs_provision as prov
from helpers import log_action, permission_required, utc_iso
from models import AcsDevice, AcsDeviceCr, AcsDeviceLabel, AcsProvRule, AcsProvState, SystemConfig, db

bp = Blueprint('acs_prov', __name__)
_VIEW = 'view_onus'
_MANAGE = 'genieacs_manage'
APPLY_CONFIRM = 'AKTIFKAN PROVISIONING'
_NAME_RE = re.compile(r'^[a-z][a-z0-9_]{0,31}$')
_TEMPLATE_RE = re.compile(r'^\{[a-z_0-9]+\}$')
_PATH_RE = re.compile(r'^(\{root\}|InternetGatewayDevice|Device)\.[A-Za-z0-9_.\-*{}\[\]:]+$')
STATUSES = ('ok', 'pending', 'applied', 'dry_run', 'failed', 'blocked')


def _user():
    return getattr(current_user, 'username', None)


def _can_write():
    return current_user.has_permission('configure_onu')


def _rule_dict(r, counts=None):
    vs = {}
    for k, v in prov.load_vars(r).items():
        sec = bool(v.get('secret'))
        vs[k] = {'secret': sec, 'has_value': bool(v.get('value')), 'value': '' if sec else v.get('value', '')}
    b = next((x for x in prov.BUILTINS if x['key'] == r.builtin_key), None)
    return {'id': r.id, 'builtin_key': r.builtin_key, 'name': r.name, 'description': b['desc'] if b else '',
            'enabled': bool(r.enabled), 'mode': r.mode, 'data_model': r.data_model,
            'manufacturers': r.manufacturers, 'products': r.products, 'skip_products': r.skip_products,
            'vars': vs, 'params': prov.load_params(r), 'updated_at': utc_iso(r.updated_at), 'updated_by': r.updated_by,
            'counts': counts or {}}


def _counts():
    out = {}
    for rid, st, n in db.session.query(AcsProvState.rule_id, AcsProvState.status, func.count()).group_by(
            AcsProvState.rule_id, AcsProvState.status):
        out.setdefault(rid, {})[st] = n
    return out


def _validate(data, r):
    """Terapkan field dari `data` ke aturan `r`; (None) atau pesan galat."""
    if 'name' in data:
        name = str(data['name'] or '').strip()
        if not 1 <= len(name) <= 120:
            return 'nama 1–120 karakter'
        r.name = name
    if 'data_model' in data:
        if data['data_model'] not in ('', 'tr098', 'tr181'):
            return 'data_model harus kosong, tr098, atau tr181'
        r.data_model = data['data_model']
    for f in ('manufacturers', 'products', 'skip_products'):
        if f in data:
            v = str(data[f] or '').strip()
            if len(v) > 200 or re.search(r'[\x00-\x1f]', v):
                return f'{f} tidak valid'
            setattr(r, f, v)
    if 'vars' in data:
        old = prov.load_vars(r)
        new = {}
        if not isinstance(data['vars'], dict) or len(data['vars']) > 20:
            return 'vars harus objek (maks 20)'
        for k, v in data['vars'].items():
            if not _NAME_RE.match(k) or k in prov.SYSTEM_VARS:
                return f'nama variabel tidak valid: {k}'
            v = v if isinstance(v, dict) else {'value': v}
            secret = bool(v.get('secret', (old.get(k) or {}).get('secret', False)))
            val = v.get('value')
            if val is None or (secret and val == ''):          # rahasia kosong = pertahankan nilai lama
                new[k] = old.get(k) or {'value': '', 'secret': secret}
                new[k]['secret'] = secret
            else:
                val = str(val)
                if len(val) > 128 or re.search(r'[\x00-\x1f]', val):
                    return f'nilai {k} tidak valid'
                new[k] = prov.store_var(k, val, secret)
        r.vars = json.dumps(new)
    if 'params' in data:
        ps = data['params']
        if not isinstance(ps, list) or len(ps) > 200:
            return 'params harus daftar (maks 200)'
        clean = []
        for it in ps:
            if not isinstance(it, dict):
                return 'parameter tidak valid'
            path, val = str(it.get('path') or ''), str(it.get('value') if it.get('value') is not None else '')
            if not _PATH_RE.match(path) or len(path) > 256:
                return f'path tidak valid: {path[:60]}'
            if len(val) > 256 or re.search(r'[\x00-\x1f]', val):
                return f'nilai tidak valid untuk {path[-40:]}'
            typ = it.get('type') if it.get('type') in prov.XSD else 'string'
            secret = bool(it.get('secret'))
            if secret and not _TEMPLATE_RE.match(val):
                return 'parameter rahasia harus memakai variabel, mis. {admin_pass}'
            item = {'path': path, 'value': val, 'type': typ, 'secret': secret, 'optional': bool(it.get('optional', True))}
            for f in ('manufacturers', 'products', 'skip_products'):
                if it.get(f):
                    item[f] = str(it[f])[:200]
            clean.append(item)
        r.params = json.dumps(clean)
    return None


def _need_confirm(r, data, was):
    """Mengaktifkan aturan mode apply (atau mengubah ke apply) butuh konfirmasi."""
    becomes_live = bool(r.enabled) and r.mode == 'apply'
    was_live = bool(was.get('enabled')) and was.get('mode') == 'apply'
    return becomes_live and not was_live and data.get('confirm') != APPLY_CONFIRM


@bp.route('/api/acs/provision/rules', methods=['GET'])
@login_required
@permission_required(_VIEW)
def list_rules():
    c = _counts()
    rows = AcsProvRule.query.order_by(AcsProvRule.id).all()
    return jsonify({'success': True, 'rules': [_rule_dict(r, c.get(r.id)) for r in rows],
                    'builtins_missing': [b['key'] for b in prov.BUILTINS
                                         if b['key'] not in {r.builtin_key for r in rows}]})


@bp.route('/api/acs/provision/seed', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def seed():
    if not _can_write():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    n = prov.seed_builtins(_user())
    log_action('acs_prov_seed', 'acs', detail=f'{n} aturan bawaan')
    return jsonify({'success': True, 'created': n})


@bp.route('/api/acs/provision/rules', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def create_rule():
    if not _can_write():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    data = request.get_json(silent=True) or {}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    r = AcsProvRule(name='', enabled=False, mode='dry_run', created_at=now, updated_at=now, updated_by=_user())
    msg = _validate(data, r)
    if msg or not r.name:
        return jsonify({'success': False, 'message': msg or 'nama wajib'}), 400
    db.session.add(r)
    db.session.commit()
    log_action('acs_prov_create', 'acs', target=r.name)
    return jsonify({'success': True, 'rule': _rule_dict(r)})


@bp.route('/api/acs/provision/rules/<int:rule_id>', methods=['PUT'])
@login_required
@permission_required(_MANAGE)
def update_rule(rule_id):
    if not _can_write():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    r = db.session.get(AcsProvRule, rule_id)
    if r is None:
        return jsonify({'success': False, 'message': 'aturan tidak ditemukan'}), 404
    data = request.get_json(silent=True) or {}
    was = {'enabled': r.enabled, 'mode': r.mode}
    msg = _validate(data, r)
    if msg:
        db.session.rollback()
        return jsonify({'success': False, 'message': msg}), 400
    if 'enabled' in data:
        r.enabled = bool(data['enabled'])
    if 'mode' in data:
        if data['mode'] not in ('dry_run', 'apply'):
            db.session.rollback()
            return jsonify({'success': False, 'message': 'mode harus dry_run atau apply'}), 400
        r.mode = data['mode']
    if _need_confirm(r, data, was):
        db.session.rollback()
        return jsonify({'success': False, 'message': f'menjalankan aturan butuh konfirmasi "{APPLY_CONFIRM}"'}), 400
    r.updated_at, r.updated_by = datetime.now(timezone.utc).replace(tzinfo=None), _user()
    if was['mode'] != r.mode or (data.keys() & {'params', 'vars', 'data_model', 'manufacturers', 'products', 'skip_products'}):
        AcsProvState.query.filter_by(rule_id=r.id).update({'attempts': 0})   # definisi berubah → coba ulang dari awal
    db.session.commit()
    log_action('acs_prov_update', 'acs', target=r.name,
               detail=json.dumps({'enabled': r.enabled, 'mode': r.mode, 'fields': sorted(data.keys() - {'confirm'})}))
    return jsonify({'success': True, 'rule': _rule_dict(r, _counts().get(r.id))})


@bp.route('/api/acs/provision/rules/<int:rule_id>', methods=['DELETE'])
@login_required
@permission_required(_MANAGE)
def delete_rule(rule_id):
    if not _can_write():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    r = db.session.get(AcsProvRule, rule_id)
    if r is None:
        return jsonify({'success': False, 'message': 'aturan tidak ditemukan'}), 404
    AcsProvState.query.filter_by(rule_id=r.id).delete()
    name = r.name
    db.session.delete(r)
    db.session.commit()
    log_action('acs_prov_delete', 'acs', target=name)
    return jsonify({'success': True})


@bp.route('/api/acs/provision/rules/<int:rule_id>/preview', methods=['POST'])
@login_required
@permission_required(_VIEW)
def preview_rule(rule_id):
    r = db.session.get(AcsProvRule, rule_id)
    if r is None:
        return jsonify({'success': False, 'message': 'aturan tidak ditemukan'}), 404
    return jsonify({'success': True, 'preview': prov.preview(r)})


@bp.route('/api/acs/provision/state', methods=['GET'])
@login_required
@permission_required(_VIEW)
def state_list():
    q = db.session.query(AcsProvState, AcsDevice).join(AcsDevice, AcsDevice.id == AcsProvState.device_id)
    if request.args.get('rule_id', '').isdigit():
        q = q.filter(AcsProvState.rule_id == int(request.args['rule_id']))
    if request.args.get('status') in STATUSES:
        q = q.filter(AcsProvState.status == request.args['status'])
    rows = q.order_by(AcsProvState.checked_at.desc()).limit(200).all()
    return jsonify({'success': True, 'states': [{
        'device_id': d.id, 'serial': d.serial_number, 'model': d.model_name or d.product_class,
        'rule_id': s.rule_id, 'status': s.status, 'attempts': s.attempts, 'note': s.note,
        'applied_at': utc_iso(s.applied_at), 'checked_at': utc_iso(s.checked_at)} for s, d in rows]})


@bp.route('/api/acs/provision/settings', methods=['GET', 'PUT'])
@login_required
@permission_required(_VIEW)
def settings():
    if request.method == 'PUT':
        if not (current_user.has_permission(_MANAGE) and _can_write()):
            return jsonify({'success': False, 'message': 'butuh izin kelola ACS + configure_onu'}), 403
        url = str((request.get_json(silent=True) or {}).get('acs_url') or '').strip()
        if url:
            u = urlparse(url)
            if u.scheme not in ('http', 'https') or not u.hostname or re.search(r'\s', url) or len(url) > 200:
                return jsonify({'success': False, 'message': 'URL ACS harus http(s)://host[:port]'}), 400
        row = SystemConfig.query.filter_by(key='acs_public_url').first()
        if row is None:
            row = SystemConfig(key='acs_public_url', value=url)
            db.session.add(row)
        row.value = url
        db.session.commit()
        log_action('acs_prov_settings', 'acs', detail='URL ACS publik diperbarui')
    sv = prov.system_vars()
    return jsonify({'success': True, 'acs_url': sv['acs_url'], 'acs_user': sv['acs_user'],
                    'has_acs_pass': bool(sv['acs_pass']), 'cr_user': sv['cr_user'], 'has_cr_pass': bool(sv['cr_pass'])})


@bp.route('/api/acs/devices/<int:device_id>/cr', methods=['GET', 'PUT', 'DELETE'])
@login_required
@permission_required(_VIEW)
def device_cr(device_id):
    """Kredensial Connection Request khusus modem ini (dicoba sebelum yang global). Password tidak pernah dikirim balik."""
    if db.session.get(AcsDevice, device_id) is None:
        return jsonify({'success': False, 'message': 'perangkat tidak ditemukan'}), 404
    row = AcsDeviceCr.query.filter_by(device_id=device_id).first()
    if request.method != 'GET':
        if not (current_user.has_permission(_MANAGE) and _can_write()):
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
        row.updated_at, row.updated_by = datetime.now(timezone.utc).replace(tzinfo=None), _user()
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
        row.label, row.updated_by = label, _user()
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.session.commit()
    log_action('acs_label', 'acs', target=str(device_id), detail=label[:100])
    return jsonify({'success': True, 'label': label or None})
