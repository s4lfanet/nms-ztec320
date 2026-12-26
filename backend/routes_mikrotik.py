"""Mikrotik RouterOS integration — PPPoE/link-state monitoring.

Endpoints:
  GET/POST        /api/mikrotik            list / create device
  PUT/DELETE      /api/mikrotik/<id>       update / delete device
  POST            /api/mikrotik/<id>/test  test connection (live RouterOS query)
  GET             /api/mikrotik/link-state live OnuLinkState map {onu_id: {...}}
  POST            /api/onu/<id>/ping       on-demand ping for one ONU's client IP

Credentials are stored server-side only — the api_password is NEVER returned
to the frontend (masked as '' / kept when left blank on update).
"""
import logging
from datetime import datetime, timezone, timedelta

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from helpers import log_action, permission_required, super_admin_required
from models import db, MikrotikDevice, ONU, OLT, OnuLinkState
from routeros_client import RouterOSClient

bp = Blueprint('mikrotik', __name__)
logger = logging.getLogger(__name__)


def _dev_to_dict(d):
    return {
        'id': d.id,
        'name': d.name,
        'host': d.host,
        'api_mode': d.api_mode,
        'api_port': d.api_port,
        'api_ssl': bool(d.api_ssl),
        'api_user': d.api_user,
        'has_password': bool(d.api_password),
        'enabled': bool(d.enabled),
        'ping_enabled': bool(d.ping_enabled),
        'ping_batch': d.ping_batch,
        'ping_source': d.ping_source or 'mikrotik',
        'cpu_load': d.cpu_load, 'mem_used_pct': d.mem_used_pct, 'temperature': d.temperature,
        'ros_uptime': d.ros_uptime or '', 'ros_version': d.ros_version or '', 'board': d.board or '',
        'health_at': d.health_at.isoformat() + 'Z' if d.health_at else None,
        'last_ok': bool(d.last_ok),
        'last_error': d.last_error or '',
        'last_polled_at': d.last_polled_at.isoformat() + 'Z' if d.last_polled_at else None,
    }


@bp.route('/api/mikrotik', methods=['GET'])
@permission_required('settings_ip_olts')
def list_devices():
    rows = MikrotikDevice.query.order_by(MikrotikDevice.name).all()
    return jsonify({'success': True, 'devices': [_dev_to_dict(d) for d in rows]})


@bp.route('/api/mikrotik', methods=['POST'])
@permission_required('settings_ip_olts')
def create_device():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    host = (data.get('host') or '').strip()
    if not name or not host:
        return jsonify({'success': False, 'message': 'Nama dan host wajib diisi'}), 400
    d = MikrotikDevice(
        name=name, host=host,
        api_mode=(data.get('api_mode') or 'api').lower(),
        api_port=int(data.get('api_port') or 8728),
        api_ssl=bool(data.get('api_ssl')),
        api_user=(data.get('api_user') or '').strip(),
        api_password=data.get('api_password') or '',
        enabled=bool(data.get('enabled', True)),
        ping_enabled=bool(data.get('ping_enabled', True)),
        ping_batch=max(1, int(data.get('ping_batch') or 25)),
        ping_source='vps' if data.get('ping_source') == 'vps' else 'mikrotik',
    )
    db.session.add(d)
    db.session.commit()
    log_action('mikrotik_add', 'settings', target=name,
               detail=f'{host}:{d.api_port} mode={d.api_mode}')
    return jsonify({'success': True, 'device': _dev_to_dict(d)})


@bp.route('/api/mikrotik/<int:dev_id>', methods=['PUT'])
@permission_required('settings_ip_olts')
def update_device(dev_id):
    d = db.session.get(MikrotikDevice, dev_id)
    if not d:
        return jsonify({'success': False, 'message': 'Device tidak ditemukan'}), 404
    data = request.get_json(silent=True) or {}
    for f in ('name', 'host', 'api_user'):
        if f in data:
            setattr(d, f, (data[f] or '').strip())
    if 'api_mode' in data:
        d.api_mode = (data['api_mode'] or 'api').lower()
    if 'api_port' in data:
        d.api_port = int(data['api_port'] or d.api_port)
    for f in ('api_ssl', 'enabled', 'ping_enabled'):
        if f in data:
            setattr(d, f, bool(data[f]))
    if 'ping_batch' in data:
        d.ping_batch = max(1, int(data['ping_batch'] or d.ping_batch))
    if 'ping_source' in data:
        d.ping_source = 'vps' if data['ping_source'] == 'vps' else 'mikrotik'
    # blank password = keep existing; explicit non-empty = replace
    if data.get('api_password'):
        d.api_password = data['api_password']
    db.session.commit()
    log_action('mikrotik_update', 'settings', target=d.name, detail=f'{d.host}')
    return jsonify({'success': True, 'device': _dev_to_dict(d)})


