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








def test_secret_leaf_covers_pwd_token_community():
    import acs_config
    for leaf in ('UserPwd', 'AuthToken', 'ReadCommunity', 'KeyPassphrase', 'PreSharedKey'):
        assert acs_config.is_secret('A.B.' + leaf), leaf
    assert not acs_config.is_secret('A.B.SSID')
