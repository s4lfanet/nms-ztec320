"""Down Detector + DNS Monitor: parser DNS, validasi, vonis, debounce, alert, API."""
import os
import socket
import struct
import sys
import threading
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import downdetector as dd  # noqa: E402
from app import app, db  # noqa: E402
from models import DdCheck, DdState, DdTarget, DnsCheck, Notification  # noqa: E402
from test_acs_mapping import GUEST_PW, H, client, login  # noqa: E402,F401


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _reply(query, ips, rcode=0):
    qid = struct.unpack('>H', query[:2])[0]
    end = query.index(b'\x00', 12) + 5
    body = query[12:end]
    hdr = struct.pack('>HHHHHH', qid, 0x8180 | rcode, 1, len(ips), 0, 0)
    ans = b''.join(b'\xc0\x0c' + struct.pack('>HHIH', 1, 1, 60, 4) + socket.inet_aton(ip) for ip in ips)
    return hdr + body + ans


def _dns_server(ips, rcode=0, drop=False):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(('127.0.0.1', 0))
    s.settimeout(3)

    def run():
        try:
            data, addr = s.recvfrom(512)
            if not drop:
                s.sendto(_reply(data, ips, rcode), addr)
        except OSError:
            pass
        finally:
            s.close()
    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1]


def test_dns_query_ok_and_flags():
    r = dd.dns_query('127.0.0.1', 'facebook.com', timeout=2, port=_dns_server(['157.240.1.35']))
    assert r['ok'] and r['rcode'] == 'NOERROR' and r['answers'] == '157.240.1.35' and not r['flag']
    # jawaban 0.0.0.0 / privat = blokir atau pembajakan
    r = dd.dns_query('127.0.0.1', 'x.com', timeout=2, port=_dns_server(['0.0.0.0']))
    assert not r['ok'] and r['flag'] == 'suspect'
    r = dd.dns_query('127.0.0.1', 'x.com', timeout=2, port=_dns_server(['10.1.2.3']))
    assert r['flag'] == 'suspect'
    r = dd.dns_query('127.0.0.1', 'nope.example.com', timeout=2, port=_dns_server([], rcode=3))
    assert not r['ok'] and r['rcode'] == 'NXDOMAIN'
    r = dd.dns_query('127.0.0.1', 'x.com', timeout=0.4, port=_dns_server([], drop=True))
    assert not r['ok'] and r['rcode'] == 'TIMEOUT'


def test_dns_parser_rejects_foreign_packets():
    q = dd.build_query('a.example.com', 1234)
    good = _reply(q, ['1.2.3.4'])
    assert dd.parse_response(good, 1234) == ('NOERROR', ['1.2.3.4'])
    for bad, qid in ((good, 999), (good[:5], 1234), (b'\x04\xd2' + b'\x00\x00' + good[4:], 1234),
                     (good[:-3], 1234)):
        try:
            dd.parse_response(bad, qid)
        except ValueError:
            continue
        raise AssertionError('harus ditolak')


def test_validation():
    assert dd.valid_host('WWW.Facebook.com.') == 'www.facebook.com'
    for bad in ('127.0.0.1', 'localhost', 'a.local', 'x', 'a b.com', 'http://x.com', '-a.com', 'a..com',
                'x.com/../etc', 'a' * 64 + '.com'):
        assert dd.valid_host(bad) is None, bad
    assert dd.valid_resolver_ip('8.8.8.8') == '8.8.8.8'
    assert dd.valid_resolver_ip('192.168.1.1') == '192.168.1.1'   # DNS ISP/router privat boleh
    for bad in ('127.0.0.1', '169.254.169.254', '0.0.0.0', '224.0.0.1', 'abc', '::1', '1.2.3'):
        assert dd.valid_resolver_ip(bad) is None, bad


def test_https_probe_refuses_non_public(monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **k: [(socket.AF_INET, 1, 6, '', ('10.0.0.5', 443))])
    r = dd.probe_https('internal.example.com', timeout=1)
    assert not r['ok'] and 'non-publik' in r['detail']
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **k: [(socket.AF_INET, 1, 6, '', ('169.254.169.254', 443))])
    assert not dd.probe_https('meta.example.com', timeout=1)['ok']


def test_verdict_matrix():
    v = dd.verdict
    assert v({}) == 'unknown' and v({'nms': 'unknown'}) == 'unknown'
    assert v({'nms': 'up', 'mt:1': 'up'}) == 'ok'
    assert v({'nms': 'up', 'mt:1': 'slow'}) == 'slow'
    assert v({'nms': 'down', 'mt:1': 'down'}) == 'down'
    assert v({'nms': 'up', 'mt:1': 'down'}) == 'isp_issue'
    assert v({'nms': 'up', 'mt:1': 'up', 'mt:2': 'down'}) == 'isp_issue'
    assert v({'nms': 'down', 'mt:1': 'up'}) == 'nms_issue'
    assert v({'nms': 'up', 'mt:1': 'degraded'}) == 'degraded'
    assert v({'mt:1': 'down', 'mt:2': 'down'}) == 'down'
    assert v({'nms': 'up', 'mt:1': 'unknown'}) == 'ok'   # router tak terjangkau bukan salah situs