@bp.route('/api/mikrotik/<int:dev_id>', methods=['DELETE'])
@permission_required('settings_ip_olts')
def delete_device(dev_id):
    d = db.session.get(MikrotikDevice, dev_id)
    if not d:
        return jsonify({'success': False, 'message': 'Device tidak ditemukan'}), 404
    OnuLinkState.query.filter_by(mikrotik_id=dev_id).update({'mikrotik_id': None})
    from models import PppoeSessionEvent
    PppoeSessionEvent.query.filter_by(mikrotik_id=dev_id).update({'mikrotik_id': None})
    db.session.delete(d)
    db.session.commit()
    log_action('mikrotik_delete', 'settings', target=d.name)
    return jsonify({'success': True})


@bp.route('/api/mikrotik/<int:dev_id>/test', methods=['POST'])
@permission_required('settings_ip_olts')
def test_device(dev_id):
    d = db.session.get(MikrotikDevice, dev_id)
    if not d:
        return jsonify({'success': False, 'message': 'Device tidak ditemukan'}), 404
    try:
        with RouterOSClient(d.host, d.api_mode, d.api_port, d.api_ssl,
                            d.api_user, d.api_password, timeout=8) as cli:
            identity = cli.get_identity()
            sessions = cli.get_pppoe_active() or []
        d.last_ok, d.last_error = True, ''
        d.last_polled_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.commit()
        return jsonify({'success': True, 'identity': identity,
                        'active_sessions': len(sessions)})
    except Exception as e:
        d.last_ok, d.last_error = False, str(e)[:300]
        db.session.commit()
        return jsonify({'success': False, 'message': str(e)[:300]})


def _state_to_dict(s):
    return {
        'link_state': s.link_state,
        'pppoe_user': s.pppoe_user,
        'pppoe_ip': s.pppoe_ip,
        'session_up': bool(s.session_up),
        'session_uptime': s.session_uptime,
        'rtt_ms': s.rtt_ms,
        'loss_pct': s.loss_pct,
        'checked_at': s.checked_at.isoformat() + 'Z' if s.checked_at else None,
        'ping_checked_at': s.ping_checked_at.isoformat() + 'Z' if s.ping_checked_at else None,
    }


@bp.route('/api/mikrotik/mac-match', methods=['GET'])
@login_required
@permission_required('settings_ip_olts')
def mac_match_preview():
    """Preview: match active PPPoE sessions to non-ZTE ONUs by caller-id MAC.

    ?strip=N (0-3) drops the last N MAC octets on both sides before comparing.
    ?offset=N (0-64) compares MACs as numbers: |session MAC - ONU MAC| <= N
    within the same OUI (CPE WAN MAC = ONU MAC + small offset, also across
    octet boundaries). Nearest ONU is reported; ties / several sessions on one
    ONU are flagged ambiguous. Only unambiguous matches are marked eligible.
    See mac_match.py.
    """
    import link_state_poller as lsp
    def _int_arg(name, hi):
        try:
            return min(hi, max(0, int(request.args.get(name) or 0)))
        except (TypeError, ValueError):
            return 0
    strip, offset = _int_arg('strip', 3), _int_arg('offset', 64)
    only_unnamed = request.args.get('unnamed', '1') == '1'

    sessions, dev_errors = [], []
    for dev in MikrotikDevice.query.filter_by(enabled=True).all():
        try:
            with RouterOSClient(dev.host, dev.api_mode, dev.api_port, dev.api_ssl,
                                dev.api_user, dev.api_password, timeout=15) as cli:
                for s in cli.get_pppoe_active() or []:
                    sessions.append({'name': s.get('name', ''),
                                     'caller_id': s.get('caller-id', ''),
                                     'address': s.get('address', ''),
                                     'uptime': s.get('uptime', ''),
                                     'device': dev.name})
        except Exception as e:
            dev_errors.append(f'{dev.name}: {str(e)[:120]}')

    olt_vendor = {o.id: (o.vendor or 'zte') for o in OLT.query.all()}
    onus = [o for o in ONU.query.all()
            if olt_vendor.get(o.olt_id) != 'zte' and lsp._norm_mac(o.serial_number)]
    if only_unnamed:
        onus = [o for o in onus if not lsp._name_is_usable(o.name)]

    from mac_match import match_sessions
    onu_by_id = {o.id: o for o in onus}
    found, collisions = match_sessions(
        sessions, [(o.id, o.serial_number) for o in onus], strip=strip, offset=offset)
    matches = []
    for m in found:
        s = sessions[m['session_idx']]
        o = onu_by_id[m['onu_key']]
        matches.append({
            'onu_id': o.id, 'onu_index': o.onu_index,
            'onu_name': o.name or '', 'serial': o.serial_number,
            'olt_id': o.olt_id,
            'session_name': s['name'], 'caller_id': s['caller_id'],
            'address': s['address'], 'uptime': s['uptime'],
            'device': s['device'],
            'match': m['match'], 'delta': m['delta'],
            'collision': m['collision'],
        })
    return jsonify({'success': True, 'matches': matches, 'collisions': collisions,
                    'sessions': len(sessions), 'onus_scanned': len(onus),
                    'device_errors': dev_errors})


