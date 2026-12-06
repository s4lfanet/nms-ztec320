"""Tes koneksi NMS ke dirinya sendiri dan ke perangkat: database, WebSocket, pekerjaan latar, dan OLT.

- `liveness()`  : ringan (database + WebSocket) — dipakai healthcheck Docker lewat /api/public/health.
- `run()`       : lengkap, dipakai tombol "Tes koneksi" di halaman Update Sistem (/api/system/self-check).
Semua pemeriksaan read-only. Cek OLT hanya TCP connect ke port CLI (telnet/SSH); tidak login dan tidak
mengirim perintah ke OLT.
"""
import os
import socket
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone


def ws_port():
    try:
        return int(os.environ.get('NMS_WS_PORT') or 8765)
    except ValueError:
        return 8765


def _timed(fn):
    t0 = time.perf_counter()
    try:
        res = fn() or {}
        ok = res.pop('ok', True)
        err = res.pop('error', None)
    except Exception as e:
        res, ok, err = {}, False, f'{type(e).__name__}: {e}'[:200]
    out = {'ok': bool(ok), 'ms': round((time.perf_counter() - t0) * 1000, 1)}
    if err:
        out['error'] = err
    out.update(res)
    return out


def check_database():
    from models import db
    from sqlalchemy import text

    def _q():
        db.session.execute(text('SELECT 1'))
        return {}
    return _timed(_q)


def check_websocket(timeout=2.0):
    """Server WebSocket/FastAPI (sidecar) — endpoint /health-nya, tanpa proxy sistem."""
    import json

    def _get():
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{ws_port()}/health', timeout=timeout) as r:
            body = json.loads(r.read().decode() or '{}')
        return {'ok': body.get('status') == 'ok', 'ws_clients': body.get('ws_clients', 0),
                'port': ws_port()}
    return _timed(_get)


def check_jobs():
    import job_health

    def _j():
        jobs = job_health.status()
        late = [j['title'] for j in jobs if not j.get('ok')]
        return {'ok': not late, 'late': late, 'total': len(jobs),
                **({'error': 'Terlambat: ' + ', '.join(late)} if late else {})}
    return _timed(_j)


def _tcp(host, port, timeout):
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, round((time.perf_counter() - t0) * 1000, 1), None
    except Exception as e:
        return False, round((time.perf_counter() - t0) * 1000, 1), (str(e) or type(e).__name__)[:120]


def check_olts(timeout=2.0, max_workers=16):
    """TCP connect ke port CLI tiap OLT yang dipantau. OLT tanpa telnet/SSH dilewati."""
    from models import OLT
    rows = []
    for o in OLT.query.filter(OLT.monitoring_enabled.is_(True)).order_by(OLT.name).all():
        if o.telnet_enabled:
            port, kind = (o.telnet_port or 23), 'telnet'
        elif o.ssh_enabled:
            port, kind = (getattr(o, 'ssh_port', None) or 22), 'ssh'
        else:
            rows.append({'id': o.id, 'name': o.name, 'ip': o.ip_address, 'skipped': True})
            continue
        rows.append({'id': o.id, 'name': o.name, 'ip': o.ip_address, 'port': port, 'kind': kind})
    todo = [r for r in rows if not r.get('skipped')]
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(todo) or 1))) as ex:
        for r, (ok, ms, err) in zip(todo, ex.map(lambda r: _tcp(r['ip'], r['port'], timeout), todo)):
            r.update(ok=ok, ms=ms, **({'error': err} if err else {}))
    return {'ok': all(r.get('ok') for r in todo), 'total': len(todo),
            'down': sum(1 for r in todo if not r.get('ok')), 'items': rows}


def liveness():
    """(ok, detail) ringan untuk healthcheck: database + WebSocket."""
    db_res, ws_res = check_database(), check_websocket()
    return db_res['ok'] and ws_res['ok'], {'database': db_res['ok'], 'websocket': ws_res['ok']}


def run(include_olts=False, olt_timeout=2.0):
    checks = {'database': check_database(), 'websocket': check_websocket(), 'jobs': check_jobs()}
    if include_olts:
        checks['olts'] = check_olts(olt_timeout)
    # OLT mati tidak membuat NMS sendiri "tidak sehat" — hanya database/WebSocket/pekerjaan yang dihitung.
    ok = all(checks[k]['ok'] for k in ('database', 'websocket', 'jobs'))
    return {'ok': ok, 'checks': checks, 'checked_at': datetime.now(timezone.utc).isoformat()}
