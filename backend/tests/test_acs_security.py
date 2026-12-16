"""Phase 13 — Connection Request setelah tugas dibuat & persetujuan perangkat (known_only)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_mapping  # noqa: E402
from app import app, db  # noqa: E402
from models import ActionLog  # noqa: E402
from test_acs_mapping import H, client, device, login, onu  # noqa: E402,F401


def _mapped():
    o = onu('kr', 'HWTC0000C001')
    d = device('HWTC0000C001')
    d.data_model = 'tr098'
    db.session.commit()
    acs_mapping.reconcile_all()
    return o.id, d.id


def _fake_task(monkeypatch):
    monkeypatch.setattr(acs_client, 'create_task', lambda *a, **k: {'id': 7, 'status': 'queued'})


def test_reboot_sends_connection_request(client, monkeypatch):
    _fake_task(monkeypatch)
    calls = []

    def cr(device_id, by=None, credentials=None):
        calls.append((device_id, by))
        return {'status': 'sent', 'http_status': 204, 'detail': 'ok'}
    monkeypatch.setattr(acs_client, 'connection_request', cr)
    with app.app_context():
        oid, did = _mapped()
    login(client)
    r = client.post(f'/api/onu/{oid}/acs/action', json={'action': 'reboot'}, headers=H).get_json()
    assert r['success'] and r['delivery'] == 'connection_request'
    assert r['connection_request']['status'] == 'sent' and calls == [(did, 'admin')]


def test_blocked_or_down_connection_request_keeps_task_queued(client, monkeypatch):
    _fake_task(monkeypatch)
    monkeypatch.setattr(acs_client, 'connection_request',
                        lambda *a, **k: {'status': 'blocked', 'detail': 'alamat di luar daftar izin'})
    with app.app_context():
        oid, _ = _mapped()
    login(client)
    r = client.post(f'/api/onu/{oid}/acs/action', json={'action': 'reboot'}, headers=H).get_json()
    assert r['success'] and r['delivery'] == 'next_inform'
    assert r['connection_request']['status'] == 'blocked'

    def down(*a, **k):
        raise acs_client.AcsUnavailable('layanan Native ACS tidak dapat dihubungi: ConnectError')
    monkeypatch.setattr(acs_client, 'connection_request', down)
    r = client.post(f'/api/onu/{oid}/acs/action', json={'action': 'reboot'}, headers=H).get_json()
    assert r['success'] and r['delivery'] == 'next_inform' and r['connection_request']['status'] == 'unavailable'


def test_enrolment_list_approve_dismiss(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(acs_client, 'enrolment', lambda: {'policy': 'known_only', 'pending': [
        {'device_key': '00E0FC-HG8245-X1', 'serial_number': 'X1', 'attempts': 3}]})

    def approve(device_key=None, by=None, **ident):
        seen['approve'] = (device_key, by, ident)
        return {'device_key': device_key or f"{ident['oui']}-{ident.get('product_class')}-{ident['serial_number']}",
                'device_id': 5, 'created': True}
    monkeypatch.setattr(acs_client, 'enrolment_approve', approve)
    monkeypatch.setattr(acs_client, 'enrolment_dismiss', lambda k: {'removed': True})
    login(client)
    r = client.get('/api/acs/enrolment').get_json()
    assert r['policy'] == 'known_only' and r['pending'][0]['attempts'] == 3
    r = client.post('/api/acs/enrolment/approve', json={'device_key': '00E0FC-HG8245-X1'}, headers=H).get_json()
    assert r['success'] and seen['approve'][0] == '00E0FC-HG8245-X1' and seen['approve'][1] == 'admin'
    # Daftarkan lebih dulu dengan identitas.
    r = client.post('/api/acs/enrolment/approve', json={'oui': '00E0FC', 'product_class': 'HG8245',
                                                        'serial_number': 'X2'}, headers=H).get_json()
    assert r['success'] and seen['approve'][2]['serial_number'] == 'X2'
    bad = client.post('/api/acs/enrolment/approve', json={'oui': '00E0FC', 'serial_number': 'x;rm'}, headers=H)
    assert bad.status_code == 400
    assert client.post('/api/acs/enrolment/approve', json={}, headers=H).status_code == 400
    r = client.post('/api/acs/enrolment/dismiss', json={'device_key': '00E0FC-HG8245-X1'}, headers=H).get_json()
    assert r['removed']
    with app.app_context():
        acts = {a.action for a in ActionLog.query.all()}
    assert {'acs_enrolment_approve', 'acs_enrolment_dismiss'} <= acts


def test_enrolment_service_down_is_reported(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    login(client)
    r = client.get('/api/acs/enrolment')
    assert r.status_code == 503 and r.get_json()['pending'] == []


def test_enrolment_requires_manage_permission(client):
    from test_acs_mapping import GUEST_PW
    login(client, 'tamu', GUEST_PW)
    assert client.get('/api/acs/enrolment').status_code == 403
    assert client.post('/api/acs/enrolment/approve', json={'device_key': 'x'}, headers=H).status_code == 403


def test_firmware_url_rejects_special_hosts():
    import routes_acs_admin as ra
    assert ra.validate_firmware_url('http://192.168.1.10/fw.bin') is None
    assert ra.validate_firmware_url('https://fw.example.net/fw.bin') is None
    for bad in ('http://127.0.0.1/fw.bin', 'http://localhost/fw.bin', 'http://169.254.169.254/x',
                'http://0.0.0.0/x', 'http://[::1]/x', 'http://224.0.0.1/x'):
        assert ra.validate_firmware_url(bad), bad


def test_secret_leaf_covers_pwd_token_community():
    import acs_config
    for leaf in ('UserPwd', 'AuthToken', 'ReadCommunity', 'KeyPassphrase', 'PreSharedKey'):
        assert acs_config.is_secret('A.B.' + leaf), leaf
    assert not acs_config.is_secret('A.B.SSID')
