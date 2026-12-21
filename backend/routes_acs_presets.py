"""API preset Native ACS (lihat acs_presets.py). Preset baru selalu `dry_run`; `apply` butuh izin configure_onu dan
kata konfirmasi. Preset tidak menulis parameter modem — hanya tag, pengambilan parameter (baca), dan memajukan Provision."""
import re
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

import acs_presets as ap
from helpers import log_action, permission_required, utc_iso
from models import AcsDevice, AcsPreset, db

bp = Blueprint('acs_presets', __name__)
_VIEW = 'view_onus'
_MANAGE = 'genieacs_manage'
APPLY_CONFIRM = 'AKTIFKAN PRESET'
MAX_PRESETS = 30
_LIST_RE = re.compile(r'^[A-Za-z0-9 ._,\-+/]{0,200}$')


def _norm_tags(raw):
    from routes_acs_admin import _norm_tags as f
    return f(raw)


def _d(p):
    return {'id': p.id, 'builtin_key': p.builtin_key, 'description': next((b['desc'] for b in ap.BUILTINS if b['key'] == p.builtin_key), ''), 'name': p.name, 'enabled': bool(p.enabled), 'mode': p.mode, 'events': p.events,
            'require_tag': p.require_tag, 'data_model': p.data_model, 'manufacturers': p.manufacturers,
            'products': p.products, 'skip_products': p.skip_products, 'actions': ap.load_actions(p),
            'matched': p.matched or 0, 'executed': p.executed or 0, 'last_run_at': utc_iso(p.last_run_at),
            'updated_at': utc_iso(p.updated_at), 'updated_by': p.updated_by}


def _validate(data, p):
    """Terapkan field yang ada di `data` ke `p`; → pesan galat atau None."""
    if 'name' in data:
        name = str(data['name'] or '').strip()
        if not name or len(name) > 120:
            return 'nama wajib (maks 120 karakter)'
        p.name = name
    for k in ('events', 'manufacturers', 'products', 'skip_products'):
        if k in data:
            v = str(data[k] or '').strip()
            if not _LIST_RE.match(v):
                return f'{k}: karakter tidak valid'
            setattr(p, k, v)
    if 'events' in data:
        bad = [e for e in ap._split(p.events) if e not in {c.lower() for c in ap.EVENT_CODES}]
        if bad:
            return f'event tidak dikenal: {bad[0]}'
    if 'data_model' in data:
        if data['data_model'] not in ('', 'tr098', 'tr181'):
            return 'data_model harus kosong, tr098, atau tr181'
        p.data_model = data['data_model']
    if 'require_tag' in data:
        v = str(data['require_tag'] or '').strip()
        if v:
            tags, err = _norm_tags([v])
            if err:
                return err
            v = tags[0]
        p.require_tag = v
    if 'actions' in data:
        acts, err = ap.validate_actions(data['actions'], _norm_tags)
        if err:
            return err
        import json
        p.actions = json.dumps(acts)
    return None


def _forbidden():
    return not current_user.has_permission('configure_onu')


@bp.route('/api/acs/presets', methods=['GET'])
@login_required
@permission_required(_VIEW)
def presets_list():
    rows = AcsPreset.query.order_by(AcsPreset.id).all()
    have = {p.builtin_key for p in rows}
    return jsonify({'success': True, 'presets': [_d(p) for p in rows],
                    'builtins_missing': [b['key'] for b in ap.BUILTINS if b['key'] not in have],
                    'events': list(ap.EVENT_CODES), 'actions': list(ap.ACTION_TYPES), 'max': MAX_PRESETS})


