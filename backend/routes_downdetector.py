"""API Down Detector + DNS Monitor.

GET  /api/downdetector/overview            ringkasan realtime (view_dashboard)
GET  /api/downdetector/targets/<id>/history?hours=1
POST /api/downdetector/targets             tambah target  (settings_ip_olts)
PUT/DELETE /api/downdetector/targets/<id>  ubah / hapus (bawaan hanya bisa dinonaktifkan)
PUT  /api/downdetector/settings            interval, ambang, retensi
POST /api/downdetector/run                 cek sekarang
GET  /api/dnsmon/overview
POST /api/dnsmon/resolvers, DELETE /api/dnsmon/resolvers/<id>
POST /api/dnsmon/domains,   DELETE /api/dnsmon/domains/<id>
"""
import logging
from datetime import timedelta

from flask import Blueprint, jsonify, request

import downdetector as dd
from helpers import log_action, permission_required
from models import (db, DdCheck, DdState, DdTarget, DnsCheck, DnsDomain, DnsResolver, MikrotikDevice)

bp = Blueprint('downdetector', __name__)
logger = logging.getLogger(__name__)

CATEGORIES = {'social', 'video', 'messaging', 'search', 'game', 'cloud', 'shop', 'custom'}
MAX_TARGETS, MAX_DOMAINS, MAX_RESOLVERS = 60, 40, 12


def _err(msg, code=400):
    return jsonify({'success': False, 'message': msg}), code


def _spark(rows, n=40):
    """Titik terakhir (lama → baru): latensi ms, None = gagal."""
    return [(r.latency_ms if r.ok else None) for r in rows[-n:]]


def _sources():
    return [{'source': 'nms', 'name': 'Server NMS'}] + [
        {'source': f'mt:{d.id}', 'name': d.name}
        for d in MikrotikDevice.query.filter_by(enabled=True).order_by(MikrotikDevice.name).all()]


@bp.route('/api/downdetector/overview', methods=['GET'])
@permission_required('view_dashboard')
def dd_overview():
    dd.ensure_seed()
    s = dd.settings()
    sources = _sources()
    targets = DdTarget.query.order_by(DdTarget.sort, DdTarget.id).all()
    states = {}
    for st in DdState.query.all():
        states.setdefault(st.target_id, {})[st.source] = st
    since = dd._now() - timedelta(minutes=30)
    recent = {}
    for c in DdCheck.query.filter(DdCheck.ts >= since).order_by(DdCheck.ts).all():
        recent.setdefault((c.target_id, c.source), []).append(c)
    out = []
    for t in targets:
        tstates = states.get(t.id, {})
        per = {}
        for src in sources:
            st = tstates.get(src['source'])
            if st is None:
                continue
            per[src['source']] = {
                'status': st.status, 'latency_ms': st.latency_ms, 'detail': st.detail or '',
                'since': st.since.isoformat() + 'Z' if st.since else None,
                'spark': _spark(recent.get((t.id, src['source']), [])),
            }
        out.append({'id': t.id, 'key': t.key, 'name': t.name, 'host': t.host, 'category': t.category,
                    'enabled': bool(t.enabled), 'builtin': bool(t.builtin), 'check_http': bool(t.check_http),
                    'check_icmp': bool(t.check_icmp),
                    'verdict': dd.verdict({k: v['status'] for k, v in per.items()}) if t.enabled else 'off',
                    'sources': per})
    active = [t for t in out if t['enabled']]
    return jsonify({'success': True, 'settings': s, 'sources': sources, 'targets': out,
                    'summary': {'total': len(active),
                                'down': sum(1 for t in active if t['verdict'] == 'down'),
                                'isp_issue': sum(1 for t in active if t['verdict'] == 'isp_issue'),
                                'slow': sum(1 for t in active if t['verdict'] in ('slow', 'degraded')),
                                'ok': sum(1 for t in active if t['verdict'] == 'ok')},
                    'server_time': dd._now().isoformat() + 'Z'})


@bp.route('/api/downdetector/targets/<int:tid>/history', methods=['GET'])
@permission_required('view_dashboard')
def dd_history(tid):
    hours = max(1, min(request.args.get('hours', 1, type=int) or 1, 48))
    t = db.session.get(DdTarget, tid)
    if not t:
        return _err('Target tidak ditemukan', 404)
    since = dd._now() - timedelta(hours=hours)
    rows = (DdCheck.query.filter(DdCheck.target_id == tid, DdCheck.ts >= since)
            .order_by(DdCheck.ts).limit(5000).all())
    series = {}
    for r in rows:
        series.setdefault(r.source, []).append({'ts': r.ts.isoformat() + 'Z', 'ok': bool(r.ok),
                                                'ms': r.latency_ms, 'detail': r.detail or ''})
    return jsonify({'success': True, 'target': {'id': t.id, 'name': t.name, 'host': t.host},
                    'sources': _sources(), 'series': series})


