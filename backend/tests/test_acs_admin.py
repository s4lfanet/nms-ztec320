"""Phase 11 — menu Native ACS: ringkasan, tugas, profil, pengaturan, firmware."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_mapping  # noqa: E402
import onu_config  # noqa: E402
from app import app, db  # noqa: E402
from models import AcsTask, SystemConfig  # noqa: E402
from test_acs_mapping import H, GUEST_PW, client, device, login, onu  # noqa: E402,F401


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _seed():
    o = onu('pelanggan-a', 'HWTC0000A001')
    d1 = device('HWTC0000A001')
    d1.profile_key, d1.profile_status = 'huawei-tr098', 'unverified'
    d2 = device('ZTEG0000B002', oui='F46D04', pc='F670L')
    d2.profile_key, d2.profile_status = 'zte-tr098', 'unverified'
    d2.last_inform_at = _now() - timedelta(days=3)
    now = _now()
    for i, (key, rpc, st, fault) in enumerate([
        (d1.device_key, 'GetParameterValues', 'completed', None),
        (d1.device_key, 'SetParameterValues', 'failed', 'Invalid arguments'),
        (d2.device_key, 'Reboot', 'unknown', None),
        (d2.device_key, 'Reboot', 'queued', None)], start=1):
        db.session.add(AcsTask(id=i, device_key=key, rpc=rpc, payload='{}', payload_encrypted=False, status=st,
                               priority=0, attempts=1, max_attempts=3, created_at=now, fault_string=fault))
    db.session.commit()
    acs_mapping.reconcile_all()
    return o.id, d1.id, d2.id


def test_overview_counts_and_service_state(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    with app.app_context():
        _seed()
    login(client)
    r = client.get('/api/acs/overview').get_json()
    assert r['service'] == {'configured': False, 'reachable': False}
    assert r['devices'] == {'total': 2, 'inform_1h': 1, 'inform_24h': 1, 'silent_24h': 1,
                            'mapped': 1, 'unmapped': 1, 'stale_map': 0}
    assert r['tasks_24h']['failed'] == 1 and r['tasks_24h']['queued'] == 1
    assert [f['id'] for f in r['recent_faults']] == [3, 2]
    assert {p['key'] for p in r['profiles']} == {'huawei-tr098', 'zte-tr098'}


def test_tasks_list_filter_and_onu_names(client):
    with app.app_context():
        oid, _, _ = _seed()
    login(client)
    r = client.get('/api/acs/tasks?per_page=2').get_json()
    assert r['total'] == 4 and [t['id'] for t in r['tasks']] == [4, 3]
    r = client.get('/api/acs/tasks?status=completed').get_json()
    assert r['total'] == 1 and r['tasks'][0]['onu'] == {'id': oid, 'name': 'pelanggan-a'}
    assert client.get('/api/acs/tasks?status=nope').status_code == 400


def test_profiles_with_and_without_service(client, monkeypatch):
    with app.app_context():
        _seed()
    login(client)
    monkeypatch.setattr(acs_client, 'profiles', lambda: {'profiles': [{'key': 'huawei-tr098', 'status': 'unverified'},
                                                                      {'key': 'generic-tr181', 'status': 'unverified'}]})
    r = client.get('/api/acs/profiles').get_json()
    assert r['reachable'] and {p['key']: p['devices'] for p in r['profiles']} == {'huawei-tr098': 1, 'generic-tr181': 0}

    def down():
        raise acs_client.AcsUnavailable('layanan Native ACS tidak dapat dihubungi')
    monkeypatch.setattr(acs_client, 'profiles', down)
    r = client.get('/api/acs/profiles').get_json()
    assert r['reachable'] is False and {p['key'] for p in r['profiles']} == {'huawei-tr098', 'zte-tr098'}


def test_settings_super_admin_only_and_clamped(client):
    login(client)
    assert client.get('/api/acs/settings').get_json()['map_minutes'] == 10
    r = client.put('/api/acs/settings', headers=H, json={'map_minutes': 99999})
    assert r.status_code == 200 and r.get_json()['map_minutes'] == 1440
    with app.app_context():
        assert SystemConfig.query.filter_by(key='acs_map_minutes').first().value == '1440'
    assert client.put('/api/acs/settings', headers=H, json={'map_minutes': 'x'}).status_code == 400


def test_settings_forbidden_for_viewer(client):
    login(client, 'tamu', GUEST_PW)
    assert client.put('/api/acs/settings', headers=H, json={'map_minutes': 5}).status_code in (302, 401, 403)
    assert client.get('/api/acs/overview').status_code == 403


def test_firmware_validation_lock_and_request(client, monkeypatch):
    calls = []
    monkeypatch.setattr(acs_client, 'create_task',
                        lambda key, req, **kw: calls.append((key, req)) or {'id': 9, 'status': 'queued'})
    with app.app_context():
        oid, d1, _ = _seed()
    login(client)
    url = 'https://fw.example.net/HG8245/V5.bin'
    base = f'/api/acs/devices/{d1}/firmware'
    assert client.post(base, headers=H, json={'url': url}).status_code == 400
    for bad in ('ftp://fw/x.bin', 'https://user:pw@fw/x.bin', 'https://fw/a b.bin', 'javascript:alert(1)'):
        assert client.post(base, headers=H, json={'url': bad, 'confirm': 'UPGRADE FIRMWARE'}).status_code == 400, bad
    with app.app_context():
        onu_config.acquire(oid, 'omci', 'uji', 60)
        db.session.commit()
    assert client.post(base, headers=H, json={'url': url, 'confirm': 'UPGRADE FIRMWARE'}).status_code == 409
    with app.app_context():
        onu_config.release(oid)
        db.session.commit()
    r = client.post(base, headers=H, json={'url': url, 'confirm': 'UPGRADE FIRMWARE'})
    assert r.status_code == 200
    req = calls[-1][1]
    assert req['rpc'] == 'Download' and req['url'] == url and req['file_type'] == '1 Firmware Upgrade Image'
    assert client.post('/api/acs/devices/99999/firmware', headers=H, json={'url': url, 'confirm': 'UPGRADE FIRMWARE'}).status_code == 404