@bp.route('/api/acs/presets/seed', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def presets_seed():
    """Pasang preset (dan aturan Provision) bawaan yang belum ada — semuanya nonaktif + dry_run."""
    if _forbidden():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    n = ap.seed_builtins(current_user.username)
    log_action('acs_preset_seed', 'acs', detail=f'{n} preset bawaan')
    return jsonify({'success': True, 'created': n})


@bp.route('/api/acs/presets', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def presets_create():
    if _forbidden():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    if AcsPreset.query.count() >= MAX_PRESETS:
        return jsonify({'success': False, 'message': f'maksimal {MAX_PRESETS} preset'}), 400
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    p = AcsPreset(name='', enabled=False, mode='dry_run', last_event_id=ap.max_event_id(), created_at=now, updated_at=now,
                  updated_by=current_user.username)
    data = request.get_json(silent=True) or {}
    msg = _validate(data, p)
    if msg is None and (not p.name or 'actions' not in data):
        msg = 'nama dan aksi wajib'
    if msg:
        db.session.rollback()
        return jsonify({'success': False, 'message': msg}), 400
    db.session.add(p)
    db.session.commit()
    log_action('acs_preset_create', 'acs', target=p.name)
    return jsonify({'success': True, 'preset': _d(p)})


@bp.route('/api/acs/presets/<int:pid>', methods=['PUT'])
@login_required
@permission_required(_MANAGE)
def presets_update(pid):
    if _forbidden():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    p = db.session.get(AcsPreset, pid)
    if p is None:
        return jsonify({'success': False, 'message': 'preset tidak ditemukan'}), 404
    data = request.get_json(silent=True) or {}
    was_live = bool(p.enabled) and p.mode == 'apply'
    msg = _validate(data, p)
    if msg is None and 'mode' in data and data['mode'] not in ('dry_run', 'apply'):
        msg = 'mode harus dry_run atau apply'
    if msg:
        db.session.rollback()
        return jsonify({'success': False, 'message': msg}), 400
    if 'enabled' in data:
        p.enabled = bool(data['enabled'])
    if 'mode' in data:
        p.mode = data['mode']
    if bool(p.enabled) and p.mode == 'apply' and not was_live:
        if data.get('confirm') != APPLY_CONFIRM:
            db.session.rollback()
            return jsonify({'success': False, 'message': f'menjalankan preset butuh konfirmasi "{APPLY_CONFIRM}"'}), 400
        p.last_event_id = ap.max_event_id()   # hanya event BARU setelah diaktifkan; riwayat tidak diputar ulang
        p.executed = 0
    p.updated_at, p.updated_by = datetime.now(timezone.utc).replace(tzinfo=None), current_user.username
    db.session.commit()
    log_action('acs_preset_update', 'acs', target=p.name, detail=f'enabled={p.enabled} mode={p.mode}')
    return jsonify({'success': True, 'preset': _d(p)})


@bp.route('/api/acs/presets/<int:pid>', methods=['DELETE'])
@login_required
@permission_required(_MANAGE)
def presets_delete(pid):
    if _forbidden():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    p = db.session.get(AcsPreset, pid)
    if p is None:
        return jsonify({'success': False, 'message': 'preset tidak ditemukan'}), 404
    name = p.name
    db.session.delete(p)
    db.session.commit()
    log_action('acs_preset_delete', 'acs', target=name)
    return jsonify({'success': True})


@bp.route('/api/acs/presets/<int:pid>/preview', methods=['POST'])
@login_required
@permission_required(_VIEW)
def presets_preview(pid):
    """Berapa modem yang saat ini memenuhi filter (tanpa memandang event) — untuk memastikan filter tidak terlalu luas."""
    p = db.session.get(AcsPreset, pid)
    if p is None:
        return jsonify({'success': False, 'message': 'preset tidak ditemukan'}), 404
    devs = AcsDevice.query.all()
    tags = ap._tags_of([d.id for d in devs])
    hit = [d for d in devs if ap.device_matches(p, d, tags.get(d.id, set()))]
    return jsonify({'success': True, 'total': len(devs), 'matching': len(hit),
                    'sample': [{'id': d.id, 'serial': d.serial_number, 'model': d.model_name or d.product_class} for d in hit[:10]]})


# ---------- Workflow (pembuatan objek: nokia_pppoe, ACL FiberHome, aturan web ZTE) ----------
WF_CONFIRM = 'JALANKAN WORKFLOW'


def _wf(w):
    import json as _j
    a = _j.loads(w.args or '{}')
    return {'id': w.id, 'device_id': w.device_id, 'kind': w.kind, 'status': w.status, 'note': w.note, 'steps': w.steps,
            'args': {k: v for k, v in a.items() if k != 'has_password'}, 'has_password': bool(w.secret),
            'created_at': utc_iso(w.created_at), 'finished_at': utc_iso(w.finished_at), 'created_by': w.created_by}


@bp.route('/api/acs/devices/<int:did>/workflows', methods=['GET'])
@login_required
@permission_required(_VIEW)
def workflows_list(did):
    from models import AcsWorkflow
    rows = AcsWorkflow.query.filter_by(device_id=did).order_by(AcsWorkflow.id.desc()).limit(10).all()
    return jsonify({'success': True, 'workflows': [_wf(w) for w in rows]})


@bp.route('/api/acs/devices/<int:did>/workflows', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def workflows_create(did):
    import acs_workflows as aw
    if _forbidden():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    d = db.session.get(AcsDevice, did)
    if d is None:
        return jsonify({'success': False, 'message': 'modem tidak ditemukan'}), 404
    data = request.get_json(silent=True) or {}
    if data.get('confirm') != WF_CONFIRM:
        return jsonify({'success': False, 'message': f'butuh konfirmasi "{WF_CONFIRM}"'}), 400
    args, secret, err = aw.validate_args(data.get('kind'), data.get('args'), d)
    if err:
        return jsonify({'success': False, 'message': err}), 400
    w = aw.create(d, data['kind'], args, secret, current_user.username)
    if w is None:
        return jsonify({'success': False, 'message': 'workflow jenis ini sedang berjalan untuk modem ini'}), 409
    log_action('acs_workflow_create', 'acs', target=f'ACS {d.device_key}', detail=f'{w.kind} #{w.id}')   # tanpa argumen/rahasia
    return jsonify({'success': True, 'workflow': _wf(w)})


@bp.route('/api/acs/workflows/<int:wid>/cancel', methods=['POST'])
@login_required
@permission_required(_MANAGE)
def workflows_cancel(wid):
    from models import AcsWorkflow
    if _forbidden():
        return jsonify({'success': False, 'message': 'butuh izin configure_onu'}), 403
    w = db.session.get(AcsWorkflow, wid)
    if w is None:
        return jsonify({'success': False, 'message': 'workflow tidak ditemukan'}), 404
    if w.status == 'running':
        w.status, w.note = 'cancelled', 'dibatalkan operator'
        w.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.commit()
    return jsonify({'success': True, 'workflow': _wf(w)})