def _target_fields(d, t=None):
    """Validasi; kembalikan (dict, error)."""
    out = {}
    if 'name' in d or t is None:
        name = str(d.get('name') or '').strip()
        if not 1 <= len(name) <= 80:
            return None, 'Nama wajib diisi (maks 80 karakter)'
        out['name'] = name
    if 'host' in d or t is None:
        host = dd.valid_host(str(d.get('host') or ''))
        if not host:
            return None, 'Host harus nama domain publik yang valid (mis. www.contoh.com), bukan IP/localhost'
        out['host'] = host
    if 'category' in d:
        if d['category'] not in CATEGORIES:
            return None, 'Kategori tidak dikenal'
        out['category'] = d['category']
    for k in ('check_http', 'check_icmp', 'enabled'):
        if k in d:
            if not isinstance(d[k], bool):
                return None, f'{k} harus true/false'
            out[k] = d[k]
    return out, None


@bp.route('/api/downdetector/targets', methods=['POST'])
@permission_required('settings_ip_olts')
def dd_target_add():
    d = request.get_json(silent=True) or {}
    f, e = _target_fields(d)
    if e:
        return _err(e)
    if DdTarget.query.count() >= MAX_TARGETS:
        return _err(f'Maksimal {MAX_TARGETS} target')
    if DdTarget.query.filter_by(host=f['host']).first():
        return _err('Host itu sudah dipantau')
    n = (db.session.query(db.func.max(DdTarget.id)).scalar() or 0) + 1
    t = DdTarget(key=f'custom-{n}', category=f.get('category', 'custom'), builtin=False, sort=500 + n,
                 name=f['name'], host=f['host'], check_http=f.get('check_http', True),
                 check_icmp=f.get('check_icmp', True), enabled=f.get('enabled', True))
    db.session.add(t)
    db.session.commit()
    log_action('dd_target_add', 'downdetector', t.host)
    return jsonify({'success': True, 'id': t.id})


@bp.route('/api/downdetector/targets/<int:tid>', methods=['PUT', 'DELETE'])
@permission_required('settings_ip_olts')
def dd_target_edit(tid):
    t = db.session.get(DdTarget, tid)
    if not t:
        return _err('Target tidak ditemukan', 404)
    if request.method == 'DELETE':
        if t.builtin:
            return _err('Target bawaan tidak bisa dihapus; nonaktifkan saja')
        DdCheck.query.filter_by(target_id=t.id).delete()
        DdState.query.filter_by(target_id=t.id).delete()
        db.session.delete(t)
        db.session.commit()
        log_action('dd_target_delete', 'downdetector', t.host)
        return jsonify({'success': True})
    f, e = _target_fields(request.get_json(silent=True) or {}, t)
    if e:
        return _err(e)
    if t.builtin:
        f.pop('host', None)   # host target bawaan tetap
    if 'host' in f and f['host'] != t.host and DdTarget.query.filter_by(host=f['host']).first():
        return _err('Host itu sudah dipantau')
    for k, v in f.items():
        setattr(t, k, v)
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/downdetector/settings', methods=['PUT'])
@permission_required('settings_ip_olts')
def dd_settings():
    ok, msg = dd.save_settings(request.get_json(silent=True) or {})
    if not ok:
        db.session.rollback()
        return _err(msg)
    db.session.commit()
    return jsonify({'success': True, 'settings': dd.settings()})


@bp.route('/api/downdetector/run', methods=['POST'])
@permission_required('settings_ip_olts')
def dd_run():
    res = dd.run_cycle()
    if res.get('skipped'):
        return jsonify({'success': True, 'skipped': True, 'message': 'Pengecekan sedang berjalan'})
    return jsonify({'success': True, **res})


# ---------------------------------------------------------------------------
# DNS Monitor
# ---------------------------------------------------------------------------
def _resolver_list():
    rows = [{'id': r.id, 'name': r.name, 'ip': r.ip, 'kind': r.kind, 'enabled': bool(r.enabled),
             'builtin': bool(r.builtin)} for r in DnsResolver.query.order_by(DnsResolver.id).all()]
    for d in MikrotikDevice.query.filter_by(enabled=True).order_by(MikrotikDevice.name).all():
        if dd.valid_resolver_ip(d.host):
            rows.append({'id': None, 'name': f'{d.name} (MikroTik)', 'ip': d.host, 'kind': 'router',
                         'enabled': True, 'builtin': True})
    return rows


