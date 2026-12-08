"""Auto-extracted from app.py monolith split (blueprint: ftth).
Behavior-preserving move: route bodies are unchanged from the original app.py.
"""
from flask import Blueprint, request, jsonify, g, session, redirect
from flask_login import login_required, current_user
from datetime import datetime, timezone, timedelta
from functools import wraps
import logging, re, threading, os, json, time, hashlib, shutil, hmac

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from models import encrypt_field, decrypt_field
from models import (
    db, User, Role, OLT, ONU, Template, TR069Profile, ONUCustomColumn, Fan,
    OLTSyncStatus, OLTCard, OLTUplink, ONUVlan, ONUType, SpeedProfile,
    WanIpProfile, OLTPort, AVAILABLE_PERMISSIONS, Notification, AlertRule,
    AlertHistory, BotConfig, FTTHOTB, FTTHOTBPort, FTTHODC, FTTHODP, FTTHODPPort,
    FTTHPonPort, FTTHFiberPath, FTTHJC, FTTHJCSplice, SystemConfig, ActionLog,
    MetricHistory, TrafficLog, TrafficLogHourly, OLTConfigBackup,
    FTTHFiberCore, FTTHCoreAssignmentHistory,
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

bp = Blueprint('ftth', __name__)

import ftth_quality  # noqa: E402
import ftth_budget  # noqa: E402
import ftth_photos  # noqa: E402

@bp.route('/api/ftth/quality', methods=['GET'])
@login_required
def ftth_quality_report():
    """Laporan kualitas data FTTH: core ganda/di luar kapasitas, splice hilang,
    node yatim, tanpa koordinat, ODP penuh, ONU vs PON jalur fisik."""
    return jsonify({'success': True, **ftth_quality.build_report()})


@bp.route('/api/ftth/stats', methods=['GET'])
@login_required
def ftth_stats():
    """FTTH Overview stats: aggregate ONU status counts, per-OLT/PON breakdown, infrastructure summary, orphans."""
    olts = OLT.query.all()
    onu_q = ONU.query

    # Aggregate ONU status counts
    onus = onu_q.all()
    status_counts = {'online': 0, 'offline': 0, 'los': 0, 'dyinggasp': 0, 'unregister': 0}
    for o in onus:
        s = (o.status or 'offline').lower()
        if s in status_counts:
            status_counts[s] += 1
        else:
            status_counts['offline'] += 1
    total_onu = len(onus)

    # Per-OLT breakdown
    per_olt = []
    for olt in olts:
        olt_onus = [o for o in onus if o.olt_id == olt.id]
        olt_counts = {'online': 0, 'offline': 0, 'los': 0, 'dyinggasp': 0, 'unregister': 0}
        for o in olt_onus:
            s = (o.status or 'offline').lower()
            if s in olt_counts:
                olt_counts[s] += 1
            else:
                olt_counts['offline'] += 1
        per_olt.append({
            'olt_id': olt.id, 'olt_name': olt.name,
            'total': len(olt_onus), **olt_counts,
            'is_online': olt.is_online,
        })

    # Per-PON port breakdown (from OLTPort table)
    pon_ports_db = OLTPort.query.all()
    pon_olt_map = {p.id: p.olt_id for p in pon_ports_db}
    per_pon = []
    for pp in pon_ports_db:
        parts = (pp.port_name or '').replace('gpon-olt_', '').replace('gpon-onu_', '').split('/')
        if len(parts) >= 3:
            try:
                frame, slot, port = int(parts[0]), int(parts[1]), int(parts[2])
                pon_onus = [o for o in onus if o.olt_id == pp.olt_id and o.frame == frame and o.slot == slot and o.port == port]
                online_cnt = sum(1 for o in pon_onus if (o.status or '').lower() == 'online')
                per_pon.append({
                    'port_id': pp.id, 'port_name': pp.port_name or f'{frame}/{slot}/{port}',
                    'olt_id': pp.olt_id, 'olt_name': next((olt.name for olt in olts if olt.id == pp.olt_id), ''),
                    'total': len(pon_onus), 'online': online_cnt,
                    'offline': len(pon_onus) - online_cnt,
                    'admin_status': pp.admin_status,
                })
            except (ValueError, IndexError):
                continue

    # Infrastructure summary
    otbs = FTTHOTB.query.all()
    otb_ids = [o.id for o in otbs]
    odcs = FTTHODC.query.all()
    odc_ids = [o.id for o in odcs]
    odps = FTTHODP.query.all()
    odp_ids = [o.id for o in odps]
    odp_ports_q = FTTHODPPort.query

    total_otb = len(otbs)
    total_odc = len(odcs)
    total_odp = len(odps)
    all_odp_ports = odp_ports_q.all()
    total_odp_ports = len(all_odp_ports)
    used_odp_ports = sum(1 for p in all_odp_ports if p.status == 'used')

    # Orphan detection
    _assigned_onu_ids = {p.onu_id for p in all_odp_ports if p.onu_id}
    orphan_onus = sum(1 for o in onus if o.id not in _assigned_onu_ids)
    orphan_odps = sum(1 for odp in odps if not (
        odp.jc_id if odp.feed_source == 'jc' else odp.parent_odp_port_id if odp.feed_source == 'odp' else odp.odc_id))
    orphan_odcs = sum(1 for odc in odcs if not (odc.jc_id if odc.feed_source == 'jc' else odc.otb_id))
    _pon_otb_ids = {p.otb_id for p in FTTHPonPort.query.filter(FTTHPonPort.otb_id.isnot(None)).all()}
    orphan_otbs = sum(1 for otb in otbs if not (
        otb.jc_id if otb.feed_source == 'jc' else (otb.olt_id or otb.id in _pon_otb_ids)))
    # Data completeness checks
    onus_without_technician = sum(1 for o in onus if not o.technician_id)
    onus_without_coordinates = sum(1 for o in onus if o.latitude is None or o.longitude is None)
    total_orphans = orphan_onus + orphan_odps + orphan_odcs + orphan_otbs

    return jsonify({
        'success': True,
        'onu_stats': {
            'total': total_onu,
            **status_counts,
        },
        'per_olt': per_olt,
        'per_pon': per_pon,
        'infrastructure': {
            'total_otb': total_otb,
            'total_odc': total_odc,
            'total_odp': total_odp,
            'total_odp_ports': total_odp_ports,
            'used_odp_ports': used_odp_ports,
            'available_odp_ports': total_odp_ports - used_odp_ports,
        },
        'orphans': {
            'total': total_orphans,
            'onus_without_odp': orphan_onus,
            'odps_without_odc': orphan_odps,
            'odcs_without_otb': orphan_odcs,
            'otbs_without_olt': orphan_otbs,
            'onus_without_technician': onus_without_technician,
            'onus_without_coordinates': onus_without_coordinates,
        },
    })


def _cable_fields(o):
    """Incoming-cable length/attenuation dict fragment, shared by every FTTH
    node dict helper (OTB/ODC/ODP/ODP-port/JC each own exactly one incoming
    feed). cable_attenuation_db is computed on read, not stored — the two
    raw fields (length, dB/km) stay the single source of truth."""
    length = o.cable_length_meters
    per_km = o.cable_attenuation_per_km if o.cable_attenuation_per_km is not None else 0.35
    # Not rounded here — this value gets summed across hops in the trace's
    # total_attenuation_db; rounding per-segment first would let rounding
    # error compound across a long chain. Round once, only at the final sum
    # (and let the frontend round for display of a single segment).
    attenuation_db = (length / 1000.0) * per_km if length is not None else None
    return {
        'cable_length_meters': length,
        'cable_attenuation_per_km': per_km,
        'cable_attenuation_db': attenuation_db,
    }


# ─── FTTH tahap 3: keterangan lapangan (kabel masuk, status, tanggal pasang) ───
NODE_STATUSES = ('planned', 'active', 'maintenance', 'retired')
CABLE_TYPES = ('', 'adss', 'figure8', 'duct', 'drop', 'indoor', 'other')
FIELD_INFO_KEYS = ('cable_label', 'cable_type', 'cable_cores', 'cable_route', 'node_status', 'installed_at')


def _field_info_dict(o):
    return {
        'cable_label': o.cable_label or '',
        'cable_type': o.cable_type or '',
        'cable_cores': o.cable_cores,
        'cable_route': o.cable_route or '',
        'node_status': o.node_status or 'active',
        'installed_at': o.installed_at.isoformat() if o.installed_at else None,
    }


def _apply_field_info(o, d):
    """Set kolom keterangan lapangan dari payload; kembalikan pesan error atau None."""
    from datetime import date as _date
    if 'cable_label' in d:
        o.cable_label = (d.get('cable_label') or '').strip()[:100]
    if 'cable_route' in d:
        o.cable_route = (d.get('cable_route') or '').strip()[:2000]
    if 'cable_type' in d:
        ct = (d.get('cable_type') or '').strip().lower()
        if ct not in CABLE_TYPES:
            return f'Jenis kabel tidak dikenal: {ct}'
        o.cable_type = ct
    if 'cable_cores' in d:
        v = d.get('cable_cores')
        if v in (None, ''):
            o.cable_cores = None
        else:
            try:
                v = int(v)
            except (TypeError, ValueError):
                return 'Jumlah core kabel harus angka'
            if not 1 <= v <= 576:
                return 'Jumlah core kabel harus 1–576'
            o.cable_cores = v
    if 'node_status' in d:
        st = (d.get('node_status') or 'active').strip().lower()
        if st not in NODE_STATUSES:
            return f'Status node tidak dikenal: {st}'
        o.node_status = st
    if 'installed_at' in d:
        v = d.get('installed_at')
        if v in (None, ''):
            o.installed_at = None
        else:
            try:
                o.installed_at = _date.fromisoformat(str(v)[:10])
            except ValueError:
                return 'Tanggal pasang harus format YYYY-MM-DD'
    return None


def _otb_to_dict_base(o):
    odc_count = FTTHODC.query.filter_by(otb_id=o.id).count()
    total_cores = o.total_cores or 0
    jc = db.session.get(FTTHJC, o.jc_id) if o.jc_id else None
    return {
        'id': o.id, 'name': o.name, 'type': o.type, 'model': o.model,
        'location': o.location, 'latitude': o.latitude, 'longitude': o.longitude,
        'olt_id': o.olt_id, 'olt_name': o.olt.name if o.olt else '',
        'pon_port': o.pon_port, 'total_cores': total_cores,
        'fibers_per_tube': o.fibers_per_tube or 12,
        'feed_source': o.feed_source or 'pon',
        'jc_id': o.jc_id, 'jc_name': jc.name if jc else '',
        'jc_core_number': o.jc_core_number,
        'description': o.description or '',
        'odc_count': odc_count,
        'used_cores': odc_count,
        'available_cores': max(0, total_cores - odc_count),
        'is_active': odc_count > 0,
        **_cable_fields(o),
    }


def _odc_to_dict_base(o):
    odp_count = FTTHODP.query.filter_by(odc_id=o.id).count()
    total_cores = o.total_cores or 0
    jc = db.session.get(FTTHJC, o.jc_id) if o.jc_id else None
    return {
        'id': o.id, 'name': o.name, 'model': o.model,
        'location': o.location, 'latitude': o.latitude, 'longitude': o.longitude,
        'otb_id': o.otb_id, 'otb_name': o.otb.name if o.otb else '',
        'otb_core_number': o.otb_core_number,
        'feed_source': o.feed_source or 'otb',
        'jc_id': o.jc_id, 'jc_name': jc.name if jc else '',
        'jc_core_number': o.jc_core_number,
        'total_cores': total_cores, 'fibers_per_tube': o.fibers_per_tube or 12,
        'splitter_model': o.splitter_model,
        'splitter_ratio_type': o.splitter_ratio_type or 'even',
        'splitter_tap_loss_db': o.splitter_tap_loss_db,
        'splitter_through_loss_db': o.splitter_through_loss_db,
        'description': o.description or '',
        'odp_count': odp_count,
        'used_cores': odp_count,
        'available_cores': max(0, total_cores - odp_count),
        'is_active': odp_count > 0,
        **_cable_fields(o),
    }


def _odp_to_dict_base(o):
    used_ports_count = FTTHODPPort.query.filter_by(odp_id=o.id, status='used').count()
    total_ports = o.total_ports or 0
    jc = db.session.get(FTTHJC, o.jc_id) if o.jc_id else None
    parent_port = db.session.get(FTTHODPPort, o.parent_odp_port_id) if o.parent_odp_port_id else None
    parent_odp = db.session.get(FTTHODP, parent_port.odp_id) if parent_port else None
    return {
        'id': o.id, 'name': o.name, 'model': o.model,
        'location': o.location, 'latitude': o.latitude, 'longitude': o.longitude,
        'odc_id': o.odc_id, 'odc_name': o.odc.name if o.odc else '',
        'odc_core_number': o.odc_core_number,
        'feed_source': o.feed_source or 'odc',
        'jc_id': o.jc_id, 'jc_name': jc.name if jc else '',
        'jc_core_number': o.jc_core_number,
        'parent_odp_port_id': o.parent_odp_port_id,
        'parent_odp_id': parent_odp.id if parent_odp else None,
        'parent_odp_name': parent_odp.name if parent_odp else '',
        'parent_odp_port_number': parent_port.port_number if parent_port else None,
        'total_ports': total_ports, 'splitter_model': o.splitter_model,
        'splitter_ratio_type': o.splitter_ratio_type or 'even',
        'splitter_tap_loss_db': o.splitter_tap_loss_db,
        'splitter_through_loss_db': o.splitter_through_loss_db,
        'description': o.description or '',
        'used_ports': used_ports_count,
        'available_ports': max(0, total_ports - used_ports_count),
        'is_active': used_ports_count > 0,
        **_cable_fields(o),
    }


def _jc_to_dict_base(j):
    parent_name = ''
    if j.parent_type and j.parent_id:
        if j.parent_type == 'pon':
            p = db.session.get(FTTHPonPort, j.parent_id)
            parent_name = (p.pon_name or f'{p.frame}/{p.slot}/{p.port}') if p else ''
        elif j.parent_type == 'odp_port':
            p = db.session.get(FTTHODPPort, j.parent_id)
            parent_name = f'{p.odp.name} Port {p.port_number}' if p and p.odp else ''
        else:
            parent_model = {'otb': FTTHOTB, 'odc': FTTHODC, 'jc': FTTHJC}.get(j.parent_type)
            if parent_model:
                p = db.session.get(parent_model, j.parent_id)
                parent_name = p.name if p else ''
    splices = FTTHJCSplice.query.filter_by(jc_id=j.id).order_by(FTTHJCSplice.core_out).all()
    return {
        'id': j.id, 'name': j.name, 'closure_type': j.closure_type or 'inline',
        'location': j.location or '', 'latitude': j.latitude, 'longitude': j.longitude,
        'total_cores': j.total_cores or 0, 'fibers_per_tube': j.fibers_per_tube or 12,
        'parent_type': j.parent_type, 'parent_id': j.parent_id, 'parent_name': parent_name,
        'description': j.description or '',
        'splice_count': len(splices),
        'splices': [_jc_splice_to_dict(s) for s in splices],
        **_cable_fields(j),
    }


def _otb_to_dict(o):
    return {**_otb_to_dict_base(o), **_field_info_dict(o)}


def _odc_to_dict(o):
    return {**_odc_to_dict_base(o), **_field_info_dict(o)}


def _odp_to_dict(o):
    return {**_odp_to_dict_base(o), **_field_info_dict(o)}


def _jc_to_dict(j):
    return {**_jc_to_dict_base(j), **_field_info_dict(j)}


def _jc_splice_to_dict(s):
    return {
        'id': s.id, 'jc_id': s.jc_id, 'core_in': s.core_in, 'core_out': s.core_out, 'label': s.label or '',
        'tube_in_label': s.tube_in_label or '', 'tube_out_label': s.tube_out_label or '',
    }


def _jc_creates_cycle(jc_id, start_parent_type, start_parent_id, _max_depth=25):
    """Would setting jc_id's parent to (start_parent_type, start_parent_id)
    create a JC->JC cycle? Walk up the proposed parent chain looking for jc_id."""
    t, i, depth = start_parent_type, start_parent_id, 0
    while t == 'jc' and i and depth < _max_depth:
        if i == jc_id:
            return True
        parent = db.session.get(FTTHJC, i)
        if not parent:
            break
        t, i = parent.parent_type, parent.parent_id
        depth += 1
    return depth >= _max_depth


def _odp_creates_cycle(odp_id, start_parent_odp_id, _max_depth=25):
    """Would setting odp_id's parent feed to a port on start_parent_odp_id
    create an ODP->ODP cycle? Walk up the proposed parent chain (each hop
    resolved via parent_odp_port_id -> that port's own ODP) looking for
    odp_id."""
    current_id, depth = start_parent_odp_id, 0
    while current_id and depth < _max_depth:
        if current_id == odp_id:
            return True
        parent = db.session.get(FTTHODP, current_id)
        if not parent or parent.feed_source != 'odp' or not parent.parent_odp_port_id:
            break
        port = db.session.get(FTTHODPPort, parent.parent_odp_port_id)
        current_id = port.odp_id if port else None
        depth += 1
    return depth >= _max_depth


def _odp_parent_port_conflict(port_id, exclude_odp_id=None):
    """A FTTHODPPort can't simultaneously feed a child ODP and be assigned
    to a customer ONU directly — return a human-readable message if
    port_id is unavailable to become a parent feed, else None."""
    port = db.session.get(FTTHODPPort, port_id)
    if not port:
        return 'Port ODP tujuan tidak ditemukan'
    if port.onu_id or port.status == 'used':
        return 'Port ini sudah dipakai untuk ONU pelanggan, tidak bisa jadi feed ODP lain'
    existing = FTTHODP.query.filter_by(feed_source='odp', parent_odp_port_id=port_id).first()
    if existing and existing.id != exclude_odp_id:
        return f'Port ini sudah dipakai untuk feed ODP "{existing.name}"'
    return None


_CORE_OWNER_TYPES = frozenset({'otb', 'odc', 'jc'})


def _touch_core(owner_type, owner_id, core_number, new_status,
                 assigned_to_type=None, assigned_to_id=None, reason=''):
    """Upsert the FTTHFiberCore row for (owner_type, owner_id, core_number) to
    new_status, lazily creating it if this is the first time this core has
    been referenced (mirrors the _ensure_otb_ports lazy-backfill pattern).
    Logs a FTTHCoreAssignmentHistory row whenever the status actually
    changes. Purely additive/supplementary — the real topology is still
    governed by the *_core_number fields on OTB/ODC/ODP/JCSplice; this is
    a best-effort status+history layer on top, so failures here should
    never block the caller's actual save. Does not commit — caller's
    existing db.session.commit() covers this too.
    """
    if not owner_type or owner_type not in _CORE_OWNER_TYPES or not owner_id or not core_number:
        return
    core = FTTHFiberCore.query.filter_by(owner_type=owner_type, owner_id=owner_id, core_number=core_number).first()
    previous_status = core.status if core else None
    if not core:
        core = FTTHFiberCore(owner_type=owner_type, owner_id=owner_id, core_number=core_number, status=new_status,
                              assigned_to_type=assigned_to_type, assigned_to_id=assigned_to_id)
        db.session.add(core)
        db.session.flush()
    else:
        core.status = new_status
        core.assigned_to_type = assigned_to_type
        core.assigned_to_id = assigned_to_id
    if previous_status != new_status:
        if previous_status in (None, 'available') and new_status == 'used':
            action = 'assigned'
        elif previous_status == 'used' and new_status == 'available':
            action = 'unassigned'
        else:
            action = 'status_change'
        performed_by = getattr(current_user, 'username', '') if current_user and current_user.is_authenticated else ''
        db.session.add(FTTHCoreAssignmentHistory(
            core_id=core.id, action=action, previous_status=previous_status, new_status=new_status,
            assigned_to_type=assigned_to_type, assigned_to_id=assigned_to_id,
            performed_by=performed_by, reason=reason,
        ))


def _release_core(owner_type, owner_id, core_number, reason=''):
    """Convenience wrapper: mark a core available again (detach/delete paths).
    Bila ternyata masih ada node lain yang memakai core ini (data lama yang
    bentrok), core tetap 'used' dan dialihkan ke node tersebut — bukan
    ditandai tersedia padahal masih terpakai."""
    # Node yang sedang melepas = pemegang core saat ini (pada hapus node ia
    # masih ada di DB) — jangan dihitung sebagai "pemakai lain".
    cur = FTTHFiberCore.query.filter_by(owner_type=owner_type, owner_id=owner_id, core_number=core_number).first()
    holder = (cur.assigned_to_type, cur.assigned_to_id) if cur else (None, None)
    try:
        others = [(k, o) for k, o in ftth_quality.users_of(owner_type, owner_id, core_number) if (k, o.id) != holder]
    except Exception:
        others = []
    if others:
        kind, obj = others[0]
        _touch_core(owner_type, owner_id, core_number, cur.status if cur and cur.status == 'damaged' else 'used', kind, obj.id, reason=reason)
        return
    if cur and cur.status == 'damaged':
        # Core rusak tetap rusak walau sudah tidak dipakai — hanya lepas pemakainya.
        cur.assigned_to_type = cur.assigned_to_id = None
        return
    _touch_core(owner_type, owner_id, core_number, 'available', reason=reason)


def _odp_port_to_dict(p):
    onu = ONU.query.get(p.onu_id) if p.onu_id else None
    jc = db.session.get(FTTHJC, p.jc_id) if p.jc_id else None
    fed_odp = FTTHODP.query.filter_by(feed_source='odp', parent_odp_port_id=p.id).first()
    return {
        'id': p.id, 'odp_id': p.odp_id, 'port_number': p.port_number,
        'onu_id': p.onu_id, 'status': p.status,
        'customer_name': p.customer_name, 'customer_phone': p.customer_phone,
        'description': p.description or '',
        'feed_source': p.feed_source or 'direct',
        'jc_id': p.jc_id, 'jc_name': jc.name if jc else '',
        'jc_core_number': p.jc_core_number,
        'onu_name': onu.name if onu else '',
        'onu_serial': onu.serial_number if onu else '',
        'onu_status': onu.status if onu else '',
        'onu_id_str': onu.onu_id_str if onu else '',
        'onu_latitude': onu.latitude if onu else None,
        'onu_longitude': onu.longitude if onu else None,
        'fed_odp_id': fed_odp.id if fed_odp else None,
        'fed_odp_name': fed_odp.name if fed_odp else '',
        **_cable_fields(p),
    }


def _otb_port_to_dict(p):
    odc = FTTHODC.query.filter_by(otb_id=p.otb_id, otb_core_number=p.port_number).first()
    return {
        'id': p.id, 'otb_id': p.otb_id, 'port_number': p.port_number,
        'label': p.label or '', 'description': p.description or '',
        'status': 'used' if odc else 'available',
        'odc_id': odc.id if odc else None,
        'odc_name': odc.name if odc else '',
    }


def _ensure_otb_ports(otb):
    """Create any missing FTTHOTBPort rows up to otb.total_cores (idempotent)."""
    existing = {p.port_number for p in FTTHOTBPort.query.filter_by(otb_id=otb.id).all()}
    for i in range(1, (otb.total_cores or 0) + 1):
        if i not in existing:
            db.session.add(FTTHOTBPort(otb_id=otb.id, port_number=i))


@bp.route('/api/ftth/otb', methods=['GET'])
@login_required
def ftth_otb_list():
    items = FTTHOTB.query.order_by(FTTHOTB.name).all()
    return jsonify({'success': True, 'items': [_otb_to_dict(o) for o in items]})


@bp.route('/api/ftth/otb', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_otb_create():
    d = request.get_json() or {}
    feed_source = d.get('feed_source', 'pon')
    o = FTTHOTB(
        name=d.get('name', ''), type=d.get('type', 'otb'), model=d.get('model', ''),
        location=d.get('location', ''), latitude=d.get('latitude'), longitude=d.get('longitude'),
        olt_id=d.get('olt_id') if feed_source == 'pon' else None,
        pon_port=d.get('pon_port', '') if feed_source == 'pon' else '',
        total_cores=d.get('total_cores', 12), fibers_per_tube=d.get('fibers_per_tube', 12),
        feed_source=feed_source,
        jc_id=d.get('jc_id') if feed_source == 'jc' else None,
        jc_core_number=d.get('jc_core_number') if feed_source == 'jc' else None,
        cable_length_meters=d.get('cable_length_meters'),
        cable_attenuation_per_km=d.get('cable_attenuation_per_km', 0.35),
        description=d.get('description', ''),
    )
    _fi_err = _apply_field_info(o, d)
    if _fi_err:
        return jsonify({'success': False, 'message': _fi_err}), 400
    err = ftth_quality.feed_error('otb', o)
    if err:
        return jsonify({'success': False, 'message': err}), 400
    db.session.add(o)
    db.session.flush()
    _ensure_otb_ports(o)
    if o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _touch_core('jc', o.jc_id, o.jc_core_number, 'used', 'otb', o.id)
    db.session.commit()
    return jsonify({'success': True, 'item': _otb_to_dict(o)})


@bp.route('/api/ftth/otb/<int:otb_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_otb_update(otb_id):
    o = db.session.get(FTTHOTB, otb_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    old_feed_source, old_jc_id, old_jc_core_number = o.feed_source, o.jc_id, o.jc_core_number
    old_feed = ftth_quality.feed_tuple('otb', o)
    d = request.get_json() or {}
    for k in ['name', 'type', 'model', 'location', 'pon_port', 'description']:
        if k in d: setattr(o, k, d[k])
    for k in ['latitude', 'longitude', 'cable_length_meters', 'cable_attenuation_per_km']:
        if k in d: setattr(o, k, d[k])
    for k in ['total_cores', 'fibers_per_tube']:
        if k in d: setattr(o, k, d[k])
    if 'feed_source' in d:
        o.feed_source = d['feed_source']
        if o.feed_source == 'pon':
            o.jc_id = None; o.jc_core_number = None
            if 'olt_id' in d: o.olt_id = d['olt_id']
        elif o.feed_source == 'jc':
            o.olt_id = None
            if 'jc_id' in d: o.jc_id = d['jc_id']
            if 'jc_core_number' in d: o.jc_core_number = d['jc_core_number']
    else:
        if 'olt_id' in d: o.olt_id = d['olt_id']
        if 'jc_id' in d: o.jc_id = d['jc_id']
        if 'jc_core_number' in d: o.jc_core_number = d['jc_core_number']
    _fi_err = _apply_field_info(o, d)
    if _fi_err:
        db.session.rollback()
        return jsonify({'success': False, 'message': _fi_err}), 400
    err = ftth_quality.feed_error('otb', o, old_feed)
    if err:
        db.session.rollback()
        return jsonify({'success': False, 'message': err}), 400
    if 'total_cores' in d:
        _ensure_otb_ports(o)
    if old_feed_source == 'jc' and old_jc_id and old_jc_core_number and \
       (o.feed_source != 'jc' or o.jc_id != old_jc_id or o.jc_core_number != old_jc_core_number):
        _release_core('jc', old_jc_id, old_jc_core_number, reason='OTB feed changed')
    if o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _touch_core('jc', o.jc_id, o.jc_core_number, 'used', 'otb', o.id)
    db.session.commit()
    return jsonify({'success': True, 'item': _otb_to_dict(o)})


@bp.route('/api/ftth/otb/<int:otb_id>/ports', methods=['GET'])
@login_required
def ftth_otb_ports(otb_id):
    o = db.session.get(FTTHOTB, otb_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    # Backfill: OTBs created before per-port naming existed have no port rows yet.
    _ensure_otb_ports(o)
    db.session.commit()
    ports = FTTHOTBPort.query.filter_by(otb_id=otb_id).order_by(FTTHOTBPort.port_number).all()
    return jsonify({'success': True, 'ports': [_otb_port_to_dict(p) for p in ports]})


@bp.route('/api/ftth/otb-port/<int:port_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_otb_port_update(port_id):
    p = db.session.get(FTTHOTBPort, port_id)
    if not p: return jsonify({'success': False, 'message': 'Not found'}), 404
    d = request.get_json() or {}
    for k in ['label', 'description']:
        if k in d: setattr(p, k, d[k])
    db.session.commit()
    return jsonify({'success': True, 'port': _otb_port_to_dict(p)})


@bp.route('/api/ftth/otb/<int:otb_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_otb_delete(otb_id):
    o = db.session.get(FTTHOTB, otb_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    for jc in FTTHJC.query.filter_by(parent_type='otb', parent_id=otb_id).all():
        jc.parent_type = None; jc.parent_id = None
    if o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _release_core('jc', o.jc_id, o.jc_core_number, reason='OTB deleted')
    FTTHFiberCore.query.filter_by(owner_type='otb', owner_id=otb_id).delete()
    ftth_photos.remove_all('otb', o.id)
    db.session.delete(o)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/ftth/odc', methods=['GET'])
@login_required
def ftth_odc_list():
    otb_id = request.args.get('otb_id', type=int)
    q = FTTHODC.query
    if otb_id: q = q.filter_by(otb_id=otb_id)
    items = q.order_by(FTTHODC.name).all()
    return jsonify({'success': True, 'items': [_odc_to_dict(o) for o in items]})


@bp.route('/api/ftth/odc', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odc_create():
    d = request.get_json() or {}
    feed_source = d.get('feed_source', 'otb')
    o = FTTHODC(
        name=d.get('name', ''), model=d.get('model', ''),
        location=d.get('location', ''), latitude=d.get('latitude'), longitude=d.get('longitude'),
        otb_id=d.get('otb_id') if feed_source == 'otb' else None,
        otb_core_number=d.get('otb_core_number', 1),
        feed_source=feed_source,
        jc_id=d.get('jc_id') if feed_source == 'jc' else None,
        jc_core_number=d.get('jc_core_number') if feed_source == 'jc' else None,
        total_cores=d.get('total_cores', 8), fibers_per_tube=d.get('fibers_per_tube', 12),
        splitter_model=d.get('splitter_model', ''),
        splitter_ratio_type=d.get('splitter_ratio_type', 'even'),
        splitter_tap_loss_db=d.get('splitter_tap_loss_db'),
        splitter_through_loss_db=d.get('splitter_through_loss_db'),
        cable_length_meters=d.get('cable_length_meters'),
        cable_attenuation_per_km=d.get('cable_attenuation_per_km', 0.35),
        description=d.get('description', ''),
    )
    _fi_err = _apply_field_info(o, d)
    if _fi_err:
        return jsonify({'success': False, 'message': _fi_err}), 400
    err = ftth_quality.feed_error('odc', o)
    if err:
        return jsonify({'success': False, 'message': err}), 400
    db.session.add(o)
    db.session.commit()
    if o.feed_source == 'otb' and o.otb_id and o.otb_core_number:
        _touch_core('otb', o.otb_id, o.otb_core_number, 'used', 'odc', o.id)
    elif o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _touch_core('jc', o.jc_id, o.jc_core_number, 'used', 'odc', o.id)
    db.session.commit()
    return jsonify({'success': True, 'item': _odc_to_dict(o)})


@bp.route('/api/ftth/odc/<int:odc_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odc_update(odc_id):
    o = db.session.get(FTTHODC, odc_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    old_feed_source, old_otb_id, old_otb_core_number = o.feed_source, o.otb_id, o.otb_core_number
    old_jc_id, old_jc_core_number = o.jc_id, o.jc_core_number
    old_feed = ftth_quality.feed_tuple('odc', o)
    d = request.get_json() or {}
    for k in ['name', 'model', 'location', 'splitter_model', 'splitter_ratio_type', 'description']:
        if k in d: setattr(o, k, d[k])
    for k in ['latitude', 'longitude', 'splitter_tap_loss_db', 'splitter_through_loss_db', 'cable_length_meters', 'cable_attenuation_per_km']:
        if k in d: setattr(o, k, d[k])
    for k in ['otb_core_number', 'total_cores', 'fibers_per_tube']:
        if k in d: setattr(o, k, d[k])
    if 'feed_source' in d:
        o.feed_source = d['feed_source']
        if o.feed_source == 'otb':
            o.jc_id = None; o.jc_core_number = None
            if 'otb_id' in d: o.otb_id = d['otb_id']
        elif o.feed_source == 'jc':
            o.otb_id = None
            if 'jc_id' in d: o.jc_id = d['jc_id']
            if 'jc_core_number' in d: o.jc_core_number = d['jc_core_number']
    else:
        if 'otb_id' in d: o.otb_id = d['otb_id']
        if 'jc_id' in d: o.jc_id = d['jc_id']
        if 'jc_core_number' in d: o.jc_core_number = d['jc_core_number']
    _fi_err = _apply_field_info(o, d)
    if _fi_err:
        db.session.rollback()
        return jsonify({'success': False, 'message': _fi_err}), 400
    err = ftth_quality.feed_error('odc', o, old_feed)
    if err:
        db.session.rollback()
        return jsonify({'success': False, 'message': err}), 400
    # Release whichever old reservation no longer applies, then claim the new one.
    if old_feed_source == 'otb' and old_otb_id and old_otb_core_number and \
       (o.feed_source != 'otb' or o.otb_id != old_otb_id or o.otb_core_number != old_otb_core_number):
        _release_core('otb', old_otb_id, old_otb_core_number, reason='ODC feed changed')
    if old_feed_source == 'jc' and old_jc_id and old_jc_core_number and \
       (o.feed_source != 'jc' or o.jc_id != old_jc_id or o.jc_core_number != old_jc_core_number):
        _release_core('jc', old_jc_id, old_jc_core_number, reason='ODC feed changed')
    if o.feed_source == 'otb' and o.otb_id and o.otb_core_number:
        _touch_core('otb', o.otb_id, o.otb_core_number, 'used', 'odc', o.id)
    elif o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _touch_core('jc', o.jc_id, o.jc_core_number, 'used', 'odc', o.id)
    db.session.commit()
    return jsonify({'success': True, 'item': _odc_to_dict(o)})


@bp.route('/api/ftth/odc/<int:odc_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odc_delete(odc_id):
    o = db.session.get(FTTHODC, odc_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    for jc in FTTHJC.query.filter_by(parent_type='odc', parent_id=odc_id).all():
        jc.parent_type = None; jc.parent_id = None
    if o.feed_source == 'otb' and o.otb_id and o.otb_core_number:
        _release_core('otb', o.otb_id, o.otb_core_number, reason='ODC deleted')
    elif o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _release_core('jc', o.jc_id, o.jc_core_number, reason='ODC deleted')
    FTTHFiberCore.query.filter_by(owner_type='odc', owner_id=odc_id).delete()
    ftth_photos.remove_all('odc', o.id)
    db.session.delete(o)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/ftth/odp', methods=['GET'])
@login_required
def ftth_odp_list():
    odc_id = request.args.get('odc_id', type=int)
    q = FTTHODP.query
    if odc_id: q = q.filter_by(odc_id=odc_id)
    items = q.order_by(FTTHODP.name).all()
    return jsonify({'success': True, 'items': [_odp_to_dict(o) for o in items]})


@bp.route('/api/ftth/odp', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odp_create():
    d = request.get_json() or {}
    feed_source = d.get('feed_source', 'odc')
    parent_odp_port_id = d.get('parent_odp_port_id') if feed_source == 'odp' else None
    if feed_source == 'odp' and parent_odp_port_id:
        conflict = _odp_parent_port_conflict(parent_odp_port_id)
        if conflict:
            return jsonify({'success': False, 'message': conflict}), 400
    o = FTTHODP(
        name=d.get('name', ''), model=d.get('model', ''),
        location=d.get('location', ''), latitude=d.get('latitude'), longitude=d.get('longitude'),
        odc_id=d.get('odc_id') if feed_source == 'odc' else None,
        odc_core_number=d.get('odc_core_number', 1),
        feed_source=feed_source,
        jc_id=d.get('jc_id') if feed_source == 'jc' else None,
        jc_core_number=d.get('jc_core_number') if feed_source == 'jc' else None,
        parent_odp_port_id=parent_odp_port_id,
        total_ports=d.get('total_ports', 8), splitter_model=d.get('splitter_model', ''),
        splitter_ratio_type=d.get('splitter_ratio_type', 'even'),
        splitter_tap_loss_db=d.get('splitter_tap_loss_db'),
        splitter_through_loss_db=d.get('splitter_through_loss_db'),
        cable_length_meters=d.get('cable_length_meters'),
        cable_attenuation_per_km=d.get('cable_attenuation_per_km', 0.35),
        description=d.get('description', ''),
    )
    _fi_err = _apply_field_info(o, d)
    if _fi_err:
        return jsonify({'success': False, 'message': _fi_err}), 400
    err = ftth_quality.feed_error('odp', o)
    if err:
        return jsonify({'success': False, 'message': err}), 400
    db.session.add(o)
    db.session.commit()
    # Auto-create ports
    for i in range(1, o.total_ports + 1):
        db.session.add(FTTHODPPort(odp_id=o.id, port_number=i, status='available'))
    if o.feed_source == 'odc' and o.odc_id and o.odc_core_number:
        _touch_core('odc', o.odc_id, o.odc_core_number, 'used', 'odp', o.id)
    elif o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _touch_core('jc', o.jc_id, o.jc_core_number, 'used', 'odp', o.id)
    db.session.commit()
    return jsonify({'success': True, 'item': _odp_to_dict(o)})


@bp.route('/api/ftth/odp/<int:odp_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odp_update(odp_id):
    o = db.session.get(FTTHODP, odp_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    old_feed_source, old_odc_id, old_odc_core_number = o.feed_source, o.odc_id, o.odc_core_number
    old_jc_id, old_jc_core_number = o.jc_id, o.jc_core_number
    old_feed = ftth_quality.feed_tuple('odp', o)
    d = request.get_json() or {}
    for k in ['name', 'model', 'location', 'splitter_model', 'splitter_ratio_type', 'description']:
        if k in d: setattr(o, k, d[k])
    for k in ['latitude', 'longitude', 'splitter_tap_loss_db', 'splitter_through_loss_db', 'cable_length_meters', 'cable_attenuation_per_km']:
        if k in d: setattr(o, k, d[k])
    for k in ['odc_core_number', 'total_ports']:
        if k in d: setattr(o, k, d[k])
    if 'feed_source' in d:
        new_feed_source = d['feed_source']
        if new_feed_source == 'odp':
            new_parent_port_id = d.get('parent_odp_port_id', o.parent_odp_port_id)
            if new_parent_port_id:
                port = db.session.get(FTTHODPPort, new_parent_port_id)
                if port and (port.odp_id == o.id or _odp_creates_cycle(o.id, port.odp_id)):
                    return jsonify({'success': False, 'message': 'This would create a circular ODP chain'}), 400
                conflict = _odp_parent_port_conflict(new_parent_port_id, exclude_odp_id=o.id)
                if conflict:
                    return jsonify({'success': False, 'message': conflict}), 400
        o.feed_source = new_feed_source
        if o.feed_source == 'odc':
            o.jc_id = None; o.jc_core_number = None; o.parent_odp_port_id = None
            if 'odc_id' in d: o.odc_id = d['odc_id']
        elif o.feed_source == 'jc':
            o.odc_id = None; o.parent_odp_port_id = None
            if 'jc_id' in d: o.jc_id = d['jc_id']
            if 'jc_core_number' in d: o.jc_core_number = d['jc_core_number']
        elif o.feed_source == 'odp':
            o.odc_id = None; o.jc_id = None; o.jc_core_number = None
            if 'parent_odp_port_id' in d: o.parent_odp_port_id = d['parent_odp_port_id']
    else:
        if 'odc_id' in d: o.odc_id = d['odc_id']
        if 'jc_id' in d: o.jc_id = d['jc_id']
        if 'jc_core_number' in d: o.jc_core_number = d['jc_core_number']
        if 'parent_odp_port_id' in d and o.feed_source == 'odp':
            new_parent_port_id = d['parent_odp_port_id']
            if new_parent_port_id:
                port = db.session.get(FTTHODPPort, new_parent_port_id)
                if port and (port.odp_id == o.id or _odp_creates_cycle(o.id, port.odp_id)):
                    return jsonify({'success': False, 'message': 'This would create a circular ODP chain'}), 400
                conflict = _odp_parent_port_conflict(new_parent_port_id, exclude_odp_id=o.id)
                if conflict:
                    return jsonify({'success': False, 'message': conflict}), 400
            o.parent_odp_port_id = new_parent_port_id
    # Auto-create missing ports if total_ports increased
    if 'total_ports' in d:
        existing = FTTHODPPort.query.filter_by(odp_id=o.id).count()
        for i in range(existing + 1, o.total_ports + 1):
            db.session.add(FTTHODPPort(odp_id=o.id, port_number=i, status='available'))
    _fi_err = _apply_field_info(o, d)
    if _fi_err:
        db.session.rollback()
        return jsonify({'success': False, 'message': _fi_err}), 400
    err = ftth_quality.feed_error('odp', o, old_feed)
    if err:
        db.session.rollback()
        return jsonify({'success': False, 'message': err}), 400
    if old_feed_source == 'odc' and old_odc_id and old_odc_core_number and \
       (o.feed_source != 'odc' or o.odc_id != old_odc_id or o.odc_core_number != old_odc_core_number):
        _release_core('odc', old_odc_id, old_odc_core_number, reason='ODP feed changed')
    if old_feed_source == 'jc' and old_jc_id and old_jc_core_number and \
       (o.feed_source != 'jc' or o.jc_id != old_jc_id or o.jc_core_number != old_jc_core_number):
        _release_core('jc', old_jc_id, old_jc_core_number, reason='ODP feed changed')
    if o.feed_source == 'odc' and o.odc_id and o.odc_core_number:
        _touch_core('odc', o.odc_id, o.odc_core_number, 'used', 'odp', o.id)
    elif o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _touch_core('jc', o.jc_id, o.jc_core_number, 'used', 'odp', o.id)
    db.session.commit()
    return jsonify({'success': True, 'item': _odp_to_dict(o)})


@bp.route('/api/ftth/odp/<int:odp_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odp_delete(odp_id):
    o = db.session.get(FTTHODP, odp_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    if o.feed_source == 'odc' and o.odc_id and o.odc_core_number:
        _release_core('odc', o.odc_id, o.odc_core_number, reason='ODP deleted')
    elif o.feed_source == 'jc' and o.jc_id and o.jc_core_number:
        _release_core('jc', o.jc_id, o.jc_core_number, reason='ODP deleted')
    # Detach (don't cascade-delete) any child ODP fed from one of this ODP's
    # ports — the ports are about to be cascade-deleted along with o.
    own_port_ids = [p.id for p in FTTHODPPort.query.filter_by(odp_id=o.id).all()]
    if own_port_ids:
        for child in FTTHODP.query.filter_by(feed_source='odp').filter(FTTHODP.parent_odp_port_id.in_(own_port_ids)).all():
            child.parent_odp_port_id = None
    ftth_photos.remove_all('odp', o.id)
    db.session.delete(o)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/ftth/odp/<int:odp_id>/ports', methods=['GET'])
@login_required
def ftth_odp_ports(odp_id):
    ports = FTTHODPPort.query.filter_by(odp_id=odp_id).order_by(FTTHODPPort.port_number).all()
    return jsonify({'success': True, 'ports': [_odp_port_to_dict(p) for p in ports]})


@bp.route('/api/ftth/odp-port/<int:port_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odp_port_update(port_id):
    p = db.session.get(FTTHODPPort, port_id)
    if not p: return jsonify({'success': False, 'message': 'Not found'}), 404
    old_feed_source, old_jc_id, old_jc_core_number = p.feed_source, p.jc_id, p.jc_core_number
    old_feed = ftth_quality.feed_tuple('odp_port', p)
    old_onu_id = p.onu_id
    d = request.get_json() or {}
    if d.get('onu_id'):
        fed_odp = FTTHODP.query.filter_by(feed_source='odp', parent_odp_port_id=p.id).first()
        if fed_odp:
            return jsonify({'success': False, 'message': f'Port ini sudah jadi feed ODP "{fed_odp.name}", tidak bisa dipakai untuk ONU pelanggan'}), 400
        other = FTTHODPPort.query.filter(FTTHODPPort.onu_id == d['onu_id'], FTTHODPPort.id != p.id).first()
        if other:
            other_odp = db.session.get(FTTHODP, other.odp_id)
            return jsonify({'success': False, 'message': f'ONU ini sudah terpasang di {other_odp.name if other_odp else "ODP lain"} port {other.port_number} — lepas dulu dari port itu'}), 400
    for k in ['port_number', 'onu_id', 'status', 'customer_name', 'customer_phone', 'description', 'cable_length_meters', 'cable_attenuation_per_km']:
        if k in d: setattr(p, k, d[k])
    if 'feed_source' in d:
        p.feed_source = d['feed_source']
        if p.feed_source == 'jc':
            if 'jc_id' in d: p.jc_id = d['jc_id']
            if 'jc_core_number' in d: p.jc_core_number = d['jc_core_number']
        else:
            p.jc_id = None; p.jc_core_number = None
    else:
        if 'jc_id' in d: p.jc_id = d['jc_id']
        if 'jc_core_number' in d: p.jc_core_number = d['jc_core_number']
    if p.onu_id:
        p.status = 'used'
    elif p.status == 'used':
        p.status = 'available'
    # Customer coordinates are stored on the linked ONU (onus.latitude/
    # longitude drive the map marker), not on the port itself.
    if ('latitude' in d or 'longitude' in d) and p.onu_id:
        onu = db.session.get(ONU, p.onu_id)
        if onu:
            try:
                if 'latitude' in d:
                    onu.latitude = float(d['latitude']) if d['latitude'] not in (None, '') else None
                if 'longitude' in d:
                    onu.longitude = float(d['longitude']) if d['longitude'] not in (None, '') else None
            except (ValueError, TypeError):
                return jsonify({'success': False, 'message': 'Format koordinat tidak valid'}), 400
    err = ftth_quality.feed_error('odp_port', p, old_feed)
    if err:
        db.session.rollback()
        return jsonify({'success': False, 'message': err}), 400
    if old_feed_source == 'jc' and old_jc_id and old_jc_core_number and \
       (p.feed_source != 'jc' or p.jc_id != old_jc_id or p.jc_core_number != old_jc_core_number):
        _release_core('jc', old_jc_id, old_jc_core_number, reason='ODP port feed changed')
    if p.feed_source == 'jc' and p.jc_id and p.jc_core_number:
        _touch_core('jc', p.jc_id, p.jc_core_number, 'used', 'odp_port', p.id)
    db.session.commit()
    # Peringatan (tidak memblokir): ONU terdaftar di PON lain dari jalur fisik ODP.
    warning = None
    if p.onu_id and p.onu_id != old_onu_id:
        try:
            warning = ftth_quality.pon_mismatch(db.session.get(ONU, p.onu_id), db.session.get(FTTHODP, p.odp_id))
        except Exception:
            warning = None
    return jsonify({'success': True, 'port': _odp_port_to_dict(p), 'warning': warning})


@bp.route('/api/ftth/odp/<int:odp_id>/seed-onu-coords', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odp_seed_onu_coords(odp_id):
    """Copy the ODP's location to every linked customer ONU that lacks
    coordinates, with a small deterministic jitter per port so the map
    marker and drop line are visible instead of stacked on the ODP."""
    import math
    odp = db.session.get(FTTHODP, odp_id)
    if not odp:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    if not (odp.latitude and odp.longitude):
        return jsonify({'success': False, 'message': 'ODP belum punya koordinat'}), 400
    updated, skipped = 0, 0
    for p in FTTHODPPort.query.filter_by(odp_id=odp_id).all():
        if not p.onu_id:
            continue
        onu = db.session.get(ONU, p.onu_id)
        if not onu:
            continue
        if onu.latitude and onu.longitude:
            skipped += 1
            continue
        ang = math.radians((p.port_number or 1) * 137.5)
        r = 15 + ((p.port_number or 1) % 3) * 10  # 15-35 m ring around the ODP
        onu.latitude = round(odp.latitude + r * math.cos(ang) / 111320.0, 7)
        onu.longitude = round(odp.longitude
                              + r * math.sin(ang) / (111320.0 * math.cos(math.radians(odp.latitude))), 7)
        updated += 1
    db.session.commit()
    return jsonify({'success': True, 'updated': updated, 'skipped': skipped,
                    'message': f'{updated} lokasi pelanggan diisi dari posisi ODP'})


@bp.route('/api/ftth/odp-port/<int:port_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_odp_port_delete(port_id):
    p = db.session.get(FTTHODPPort, port_id)
    if not p: return jsonify({'success': False, 'message': 'Not found'}), 404
    for jc in FTTHJC.query.filter_by(parent_type='odp_port', parent_id=port_id).all():
        jc.parent_type = None; jc.parent_id = None
    if p.feed_source == 'jc' and p.jc_id and p.jc_core_number:
        _release_core('jc', p.jc_id, p.jc_core_number, reason='ODP port deleted')
    db.session.delete(p)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/ftth/jc', methods=['GET'])
@login_required
def ftth_jc_list():
    items = FTTHJC.query.order_by(FTTHJC.name).all()
    return jsonify({'success': True, 'items': [_jc_to_dict(j) for j in items]})


@bp.route('/api/ftth/jc', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_jc_create():
    d = request.get_json() or {}
    j = FTTHJC(
        name=d.get('name', ''), closure_type=d.get('closure_type', 'inline'),
        location=d.get('location', ''), latitude=d.get('latitude'), longitude=d.get('longitude'),
        total_cores=d.get('total_cores', 12), fibers_per_tube=d.get('fibers_per_tube', 12),
        parent_type=d.get('parent_type'), parent_id=d.get('parent_id'),
        cable_length_meters=d.get('cable_length_meters'),
        cable_attenuation_per_km=d.get('cable_attenuation_per_km', 0.35),
        description=d.get('description', ''),
    )
    _fi_err = _apply_field_info(j, d)
    if _fi_err:
        return jsonify({'success': False, 'message': _fi_err}), 400
    db.session.add(j)
    db.session.commit()
    return jsonify({'success': True, 'item': _jc_to_dict(j)})


@bp.route('/api/ftth/jc/<int:jc_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_jc_update(jc_id):
    j = db.session.get(FTTHJC, jc_id)
    if not j: return jsonify({'success': False, 'message': 'Not found'}), 404
    d = request.get_json() or {}
    new_parent_type = d.get('parent_type', j.parent_type)
    new_parent_id = d.get('parent_id', j.parent_id)
    if new_parent_type == 'jc' and new_parent_id:
        if new_parent_id == j.id or _jc_creates_cycle(j.id, new_parent_type, new_parent_id):
            return jsonify({'success': False, 'message': 'This would create a circular JC chain'}), 400
    for k in ['name', 'closure_type', 'location', 'description']:
        if k in d: setattr(j, k, d[k])
    for k in ['latitude', 'longitude', 'cable_length_meters', 'cable_attenuation_per_km']:
        if k in d: setattr(j, k, d[k])
    for k in ['total_cores', 'fibers_per_tube', 'parent_type', 'parent_id']:
        if k in d: setattr(j, k, d[k])
    _fi_err = _apply_field_info(j, d)
    if _fi_err:
        db.session.rollback()
        return jsonify({'success': False, 'message': _fi_err}), 400
    db.session.commit()
    return jsonify({'success': True, 'item': _jc_to_dict(j)})


@bp.route('/api/ftth/jc/<int:jc_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_jc_delete(jc_id):
    j = db.session.get(FTTHJC, jc_id)
    if not j: return jsonify({'success': False, 'message': 'Not found'}), 404
    # Detach (don't cascade-delete) anything fed from this closure — losing
    # the JC waypoint shouldn't take out real infrastructure downstream.
    for odc in FTTHODC.query.filter_by(feed_source='jc', jc_id=j.id).all():
        odc.jc_id = None; odc.jc_core_number = None
    for odp in FTTHODP.query.filter_by(feed_source='jc', jc_id=j.id).all():
        odp.jc_id = None; odp.jc_core_number = None
    for otb in FTTHOTB.query.filter_by(feed_source='jc', jc_id=j.id).all():
        otb.jc_id = None; otb.jc_core_number = None
    for port in FTTHODPPort.query.filter_by(feed_source='jc', jc_id=j.id).all():
        port.jc_id = None; port.jc_core_number = None
    for child in FTTHJC.query.filter_by(parent_type='jc', parent_id=j.id).all():
        child.parent_type = None; child.parent_id = None
    # Release whatever core(s) this JC's own splices were consuming from its
    # parent, and drop the FTTHFiberCore rows this JC itself owned (its
    # outgoing splice cores) — the JC is gone, so tracking them no longer
    # means anything.
    if j.parent_type in _CORE_OWNER_TYPES and j.parent_id:
        for s in FTTHJCSplice.query.filter_by(jc_id=j.id).all():
            if s.core_in:
                _release_core(j.parent_type, j.parent_id, s.core_in, reason='JC deleted')
    FTTHFiberCore.query.filter_by(owner_type='jc', owner_id=j.id).delete()
    ftth_photos.remove_all('jc', j.id)
    db.session.delete(j)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/ftth/jc/<int:jc_id>/splice', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_jc_splice_create(jc_id):
    j = db.session.get(FTTHJC, jc_id)
    if not j: return jsonify({'success': False, 'message': 'JC not found'}), 404
    d = request.get_json() or {}
    if not d.get('core_in') or not d.get('core_out'):
        return jsonify({'success': False, 'message': 'core_in and core_out are required'}), 400
    co = ftth_quality._int(d['core_out'])
    if co is None or co < 1 or (j.total_cores and co > j.total_cores):
        return jsonify({'success': False, 'message': f"Core out {d['core_out']} di luar kapasitas JC \"{j.name}\" ({j.total_cores} core)"}), 400
    if FTTHJCSplice.query.filter_by(jc_id=jc_id, core_out=d['core_out']).first():
        return jsonify({'success': False, 'message': f"Core out {d['core_out']} is already used by another splice in this JC"}), 400
    s = FTTHJCSplice(jc_id=jc_id, core_in=d['core_in'], core_out=d['core_out'], label=d.get('label', ''),
                      tube_in_label=d.get('tube_in_label', ''), tube_out_label=d.get('tube_out_label', ''))
    db.session.add(s)
    db.session.flush()
    _touch_core('jc', jc_id, s.core_out, 'used', 'jc_splice', s.id)
    if j.parent_type in _CORE_OWNER_TYPES and j.parent_id:
        _touch_core(j.parent_type, j.parent_id, s.core_in, 'used', 'jc', j.id)
    db.session.commit()
    return jsonify({'success': True, 'splice': _jc_splice_to_dict(s)})


@bp.route('/api/ftth/jc/<int:jc_id>/splice/<int:splice_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_jc_splice_update(jc_id, splice_id):
    s = db.session.get(FTTHJCSplice, splice_id)
    if not s or s.jc_id != jc_id: return jsonify({'success': False, 'message': 'Not found'}), 404
    j = db.session.get(FTTHJC, jc_id)
    old_core_in, old_core_out = s.core_in, s.core_out
    d = request.get_json() or {}
    if 'core_out' in d and d['core_out'] != s.core_out:
        if FTTHJCSplice.query.filter_by(jc_id=jc_id, core_out=d['core_out']).first():
            return jsonify({'success': False, 'message': f"Core out {d['core_out']} is already used by another splice in this JC"}), 400
    for k in ['core_in', 'core_out', 'label', 'tube_in_label', 'tube_out_label']:
        if k in d: setattr(s, k, d[k])
    if old_core_out != s.core_out:
        _release_core('jc', jc_id, old_core_out, reason='splice core_out changed')
        _touch_core('jc', jc_id, s.core_out, 'used', 'jc_splice', s.id)
    if old_core_in != s.core_in and j and j.parent_type in _CORE_OWNER_TYPES and j.parent_id:
        _release_core(j.parent_type, j.parent_id, old_core_in, reason='splice core_in changed')
        _touch_core(j.parent_type, j.parent_id, s.core_in, 'used', 'jc', j.id)
    db.session.commit()
    return jsonify({'success': True, 'splice': _jc_splice_to_dict(s)})


@bp.route('/api/ftth/jc/<int:jc_id>/splice/<int:splice_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_jc_splice_delete(jc_id, splice_id):
    s = db.session.get(FTTHJCSplice, splice_id)
    if not s or s.jc_id != jc_id: return jsonify({'success': False, 'message': 'Not found'}), 404
    j = db.session.get(FTTHJC, jc_id)
    # Detach anything downstream that was fed from exactly this spliced-out core
    for odc in FTTHODC.query.filter_by(feed_source='jc', jc_id=jc_id, jc_core_number=s.core_out).all():
        odc.jc_id = None; odc.jc_core_number = None
    for odp in FTTHODP.query.filter_by(feed_source='jc', jc_id=jc_id, jc_core_number=s.core_out).all():
        odp.jc_id = None; odp.jc_core_number = None
    for otb in FTTHOTB.query.filter_by(feed_source='jc', jc_id=jc_id, jc_core_number=s.core_out).all():
        otb.jc_id = None; otb.jc_core_number = None
    for port in FTTHODPPort.query.filter_by(feed_source='jc', jc_id=jc_id, jc_core_number=s.core_out).all():
        port.jc_id = None; port.jc_core_number = None
    _release_core('jc', jc_id, s.core_out, reason='splice deleted')
    if j and j.parent_type in _CORE_OWNER_TYPES and j.parent_id and s.core_in:
        _release_core(j.parent_type, j.parent_id, s.core_in, reason='splice deleted')
    db.session.delete(s)
    db.session.commit()
    return jsonify({'success': True})


def _fiber_core_to_dict(c):
    return {
        'id': c.id, 'owner_type': c.owner_type, 'owner_id': c.owner_id, 'core_number': c.core_number,
        'status': c.status, 'assigned_to_type': c.assigned_to_type, 'assigned_to_id': c.assigned_to_id,
        'attenuation_db': c.attenuation_db, 'notes': c.notes or '',
        'updated_at': utc_iso(c.updated_at) if c.updated_at else None,
    }


@bp.route('/api/ftth/cores/<owner_type>/<int:owner_id>', methods=['GET'])
@login_required
def ftth_cores_list(owner_type, owner_id):
    if owner_type not in _CORE_OWNER_TYPES:
        return jsonify({'success': False, 'message': 'Invalid owner_type'}), 400
    items = FTTHFiberCore.query.filter_by(owner_type=owner_type, owner_id=owner_id).order_by(FTTHFiberCore.core_number).all()
    return jsonify({'success': True, 'cores': [_fiber_core_to_dict(c) for c in items]})


@bp.route('/api/ftth/cores/<int:core_id>/history', methods=['GET'])
@login_required
def ftth_core_history(core_id):
    core = db.session.get(FTTHFiberCore, core_id)
    if not core:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    rows = FTTHCoreAssignmentHistory.query.filter_by(core_id=core_id).order_by(FTTHCoreAssignmentHistory.created_at.desc()).all()
    return jsonify({'success': True, 'history': [{
        'id': h.id, 'action': h.action, 'previous_status': h.previous_status, 'new_status': h.new_status,
        'assigned_to_type': h.assigned_to_type, 'assigned_to_id': h.assigned_to_id,
        'performed_by': h.performed_by or '', 'reason': h.reason or '',
        'created_at': utc_iso(h.created_at) if h.created_at else None,
    } for h in rows]})


# ─── FTTH tahap 3: status core manual & foto node ───

_CORE_OWNER_MODEL = {'otb': FTTHOTB, 'odc': FTTHODC, 'jc': FTTHJC}


@bp.route('/api/ftth/cores/<owner_type>/<int:owner_id>/<int:core_number>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_core_set_status(owner_type, owner_id, core_number):
    """Tandai core: available / reserved (dicadangkan) / damaged (rusak/putus),
    plus redaman terukur & catatan. 'used' hanya diatur otomatis oleh feed node."""
    if owner_type not in _CORE_OWNER_MODEL:
        return jsonify({'success': False, 'message': 'Invalid owner_type'}), 400
    owner = db.session.get(_CORE_OWNER_MODEL[owner_type], owner_id)
    if not owner:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    if core_number < 1 or (owner.total_cores and core_number > owner.total_cores):
        return jsonify({'success': False, 'message': f'Core {core_number} di luar kapasitas ({owner.total_cores} core)'}), 400
    d = request.get_json() or {}
    status = d.get('status')
    if status is not None and status not in ('available', 'reserved', 'damaged'):
        return jsonify({'success': False, 'message': 'Status harus available, reserved, atau damaged'}), 400
    users = ftth_quality.users_of(owner_type, owner_id, core_number)
    if owner_type == 'otb':
        users += [('pon', p) for p in FTTHPonPort.query.filter_by(otb_id=owner_id, otb_core_number=core_number)]
    if status in ('available', 'reserved') and users:
        kind, obj = users[0]
        return jsonify({'success': False, 'message':
                        f'Core {core_number} sedang dipakai {ftth_quality.LABEL[kind]} "{ftth_quality._name(kind, obj)}" — lepas dulu dari node itu'}), 400
    core = FTTHFiberCore.query.filter_by(owner_type=owner_type, owner_id=owner_id, core_number=core_number).first()
    if not core:
        core = FTTHFiberCore(owner_type=owner_type, owner_id=owner_id, core_number=core_number, status='available')
        db.session.add(core)
        db.session.flush()
    prev = core.status
    if 'attenuation_db' in d:
        v = d.get('attenuation_db')
        try:
            core.attenuation_db = None if v in (None, '') else float(v)
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': 'Redaman harus angka (dB)'}), 400
    if 'notes' in d:
        core.notes = (d.get('notes') or '').strip()[:1000]
    if status is not None and status != prev:
        # Core rusak yang masih terhubung tetap mencatat pemakainya.
        if status == 'damaged' and users and not core.assigned_to_type:
            core.assigned_to_type, core.assigned_to_id = users[0][0], users[0][1].id
        if status in ('available', 'reserved'):
            core.assigned_to_type = core.assigned_to_id = None
        core.status = status
        db.session.add(FTTHCoreAssignmentHistory(
            core_id=core.id, action='status_change', previous_status=prev, new_status=status,
            assigned_to_type=core.assigned_to_type, assigned_to_id=core.assigned_to_id,
            performed_by=getattr(current_user, 'username', '') or '', reason=core.notes or ''))
    db.session.commit()
    log_action('ftth_core_status', 'ftth', target=f'{owner_type}:{owner_id}:{core_number}',
               detail=f'{prev} -> {core.status}')
    warning = None
    if core.status == 'damaged' and users:
        warning = f'Core {core_number} ditandai rusak padahal masih dipakai {len(users)} node — pindahkan ke core lain'
    return jsonify({'success': True, 'core': _fiber_core_to_dict(core), 'warning': warning})


@bp.route('/api/ftth/photos/<kind>/<int:node_id>', methods=['GET'])
@login_required
def ftth_photos_list(kind, node_id):
    if kind not in ftth_photos.KINDS:
        return jsonify({'success': False, 'message': 'Jenis node tidak valid'}), 400
    return jsonify({'success': True, 'photos': ftth_photos.list_photos(kind, node_id),
                    'max': ftth_photos.MAX_PHOTOS})


@bp.route('/api/ftth/photos/<kind>/<int:node_id>', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_photos_upload(kind, node_id):
    model = {'otb': FTTHOTB, 'odc': FTTHODC, 'odp': FTTHODP, 'jc': FTTHJC}.get(kind)
    if not model or not db.session.get(model, node_id):
        return jsonify({'success': False, 'message': 'Node tidak ditemukan'}), 404
    f = request.files.get('photo')
    name, msg = ftth_photos.save(kind, node_id, f.read(ftth_photos.MAX_BYTES + 1) if f else b'')
    if not name:
        return jsonify({'success': False, 'message': msg}), 400
    log_action('ftth_photo_upload', 'ftth', target=f'{kind}:{node_id}', detail=name)
    return jsonify({'success': True, 'photos': ftth_photos.list_photos(kind, node_id)})


@bp.route('/api/ftth/photos/<kind>/<int:node_id>/<name>', methods=['GET'])
@login_required
def ftth_photo_get(kind, node_id, name):
    from flask import send_file
    p = ftth_photos.path_of(kind, node_id, name)
    if not p:
        return jsonify({'success': False, 'message': 'Tidak ada foto'}), 404
    resp = send_file(p, max_age=86400)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@bp.route('/api/ftth/photos/<kind>/<int:node_id>/<name>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_photo_delete(kind, node_id, name):
    if not ftth_photos.remove(kind, node_id, name):
        return jsonify({'success': False, 'message': 'Foto tidak ditemukan'}), 404
    log_action('ftth_photo_delete', 'ftth', target=f'{kind}:{node_id}', detail=name)
    return jsonify({'success': True, 'photos': ftth_photos.list_photos(kind, node_id)})


def _build_odp_dict_full(odp, _depth=0):
    d = _odp_to_dict(odp)
    ports = FTTHODPPort.query.filter_by(odp_id=odp.id).order_by(FTTHODPPort.port_number).all()
    d['ports'] = [_odp_port_to_dict(p) for p in ports]
    if _depth > 20:  # guard against a pathological/cyclic ODP->ODP chain
        d['odps'] = []
        return d
    port_ids = [p.id for p in ports]
    child_odps = FTTHODP.query.filter_by(feed_source='odp').filter(FTTHODP.parent_odp_port_id.in_(port_ids)).order_by(FTTHODP.name).all() if port_ids else []
    d['odps'] = [_build_odp_dict_full(child, _depth + 1) for child in child_odps]
    return d


def _build_odc_dict_full(odc, _depth=0):
    d = _odc_to_dict(odc)
    d['odps'] = [_build_odp_dict_full(odp) for odp in FTTHODP.query.filter_by(feed_source='odc', odc_id=odc.id).order_by(FTTHODP.name).all()]
    d['jcs'] = [_build_jc_dict_full(jc, _depth + 1) for jc in FTTHJC.query.filter_by(parent_type='odc', parent_id=odc.id).order_by(FTTHJC.name).all()] if _depth < 20 else []
    return d


def _build_jc_dict_full(jc, _depth=0):
    d = _jc_to_dict(jc)  # already includes 'splices'
    if _depth > 20:  # guard against a pathological/cyclic chain
        d['odcs'], d['odps'], d['jcs'] = [], [], []
        return d
    d['odcs'] = [_build_odc_dict_full(odc, _depth + 1) for odc in FTTHODC.query.filter_by(feed_source='jc', jc_id=jc.id).order_by(FTTHODC.name).all()]
    d['odps'] = [_build_odp_dict_full(odp) for odp in FTTHODP.query.filter_by(feed_source='jc', jc_id=jc.id).order_by(FTTHODP.name).all()]
    d['jcs'] = [_build_jc_dict_full(child, _depth + 1) for child in FTTHJC.query.filter_by(parent_type='jc', parent_id=jc.id).order_by(FTTHJC.name).all()]
    return d


@bp.route('/api/ftth/tree', methods=['GET'])
@login_required
def ftth_tree():
    otbs = FTTHOTB.query.order_by(FTTHOTB.name).all()
    result = []
    for otb in otbs:
        otb_d = _otb_to_dict(otb)
        otb_d['odcs'] = [_build_odc_dict_full(odc) for odc in FTTHODC.query.filter_by(feed_source='otb', otb_id=otb.id).order_by(FTTHODC.name).all()]
        otb_d['jcs'] = [_build_jc_dict_full(jc) for jc in FTTHJC.query.filter_by(parent_type='otb', parent_id=otb.id).order_by(FTTHJC.name).all()]
        result.append(otb_d)
    return jsonify({'success': True, 'tree': result})


def _trace_upstream_from_odp(odp, _depth=0):
    """Walk from an ODP up through its feed (ODC or JC — possibly several JC
    hops) to the root OTB and the OLT PON port that lights it, returning
    hops ordered OLT-first / ODP-last. A break in the chain (a node whose
    feed isn't set) stops the climb and adds a 'gap' hop instead of raising,
    since an incomplete chain is itself useful troubleshooting information —
    it points at exactly which piece of data entry is missing."""
    hops = []

    def climb(node_type, node_id, core_number, depth):
        if depth > 25 or not node_type or not node_id:
            return
        if node_type == 'otb':
            otb = db.session.get(FTTHOTB, node_id)
            if not otb:
                return
            hops.insert(0, {'type': 'otb', 'id': otb.id, 'name': otb.name, 'core': core_number,
                             'cable_attenuation_db': _cable_fields(otb)['cable_attenuation_db']})
            if otb.feed_source == 'jc' and otb.jc_id:
                climb('jc', otb.jc_id, otb.jc_core_number, depth + 1)
            else:
                # PON yang di-patch ke core INI (bukan sembarang PON pertama di OTB).
                pon = (FTTHPonPort.query.filter_by(otb_id=otb.id, otb_core_number=core_number).first() if core_number else None) \
                    or FTTHPonPort.query.filter_by(otb_id=otb.id).first()
                if pon:
                    olt = db.session.get(OLT, pon.olt_id) if pon.olt_id else None
                    hops.insert(0, {'type': 'olt', 'id': pon.olt_id, 'name': (olt.name if olt else pon.olt_name) or '', 'detail': pon.pon_name or f'{pon.frame}/{pon.slot}/{pon.port}',
                                    'frame': pon.frame, 'slot': pon.slot, 'port': pon.port})
                elif otb.olt_id:
                    olt = db.session.get(OLT, otb.olt_id)
                    fr, sl, pt = ftth_quality.parse_pon_name(otb.pon_port)
                    hops.insert(0, {'type': 'olt', 'id': otb.olt_id, 'name': olt.name if olt else '', 'detail': otb.pon_port or '',
                                    'frame': fr, 'slot': sl, 'port': pt})
            return
        if node_type == 'pon':
            pon = db.session.get(FTTHPonPort, node_id)
            if not pon:
                return
            olt = db.session.get(OLT, pon.olt_id) if pon.olt_id else None
            hops.insert(0, {'type': 'olt', 'id': pon.olt_id, 'name': (olt.name if olt else pon.olt_name) or '', 'detail': pon.pon_name or f'{pon.frame}/{pon.slot}/{pon.port}',
                            'frame': pon.frame, 'slot': pon.slot, 'port': pon.port})
            return
        if node_type == 'odc':
            odc = db.session.get(FTTHODC, node_id)
            if not odc:
                return
            hops.insert(0, {'type': 'odc', 'id': odc.id, 'name': odc.name, 'core': core_number,
                             'cable_attenuation_db': _cable_fields(odc)['cable_attenuation_db']})
            if odc.feed_source == 'otb' and odc.otb_id:
                climb('otb', odc.otb_id, odc.otb_core_number, depth + 1)
            elif odc.feed_source == 'jc' and odc.jc_id:
                climb('jc', odc.jc_id, odc.jc_core_number, depth + 1)
            else:
                hops.insert(0, {'type': 'gap', 'message': f'{odc.name} belum tersambung ke OTB/JC manapun'})
            return
        if node_type == 'jc':
            jc = db.session.get(FTTHJC, node_id)
            if not jc:
                return
            splice = FTTHJCSplice.query.filter_by(jc_id=jc.id, core_out=core_number).first() if core_number else None
            hops.insert(0, {
                'type': 'jc', 'id': jc.id, 'name': jc.name,
                'core_out': core_number, 'core_in': splice.core_in if splice else None,
                'splice_label': splice.label if splice else '',
                'cable_attenuation_db': _cable_fields(jc)['cable_attenuation_db'],
            })
            if not splice:
                hops.insert(0, {'type': 'gap', 'message': f'{jc.name} tidak punya splice untuk core {core_number}'})
                return
            if jc.parent_type and jc.parent_id:
                climb(jc.parent_type, jc.parent_id, splice.core_in, depth + 1)
            else:
                hops.insert(0, {'type': 'gap', 'message': f'{jc.name} belum ada "Fed From" (parent)'})
            return
        if node_type == 'odp':
            parent_odp = db.session.get(FTTHODP, node_id)
            if not parent_odp:
                return
            port = db.session.get(FTTHODPPort, core_number) if core_number else None  # core_number carries parent_odp_port_id for this branch
            hops.insert(0, {'type': 'odp', 'id': parent_odp.id, 'name': parent_odp.name, 'port': port.port_number if port else None,
                             'cable_attenuation_db': _cable_fields(parent_odp)['cable_attenuation_db']})
            _climb_from_odp_feed(parent_odp, hops, depth)
            return

    def _climb_from_odp_feed(node_odp, hops_list, depth):
        """Resolve one ODP's own upstream feed (ODC / JC / another ODP's
        port) and continue the climb. Shared by the trace entry point and
        by the 'odp' branch of climb() so a multi-level ODP cascade
        (ODP -> ODP -> ODC -> ...) walks all the way up."""
        if node_odp.feed_source == 'odc' and node_odp.odc_id:
            climb('odc', node_odp.odc_id, node_odp.odc_core_number, depth)
        elif node_odp.feed_source == 'jc' and node_odp.jc_id:
            climb('jc', node_odp.jc_id, node_odp.jc_core_number, depth)
        elif node_odp.feed_source == 'odp' and node_odp.parent_odp_port_id:
            port = db.session.get(FTTHODPPort, node_odp.parent_odp_port_id)
            if port:
                climb('odp', port.odp_id, port.id, depth + 1)
            else:
                hops_list.insert(0, {'type': 'gap', 'message': f'{node_odp.name} terhubung ke port ODP yang tidak ditemukan'})
        else:
            hops_list.insert(0, {'type': 'gap', 'message': f'{node_odp.name} belum tersambung ke ODC/JC/ODP manapun'})

    hops.append({'type': 'odp', 'id': odp.id, 'name': odp.name, 'port': None,
                 'cable_attenuation_db': _cable_fields(odp)['cable_attenuation_db']})
    _climb_from_odp_feed(odp, hops, _depth)
    return hops


@bp.route('/api/ftth/trace/onu/<int:onu_id>', methods=['GET'])
@login_required
def ftth_trace_onu(onu_id):
    """Full upstream path for one ONU/customer: OLT -> PON -> OTB(core) ->
    [JC splices] -> ODC(core) -> [JC splices] -> ODP(port) -> customer.
    Used by the ONU detail page so staff can see exactly which physical
    segment a customer sits on without manually browsing the Tree view."""
    onu = db.session.get(ONU, onu_id)
    if not onu:
        return jsonify({'success': False, 'message': 'ONU not found'}), 404
    port = onu.odp_port
    if not port:
        return jsonify({'success': True, 'complete': False, 'hops': [], 'message': 'ONU ini belum di-assign ke port ODP manapun'})
    odp = db.session.get(FTTHODP, port.odp_id)
    hops = _trace_upstream_from_odp(odp) if odp else [{'type': 'gap', 'message': 'ODP untuk port ini tidak ditemukan'}]
    if hops and hops[-1].get('type') == 'odp':
        hops[-1]['port'] = port.port_number
        # The ODP-port's own drop-cable segment (ODP -> customer) is a
        # distinct physical run from the ODP's own incoming feed above —
        # tracked separately on FTTHODPPort, folded in here as its own key.
        hops[-1]['drop_cable_attenuation_db'] = _cable_fields(port)['cable_attenuation_db']
    if port.feed_source == 'jc' and port.jc_id:
        jc = db.session.get(FTTHJC, port.jc_id)
        if jc:
            splice = FTTHJCSplice.query.filter_by(jc_id=jc.id, core_out=port.jc_core_number).first() if port.jc_core_number else None
            hops.append({
                'type': 'jc', 'id': jc.id, 'name': jc.name,
                'core_out': port.jc_core_number, 'core_in': splice.core_in if splice else None,
                'splice_label': splice.label if splice else '',
                'cable_attenuation_db': _cable_fields(jc)['cable_attenuation_db'],
            })
            if not splice:
                hops.append({'type': 'gap', 'message': f'{jc.name} tidak punya splice untuk core {port.jc_core_number}'})
        else:
            hops.append({'type': 'gap', 'message': 'JC drop cable untuk port ini tidak ditemukan'})
    hops.append({'type': 'onu', 'id': onu.id, 'name': onu.name or onu.serial_number or '', 'serial': onu.serial_number or '', 'status': onu.status or ''})
    complete = not any(h.get('type') == 'gap' for h in hops)
    # Cumulative attenuation across the whole path — only meaningful (and only
    # returned) when every segment along the way has cable length data; a
    # partial sum would understate the real loss, so show nothing rather than
    # a misleading number.
    segment_values = []
    for h in hops:
        if h.get('type') in ('otb', 'odc', 'jc'):
            segment_values.append(h.get('cable_attenuation_db'))
        elif h.get('type') == 'odp':
            segment_values.append(h.get('cable_attenuation_db'))
            segment_values.append(h.get('drop_cable_attenuation_db'))
    total_attenuation_db = round(sum(segment_values), 3) if segment_values and all(v is not None for v in segment_values) else None
    # Anggaran redaman lengkap (kabel + splitter + konektor + splice) vs RX terukur.
    try:
        budget = ftth_budget.build(hops, onu, port)
    except Exception:
        logger.exception('ftth budget failed for onu %s', onu_id)
        budget = None
    return jsonify({'success': True, 'complete': complete, 'hops': hops, 'total_attenuation_db': total_attenuation_db,
                    'budget': budget})


@bp.route('/api/ftth/budget-settings', methods=['GET'])
@login_required
def ftth_budget_settings_get():
    return jsonify({'success': True, 'settings': ftth_budget.settings(), 'defaults': ftth_budget.DEFAULTS,
                    'splitter_loss': ftth_budget.SPLITTER_LOSS})


@bp.route('/api/ftth/budget-settings', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_budget_settings_put():
    d = request.get_json() or {}
    limits = {'ftth_connector_loss_db': (0, 3), 'ftth_splice_loss_db': (0, 1),
              'ftth_olt_tx_dbm': (-5, 12), 'ftth_budget_tolerance_db': (0.5, 15)}
    for k, (lo, hi) in limits.items():
        if k not in d:
            continue
        try:
            v = float(d[k])
        except (TypeError, ValueError):
            return jsonify({'success': False, 'message': f'Nilai {k} tidak valid'}), 400
        if not lo <= v <= hi:
            return jsonify({'success': False, 'message': f'{k} harus antara {lo} dan {hi}'}), 400
        row = SystemConfig.query.filter_by(key=k).first()
        if row:
            row.value = str(v)
        else:
            db.session.add(SystemConfig(key=k, value=str(v)))
    db.session.commit()
    log_action('ftth_budget_settings', 'ftth', detail=str({k: d[k] for k in limits if k in d}))
    return jsonify({'success': True, 'settings': ftth_budget.settings()})


# ── Kunci Google Maps (opsional, "premium"): Map Tiles API untuk peta Google di peta FTTH ──
_GMAPS_KEY_RE = re.compile(r'^[A-Za-z0-9_\-]{30,80}$')


@bp.route('/api/ftth/map-config', methods=['GET'])
@login_required
def ftth_map_config():
    """Dipakai peta di browser. Kunci Google adalah kunci browser (batasi dengan HTTP referrer di Google Cloud)."""
    row = SystemConfig.query.filter_by(key='gmaps_api_key_enc').first()
    key = decrypt_field(row.value) if row and row.value else ''
    return jsonify({'success': True, 'google': bool(key), 'google_key': key})


@bp.route('/api/ftth/map-config', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_map_config_save():
    d = request.get_json(silent=True) or {}
    row = SystemConfig.query.filter_by(key='gmaps_api_key_enc').first()
    if d.get('clear'):
        val = ''
    else:
        key = str(d.get('google_key') or '').strip()
        if not _GMAPS_KEY_RE.match(key):
            return jsonify({'success': False, 'message': 'Format API key Google tidak valid'}), 400
        val = encrypt_field(key)
    if row:
        row.value = val
    else:
        db.session.add(SystemConfig(key='gmaps_api_key_enc', value=val))
    db.session.commit()
    log_action('ftth_map_config', 'ftth', detail='gmaps key ' + ('dihapus' if not val else 'diatur'))
    return jsonify({'success': True, 'google': bool(val)})


# Moved to ftth_topology so the alert monitor can reuse it.
from ftth_topology import collect_downstream_onus as _collect_downstream_onus  # noqa: E402


@bp.route('/api/ftth/impact/<node_type>/<int:node_id>', methods=['GET'])
@login_required
def ftth_impact(node_type, node_id):
    """How many customers sit downstream of this OTB/JC/ODC/ODP — for
    triaging a cut trunk cable: which node's break affects the most people."""
    if node_type not in ('otb', 'jc', 'odc', 'odp'):
        return jsonify({'success': False, 'message': 'Invalid node_type'}), 400
    model = {'otb': FTTHOTB, 'jc': FTTHJC, 'odc': FTTHODC, 'odp': FTTHODP}[node_type]
    node = db.session.get(model, node_id)
    if not node:
        return jsonify({'success': False, 'message': 'Not found'}), 404
    onus = _collect_downstream_onus(node_type, node_id)
    online = sum(1 for u in onus if (u.status or '').lower() == 'online')
    return jsonify({
        'success': True, 'name': getattr(node, 'name', '') or '',
        'total': len(onus), 'online': online, 'offline': len(onus) - online,
        'customers': [{'id': u.id, 'name': u.name or u.serial_number or '', 'serial': u.serial_number or '', 'status': u.status or ''} for u in onus[:200]],
        'truncated': len(onus) > 200,
    })


@bp.route('/api/ftth/map', methods=['GET'])
@login_required
def ftth_map():
    markers = []
    # Build OLT name lookup
    olts = OLT.query.all()
    olt_name_map = {o.id: o.name for o in olts}

    # Pre-compute used-core counts for OTB/ODC and used-port counts for ODP
    # so each marker can show utilization without an N+1 query per node.
    odc_used_cores = {}
    for odc in FTTHODC.query.all():
        if odc.otb_id:
            odc_used_cores.setdefault(odc.otb_id, set()).add(odc.otb_core_number)
    odp_used_ports = {}
    for odp in FTTHODP.query.all():
        used = sum(1 for p in odp.ports if p.status == 'used')
        odp_used_ports[odp.id] = used
    # ODP port → ONU lookup for ONU markers (so we can show which ODP port a
    # customer is plugged into without a per-ONU query).
    onu_odp_info = {}  # onu_id -> (odp_name, port_number, customer_name, customer_phone)
    for odp in FTTHODP.query.all():
        for port in odp.ports:
            if port.onu_id:
                onu_odp_info[port.onu_id] = (odp.name, port.port_number, port.customer_name, port.customer_phone)
    # Technician name lookup
    from models import User
    tech_map = {u.id: u.full_name for u in User.query.all()}
    # Live PPPoE/ping link-state per ONU (polled from Mikrotik devices)
    from models import OnuLinkState
    link_state_map = {s.onu_id: s for s in OnuLinkState.query.all()}

    def _onu_link_fields(onu_id):
        s = link_state_map.get(onu_id)
        if not s:
            return {'link_state': 'unknown'}
        return {
            'link_state': s.link_state or 'unknown',
            'pppoe_ip': s.pppoe_ip or '',
            'session_uptime': s.session_uptime or '',
            'rtt_ms': s.rtt_ms,
            'loss_pct': s.loss_pct,
            'link_checked_at': s.checked_at.isoformat() + 'Z' if s.checked_at else None,
        }

    for o in FTTHOTB.query.all():
        if o.latitude and o.longitude:
            used = len(odc_used_cores.get(o.id, set()))
            markers.append({'type': 'otb', 'id': o.id, 'name': o.name, 'lat': o.latitude, 'lng': o.longitude,
                             'subtype': o.type, 'model': o.model or '', 'location': o.location or '',
                             'olt_name': olt_name_map.get(o.olt_id, '') if o.olt_id else '',
                             'pon_port': o.pon_port or '',
                             'total_cores': o.total_cores, 'used_cores': used,
                             'description': o.description or ''})
    odc_list = FTTHODC.query.all()
    odc_ids = [o.id for o in odc_list]
    for o in odc_list:
        if o.latitude and o.longitude:
            parent_name = ''
            if o.feed_source == 'jc' and o.jc_id:
                jc = db.session.get(FTTHJC, o.jc_id)
                parent_name = f'JC {jc.name}' if jc else ''
            elif o.otb_id:
                otb = db.session.get(FTTHOTB, o.otb_id)
                parent_name = otb.name if otb else ''
            used = sum(1 for odp in o.odps if odp.latitude)  # rough: count child ODPs
            markers.append({'type': 'odc', 'id': o.id, 'name': o.name, 'lat': o.latitude, 'lng': o.longitude,
                            'model': o.model or '', 'location': o.location or '',
                            'splitter_model': o.splitter_model or '',
                            'total_cores': o.total_cores, 'used_cores': used,
                            'feed_source': o.feed_source, 'parent_name': parent_name,
                            'odc_core_number': o.otb_core_number if o.feed_source == 'otb' else (o.jc_core_number if o.feed_source == 'jc' else None),
                            'description': o.description or ''})
    odp_list = FTTHODP.query.all()
    odp_ids = [o.id for o in odp_list]
    for o in odp_list:
        if o.latitude and o.longitude:
            parent_name = ''
            if o.feed_source == 'odc' and o.odc_id:
                odc = db.session.get(FTTHODC, o.odc_id)
                parent_name = odc.name if odc else ''
            elif o.feed_source == 'jc' and o.jc_id:
                jc = db.session.get(FTTHJC, o.jc_id)
                parent_name = f'JC {jc.name}' if jc else ''
            elif o.feed_source == 'odp' and o.parent_odp_port_id:
                port = db.session.get(FTTHODPPort, o.parent_odp_port_id)
                if port:
                    parent_odp = db.session.get(FTTHODP, port.odp_id)
                    parent_name = f'{parent_odp.name} (Port {port.port_number})' if parent_odp else ''
            used = odp_used_ports.get(o.id, 0)
            markers.append({'type': 'odp', 'id': o.id, 'name': o.name, 'lat': o.latitude, 'lng': o.longitude,
                            'model': o.model or '', 'location': o.location or '',
                            'splitter_model': o.splitter_model or '',
                            'total_ports': o.total_ports, 'used_ports': used,
                            'feed_source': o.feed_source, 'parent_name': parent_name,
                            'description': o.description or ''})
    jc_list = FTTHJC.query.all()
    for j in jc_list:
        if j.latitude and j.longitude:
            parent_name = ''
            if j.parent_type and j.parent_id:
                pmodel = {'otb': FTTHOTB, 'odc': FTTHODC, 'odp': FTTHODP, 'jc': FTTHJC}.get(j.parent_type)
                if pmodel:
                    pnode = db.session.get(pmodel, j.parent_id)
                    parent_name = pnode.name if pnode else ''
            markers.append({'type': 'jc', 'id': j.id, 'name': j.name, 'lat': j.latitude, 'lng': j.longitude,
                            'subtype': j.closure_type, 'location': j.location or '',
                            'total_cores': j.total_cores,
                            'splice_count': len(j.splices),
                            'parent_type': j.parent_type or '', 'parent_name': parent_name,
                            'description': j.description or ''})
    # ONU markers with status and details
    onu_query = ONU.query
    for o in onu_query.all():
        if o.latitude and o.longitude:
            odp_name, odp_port, cust_name, cust_phone = onu_odp_info.get(o.id, ('', 0, '', ''))
            markers.append({'type': 'onu', 'id': o.id, 'name': o.name or o.serial_number or f'ONU {o.onu_id_str}',
                            'lat': o.latitude, 'lng': o.longitude, 'status': o.status,
                            'serial': o.serial_number, 'olt_id': o.olt_id,
                            'olt_name': olt_name_map.get(o.olt_id, ''),
                            'onu_id_str': o.onu_id_str,
                            'rx_power': o.rx_power, 'tx_power': o.tx_power,
                            'onu_rx_power': o.onu_rx_power,
                            'description': o.description or '',
                            'distance': o.distance,
                            'pppoe': o.pppoe or '',
                            'actual_type': o.actual_type or '',
                            'technician': tech_map.get(o.technician_id, '') if o.technician_id else '',
                            'odp_name': odp_name, 'odp_port': odp_port,
                            'customer_name': cust_name, 'customer_phone': cust_phone,
                            'map_locked': bool(o.map_locked),
                            **_onu_link_fields(o.id)})
    # Build connections (lines) with from_id/to_id for path highlighting
    def _node_latlng(ntype, nid):
        model = {'otb': FTTHOTB, 'odc': FTTHODC, 'odp': FTTHODP, 'jc': FTTHJC}.get(ntype)
        if not model or not nid:
            return None
        n = db.session.get(model, nid)
        return (n.latitude, n.longitude) if n and n.latitude and n.longitude else None

    lines = []
    for otb in FTTHOTB.query.all():
        if otb.feed_source == 'jc' and otb.jc_id and otb.latitude:
            j_ll = _node_latlng('jc', otb.jc_id)
            if j_ll:
                lines.append({'from_lat': j_ll[0], 'from_lng': j_ll[1], 'to_lat': otb.latitude, 'to_lng': otb.longitude, 'from_type': 'jc', 'to_type': 'otb', 'from_id': otb.jc_id, 'to_id': otb.id, 'label': f'Core {otb.jc_core_number}'})
    for odc in odc_list:
        if odc.feed_source == 'otb' and odc.otb_id:
            otb = db.session.get(FTTHOTB, odc.otb_id)
            if otb and otb.latitude and odc.latitude:
                lines.append({'from_lat': otb.latitude, 'from_lng': otb.longitude, 'to_lat': odc.latitude, 'to_lng': odc.longitude, 'from_type': 'otb', 'to_type': 'odc', 'from_id': otb.id, 'to_id': odc.id, 'label': f'Core {odc.otb_core_number}'})
        elif odc.feed_source == 'jc' and odc.jc_id:
            j_ll = _node_latlng('jc', odc.jc_id)
            if j_ll and odc.latitude:
                lines.append({'from_lat': j_ll[0], 'from_lng': j_ll[1], 'to_lat': odc.latitude, 'to_lng': odc.longitude, 'from_type': 'jc', 'to_type': 'odc', 'from_id': odc.jc_id, 'to_id': odc.id, 'label': f'Core {odc.jc_core_number}'})
    for odp in odp_list:
        if odp.feed_source == 'odc' and odp.odc_id:
            odc = db.session.get(FTTHODC, odp.odc_id)
            if odc and odc.latitude and odp.latitude:
                lines.append({'from_lat': odc.latitude, 'from_lng': odc.longitude, 'to_lat': odp.latitude, 'to_lng': odp.longitude, 'from_type': 'odc', 'to_type': 'odp', 'from_id': odc.id, 'to_id': odp.id, 'label': f'Core {odp.odc_core_number}'})
        elif odp.feed_source == 'jc' and odp.jc_id:
            j_ll = _node_latlng('jc', odp.jc_id)
            if j_ll and odp.latitude:
                lines.append({'from_lat': j_ll[0], 'from_lng': j_ll[1], 'to_lat': odp.latitude, 'to_lng': odp.longitude, 'from_type': 'jc', 'to_type': 'odp', 'from_id': odp.jc_id, 'to_id': odp.id, 'label': f'Core {odp.jc_core_number}'})
        elif odp.feed_source == 'odp' and odp.parent_odp_port_id:
            port = db.session.get(FTTHODPPort, odp.parent_odp_port_id)
            if port:
                parent_odp = db.session.get(FTTHODP, port.odp_id)
                if parent_odp and parent_odp.latitude and odp.latitude:
                    lines.append({'from_lat': parent_odp.latitude, 'from_lng': parent_odp.longitude, 'to_lat': odp.latitude, 'to_lng': odp.longitude, 'from_type': 'odp', 'to_type': 'odp', 'from_id': parent_odp.id, 'to_id': odp.id, 'label': f'Port {port.port_number}'})
    # JC ← parent (otb/odc/jc) connection lines
    for j in jc_list:
        if j.parent_type and j.parent_id:
            j_ll = _node_latlng('jc', j.id)
            p_ll = _node_latlng(j.parent_type, j.parent_id)
            if j_ll and p_ll:
                lines.append({'from_lat': p_ll[0], 'from_lng': p_ll[1], 'to_lat': j_ll[0], 'to_lng': j_ll[1], 'from_type': j.parent_type, 'to_type': 'jc', 'from_id': j.parent_id, 'to_id': j.id, 'label': j.name})
    # ODP → ONU connection lines (or JC → ONU when the drop cable routes through a JC)
    for odp in odp_list:
        if odp.latitude and (odp.odc_id or odp.jc_id):
            for port in odp.ports:
                if port.onu_id:
                    onu = db.session.get(ONU, port.onu_id)
                    if not (onu and onu.latitude):
                        continue
                    link_fields = _onu_link_fields(onu.id)
                    if port.feed_source == 'jc' and port.jc_id:
                        j_ll = _node_latlng('jc', port.jc_id)
                        if j_ll:
                            lines.append({'from_lat': j_ll[0], 'from_lng': j_ll[1],
                                          'to_lat': onu.latitude, 'to_lng': onu.longitude,
                                          'from_type': 'jc', 'to_type': 'onu',
                                          'from_id': port.jc_id, 'to_id': onu.id,
                                          'label': f'Core {port.jc_core_number}',
                                          **link_fields})
                            continue
                    lines.append({'from_lat': odp.latitude, 'from_lng': odp.longitude,
                                  'to_lat': onu.latitude, 'to_lng': onu.longitude,
                                  'from_type': 'odp', 'to_type': 'onu',
                                  'from_id': odp.id, 'to_id': onu.id,
                                  'label': f'Port {port.port_number}',
                                  **link_fields})
    return jsonify({'success': True, 'markers': markers, 'lines': lines})


@bp.route('/api/ftth/paths', methods=['GET'])
@login_required
def ftth_paths_list():
    paths = FTTHFiberPath.query.all()
    return jsonify({'success': True, 'paths': [{
        'id': p.id, 'from_type': p.from_type, 'from_id': p.from_id,
        'to_type': p.to_type, 'to_id': p.to_id,
        'coordinates': json.loads(p.coordinates) if p.coordinates else [],
        'path_type': p.path_type,
    } for p in paths]})


@bp.route('/api/ftth/paths', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_paths_create():
    data = request.get_json()
    path = FTTHFiberPath(
        from_type=data['from_type'], from_id=data['from_id'],
        to_type=data['to_type'], to_id=data['to_id'],
        coordinates=json.dumps(data.get('coordinates', [])),
        path_type=data.get('path_type', 'manual'),
    )
    db.session.add(path)
    db.session.commit()
    return jsonify({'success': True, 'id': path.id})


@bp.route('/api/ftth/paths/<int:path_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_paths_update(path_id):
    path = db.session.get(FTTHFiberPath, path_id)
    if not path:
        return jsonify({'success': False, 'message': 'Path not found'}), 404
    data = request.get_json()
    if 'coordinates' in data:
        path.coordinates = json.dumps(data['coordinates'])
    if 'path_type' in data:
        path.path_type = data['path_type']
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/ftth/paths/<int:path_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_paths_delete(path_id):
    path = db.session.get(FTTHFiberPath, path_id)
    if not path:
        return jsonify({'success': False, 'message': 'Path not found'}), 404
    db.session.delete(path)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/ftth/auto-route', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_auto_route():
    """Auto-route between two coordinates using OSRM public API."""
    data = request.get_json()
    try:  # audit 2026-11: koordinat masuk ke URL → wajib angka valid
        from_lat, from_lng = float(data['from_lat']), float(data['from_lng'])
        to_lat, to_lng = float(data['to_lat']), float(data['to_lng'])
    except (KeyError, TypeError, ValueError):
        return jsonify({'success': False, 'message': 'Koordinat tidak valid'}), 400
    if not (-90 <= from_lat <= 90 and -90 <= to_lat <= 90 and -180 <= from_lng <= 180 and -180 <= to_lng <= 180):
        return jsonify({'success': False, 'message': 'Koordinat di luar jangkauan'}), 400
    from_type, from_id = data.get('from_type', ''), data.get('from_id', 0)
    to_type, to_id = data.get('to_type', ''), data.get('to_id', 0)

    import urllib.request
    import urllib.error
    osrm_url = f'https://router.project-osrm.org/route/v1/driving/{from_lng},{from_lat};{to_lng},{to_lat}?overview=full&geometries=geojson'
    try:
        req = urllib.request.Request(osrm_url, headers={'User-Agent': 'Salfanet-NMS/1.0'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            osrm_data = json.loads(resp.read().decode())
        if osrm_data.get('code') != 'Ok' or not osrm_data.get('routes'):
            return jsonify({'success': False, 'message': 'OSRM routing failed'}), 400
        coords = osrm_data['routes'][0]['geometry']['coordinates']  # [[lng, lat], ...]
        # Convert to [lat, lng] for Leaflet
        latlng_coords = [[c[1], c[0]] for c in coords]
        # Save to DB
        path = FTTHFiberPath(
            from_type=from_type, from_id=from_id,
            to_type=to_type, to_id=to_id,
            coordinates=json.dumps(latlng_coords),
            path_type='auto',
        )
        db.session.add(path)
        db.session.commit()
        return jsonify({'success': True, 'id': path.id, 'coordinates': latlng_coords})
    except urllib.error.URLError as e:
        return jsonify({'success': False, 'message': f'OSRM request failed: {str(e)}'}), 502
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@bp.route('/api/ftth/available-onus', methods=['GET'])
@login_required
def ftth_available_onus():
    olt_id = request.args.get('olt_id', type=int)
    q = ONU.query.filter(~ONU.id.in_(db.session.query(FTTHODPPort.onu_id).filter(FTTHODPPort.onu_id.isnot(None))))
    if olt_id:
        q = q.filter_by(olt_id=olt_id)
    onus = q.order_by(ONU.name).limit(200).all()
    return jsonify({'success': True, 'onus': [{'id': o.id, 'name': o.name, 'serial': o.serial_number, 'onu_id_str': o.onu_id_str, 'olt_id': o.olt_id, 'olt_name': o.olt.name if o.olt else ''} for o in onus]})


def _pon_to_dict(p):
    # Count ONUs on this PON port
    onu_q = ONU.query.filter_by(olt_id=p.olt_id, frame=p.frame, slot=p.slot, port=p.port) if p.olt_id else ONU.query.filter_by(frame=p.frame, slot=p.slot, port=p.port)
    onus = onu_q.all()
    total_onu = len(onus)
    online_onu = sum(1 for o in onus if (o.status or '').lower() == 'online')
    return {
        'id': p.id, 'olt_id': p.olt_id, 'olt_name': p.olt_name,
        'frame': p.frame, 'slot': p.slot, 'port': p.port,
        'pon_name': p.pon_name,
        'otb_id': p.otb_id, 'otb_name': p.otb.name if p.otb else '',
        'otb_core_number': p.otb_core_number,
        'description': p.description or '',
        'total_onu': total_onu,
        'online_onu': online_onu,
        'offline_onu': total_onu - online_onu,
    }


@bp.route('/api/ftth/pon/real/<int:olt_id>', methods=['GET'])
@login_required
def ftth_pon_real_ports(olt_id):
    """Real PON ports already discovered from this OLT (via SNMP/telnet sync,
    stored in OLTPort) — used to populate the "Add PON Port" picker instead
    of making staff type frame/slot/port by hand. Only ports not yet mapped
    into FTTHPonPort are flagged as `already_mapped: false`."""
    import re as _re
    olt = db.session.get(OLT, olt_id)
    if not olt:
        return jsonify({'success': False, 'message': 'OLT not found'}), 404
    mapped_names = {p.pon_name for p in FTTHPonPort.query.filter_by(olt_id=olt_id).all() if p.pon_name}
    ports = OLTPort.query.filter_by(olt_id=olt_id).order_by(OLTPort.port_number).all()
    result = []
    for p in ports:
        m = _re.match(r'(?:gpon|epon)-olt_(\d+)/(\d+)/(\d+)', p.port_name or '')
        frame, slot, port = (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (1, 1, p.port_number)
        result.append({
            'port_name': p.port_name or f'gpon-olt_{frame}/{slot}/{port}',
            'frame': frame, 'slot': slot, 'port': port,
            'onu_count': p.onu_count or 0, 'onu_online': p.onu_online or 0,
            'already_mapped': (p.port_name or '') in mapped_names,
        })
    return jsonify({'success': True, 'olt_name': olt.name, 'ports': result})


@bp.route('/api/ftth/pon', methods=['GET'])
@login_required
def ftth_pon_list():
    q = FTTHPonPort.query
    items = q.order_by(FTTHPonPort.pon_name).all()
    return jsonify({'success': True, 'items': [_pon_to_dict(p) for p in items]})


@bp.route('/api/ftth/pon', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_pon_create():
    d = request.get_json() or {}
    o = FTTHPonPort(
        olt_id=d.get('olt_id'), olt_name=d.get('olt_name', ''),
        frame=d.get('frame', 1), slot=d.get('slot', 1), port=d.get('port', 1),
        pon_name=d.get('pon_name', ''),
        otb_id=d.get('otb_id'), otb_core_number=d.get('otb_core_number', 1),
        description=d.get('description', ''),
    )
    err = ftth_quality.check_pon_core(o.otb_id, o.otb_core_number)
    if err:
        return jsonify({'success': False, 'message': err}), 400
    db.session.add(o)
    db.session.commit()
    return jsonify({'success': True, 'item': _pon_to_dict(o)})


@bp.route('/api/ftth/pon/<int:pon_id>', methods=['PUT'])
@login_required
@permission_required('settings_ip_olts')
def ftth_pon_update(pon_id):
    o = db.session.get(FTTHPonPort, pon_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    old_core = (o.otb_id, o.otb_core_number)
    d = request.get_json() or {}
    for k in ['olt_name', 'pon_name', 'description']:
        if k in d: setattr(o, k, d[k])
    for k in ['frame', 'slot', 'port', 'otb_core_number']:
        if k in d: setattr(o, k, int(d[k]))
    for k in ['olt_id', 'otb_id']:
        if k in d: setattr(o, k, d[k] if d[k] else None)
    if (o.otb_id, o.otb_core_number) != old_core:
        err = ftth_quality.check_pon_core(o.otb_id, o.otb_core_number, me_id=o.id)
        if err:
            db.session.rollback()
            return jsonify({'success': False, 'message': err}), 400
    db.session.commit()
    return jsonify({'success': True, 'item': _pon_to_dict(o)})


@bp.route('/api/ftth/pon/<int:pon_id>', methods=['DELETE'])
@login_required
@permission_required('settings_ip_olts')
def ftth_pon_delete(pon_id):
    o = db.session.get(FTTHPonPort, pon_id)
    if not o: return jsonify({'success': False, 'message': 'Not found'}), 404
    for jc in FTTHJC.query.filter_by(parent_type='pon', parent_id=pon_id).all():
        jc.parent_type = None; jc.parent_id = None
    db.session.delete(o)
    db.session.commit()
    return jsonify({'success': True})


def _export_extra(o):
    return [o.get('feed_source'), o.get('jc_name'), o.get('jc_core_number'), o.get('cable_length_meters'), o.get('cable_attenuation_per_km'),
            o.get('cable_label'), o.get('cable_type'), o.get('cable_cores'), o.get('cable_route'), o.get('node_status'), o.get('installed_at')]


@bp.route('/api/ftth/export.json', methods=['GET'])
@login_required
def ftth_export_json():
    """Backup lengkap infrastruktur FTTH (semua node, port, splice, status core,
    keterangan lapangan) dalam satu JSON — untuk arsip/migrasi."""
    from flask import Response
    import json as _json
    payload = {
        'version': 3,
        'exported_at': utc_iso(datetime.now(timezone.utc)),
        'pon_ports': [_pon_to_dict(p) for p in FTTHPonPort.query.all()],
        'otbs': [_otb_to_dict(o) for o in FTTHOTB.query.all()],
        'jcs': [_jc_to_dict(j) for j in FTTHJC.query.all()],
        'odcs': [_odc_to_dict(o) for o in FTTHODC.query.all()],
        'odps': [_odp_to_dict(o) for o in FTTHODP.query.all()],
        'odp_ports': [_odp_port_to_dict(p) for p in FTTHODPPort.query.all()],
        'fiber_cores': [_fiber_core_to_dict(c) for c in FTTHFiberCore.query.all()],
        'photos': {f'{k}:{nid}': ftth_photos.list_photos(k, nid)
                   for k, model in (('otb', FTTHOTB), ('odc', FTTHODC), ('odp', FTTHODP), ('jc', FTTHJC))
                   for nid in [r.id for r in model.query.all()] if ftth_photos.list_photos(k, nid)},
    }
    resp = Response(_json.dumps(payload, ensure_ascii=False, indent=1, default=str), mimetype='application/json')
    resp.headers['Content-Disposition'] = 'attachment; filename=ftth_infrastructure.json'
    return resp


@bp.route('/api/ftth/export', methods=['GET'])
@login_required
def ftth_export():
    data = {
        'pon_ports': [], 'otbs': [], 'odcs': [], 'odps': [], 'odp_ports': [],
    }
    for p in FTTHPonPort.query.all():
        data['pon_ports'].append(_pon_to_dict(p))
    for o in FTTHOTB.query.all():
        data['otbs'].append(_otb_to_dict(o))
    for o in FTTHODC.query.all():
        data['odcs'].append(_odc_to_dict(o))
    for o in FTTHODP.query.all():
        data['odps'].append(_odp_to_dict(o))
    for p in FTTHODPPort.query.all():
        data['odp_ports'].append(_odp_port_to_dict(p))
    from io import StringIO
    import csv
    si = StringIO()
    writer = csv.writer(si)
    # Write as structured CSV with sections
    writer.writerow(['=== PON PORTS ==='])
    writer.writerow(['id', 'olt_name', 'frame', 'slot', 'port', 'pon_name', 'otb_name', 'otb_core_number', 'description'])
    for p in data['pon_ports']:
        writer.writerow([p['id'], p['olt_name'], p['frame'], p['slot'], p['port'], p['pon_name'], p['otb_name'], p['otb_core_number'], p['description']])
    writer.writerow([])
    writer.writerow(['=== OTB/ODF ==='])
    writer.writerow(['id', 'name', 'type', 'model', 'location', 'latitude', 'longitude', 'total_cores', 'description', 'feed_source', 'jc_name', 'jc_core_number', 'cable_length_meters', 'cable_attenuation_per_km', 'cable_label', 'cable_type', 'cable_cores', 'cable_route', 'node_status', 'installed_at'])
    for o in data['otbs']:
        writer.writerow([o['id'], o['name'], o['type'], o['model'], o['location'], o['latitude'], o['longitude'], o['total_cores'], o['description']] + _export_extra(o))
    writer.writerow([])
    writer.writerow(['=== ODC ==='])
    writer.writerow(['id', 'name', 'model', 'location', 'latitude', 'longitude', 'otb_name', 'otb_core_number', 'total_cores', 'splitter_model', 'description', 'feed_source', 'jc_name', 'jc_core_number', 'cable_length_meters', 'cable_attenuation_per_km', 'cable_label', 'cable_type', 'cable_cores', 'cable_route', 'node_status', 'installed_at', 'splitter_ratio_type', 'splitter_tap_loss_db', 'splitter_through_loss_db'])
    for o in data['odcs']:
        writer.writerow([o['id'], o['name'], o['model'], o['location'], o['latitude'], o['longitude'], o['otb_name'], o['otb_core_number'], o['total_cores'], o['splitter_model'], o['description']] + _export_extra(o) + [o.get('splitter_ratio_type'), o.get('splitter_tap_loss_db'), o.get('splitter_through_loss_db')])
    writer.writerow([])
    writer.writerow(['=== ODP ==='])
    writer.writerow(['id', 'name', 'model', 'location', 'latitude', 'longitude', 'odc_name', 'odc_core_number', 'total_ports', 'splitter_model', 'description', 'feed_source', 'jc_name', 'jc_core_number', 'cable_length_meters', 'cable_attenuation_per_km', 'cable_label', 'cable_type', 'cable_cores', 'cable_route', 'node_status', 'installed_at', 'splitter_ratio_type', 'splitter_tap_loss_db', 'splitter_through_loss_db', 'parent_odp_port_id'])
    for o in data['odps']:
        writer.writerow([o['id'], o['name'], o['model'], o['location'], o['latitude'], o['longitude'], o['odc_name'], o['odc_core_number'], o['total_ports'], o['splitter_model'], o['description']] + _export_extra(o) + [o.get('splitter_ratio_type'), o.get('splitter_tap_loss_db'), o.get('splitter_through_loss_db'), o.get('parent_odp_port_id')])
    writer.writerow([])
    writer.writerow(['=== ODP PORTS ==='])
    writer.writerow(['id', 'odp_id', 'port_number', 'status', 'customer_name', 'customer_phone', 'onu_name', 'onu_serial', 'description', 'feed_source', 'jc_name', 'jc_core_number', 'cable_length_meters', 'cable_attenuation_per_km'])
    for p in data['odp_ports']:
        writer.writerow([p['id'], p['odp_id'], p['port_number'], p['status'], p['customer_name'], p['customer_phone'], p['onu_name'], p['onu_serial'], p['description'],
                         p.get('feed_source'), p.get('jc_name'), p.get('jc_core_number'), p.get('cable_length_meters'), p.get('cable_attenuation_per_km')])
    # Bagian tambahan (tahap 3) — diabaikan oleh import lama, berguna untuk arsip/migrasi
    writer.writerow([])
    writer.writerow(['=== JC ==='])
    writer.writerow(['id', 'name', 'closure_type', 'location', 'latitude', 'longitude', 'total_cores', 'parent_type', 'parent_name', 'description', 'cable_length_meters', 'cable_attenuation_per_km', 'cable_label', 'cable_type', 'cable_cores', 'cable_route', 'node_status', 'installed_at'])
    for j in FTTHJC.query.order_by(FTTHJC.name).all():
        o = _jc_to_dict(j)
        writer.writerow([o['id'], o['name'], o['closure_type'], o['location'], o['latitude'], o['longitude'], o['total_cores'], o['parent_type'], o['parent_name'], o['description'],
                         o.get('cable_length_meters'), o.get('cable_attenuation_per_km'), o['cable_label'], o['cable_type'], o['cable_cores'], o['cable_route'], o['node_status'], o['installed_at']])
    writer.writerow([])
    writer.writerow(['=== JC SPLICES ==='])
    writer.writerow(['jc_name', 'core_in', 'core_out', 'tube_in_label', 'tube_out_label', 'label'])
    jc_names = {j.id: j.name for j in FTTHJC.query.all()}
    for sp in FTTHJCSplice.query.order_by(FTTHJCSplice.jc_id, FTTHJCSplice.core_out).all():
        writer.writerow([jc_names.get(sp.jc_id, ''), sp.core_in, sp.core_out, sp.tube_in_label or '', sp.tube_out_label or '', sp.label or ''])
    writer.writerow([])
    writer.writerow(['=== FIBER CORES ==='])
    writer.writerow(['owner_type', 'owner_name', 'core_number', 'status', 'assigned_to_type', 'assigned_to_id', 'attenuation_db', 'notes'])
    owner_names = {('otb', o.id): o.name for o in FTTHOTB.query.all()}
    owner_names.update({('odc', o.id): o.name for o in FTTHODC.query.all()})
    owner_names.update({('jc', k): v for k, v in jc_names.items()})
    for c in FTTHFiberCore.query.filter(FTTHFiberCore.status != 'available').order_by(FTTHFiberCore.owner_type, FTTHFiberCore.owner_id, FTTHFiberCore.core_number).all():
        writer.writerow([c.owner_type, owner_names.get((c.owner_type, c.owner_id), ''), c.core_number, c.status, c.assigned_to_type or '', c.assigned_to_id or '', c.attenuation_db, c.notes or ''])
    from flask import Response
    resp = Response(si.getvalue(), mimetype='text/csv')
    resp.headers['Content-Disposition'] = 'attachment; filename=ftth_infrastructure.csv'
    return resp


@bp.route('/api/ftth/import', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def ftth_import():
    import csv as csv_mod
    from io import StringIO
    file = request.files.get('file')
    if not file:
        return jsonify({'success': False, 'message': 'No file uploaded'}), 400
    content = file.read().decode('utf-8')
    reader = csv_mod.reader(StringIO(content))
    rows = list(reader)
    section = None
    imported = {'pon_ports': 0, 'otbs': 0, 'odcs': 0, 'odps': 0, 'odp_ports': 0}
    # Build name→id maps for linking
    otb_map = {o.name: o.id for o in FTTHOTB.query.all()}
    odc_map = {o.name: o.id for o in FTTHODC.query.all()}
    odp_map = {o.name: o.id for o in FTTHODP.query.all()}
    i = 0
    while i < len(rows):
        row = rows[i]
        if not row:
            i += 1
            continue
        if row[0].startswith('==='):
            section = row[0].strip('= ').strip()
            i += 1  # skip header row
            i += 1  # skip column names row
            continue
        try:
            if section == 'PON PORTS' and len(row) >= 9:
                o = FTTHPonPort(olt_name=row[1], frame=int(row[2] or 1), slot=int(row[3] or 1),
                                port=int(row[4] or 1), pon_name=row[5],
                                otb_id=otb_map.get(row[6]), otb_core_number=int(row[7] or 1),
                                description=row[8])
                db.session.add(o)
                imported['pon_ports'] += 1
            elif section == 'OTB/ODF' and len(row) >= 9:
                o = FTTHOTB(name=row[1], type=row[2] or 'otb', model=row[3], location=row[4],
                            latitude=float(row[5]) if row[5] and row[5] != 'None' else None,
                            longitude=float(row[6]) if row[6] and row[6] != 'None' else None,
                            total_cores=int(row[7] or 12), description=row[8])
                db.session.add(o)
                db.session.flush()
                otb_map[o.name] = o.id
                imported['otbs'] += 1
            elif section == 'ODC' and len(row) >= 11:
                o = FTTHODC(name=row[1], model=row[2], location=row[3],
                            latitude=float(row[4]) if row[4] and row[4] != 'None' else None,
                            longitude=float(row[5]) if row[5] and row[5] != 'None' else None,
                            otb_id=otb_map.get(row[6]), otb_core_number=int(row[7] or 1),
                            total_cores=int(row[8] or 8), splitter_model=row[9], description=row[10])
                db.session.add(o)
                db.session.flush()
                odc_map[o.name] = o.id
                imported['odcs'] += 1
            elif section == 'ODP' and len(row) >= 11:
                o = FTTHODP(name=row[1], model=row[2], location=row[3],
                            latitude=float(row[4]) if row[4] and row[4] != 'None' else None,
                            longitude=float(row[5]) if row[5] and row[5] != 'None' else None,
                            odc_id=odc_map.get(row[6]), odc_core_number=int(row[7] or 1),
                            total_ports=int(row[8] or 8), splitter_model=row[9], description=row[10])
                db.session.add(o)
                db.session.flush()
                odp_map[o.name] = o.id
                # Auto-create ports
                for pi in range(1, o.total_ports + 1):
                    db.session.add(FTTHODPPort(odp_id=o.id, port_number=pi, status='available'))
                imported['odps'] += 1
            elif section == 'ODP PORTS' and len(row) >= 9:
                # Only import if odp_id resolves
                odp_id = int(row[1]) if row[1] and row[1].isdigit() else None
                if odp_id:
                    p = FTTHODPPort(odp_id=odp_id, port_number=int(row[2] or 1),
                                    status=row[3] or 'available', customer_name=row[4],
                                    customer_phone=row[5], description=row[8])
                    db.session.add(p)
                    imported['odp_ports'] += 1
        except Exception as ex:
            logger.warning(f"Import row error: {ex}, row: {row}")
        i += 1
    db.session.commit()
    return jsonify({'success': True, 'imported': imported})


# ─── Fase 4: ONU map pin lock/unlock + Google Maps link parser ───

@bp.route('/api/onu/<int:onu_id>/map-lock', methods=['POST'])
@login_required
def onu_map_lock(onu_id):
    """Lock/unlock an ONU's map pin position."""
    if not current_user.has_permission('configure_onu'):
        return jsonify({'success': False, 'message': 'Permission denied: configure_onu'}), 403
    onu = db.session.get(ONU, onu_id)
    if not onu:
        return jsonify({'success': False, 'message': 'ONU not found'}), 404
    data = request.get_json() or {}
    onu.map_locked = bool(data.get('locked', True))
    db.session.commit()
    log_action('map_lock' if onu.map_locked else 'map_unlock', 'onu',
               target=str(onu_id), detail=f'locked={onu.map_locked}')
    return jsonify({'success': True, 'map_locked': onu.map_locked})


@bp.route('/api/ftth/parse-maps-link', methods=['POST'])
@login_required
def parse_maps_link():
    """Parse a Google Maps URL or paste-text to extract lat/lng.
    Accepts: 'https://maps.google.com/?q=-6.2,106.8', 'https://maps.app.goo.gl/...'
    (server-side can't resolve short links without HTTP follow — client should
    expand them first), or raw '@-6.2,106.8,15z' coords, or 'lat,lng' text."""
    import re
    data = request.get_json() or {}
    text = (data.get('text') or '').strip()
    if not text:
        return jsonify({'success': False, 'message': 'No text provided'}), 400
    # Try multiple patterns
    patterns = [
        r'@(-?\d+\.?\d*),(-?\d+\.?\d*)',          # @lat,lng
        r'q=(-?\d+\.?\d*),(-?\d+\.?\d*)',          # ?q=lat,lng
        r'll=(-?\d+\.?\d*),(-?\d+\.?\d*)',         # ?ll=lat,lng
        r'center=(-?\d+\.?\d*),(-?\d+\.?\d*)',     # ?center=lat,lng
        r'(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)',  # raw lat,lng (allow space)
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            lat = float(m.group(1))
            lng = float(m.group(2))
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                return jsonify({'success': True, 'lat': lat, 'lng': lng})
    return jsonify({'success': False, 'message': 'Tidak dapat menemukan koordinat. Format: lat,lng atau URL Google Maps.'})


@bp.route('/api/ftth/map/onu-pins', methods=['GET'])
@login_required
def onu_pins_lightweight():
    """Lightweight payload — only ONU pins for map rendering (no OLT/ODP/ODC).
    Used when map needs to re-render pins frequently without full /api/ftth/map."""
    pins = []
    for o in ONU.query.filter(ONU.latitude.isnot(None), ONU.longitude.isnot(None)).all():
        pins.append({
            'id': o.id, 'lat': o.latitude, 'lng': o.longitude,
            'status': o.status, 'name': o.name or o.serial_number or o.onu_id_str,
            'map_locked': bool(o.map_locked),
        })
    return jsonify({'success': True, 'pins': pins})