@bp.route('/api/mikrotik/mac-match', methods=['POST'])
@login_required
@permission_required('edit_onu_name')
def mac_match_apply():
    """Apply reviewed matches: write session username to onu.name (+pppoe)."""
    import re as _re
    pairs = (request.get_json() or {}).get('pairs') or []
    if not isinstance(pairs, list) or len(pairs) > 500:
        return jsonify({'success': False, 'message': 'pairs invalid'}), 400
    updated, errors = 0, []
    for p in pairs:
        try:
            onu_id, name = int(p['onu_id']), str(p['name']).strip()[:120]
            if not name or not _re.match(r'^[\w@.\-]+$', name):
                errors.append(f'#{onu_id}: nama tidak valid')
                continue
            onu = db.session.get(ONU, onu_id)
            if not onu:
                errors.append(f'#{onu_id}: ONU tidak ditemukan')
                continue
            onu.name = name
            if not onu.pppoe:
                onu.pppoe = name
            updated += 1
        except Exception as e:
            errors.append(str(e)[:120])
    db.session.commit()
    log_action('mikrotik_mac_match', 'settings', target='onus',
               detail=f'applied {updated} names from PPPoE/MAC match')
    return jsonify({'success': True, 'updated': updated, 'errors': errors})


@bp.route('/api/mikrotik/poll-now', methods=['POST'])
@login_required
@permission_required('settings_ip_olts')
def poll_now():
    """Run one full poll cycle synchronously (session match + name/MAC
    auto-naming + ping batch + no_session reconcile). The result mirrors what
    the background poller does every link_check_interval seconds."""
    from link_state_poller import poll_device, reconcile_no_session, _poll_lock
    # Tunggu sampai 15s: cycle background poller biasanya selesai dalam
    # beberapa detik — jangan langsung 409 saat bentrok dengan jadwal cycle.
    if not _poll_lock.acquire(timeout=15):
        return jsonify({'success': False,
                        'message': 'Poller sedang berjalan — coba lagi beberapa detik'}), 409
    try:
        all_users, ok_ids, results = set(), set(), []
        for dev in MikrotikDevice.query.filter_by(enabled=True).all():
            try:
                users = poll_device(dev)
            except Exception as e:
                db.session.rollback()
                results.append({'name': dev.name, 'ok': False, 'error': str(e)[:200]})
                continue
            if users is None:
                results.append({'name': dev.name, 'ok': False, 'error': dev.last_error})
            else:
                all_users |= users
                ok_ids.add(dev.id)
                results.append({'name': dev.name, 'ok': True, 'sessions': len(users)})
        reconciled = reconcile_no_session(all_users, ok_ids) if ok_ids else 0
        states = {r[0]: r[1] for r in db.session.query(
            OnuLinkState.link_state, db.func.count()).group_by(OnuLinkState.link_state)}
        log_action('mikrotik_poll_now', 'settings', target='all',
                   detail=f'manual link-state poll: {results}')
        return jsonify({'success': True, 'devices': results,
                        'states': states, 'reconciled': reconciled})
    finally:
        _poll_lock.release()


