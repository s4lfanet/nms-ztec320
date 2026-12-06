"""Tes koneksi NMS (self_check): healthcheck publik, cek OLT, ringkasan."""
import self_check
from models import db, OLT
from tests.test_basic import client, clear_rate_limits  # noqa: F401  (fixture bersama)


def _login(c):
    r = c.post('/api/auth/login', json={'username': 'admin', 'password': 'admin123'})
    assert r.status_code == 200


def test_health_publik_ok_dan_tanpa_detail_internal(client, monkeypatch):
    monkeypatch.setattr(self_check, 'check_websocket', lambda timeout=2.0: {'ok': True, 'ms': 1.0})
    r = client.get('/api/public/health')            # tanpa login
    assert r.status_code == 200
    assert r.get_json() == {'status': 'ok', 'database': True, 'websocket': True}


def test_health_publik_503_bila_websocket_mati(client, monkeypatch):
    monkeypatch.setattr(self_check, 'check_websocket', lambda timeout=2.0: {'ok': False, 'ms': 2000.0, 'error': 'refused'})
    r = client.get('/api/public/health')
    assert r.status_code == 503
    assert r.get_json()['status'] == 'degraded' and r.get_json()['websocket'] is False


def test_self_check_butuh_login(client):
    assert client.get('/api/system/self-check').status_code == 401


def test_self_check_olt_mati_tidak_membuat_nms_tidak_sehat(client, monkeypatch):
    monkeypatch.setattr(self_check, 'check_websocket', lambda timeout=2.0: {'ok': True, 'ms': 1.0})
    monkeypatch.setattr(self_check, 'check_jobs', lambda: {'ok': True, 'ms': 0.1})
    from app import app
    with app.app_context():
        db.session.add_all([
            OLT(name='A-hidup', ip_address='10.0.0.1', telnet_enabled=True, telnet_port=23),
            OLT(name='B-mati', ip_address='10.0.0.2', telnet_enabled=True, telnet_port=2535),
            OLT(name='C-tanpa-cli', ip_address='10.0.0.3', telnet_enabled=False, ssh_enabled=False),
        ])
        db.session.commit()
    monkeypatch.setattr(self_check, '_tcp', lambda host, port, timeout: (host == '10.0.0.1', 5.0, None if host == '10.0.0.1' else 'timed out'))
    _login(client)
    j = client.get('/api/system/self-check?olts=1').get_json()
    assert j['ok'] is True                                   # OLT mati ≠ NMS sakit
    olts = j['checks']['olts']
    assert olts['total'] == 2 and olts['down'] == 1 and olts['ok'] is False
    by = {i['name']: i for i in olts['items']}
    assert by['A-hidup']['ok'] is True
    assert by['B-mati']['ok'] is False and by['B-mati']['error'] == 'timed out' and by['B-mati']['port'] == 2535
    assert by['C-tanpa-cli']['skipped'] is True
    # tanpa ?olts=1 → OLT tidak dicek
    assert 'olts' not in client.get('/api/system/self-check').get_json()['checks']


def test_check_websocket_gagal_dilaporkan_bukan_dilempar(monkeypatch):
    monkeypatch.setenv('NMS_WS_PORT', '1')            # port tertutup
    r = self_check.check_websocket(timeout=0.5)
    assert r['ok'] is False and 'error' in r