def test_debounce_and_alert_cycle(client):
    with app.app_context():
        dd.ensure_seed()
        t = DdTarget.query.filter_by(key='facebook').first()
        now = _now()
        fail = {'ok': False, 'latency_ms': None, 'detail': 'timeout'}
        for i in range(2):
            dd.apply_result(t.id, 'nms', fail, now, 3, 1500)
            dd.apply_result(t.id, 'mt:1', fail, now, 3, 1500)
        db.session.commit()
        assert DdState.query.filter_by(target_id=t.id, source='nms').first().status == 'degraded'
        notifs, alerts = [], []
        dd.check_down_detector(now, notifs, alerts)
        assert not notifs   # belum melewati ambang → tidak ada alert
        dd.apply_result(t.id, 'nms', fail, now, 3, 1500)
        dd.apply_result(t.id, 'mt:1', fail, now, 3, 1500)
        db.session.commit()
        dd.check_down_detector(now, notifs, alerts)
        assert [n['category'] for n in notifs] == ['down_detector'] and notifs[0]['severity'] == 'critical'
        db.session.add(Notification(olt_id=None, severity='critical', category='down_detector', title='x',
                                    message='x', target_type='dd', target_id=t.id))
        db.session.commit()
        notifs2, alerts2 = [], []
        dd.check_down_detector(now, notifs2, alerts2)
        assert not notifs2   # dedupe: notifikasi terbuka sudah ada
        ok = {'ok': True, 'latency_ms': 120.0, 'detail': 'HTTP 200'}
        dd.apply_result(t.id, 'nms', ok, now, 3, 1500)
        dd.apply_result(t.id, 'mt:1', ok, now, 3, 1500)
        db.session.commit()
        notifs3, alerts3 = [], []
        dd.check_down_detector(now, notifs3, alerts3)
        assert alerts3 and alerts3[0]['is_recovery'] and not notifs3
        assert Notification.query.filter_by(category='down_detector', resolved=False).count() == 0


def test_isp_issue_alert_is_warning(client):
    with app.app_context():
        dd.ensure_seed()
        t = DdTarget.query.filter_by(key='x').first()
        now = _now()
        ok = {'ok': True, 'latency_ms': 90.0, 'detail': ''}
        dd.apply_result(t.id, 'nms', ok, now, 1, 1500)
        dd.apply_result(t.id, 'mt:9', {'ok': False, 'latency_ms': None, 'detail': 'no reply'}, now, 1, 1500)
        db.session.commit()
        notifs, alerts = [], []
        dd.check_down_detector(now, notifs, alerts)
        assert notifs and notifs[0]['severity'] == 'warning' and 'ISP' in notifs[0]['title']


def test_slow_status_and_router_unknown(client):
    with app.app_context():
        dd.ensure_seed()
        t = DdTarget.query.filter_by(key='google').first()
        dd.apply_result(t.id, 'nms', {'ok': True, 'latency_ms': 4000.0, 'detail': ''}, _now(), 3, 1500)
        db.session.commit()
        assert DdState.query.filter_by(target_id=t.id, source='nms').first().status == 'slow'


def test_api_permissions_and_validation(client):
    login(client)
    r = client.get('/api/downdetector/overview')
    assert r.status_code == 200 and r.json['summary']['total'] >= 10
    assert any(t['key'] == 'facebook' for t in r.json['targets'])
    ok = client.post('/api/downdetector/targets', json={'name': 'Situs saya', 'host': 'www.contoh.co.id'}, headers=H)
    assert ok.status_code == 200
    for bad in ({'name': 'x', 'host': '127.0.0.1'}, {'name': 'x', 'host': 'localhost'},
                {'name': '', 'host': 'a.com'}, {'name': 'x', 'host': 'http://a.com'}):
        assert client.post('/api/downdetector/targets', json=bad, headers=H).status_code == 400
    assert client.post('/api/downdetector/targets', json={'name': 'dup', 'host': 'www.contoh.co.id'},
                       headers=H).status_code == 400
    tid = ok.json['id']
    assert client.put(f'/api/downdetector/targets/{tid}', json={'enabled': False}, headers=H).status_code == 200
    assert client.delete(f'/api/downdetector/targets/{tid}', headers=H).status_code == 200
    fb = [t for t in client.get('/api/downdetector/overview').json['targets'] if t['key'] == 'facebook'][0]
    assert client.delete(f"/api/downdetector/targets/{fb['id']}", headers=H).status_code == 400
    assert client.put('/api/downdetector/settings', json={'interval': 5}, headers=H).status_code == 400
    assert client.put('/api/downdetector/settings', json={'interval': 60, 'fail_threshold': 2},
                      headers=H).json['settings']['interval'] == 60
    # DNS
    assert client.post('/api/dnsmon/resolvers', json={'name': 'Loop', 'ip': '127.0.0.1'}, headers=H).status_code == 400
    assert client.post('/api/dnsmon/resolvers', json={'name': 'ISP', 'ip': '10.20.30.40', 'kind': 'isp'},
                       headers=H).status_code == 200
    assert client.post('/api/dnsmon/domains', json={'domain': 'bad host'}, headers=H).status_code == 400
    assert client.post('/api/dnsmon/domains', json={'domain': 'bukalapak.com'}, headers=H).status_code == 200
    ov = client.get('/api/dnsmon/overview').json
    assert any(r['ip'] == '10.20.30.40' for r in ov['resolvers'])
    assert any(d['domain'] == 'bukalapak.com' for d in ov['domains'])