@bp.route('/api/mikrotik/link-state', methods=['GET'])
@login_required
def link_states():
    rows = OnuLinkState.query.all()
    return jsonify({'success': True,
                    'states': {str(s.onu_id): _state_to_dict(s) for s in rows}})


@bp.route('/api/onu/<int:onu_id>/link-state', methods=['GET'])
@login_required
def onu_link_state(onu_id):
    s = OnuLinkState.query.filter_by(onu_id=onu_id).first()
    return jsonify({'success': True, 'state': _state_to_dict(s) if s else None})


@bp.route('/api/onu/<int:onu_id>/diagnosis', methods=['GET'])
@login_required
def onu_diagnosis(onu_id):
    """Diagnosis otomatis pelanggan dari data tersimpan (OLT + PPPoE + insiden)."""
    from models import ONU
    from diagnosis import diagnose_onu
    onu = db.session.get(ONU, onu_id)
    if not onu:
        return jsonify({'success': False, 'message': 'ONU tidak ditemukan'}), 404
    return jsonify({'success': True, 'diagnosis': diagnose_onu(onu)})


@bp.route('/api/onu/<int:onu_id>/pppoe-events', methods=['GET'])
@login_required
def onu_pppoe_events(onu_id):
    from models import PppoeSessionEvent
    days = min(30, max(1, request.args.get('days', 7, type=int)))
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    rows = (PppoeSessionEvent.query.filter(PppoeSessionEvent.onu_id == onu_id, PppoeSessionEvent.at >= since)
            .order_by(PppoeSessionEvent.at.desc()).limit(100).all())
    return jsonify({'success': True, 'events': [
        {'event': e.event, 'at': e.at.isoformat() + 'Z', 'ip': e.ip, 'prev_uptime': e.prev_uptime,
         'pppoe_user': e.pppoe_user} for e in rows]})


@bp.route('/api/onu/<int:onu_id>/ping', methods=['POST'])
@permission_required('view_onus')
def ping_onu_client(onu_id):
    """On-demand ping of an ONU's PPPoE client IP — Mikrotik first, VPS fallback."""
    s = OnuLinkState.query.filter_by(onu_id=onu_id).first()
    if not s or not s.pppoe_ip:
        return jsonify({'success': False,
                        'message': 'ONU tidak punya sesi PPPoE aktif (IP client tidak diketahui)'}), 404
    from link_state_poller import ping_from_vps, _classify, _cfg_int
    dev = db.session.get(MikrotikDevice, s.mikrotik_id) if s.mikrotik_id else None
    ping, source = None, 'vps'
    if dev and dev.enabled:
        try:
            with RouterOSClient(dev.host, dev.api_mode, dev.api_port, dev.api_ssl,
                                dev.api_user, dev.api_password, timeout=15) as cli:
                ping = cli.ping(s.pppoe_ip, count=4)
            source = 'mikrotik'
        except Exception as e:
            logger.debug('on-demand mikrotik ping failed: %s', e)
    if ping is None:
        ping = ping_from_vps(s.pppoe_ip, count=3)
    if ping is None:
        return jsonify({'success': False, 'message': 'Ping gagal dieksekusi'}), 500

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    old = s.link_state
    s.link_state, s.fail_count = _classify(
        s, ping, _cfg_int('link_slow_rtt_ms', 150), _cfg_int('link_fail_threshold', 2, 1, 10))
    s.rtt_ms, s.loss_pct = ping.get('avg_rtt_ms'), ping.get('loss_pct')
    s.ping_checked_at = now
    db.session.commit()
    if s.link_state != old:
        from link_state_poller import _broadcast_state
        _broadcast_state(s)
    return jsonify({'success': True, 'source': source, 'ip': s.pppoe_ip,
                    'ping': ping, 'state': _state_to_dict(s)})


# ─── Rute server NMS → jaringan pelanggan PPPoE (vps_routes.py) ───

