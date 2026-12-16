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


# ---- Halaman perangkat Native ACS (daftar bergaya GenieACS + detail mandiri) ----

def _state(did, domain, value, unit='', valid=True):
    from models import AcsDeviceState
    db.session.add(AcsDeviceState(device_id=did, domain=domain, raw_path='X', raw_value=str(value), value=str(value),
                                  unit=unit, encoding='string', valid=valid, updated_at=_now()))


def test_device_list_has_summary_online_flag_and_status_filters(client):
    with app.app_context():
        _, d1, d2 = _seed()
        _state(d1, 'optical.rx_power', '-21.5', 'dBm')
        _state(d1, 'optical.temperature', '41.2', 'C')
        _state(d1, 'wifi.clients_24', '3')
        _state(d1, 'wan.ip', '10.9.9.9')
        _state(d1, 'optical.tx_power', 'abc', valid=False)  # tidak valid → tidak masuk ringkasan
        db.session.commit()
    login(client)
    r = client.get('/api/acs/devices').get_json()
    by = {d['id']: d for d in r['devices']}
    assert by[d1]['online'] is True and by[d2]['online'] is False
    assert by[d1]['summary'] == {'rx_dbm': -21.5, 'temp_c': 41.2, 'clients_24': 3.0, 'wan_ip': '10.9.9.9'}
    assert by[d2]['summary'] == {}
    assert [d['id'] for d in client.get('/api/acs/devices?filter=online').get_json()['devices']] == [d1]
    assert [d['id'] for d in client.get('/api/acs/devices?filter=offline').get_json()['devices']] == [d2]


def test_device_detail_standalone_for_mapped_and_unmapped(client):
    with app.app_context():
        oid, d1, d2 = _seed()
        _state(d1, 'optical.rx_power', '-19.0', 'dBm')
        db.session.commit()
    login(client)
    r = client.get(f'/api/acs/devices/{d1}').get_json()
    assert r['device']['id'] == d1 and r['device']['online'] is True
    assert r['device']['map']['onu_id'] == oid and r['device']['summary']['rx_dbm'] == -19.0
    assert r['state']['items'][0]['domain'] == 'optical.rx_power'
    assert 'params' in r and 'tasks' in r and 'events' in r and 'olt' in r
    assert all('payload' not in t for t in r['tasks'])
    r2 = client.get(f'/api/acs/devices/{d2}').get_json()
    assert r2['device']['map'] is None and r2['device']['online'] is False and 'olt' not in r2
    assert 'onu_candidates' in r2
    assert client.get('/api/acs/devices/999999').status_code == 404


def test_device_action_and_cancel_work_without_onu_link(client, monkeypatch):
    calls = []

    def fake_create(device_key, request, created_by=None, idempotency_key=None, priority=0):
        calls.append((device_key, request, idempotency_key))
        return {'id': 7, 'status': 'queued'}
    monkeypatch.setattr(acs_client, 'create_task', fake_create)
    monkeypatch.setattr(acs_client, 'connection_request', lambda *a, **k: {'status': 'sent'})
    monkeypatch.setattr(acs_client, 'cancel_task', lambda tid, by=None: {'id': tid, 'status': 'cancelled'})
    with app.app_context():
        _, d1, d2 = _seed()
        key2 = db.session.get(__import__('models').AcsDevice, d2).device_key
    login(client)
    r = client.post(f'/api/acs/devices/{d2}/action', json={'action': 'reboot'}, headers=H)  # d2 tanpa tautan ONU
    assert r.status_code == 200 and r.get_json()['delivery'] == 'connection_request'
    assert calls[-1][0] == key2 and calls[-1][1]['rpc'] == 'Reboot' and calls[-1][2].startswith(f'dev{d2}-reboot-')
    assert client.post(f'/api/acs/devices/{d2}/action', json={'action': 'factory_reset'}, headers=H).status_code == 400
    assert client.post(f'/api/acs/devices/{d2}/action', json={'action': 'nope'}, headers=H).status_code == 400
    assert client.post('/api/acs/devices/999999/action', json={'action': 'reboot'}, headers=H).status_code == 404
    # tugas milik perangkat lain tidak bisa dibatalkan lewat perangkat ini (tugas #1 milik d1)
    assert client.post(f'/api/acs/devices/{d2}/tasks/1/cancel', headers=H).status_code == 404
    assert client.post(f'/api/acs/devices/{d2}/tasks/4/cancel', headers=H).status_code == 200


# ---- Pengambilan parameter otomatis (acs_autorefresh) ----