@bp.route('/api/dnsmon/overview', methods=['GET'])
@permission_required('view_dashboard')
def dns_overview():
    dd.ensure_seed()
    s = dd.settings()
    resolvers = _resolver_list()
    domains = [{'id': x.id, 'domain': x.domain, 'enabled': bool(x.enabled), 'builtin': bool(x.builtin)}
               for x in DnsDomain.query.order_by(DnsDomain.id).all()]
    since = dd._now() - timedelta(minutes=30)
    recent = {}
    for c in DnsCheck.query.filter(DnsCheck.ts >= since).order_by(DnsCheck.ts).all():
        recent.setdefault((c.resolver, c.domain), []).append(c)
    cells = {}
    for (ip, dom), rows in recent.items():
        last = rows[-1]
        cells[f'{ip}|{dom}'] = {
            'ok': bool(last.ok), 'ms': last.latency_ms, 'rcode': last.rcode, 'answers': last.answers,
            'flag': last.flag, 'detail': last.detail or '', 'ts': last.ts.isoformat() + 'Z',
            'slow': bool(last.ok and last.latency_ms is not None and last.latency_ms > s['dns_slow_ms']),
            'spark': [(r.latency_ms if r.ok else None) for r in rows[-30:]]}
    per_resolver = {}
    for r in resolvers:
        mine = [c for k, c in cells.items() if k.startswith(r['ip'] + '|')]
        lat = [c['ms'] for c in mine if c['ok'] and c['ms'] is not None]
        per_resolver[r['ip']] = {'checked': len(mine), 'failed': sum(1 for c in mine if not c['ok']),
                                 'suspect': sum(1 for c in mine if c['flag']),
                                 'avg_ms': round(sum(lat) / len(lat), 1) if lat else None}
    return jsonify({'success': True, 'settings': s, 'resolvers': resolvers, 'domains': domains,
                    'cells': cells, 'resolver_stats': per_resolver, 'server_time': dd._now().isoformat() + 'Z'})


@bp.route('/api/dnsmon/resolvers', methods=['POST'])
@permission_required('settings_ip_olts')
def dns_resolver_add():
    d = request.get_json(silent=True) or {}
    ip = dd.valid_resolver_ip(str(d.get('ip') or ''))
    name = str(d.get('name') or '').strip()
    if not ip:
        return _err('IP resolver tidak valid (IPv4 unicast; bukan loopback/link-local)')
    if not 1 <= len(name) <= 80:
        return _err('Nama wajib diisi (maks 80 karakter)')
    kind = d.get('kind') if d.get('kind') in ('public', 'isp', 'custom') else 'custom'
    if DnsResolver.query.count() >= MAX_RESOLVERS:
        return _err(f'Maksimal {MAX_RESOLVERS} resolver')
    if DnsResolver.query.filter_by(ip=ip).first():
        return _err('Resolver itu sudah ada')
    db.session.add(DnsResolver(name=name, ip=ip, kind=kind))
    db.session.commit()
    log_action('dns_resolver_add', 'downdetector', ip)
    return jsonify({'success': True})


@bp.route('/api/dnsmon/resolvers/<int:rid>', methods=['PUT', 'DELETE'])
@permission_required('settings_ip_olts')
def dns_resolver_edit(rid):
    r = db.session.get(DnsResolver, rid)
    if not r:
        return _err('Resolver tidak ditemukan', 404)
    if request.method == 'DELETE':
        if r.builtin:
            return _err('Resolver bawaan tidak bisa dihapus; nonaktifkan saja')
        DnsCheck.query.filter_by(resolver=r.ip).delete()
        db.session.delete(r)
    else:
        d = request.get_json(silent=True) or {}
        if 'enabled' in d:
            if not isinstance(d['enabled'], bool):
                return _err('enabled harus true/false')
            r.enabled = d['enabled']
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/dnsmon/domains', methods=['POST'])
@permission_required('settings_ip_olts')
def dns_domain_add():
    host = dd.valid_host(str((request.get_json(silent=True) or {}).get('domain') or ''))
    if not host:
        return _err('Domain tidak valid')
    if DnsDomain.query.count() >= MAX_DOMAINS:
        return _err(f'Maksimal {MAX_DOMAINS} domain')
    if DnsDomain.query.filter_by(domain=host).first():
        return _err('Domain itu sudah ada')
    db.session.add(DnsDomain(domain=host))
    db.session.commit()
    return jsonify({'success': True})


@bp.route('/api/dnsmon/domains/<int:did>', methods=['PUT', 'DELETE'])
@permission_required('settings_ip_olts')
def dns_domain_edit(did):
    x = db.session.get(DnsDomain, did)
    if not x:
        return _err('Domain tidak ditemukan', 404)
    if request.method == 'DELETE':
        if x.builtin:
            return _err('Domain bawaan tidak bisa dihapus; nonaktifkan saja')
        DnsCheck.query.filter_by(domain=x.domain).delete()
        db.session.delete(x)
    else:
        d = request.get_json(silent=True) or {}
        if 'enabled' in d:
            if not isinstance(d['enabled'], bool):
                return _err('enabled harus true/false')
            x.enabled = d['enabled']
    db.session.commit()
    return jsonify({'success': True})