@bp.route('/api/vps-routes', methods=['GET'])
@super_admin_required
def vps_routes_list():
    import vps_routes as vr
    from models import VpsRoute
    status = vr.helper_status()
    kernel = {(k.get('cidr'), k.get('gateway')) for k in vr.kernel_routes()} if status == 'ok' else set()
    rows = []
    for r in VpsRoute.query.order_by(VpsRoute.cidr).all():
        d = vr.route_dict(r)
        d['active'] = (r.cidr, r.gateway) in kernel if status == 'ok' else None
        rows.append(d)
    return jsonify({'success': True, 'helper': status, 'setup_cmd': vr.SETUP_CMD, 'routes': rows,
                    'suggestions': vr.suggestions()})


@bp.route('/api/vps-routes', methods=['POST'])
@super_admin_required
def vps_routes_add():
    import vps_routes as vr
    from models import VpsRoute
    data = request.get_json(silent=True) or {}
    cidr, gw, err = vr.validate(data.get('cidr', ''), data.get('gateway', ''))
    if err:
        return jsonify({'success': False, 'message': err}), 400
    if VpsRoute.query.filter_by(cidr=cidr).first():
        return jsonify({'success': False, 'message': f'Rute {cidr} sudah ada'}), 409
    if vr.helper_status() != 'ok':
        return jsonify({'success': False, 'message': 'Helper rute belum terpasang di server. Jalankan sekali '
                                                     f'sebagai root: {vr.SETUP_CMD}'}), 412
    r = VpsRoute(cidr=cidr, gateway=gw, note=(data.get('note') or '')[:120],
                 mikrotik_id=data.get('mikrotik_id') or None)
    ok, out = vr.apply(r)
    if not ok:  # rute ditolak helper/kernel → jangan disimpan
        return jsonify({'success': False, 'message': f'Rute ditolak: {out}'}), 400
    db.session.add(r)
    db.session.commit()
    log_action('vps_route_add', 'settings', target=cidr, detail=f'via {gw}')
    return jsonify({'success': True, 'route': vr.route_dict(r)})


@bp.route('/api/vps-routes/<int:rid>', methods=['DELETE'])
@super_admin_required
def vps_routes_delete(rid):
    import vps_routes as vr
    from models import VpsRoute
    r = db.session.get(VpsRoute, rid)
    if not r:
        return jsonify({'success': False, 'message': 'Rute tidak ditemukan'}), 404
    ok, out = vr.remove(r)
    if not ok and vr.helper_status() == 'ok':
        return jsonify({'success': False, 'message': f'Gagal menghapus rute: {out}'}), 400
    cidr, gw = r.cidr, r.gateway
    db.session.delete(r)
    db.session.commit()
    log_action('vps_route_delete', 'settings', target=cidr, detail=f'via {gw}')
    return jsonify({'success': True})


@bp.route('/api/vps-routes/<int:rid>/apply', methods=['POST'])
@super_admin_required
def vps_routes_apply(rid):
    import vps_routes as vr
    from models import VpsRoute
    r = db.session.get(VpsRoute, rid)
    if not r:
        return jsonify({'success': False, 'message': 'Rute tidak ditemukan'}), 404
    ok, out = vr.apply(r)
    db.session.commit()
    return jsonify({'success': ok, 'message': out, 'route': vr.route_dict(r)})


@bp.route('/api/vps-routes/test', methods=['POST'])
@super_admin_required
def vps_routes_test():
    """Ping dari server NMS ke satu IP (mis. IP PPPoE pelanggan) untuk menguji rute."""
    import ipaddress
    from link_state_poller import ping_from_vps
    ip = str((request.get_json(silent=True) or {}).get('ip') or '').strip()
    try:
        if ipaddress.ip_address(ip).version != 4:
            raise ValueError
    except ValueError:
        return jsonify({'success': False, 'message': 'IP tidak valid'}), 400
    res = ping_from_vps(ip, count=3, timeout_s=1)
    if res is None:
        return jsonify({'success': False, 'message': 'Ping tidak bisa dijalankan di server'}), 500
    return jsonify({'success': True, 'ip': ip, 'ping': res, 'reachable': res.get('received', 0) > 0})


# ───────────── Keamanan MikroTik (brute force / login mencurigakan) ─────────────