def test_api_guest_cannot_manage(client):
    login(client, 'tamu', GUEST_PW)
    assert client.post('/api/downdetector/targets', json={'name': 'x', 'host': 'a.com'}, headers=H).status_code == 403
    assert client.put('/api/downdetector/settings', json={'interval': 60}, headers=H).status_code == 403
    assert client.post('/api/downdetector/run', headers=H).status_code == 403
    assert client.post('/api/dnsmon/domains', json={'domain': 'a.com'}, headers=H).status_code == 403


def test_run_cycle_end_to_end_offline(client, monkeypatch):
    """Satu siklus utuh dengan probe dipalsukan: data tersimpan dan overview membacanya."""
    login(client)
    monkeypatch.setattr(dd, 'probe_https', lambda host, timeout=8.0: {'ok': True, 'latency_ms': 80.0, 'detail': 'HTTP 200'})
    monkeypatch.setattr(dd, 'dns_query', lambda ip, dom, timeout=2.5, port=53: {
        'ok': True, 'latency_ms': 20.0, 'rcode': 'NOERROR', 'answers': '1.2.3.4', 'flag': '', 'detail': ''})
    with app.app_context():
        res = dd.run_cycle(only_dns=False)
        assert res['targets'] >= 10 and res['dns'] >= 30
        assert DdCheck.query.count() >= 10 and DnsCheck.query.count() >= 30
    ov = client.get('/api/downdetector/overview').json
    fb = [t for t in ov['targets'] if t['key'] == 'facebook'][0]
    assert fb['verdict'] == 'ok' and fb['sources']['nms']['status'] == 'up'
    dn = client.get('/api/dnsmon/overview').json
    assert dn['cells']['8.8.8.8|facebook.com']['ok'] is True


def test_probe_router_parses_ping_and_errors():
    class Cli:
        def __init__(self, r):
            self.r = r

        def ping(self, host, count=2):
            if isinstance(self.r, Exception):
                raise self.r
            return self.r
    assert dd.probe_router(Cli({'sent': 2, 'received': 2, 'loss_pct': 0.0, 'avg_rtt_ms': 12.5}), 'a.com')['ok']
    bad = dd.probe_router(Cli({'sent': 2, 'received': 0, 'loss_pct': 100.0, 'avg_rtt_ms': None}), 'a.com')
    assert not bad['ok'] and 'DNS router' in bad['detail']
    err = dd.probe_router(Cli(RuntimeError('trap: no such command')), 'a.com')
    assert not err['ok'] and err['detail'].startswith('API:')


def test_ai_tool_reports_isp_issue(client):
    import ai_agent
    with app.app_context():
        dd.ensure_seed()
        t = DdTarget.query.filter_by(key='tiktok').first()
        ok = {'ok': True, 'latency_ms': 100.0, 'detail': ''}
        dd.apply_result(t.id, 'nms', ok, _now(), 1, 1500)
        dd.apply_result(t.id, 'mt:3', {'ok': False, 'latency_ms': None, 'detail': 'no reply'}, _now(), 1, 1500)
        db.session.commit()
        r = ai_agent.tool_down_detector({'query': 'tiktok'})
        assert r['bermasalah'] and r['bermasalah'][0]['vonis'] == 'isp_issue'
        assert any(n == 'down_detector' for n, *_ in ai_agent.TOOLS)


def test_sakelar_pemantau_rust(monkeypatch):
    import downdetector

    monkeypatch.delenv('NMS_RUST_POLLERS', raising=False)
    assert not downdetector.handled_by_rust()
    monkeypatch.setenv('NMS_RUST_POLLERS', 'lain, downdetector')
    assert downdetector.handled_by_rust()
    # Tidak menyentuh app sama sekali bila Rust yang memantau.
    downdetector.run_down_detector(None)