def _gpv(key, status, ago_h):
    t = _now() - timedelta(hours=ago_h)
    n = (db.session.query(db.func.max(AcsTask.id)).scalar() or 0) + 1
    db.session.add(AcsTask(id=n, device_key=key, rpc='GetParameterValues', payload='{}', payload_encrypted=False, status=status,
                           priority=0, attempts=1, max_attempts=3, created_at=t, finished_at=t if status != 'queued' else None))


def test_autorefresh_due_rules(client):
    import acs_autorefresh
    from models import AcsDevice
    with app.app_context():
        _seed()
        AcsTask.query.filter_by(rpc='GetParameterValues').delete()   # buang tugas GPV bawaan _seed
        d1, d2 = AcsDevice.query.order_by(AcsDevice.id).all()
        d1.data_model = d2.data_model = 'tr098'
        d2.last_inform_at = _now()          # d2 online juga
        db.session.commit()
        # belum pernah diambil → keduanya jatuh tempo
        assert {d.device_key for d in acs_autorefresh.due_devices(interval_h=6)} == {d1.device_key, d2.device_key}
        _gpv(d1.device_key, 'completed', 1)         # baru selesai → tidak jatuh tempo
        _gpv(d2.device_key, 'queued', 0)            # masih antre → tidak dobel
        db.session.commit()
        assert acs_autorefresh.due_devices(interval_h=6) == []
        # selesai >6 jam lalu → jatuh tempo; gagal 2 jam lalu → diulang lebih cepat (1 jam)
        AcsTask.query.filter_by(device_key=d1.device_key).delete()
        AcsTask.query.filter_by(device_key=d2.device_key).delete()
        _gpv(d1.device_key, 'completed', 7)
        _gpv(d2.device_key, 'failed', 2)
        db.session.commit()
        assert {d.device_key for d in acs_autorefresh.due_devices(interval_h=6)} == {d1.device_key, d2.device_key}
        assert acs_autorefresh.due_devices(interval_h=0) == []        # dimatikan


def test_autorefresh_cycle_queues_gpv_with_profile_roots(client, monkeypatch):
    import acs_autorefresh
    from models import AcsDevice
    calls = []
    monkeypatch.setattr(acs_client, 'configured', lambda: True)
    monkeypatch.setattr(acs_client, 'profile', lambda key: {'refresh': ['InternetGatewayDevice.WANDevice.']})
    monkeypatch.setattr(acs_client, 'create_task',
                        lambda key, req, created_by=None, idempotency_key=None, priority=0: calls.append((key, req, created_by, idempotency_key)) or {'id': 1})
    with app.app_context():
        _seed()
        AcsTask.query.filter_by(rpc='GetParameterValues').delete()
        d1 = AcsDevice.query.order_by(AcsDevice.id).first()
        d1.data_model, d1.profile_key = 'tr098', 'huawei-tr098'
        db.session.commit()
        st = acs_autorefresh.run_cycle()
        assert st['queued'] == 1 and st['error'] is None
    key, req, by, idem = calls[0]
    assert key == d1.device_key and req == {'rpc': 'GetParameterValues', 'names': ['InternetGatewayDevice.WANDevice.']}
    assert by == 'nms-auto' and idem.startswith(f'auto{d1.id}-')


def test_autorefresh_service_down_stops_cycle_quietly(client, monkeypatch):
    import acs_autorefresh
    from models import AcsDevice
    monkeypatch.setattr(acs_client, 'configured', lambda: True)
    monkeypatch.setattr(acs_client, 'profile', lambda key: None)

    def down(*a, **k):
        raise acs_client.AcsUnavailable('mati')
    monkeypatch.setattr(acs_client, 'create_task', down)
    with app.app_context():
        _seed()
        AcsTask.query.filter_by(rpc='GetParameterValues').delete()
        AcsDevice.query.update({'data_model': 'tr098', 'last_inform_at': _now()})
        db.session.commit()
        st = acs_autorefresh.run_cycle()
    assert st['queued'] == 0 and st['error'] == 'mati'


def test_settings_autorefresh_hours_roundtrip(client):
    with app.app_context():
        _seed()
    login(client)
    assert client.get('/api/acs/settings').get_json()['autorefresh_hours'] == 6
    r = client.put('/api/acs/settings', json={'autorefresh_hours': 12}, headers=H).get_json()
    assert r['autorefresh_hours'] == 12 and r['map_minutes'] == 10
    assert client.put('/api/acs/settings', json={'autorefresh_hours': 9999}, headers=H).get_json()['autorefresh_hours'] == 168
    assert client.put('/api/acs/settings', json={'autorefresh_hours': 'x'}, headers=H).status_code == 400
    assert client.put('/api/acs/settings', json={}, headers=H).status_code == 400
