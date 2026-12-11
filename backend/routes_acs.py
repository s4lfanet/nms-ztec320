"""Native ACS — data perangkat & pemetaan ONU ↔ ACS (Phase 7).

Hanya membaca tabel `acs_*` (ditulis layanan `acs/`) dan mengelola pemetaan.
Tidak mengirim perintah ke modem.
"""
from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import or_

import acs_mapping
from helpers import log_action, permission_required, utc_iso
from models import AcsDevice, AcsDeviceMap, AcsMapHistory, ONU, db

bp = Blueprint('acs', __name__)
_VIEW = 'view_onus'
_MANAGE = 'genieacs_manage'
FILTERS = ('all', 'mapped', 'unmapped', 'stale', 'manual')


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
        'model_name': d.model_name,
        'software_version': d.software_version,
        'hardware_version': d.hardware_version,
        'data_model': d.data_model,
        'last_ip': d.last_ip,
        'inform_count': d.inform_count,
        'first_seen_at': utc_iso(d.first_seen_at),
        'last_inform_at': utc_iso(d.last_inform_at),
        'last_boot_at': utc_iso(d.last_boot_at),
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
    term = (request.args.get('q') or '').strip()
    if term:
        like = f'%{term}%'
        q = q.filter(or_(AcsDevice.serial_number.ilike(like), AcsDevice.device_key.ilike(like),
                         AcsDevice.manufacturer.ilike(like), AcsDevice.model_name.ilike(like),
                         AcsDevice.last_ip.ilike(like), ONU.name.ilike(like)))
    total = q.count()
    rows = q.order_by(AcsDevice.last_inform_at.desc()).offset((page - 1) * per_page).limit(per_page).all()
    items = [_device_dict(d, m, o) for d, m, o in rows]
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


@bp.route('/api/onu/<int:onu_id>/acs', methods=['GET'])
@login_required
@permission_required(_VIEW)
def onu_acs(onu_id):
    onu = db.session.get(ONU, onu_id)
    if onu is None:
        return jsonify({'success': False, 'message': 'ONU tidak ditemukan'}), 404
    m = AcsDeviceMap.query.filter_by(onu_id=onu_id).first()
    if m:
        d = db.session.get(AcsDevice, m.device_id)
        return jsonify({'success': True, 'device': _device_dict(d, m, onu), 'candidates': []})
    return jsonify({'success': True, 'device': None, 'candidates': acs_mapping.candidates_for_onu(onu_id)})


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