@bp.route('/api/mikrotik/security', methods=['GET'])
@permission_required('settings_ip_olts')
def security_summary():
    import mikrotik_security
    try:
        hours = max(1, min(int(request.args.get('hours') or 24), 24 * 30))
    except ValueError:
        hours = 24
    dev_id = request.args.get('device_id', type=int)
    import ip_info
    data = mikrotik_security.summary(hours=hours, device_id=dev_id, limit=200)
    return jsonify({'success': True, **data, 'ip_lookup': ip_info.get_config()['provider']})


@bp.route('/api/mikrotik/security/settings', methods=['GET'])
@permission_required('settings_ip_olts')
def security_settings_get():
    import mikrotik_security
    import ai_agent
    cfg = mikrotik_security.get_settings()
    ai = ai_agent.get_config()
    return jsonify({'success': True, 'settings': cfg, 'limits': mikrotik_security.LIMITS,
                    'ai_enabled': ai.get('ai_enabled') == '1'})


@bp.route('/api/mikrotik/security/settings', methods=['PUT'])
@permission_required('settings_ip_olts')
def security_settings_put():
    import mikrotik_security
    data = request.get_json(silent=True) or {}
    changed, bad = mikrotik_security.save_settings(data)
    db.session.commit()
    if changed:
        log_action('mikrotik_security_settings', 'settings', 'Keamanan MikroTik', ', '.join(changed)[:300])
    return jsonify({'success': True, 'changed': changed, 'invalid': bad,
                    'settings': mikrotik_security.get_settings()})


@bp.route('/api/mikrotik/security/audit/<int:dev_id>', methods=['POST'])
@permission_required('settings_ip_olts')
def security_audit_run(dev_id):
    """Audit konfigurasi sekarang (hanya membaca router)."""
    import mikrotik_audit
    d = db.session.get(MikrotikDevice, dev_id)
    if not d:
        return jsonify({'success': False, 'message': 'Router tidak ditemukan'}), 404
    r = mikrotik_audit.run(d)
    log_action('mikrotik_security_audit', 'settings', d.name, f'skor {r.get("score")}' if r.get('ok') else r.get('error', '')[:200])
    if not r.get('ok'):
        return jsonify({'success': False, 'message': r.get('error') or 'Audit gagal'}), 502
    return jsonify({'success': True, 'audit': mikrotik_audit.result(d.id)})


@bp.route('/api/mikrotik/security/blocked', methods=['GET'])
@permission_required('settings_ip_olts')
def security_blocked():
    import mikrotik_block
    rows, errors = mikrotik_block.blocked()
    return jsonify({'success': True, 'blocked': rows, 'errors': errors, 'drop_rule_command': mikrotik_block.DROP_RULE})


@bp.route('/api/mikrotik/security/block', methods=['POST'])
@permission_required('settings_ip_olts')
def security_block():
    import mikrotik_block
    data = request.get_json(silent=True) or {}
    try:
        results = mikrotik_block.block(str(data.get('ip', '')), current_user.username, force=data.get('force') is True)
    except mikrotik_block.BlockError as e:
        return jsonify({'success': False, 'message': str(e), 'needs_force': e.needs_force}), e.status
    done = [r['router'] for r in results if r['ok']]
    log_action('mikrotik_block_ip', 'security', target=str(data.get('ip'))[:45],
               detail='; '.join(f"{r['router']}: {'ok' if r['ok'] else r['error']}" for r in results)[:500])
    if not done:
        return jsonify({'success': False, 'message': '; '.join(f"{r['router']}: {r['error']}" for r in results),
                        'results': results}), 502
    return jsonify({'success': True, 'results': results, 'drop_rule_command': mikrotik_block.DROP_RULE})


@bp.route('/api/mikrotik/security/unblock', methods=['POST'])
@permission_required('settings_ip_olts')
def security_unblock():
    import mikrotik_block
    data = request.get_json(silent=True) or {}
    ip, dev_id = str(data.get('ip', '')), data.get('device_id')
    if type(dev_id) is not int:
        return jsonify({'success': False, 'message': 'device_id wajib diisi'}), 400
    try:
        removed = mikrotik_block.unblock(ip, dev_id)
    except mikrotik_block.BlockError as e:
        return jsonify({'success': False, 'message': str(e)}), e.status
    log_action('mikrotik_unblock_ip', 'security', target=ip[:45], detail=f'router {dev_id}, {removed} entri')
    return jsonify({'success': True, 'removed': removed})
