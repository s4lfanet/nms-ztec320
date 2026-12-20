"""Phase 7 — pemetaan ONU ↔ perangkat Native ACS."""
import json
import os
import secrets
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client
import acs_mapping
from acs_mapping import normalize_mac, normalize_serial
from app import app, db
from models import (AcsDevice, AcsDeviceMap, AcsMapHistory, AcsParameter, OLT, ONU, OnuLinkState, Role, User)


@pytest.fixture
def client():
    from sqlalchemy import create_engine
    app.config['TESTING'] = True
    app.config['WTF_CSRF_ENABLED'] = False
    app.config['SESSION_COOKIE_DOMAIN'] = None
    tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
    tmp.close()
    engine = create_engine(f'sqlite:///{tmp.name}')
    with app.app_context():
        orig = db.engines.get(None)
        db.engines[None] = engine
        db.create_all()
        role = Role(name='Full Access', permissions='all_olt', is_system=True)
        viewer = Role(name='Viewer', permissions='view_dashboard', is_system=False)
        db.session.add_all([role, viewer])
        db.session.flush()
        admin = User(username='admin', full_name='Admin', is_super_admin=True, role_id=role.id)
        admin.set_password(ADMIN_PW)
        guest = User(username='tamu', full_name='Tamu', is_super_admin=False, role_id=viewer.id)
        guest.set_password(GUEST_PW)
        db.session.add_all([admin, guest, OLT(id=1, name='OLT-1', ip_address='10.0.0.1')])
        db.session.commit()
    with app.test_client() as c:
        yield c
    with app.app_context():
        db.drop_all()
        if orig is not None:
            db.engines[None] = orig
        else:
            db.engines.pop(None, None)
    engine.dispose()
    os.unlink(tmp.name)


H = {'X-Requested-With': 'XMLHttpRequest'}
# Password uji acak per proses (tidak ada kredensial literal di repo).
ADMIN_PW = secrets.token_hex(8)
GUEST_PW = secrets.token_hex(8)


def login(c, user='admin', pw=None):
    pw = pw or ADMIN_PW
    r = c.post('/api/auth/login', data=json.dumps({'username': user, 'password': pw}), content_type='application/json')
    assert r.status_code == 200


def onu(name, sn, pppoe=''):
    o = ONU(olt_id=1, name=name, serial_number=sn, pppoe=pppoe, status='online')
    db.session.add(o)
    db.session.flush()
    return o


def device(serial, params=(), oui='00259E', pc='EG8145V5'):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    d = AcsDevice(device_key=f'{oui}-{pc}-{serial}', oui=oui, product_class=pc, serial_number=serial,
                  manufacturer='Uji', inform_count=1, first_seen_at=now, last_inform_at=now)
    db.session.add(d)
    db.session.flush()
    for path, value in params:
        db.session.add(AcsParameter(device_id=d.id, path=path, value=value, xsd_type='string', secret=False, updated_at=now))
    db.session.flush()
    return d


WAN_MAC = 'InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.MACAddress'
WAN_USER = 'InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.Username'


def map_of(onu_id):
    return AcsDeviceMap.query.filter_by(onu_id=onu_id).first()


# ---------- normalisasi ----------

def test_normalize_serial_forms():
    assert normalize_serial('48575443ABCD1234') == 'HWTCABCD1234'
    assert normalize_serial('hwtc-abcd1234') == 'HWTCABCD1234'
    assert normalize_serial(' ZTEG C8A1B2C3 ') == 'ZTEGC8A1B2C3'
    assert normalize_serial('5A544547C8A1B2C3') == 'ZTEGC8A1B2C3'
    # Heksa 16 digit yang bukan vendor ASCII tidak diubah.
    assert normalize_serial('0011223344556677') == '0011223344556677'
    assert normalize_serial('') == ''


def test_normalize_mac():
    assert normalize_mac('AA:BB:CC:00:11:22') == 'aabbcc001122'
    assert normalize_mac('aabb.cc00.1122') == 'aabbcc001122'
    assert normalize_mac('00:00:00:00:00:00') == ''
    assert normalize_mac('bukan-mac') == ''


# ---------- rekonsiliasi ----------

def test_exact_serial_including_hex_form_links_automatically(client):
    with app.app_context():
        o = onu('pelanggan-a', 'HWTCABCD1234')
        device('48575443ABCD1234')
        db.session.commit()
        stats = acs_mapping.reconcile_all()
        assert stats['linked'] == 1
        m = map_of(o.id)
        assert m.confidence == 'exact' and not m.pinned and not m.stale
        assert AcsMapHistory.query.filter_by(onu_id=o.id, action='link').count() == 1
        # Idempoten: rekonsiliasi ulang tidak menambah riwayat.
        stats = acs_mapping.reconcile_all()
        assert stats.get('linked', 0) == 0 and stats['kept'] == 1
        assert AcsMapHistory.query.count() == 1


def test_mac_matches_pppoe_caller_id_high(client):
    with app.app_context():
        o = onu('pelanggan-b', 'ZTEG11111111')
        db.session.add(OnuLinkState(onu_id=o.id, caller_id='AA:BB:CC:00:11:22', pppoe_user='budi@isp'))
        device('SERIALBEDA01', [(WAN_MAC, 'aa:bb:cc:00:11:22')])
        db.session.commit()
        acs_mapping.reconcile_all()
        assert map_of(o.id).confidence == 'high'


def test_possible_and_ambiguous_are_not_linked(client):
    with app.app_context():
        a = onu('a', 'ZTEG00000001', pppoe='sama@isp')
        b = onu('b', 'ZTEG00000002')
        c = onu('c', 'ZTEG00000003')
        db.session.add(OnuLinkState(onu_id=b.id, caller_id='aa:bb:cc:00:00:05'))
        db.session.add(OnuLinkState(onu_id=c.id, caller_id='aa:bb:cc:00:00:09'))
        # Hanya username PPPoE → possible.
        device('X1', [(WAN_USER, 'SAMA@isp')])
        # MAC ±1 → possible.
        device('X2', [(WAN_MAC, 'aa:bb:cc:00:00:06')])
        db.session.commit()
        stats = acs_mapping.reconcile_all()
        assert stats.get('linked', 0) == 0 and stats['possible'] == 2
        assert AcsDeviceMap.query.count() == 0

        # Dua ONU dengan serial sama → ambigu.
        onu('d1', 'ALCL0000000A')
        onu('d2', 'alcl-0000000a')
        device('ALCL0000000A')
        db.session.commit()
        stats = acs_mapping.reconcile_all()
        assert stats['ambiguous'] == 1 and AcsDeviceMap.query.count() == 0


def test_two_devices_claiming_same_onu_are_both_left_unlinked(client):
    with app.app_context():
        o = onu('dobel', 'ZTEG22222222')
        db.session.add(OnuLinkState(onu_id=o.id, caller_id='aa:bb:cc:dd:ee:01'))
        device('ZTEG22222222')
        device('LAIN000001', [(WAN_MAC, 'aa:bb:cc:dd:ee:01')])
        db.session.commit()
        stats = acs_mapping.reconcile_all()
        assert stats['ambiguous'] == 2
        assert map_of(o.id) is None


def test_lost_evidence_marks_stale_not_deleted_then_restores(client):
    with app.app_context():
        o = onu('ganti', 'HWTC33333333')
        d = device('HWTC33333333')
        db.session.commit()
        acs_mapping.reconcile_all()
        o.serial_number = 'HWTC99999999'  # ONU diganti / serial di OLT berubah
        db.session.commit()
        stats = acs_mapping.reconcile_all()
        m = map_of(o.id)
        assert stats['stale'] == 1 and m is not None and m.stale
        # Rekonsiliasi berikutnya tidak menambah riwayat stale berulang.
        acs_mapping.reconcile_all()
        assert AcsMapHistory.query.filter_by(action='stale').count() == 1
        o.serial_number = 'HWTC33333333'
        db.session.commit()
        acs_mapping.reconcile_all()
        assert not map_of(o.id).stale
        assert AcsMapHistory.query.filter_by(action='restore', device_key=d.device_key).count() == 1


def test_replacement_cpe_takes_over_stale_link_only(client):
    with app.app_context():
        o = onu('pelanggan', 'ZTEG44444444')
        old = device('ZTEG44444444', pc='F609')
        db.session.commit()
        acs_mapping.reconcile_all()
        # Modem lama diganti: perangkat ACS baru dengan serial baru, serial ONU di OLT ikut berubah.
        o.serial_number = 'ZTEG55555555'
        new = device('ZTEG55555555', pc='F670L')
        db.session.commit()
        acs_mapping.reconcile_all()
        m = map_of(o.id)
        assert m.device_id == new.id and m.confidence == 'exact'
        assert AcsDeviceMap.query.filter_by(device_id=old.id).first() is None
        assert AcsMapHistory.query.filter_by(device_key=old.device_key, action='replace').count() == 1


def test_manual_link_is_never_overridden(client):
    with app.app_context():
        o1 = onu('o1', 'ZTEG66666666')
        o2 = onu('o2', 'ZTEG77777777')
        d = device('ZTEG66666666')
        db.session.commit()
        acs_mapping.manual_link(d.id, o2.id, 'tian')
        stats = acs_mapping.reconcile_all()
        m = AcsDeviceMap.query.filter_by(device_id=d.id).first()
        assert m.onu_id == o2.id and m.pinned and m.confidence == 'manual'
        assert stats['manual'] == 1 and map_of(o1.id) is None
        with pytest.raises(acs_mapping.MapConflict):
            acs_mapping.manual_link(d.id, o1.id, 'tian')
        acs_mapping.manual_link(d.id, o1.id, 'tian', replace=True)
        assert map_of(o1.id).device_id == d.id and map_of(o2.id) is None


def test_deleting_onu_removes_link_keeps_history(client):
    with app.app_context():
        from helpers import delete_onu_dependents
        o = onu('hapus', 'ZTEG88888888')
        device('ZTEG88888888')
        db.session.commit()
        acs_mapping.reconcile_all()
        delete_onu_dependents([o.id])
        db.session.delete(o)
        db.session.commit()
        assert AcsDeviceMap.query.count() == 0
        assert AcsMapHistory.query.filter_by(onu_id=o.id).count() == 1


# ---------- API ----------

def test_api_flow_and_permissions(client):
    with app.app_context():
        o = onu('api', 'HWTCAAAA0001')
        o2 = onu('api-2', 'HWTCAAAA0002')
        d = device('HWTCAAAA0001')
        d2 = device('TANPA-PASANGAN')
        db.session.commit()
        oid, o2id, did, d2id = o.id, o2.id, d.id, d2.id

    login(client, 'tamu', GUEST_PW)
    assert client.get('/api/acs/devices').status_code == 403
    # Dengan header CSRF yang benar, penolakan berasal dari izin.
    r = client.post('/api/acs/reconcile', headers=H)
    assert r.status_code == 403 and 'X-Requested-With' not in (r.get_data(as_text=True))
    assert client.post('/api/acs/map', json={'device_id': 1, 'onu_id': 1}, headers=H).status_code == 403
    client.post('/api/auth/logout', headers=H)

    login(client)
    r = client.get('/api/acs/devices?filter=unmapped').get_json()
    assert r['total'] == 2
    by_key = {x['device_key']: x for x in r['devices']}
    assert by_key['00259E-EG8145V5-HWTCAAAA0001']['classification'] == 'exact'
    assert by_key['00259E-EG8145V5-HWTCAAAA0001']['candidates'][0]['onu_name'] == 'api'
    assert by_key['00259E-EG8145V5-TANPA-PASANGAN']['classification'] == 'unmapped'
    assert client.get('/api/acs/devices?filter=salah').status_code == 400

    r = client.get(f'/api/onu/{oid}/acs').get_json()
    assert r['device'] is None and r['candidates'][0]['confidence'] == 'exact'

    resp = client.post('/api/acs/reconcile', headers=H)
    r = resp.get_json()
    assert resp.status_code == 200, (resp.status_code, r)
    assert r['stats']['linked'] == 1
    r = client.get(f'/api/onu/{oid}/acs').get_json()
    assert r['device']['device_key'].endswith('HWTCAAAA0001') and r['device']['map']['confidence'] == 'exact'

    r = client.post('/api/acs/map', json={'device_id': d2id, 'onu_id': oid}, headers=H)
    assert r.status_code == 409
    r = client.post('/api/acs/map', json={'device_id': d2id, 'onu_id': o2id}, headers=H)
    assert r.status_code == 200 and r.get_json()['map']['pinned']
    assert client.get('/api/acs/devices?filter=manual').get_json()['total'] == 1
    assert client.get('/api/acs/devices?q=api-2').get_json()['total'] == 1

    assert client.delete(f'/api/acs/map/{o2id}', headers=H).status_code == 200
    assert client.delete(f'/api/acs/map/{o2id}', headers=H).status_code == 404
    hist = client.get(f'/api/acs/map-history?onu_id={o2id}').get_json()['history']
    assert [h['action'] for h in hist] == ['unlink', 'link']
    assert client.post('/api/acs/map', json={'device_id': 'x'}, headers=H).status_code == 400
    assert client.post('/api/acs/map', json={'device_id': 999, 'onu_id': oid}, headers=H).status_code == 404
    _ = did


def test_reconcile_scales_linearly(client):
    """5.000 ONU + 5.000 perangkat: harus selesai dalam hitungan detik (indeks, bukan O(n²))."""
    import time
    with app.app_context():
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.bulk_save_objects([ONU(olt_id=1, name=f'o{i}', serial_number=f'ZTEG{i:08X}', status='online') for i in range(5000)])
        db.session.bulk_save_objects([AcsDevice(device_key=f'X-Y-ZTEG{i:08X}', oui='X', product_class='Y', serial_number=f'ZTEG{i:08X}',
                                                manufacturer='', inform_count=1, first_seen_at=now, last_inform_at=now) for i in range(5000)])
        db.session.commit()
        t = time.time()
        stats = acs_mapping.reconcile_all()
        took = time.time() - t
        print(f'reconcile 5000: {took:.2f}s')
        assert stats['linked'] == 5000
        assert took < 30, took


# ---------- Phase 8: panel ONU ----------

def _setup_mapped():
    o = onu('panel', 'HWTCBBBB0001')
    d = device('HWTCBBBB0001', [('InternetGatewayDevice.DeviceInfo.SoftwareVersion', 'V1'),
                                ('InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase', '')])
    d.data_model = 'tr098'
    p = AcsParameter.query.filter(AcsParameter.path.like('%KeyPassphrase')).first()
    p.secret = True
    db.session.commit()
    acs_mapping.reconcile_all()
    return o.id, d.id, d.device_key


def test_onu_acs_detail_hidden_when_native_acs_unused(client):
    with app.app_context():
        oid = onu('kosong', 'ZTEG00000099').id
        db.session.commit()
    login(client)
    r = client.get(f'/api/onu/{oid}/acs').get_json()
    assert r['enabled'] is False and r['device'] is None


def test_onu_acs_detail_masks_secrets_and_lists_tasks(client):
    from models import AcsTask
    with app.app_context():
        oid, _, key = _setup_mapped()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.add(AcsTask(device_key=key, rpc='SetParameterValues', payload='gAAAA-terenkripsi', payload_encrypted=True,
                               status='queued', priority=0, attempts=0, max_attempts=3, created_at=now))
        # Hasil GPV dari versi layanan lama memuat nilai mentah (termasuk PSK) — tidak boleh diteruskan.
        psk = secrets.token_hex(6)
        db.session.add(AcsTask(device_key=key, rpc='GetParameterValues', payload='{}', payload_encrypted=False,
                               status='completed', priority=0, attempts=1, max_attempts=3, created_at=now,
                               result=json.dumps({'rpc': 'GetParameterValues', 'params': [
                                   {'name': 'Device.WiFi.AccessPoint.1.Security.KeyPassphrase', 'value': psk}]})))
        db.session.commit()
    login(client)
    raw = client.get(f'/api/onu/{oid}/acs')
    assert psk not in raw.get_data(as_text=True)
    r = raw.get_json()
    gpv = next(t for t in r['tasks'] if t['rpc'] == 'GetParameterValues')
    assert gpv['result'] == {'rpc': 'GetParameterValues', 'count': 1}
    assert r['enabled'] and r['device']['device_key'] == key
    secret = [p for p in r['params'] if p['secret']]
    assert secret and all(p['value'] == '***' for p in secret)
    assert any(t['rpc'] == 'SetParameterValues' for t in r['tasks'])
    assert all('payload' not in t for t in r['tasks'])


def test_onu_acs_action_sends_task_with_guards(client, monkeypatch):
    calls = []

    def fake_create(device_key, request, created_by=None, idempotency_key=None, priority=0):
        calls.append((device_key, request, created_by, idempotency_key))
        return {'id': 7, 'status': 'queued', 'delivery': 'next_inform'}
    monkeypatch.setattr(acs_client, 'create_task', fake_create)
    with app.app_context():
        oid, _, key = _setup_mapped()
        other = onu('tanpa-tautan', 'ZTEG12121212').id
        db.session.commit()
    login(client)
    r = client.post(f'/api/onu/{oid}/acs/action', json={'action': 'refresh'}, headers=H)
    assert r.status_code == 200 and r.get_json()['delivery'] == 'next_inform'
    assert calls[-1][0] == key and calls[-1][1] == {'rpc': 'GetParameterValues', 'names': ['InternetGatewayDevice.']}
    assert calls[-1][2] == 'admin' and calls[-1][3].startswith(f'onu{oid}-refresh-')
    r = client.post(f'/api/onu/{oid}/acs/action', json={'action': 'reboot'}, headers=H)
    assert r.status_code == 200 and calls[-1][1]['rpc'] == 'Reboot'
    # Factory reset wajib konfirmasi ketik.
    assert client.post(f'/api/onu/{oid}/acs/action', json={'action': 'factory_reset'}, headers=H).status_code == 400
    r = client.post(f'/api/onu/{oid}/acs/action', json={'action': 'factory_reset', 'confirm': 'FACTORY RESET'}, headers=H)
    assert r.status_code == 200 and calls[-1][1] == {'rpc': 'FactoryReset'}
    assert client.post(f'/api/onu/{oid}/acs/action', json={'action': 'format'}, headers=H).status_code == 400
    assert client.post(f'/api/onu/{other}/acs/action', json={'action': 'reboot'}, headers=H).status_code == 404
    n = len(calls)
    # Tautan basi → perintah ditolak.
    with app.app_context():
        AcsDeviceMap.query.filter_by(onu_id=oid).first().stale = True
        db.session.commit()
    assert client.post(f'/api/onu/{oid}/acs/action', json={'action': 'reboot'}, headers=H).status_code == 409
    assert len(calls) == n


def test_onu_acs_action_service_errors(client, monkeypatch):
    def down(*a, **k):
        raise acs_client.AcsUnavailable('layanan Native ACS tidak dapat dihubungi')
    monkeypatch.setattr(acs_client, 'create_task', down)
    with app.app_context():
        oid, _, _ = _setup_mapped()
    login(client)
    r = client.post(f'/api/onu/{oid}/acs/action', json={'action': 'reboot'}, headers=H)
    assert r.status_code == 503 and 'dihubungi' in r.get_json()['message']


def test_onu_acs_action_requires_manage_permission(client):
    with app.app_context():
        oid, _, _ = _setup_mapped()
    login(client, 'tamu', GUEST_PW)
    assert client.post(f'/api/onu/{oid}/acs/action', json={'action': 'reboot'}, headers=H).status_code == 403
    assert client.get(f'/api/onu/{oid}/acs').status_code == 403


def test_cancel_only_tasks_of_this_onu(client, monkeypatch):
    from models import AcsTask
    monkeypatch.setattr(acs_client, 'cancel_task', lambda tid, by=None: {'id': tid, 'status': 'cancelled'})
    with app.app_context():
        oid, _, key = _setup_mapped()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        mine = AcsTask(device_key=key, rpc='Reboot', payload='{}', payload_encrypted=False, status='queued', priority=0,
                       attempts=0, max_attempts=3, created_at=now)
        other = AcsTask(device_key='LAIN-X-1', rpc='Reboot', payload='{}', payload_encrypted=False, status='queued',
                        priority=0, attempts=0, max_attempts=3, created_at=now)
        db.session.add_all([mine, other])
        db.session.commit()
        mine_id, other_id = mine.id, other.id
    login(client)
    assert client.post(f'/api/onu/{oid}/acs/tasks/{other_id}/cancel', headers=H).status_code == 404
    r = client.post(f'/api/onu/{oid}/acs/tasks/{mine_id}/cancel', headers=H)
    assert r.status_code == 200 and r.get_json()['task']['status'] == 'cancelled'


def test_acs_client_without_token_is_unavailable(monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    assert acs_client.configured() is False
    with pytest.raises(acs_client.AcsUnavailable):
        acs_client.create_task('k', {'rpc': 'Reboot', 'command_key': ''})


# ---- Phase 3: profil vendor ----

def _set_profile(key, status='unverified'):
    d = AcsDevice.query.first()
    d.profile_key, d.profile_version, d.profile_status = key, 1, status
    db.session.commit()


def test_onu_acs_detail_includes_profile(client):
    with app.app_context():
        oid, _, _ = _setup_mapped()
        _set_profile('huawei-tr098')
    login(client)
    r = client.get(f'/api/onu/{oid}/acs').get_json()
    assert r['device']['profile'] == {'key': 'huawei-tr098', 'version': 1, 'status': 'unverified'}


def test_refresh_uses_profile_roots_and_falls_back(client, monkeypatch):
    calls = []
    monkeypatch.setattr(acs_client, 'create_task',
                        lambda key, req, **kw: calls.append(req) or {'id': 1, 'status': 'queued', 'delivery': 'next_inform'})
    profiles = {'huawei-tr098': {'refresh': ['InternetGatewayDevice.DeviceInfo.', 'InternetGatewayDevice.WANDevice.',
                                             'Device.Asing.']}}
    monkeypatch.setattr(acs_client, 'profile', lambda key: profiles.get(key))
    with app.app_context():
        oid, _, _ = _setup_mapped()
        _set_profile('huawei-tr098')
    login(client)
    assert client.post(f'/api/onu/{oid}/acs/action', json={'action': 'refresh'}, headers=H).status_code == 200
    # Akar dari profil; akar dari data model lain dibuang.
    assert calls[-1]['names'] == ['InternetGatewayDevice.DeviceInfo.', 'InternetGatewayDevice.WANDevice.']
    with app.app_context():
        _set_profile('tidak-dikenal')
    # Profil tidak dikenal → seluruh akar data model.
    client.post(f'/api/onu/{oid}/acs/action', json={'action': 'refresh', 'n': 2}, headers=H)
    assert calls[-1]['names'] == ['InternetGatewayDevice.']


def test_refresh_profile_lookup_unavailable_is_503(client, monkeypatch):
    def down(key):
        raise acs_client.AcsUnavailable('layanan Native ACS tidak dapat dihubungi')
    monkeypatch.setattr(acs_client, 'profile', down)
    with app.app_context():
        oid, _, _ = _setup_mapped()
        _set_profile('zte-tr098')
    login(client)
    assert client.post(f'/api/onu/{oid}/acs/action', json={'action': 'refresh'}, headers=H).status_code == 503


def test_acs_client_profile_rejects_unsafe_key(monkeypatch):
    monkeypatch.setattr(acs_client, '_call', lambda *a, **k: pytest.fail('tidak boleh memanggil layanan'))
    for key in ('', '../status', 'A-B', 'x' * 65, 'a/b'):
        assert acs_client.profile(key) is None


# ---- Phase 4: nilai ternormalisasi ----

def test_onu_acs_detail_includes_normalized_state_and_olt_separately(client):
    from datetime import timedelta
    from models import AcsDeviceState
    with app.app_context():
        oid, did, _ = _setup_mapped()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.add_all([
            AcsDeviceState(device_id=did, domain='optical.rx_power', raw_path='X.RXPower', raw_value='-215',
                           value='-21.5', unit='dBm', encoding='auto_dbm', valid=True,
                           note='satuan ditebak (profil belum terverifikasi)', profile_key='huawei-tr098',
                           profile_version=1, updated_at=now),
            AcsDeviceState(device_id=did, domain='wifi.ssid_24', raw_path='X.SSID', raw_value='Lama', value='Lama',
                           unit='', encoding='string', valid=True, updated_at=now - timedelta(days=1)),
            AcsDeviceState(device_id=did, domain='optical.tx_power', raw_path='X.TXPower', raw_value='N/A',
                           value=None, unit='', encoding='auto_dbm', valid=False, note='bukan angka', updated_at=now),
        ])
        o = db.session.get(ONU, oid)
        o.status, o.onu_rx_power = 'online', -22.1
        db.session.commit()
    login(client)
    r = client.get(f'/api/onu/{oid}/acs').get_json()
    items = {i['domain']: i for i in r['state']['items']}
    assert [i['domain'] for i in r['state']['items']][:2] == ['optical.rx_power', 'optical.tx_power']
    assert items['optical.rx_power']['value'] == '-21.5' and not items['optical.rx_power']['stale']
    assert 'ditebak' in items['optical.rx_power']['note']
    assert items['wifi.ssid_24']['stale'] is True  # 1 hari > 2× interval bawaan
    assert items['optical.tx_power']['valid'] is False and items['optical.tx_power']['raw_value'] == 'N/A'
    # RX dari OLT dikirim terpisah, tidak menimpa nilai ACS.
    assert r['olt']['onu_rx_power'] == -22.1
    with app.app_context():
        import acs_state
        assert acs_state.values(did) == {'optical.rx_power': '-21.5'}


def test_state_stale_uses_reported_inform_interval(client):
    from datetime import timedelta
    from models import AcsDeviceState
    import acs_state
    with app.app_context():
        _, did, _ = _setup_mapped()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.add(AcsParameter(device_id=did, path='InternetGatewayDevice.ManagementServer.PeriodicInformInterval',
                                    value='86400', xsd_type='unsignedInt', secret=False, updated_at=now))
        db.session.add(AcsDeviceState(device_id=did, domain='wan.ip', raw_path='X', raw_value='10.0.0.1',
                                      value='10.0.0.1', unit='', encoding='string', valid=True,
                                      updated_at=now - timedelta(hours=30)))
        db.session.commit()
        st = acs_state.device_state(did, now=now)
        assert st['inform_interval'] == 86400 and st['items'][0]['stale'] is False


def test_device_list_shows_and_searches_mac(client):
    with app.app_context():
        d = device('MACSN0001')
        d.mac_address = 'AA:BB:CC:DD:EE:FF'
        device('MACSN0002')
        db.session.commit()
    login(client)
    for term in ('aa:bb:cc', 'AABB.CCDD', 'aa-bb-cc-dd-ee-ff', 'ddeeff'):
        r = client.get('/api/acs/devices', query_string={'q': term}).get_json()
        assert [x['serial_number'] for x in r['devices']] == ['MACSN0001'], term
        assert r['devices'][0]['mac_address'] == 'AA:BB:CC:DD:EE:FF'
    # Serial tetap bisa dicari, dan MAC kosong tampil sebagai null.
    r = client.get('/api/acs/devices', query_string={'q': 'MACSN0002'}).get_json()
    assert [x['mac_address'] for x in r['devices']] == [None]


def test_tags_and_faults_flow(client):
    from models import AcsTask
    with app.app_context():
        d1 = device('TAGSN0001')
        d2 = device('TAGSN0002')
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        t1 = AcsTask(device_key=d1.device_key, rpc='SetParameterValues', status='failed', fault_code=9005,
                     fault_string='Invalid parameter name', created_at=now, finished_at=now)
        t2 = AcsTask(device_key=d2.device_key, rpc='Reboot', status='failed', fault_code=9002,
                     fault_string='Internal error', created_at=now, finished_at=now)
        t3 = AcsTask(device_key=d2.device_key, rpc='GetParameterValues', status='completed', created_at=now)
        db.session.add_all([t1, t2, t3])
        db.session.commit()
        i1, i2, k1, k2 = d1.id, d2.id, t1.id, t2.id
    login(client)
    # Tag: normalisasi, validasi, filter, bulk.
    r = client.put(f'/api/acs/devices/{i1}/tags', headers=H, json={'tags': ['Rumah', ' rumah ', 'vip']})
    assert r.get_json()['tags'] == ['rumah', 'vip']
    assert client.put(f'/api/acs/devices/{i1}/tags', headers=H, json={'tags': ['bad/tag']}).status_code == 400
    assert client.put(f'/api/acs/devices/{i1}/tags', headers=H, json={'tags': [str(n) for n in range(25)]}).status_code == 400
    r = client.post('/api/acs/tags/bulk', headers=H, json={'device_ids': [i1, i2, 99999], 'add': ['batch1'], 'remove': ['vip']}).get_json()
    assert r['devices'] == 2 and r['added'] == 2 and r['removed'] == 1
    assert client.post('/api/acs/tags/bulk', headers=H, json={'device_ids': [], 'add': ['x']}).status_code == 400
    assert {t['tag']: t['count'] for t in client.get('/api/acs/tags').get_json()['tags']} == {'batch1': 2, 'rumah': 1}
    rows = client.get('/api/acs/devices', query_string={'tag': 'rumah'}).get_json()['devices']
    assert [x['serial_number'] for x in rows] == ['TAGSN0001'] and rows[0]['tags'] == ['batch1', 'rumah']
    assert client.get(f'/api/acs/devices/{i1}').get_json()['device']['tags'] == ['batch1', 'rumah']
    # Fault: hanya tugas failed, grup per kode, ack.
    f = client.get('/api/acs/faults').get_json()
    assert f['total'] == 2 and {g['fault_code'] for g in f['groups']} == {9005, 9002}
    assert f['faults'][0]['serial'] in ('TAGSN0001', 'TAGSN0002')
    assert client.get('/api/acs/faults', query_string={'code': '9005'}).get_json()['total'] == 1
    assert client.post('/api/acs/faults/ack', headers=H, json={'task_ids': [k1]}).get_json()['acked'] == 1
    assert client.get('/api/acs/faults').get_json()['total'] == 1
    assert client.get('/api/acs/faults', query_string={'acked': '1'}).get_json()['total'] == 1
    assert client.post('/api/acs/faults/ack', headers=H, json={'all': True}).get_json()['acked'] == 1
    assert client.get('/api/acs/faults').get_json()['total'] == 0
    assert client.post('/api/acs/faults/ack', headers=H, json={}).status_code == 400
    # Izin: pengguna tanpa izin kelola ditolak.
    login(client, 'tamu', GUEST_PW)
    assert client.get('/api/acs/faults').status_code == 403
    assert client.post('/api/acs/faults/ack', headers=H, json={'all': True}).status_code == 403
    assert client.put(f'/api/acs/devices/{i1}/tags', headers=H, json={'tags': []}).status_code == 403


def test_pinned_params_and_silent_report(client):
    from models import AcsParameter
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        d1 = device('PINSN0001')
        d1.last_inform_at = now - timedelta(days=2)
        d2 = device('PINSN0002')
        d2.last_inform_at = now - timedelta(days=10)
        d3 = device('PINSN0003')
        d3.last_inform_at = None
        rx = 'InternetGatewayDevice.WANDevice.1.X_GponInterafceConfig.RXPower'
        db.session.add(AcsParameter(device_id=d1.id, path=rx, value='-21.5', xsd_type='string', secret=False, updated_at=now))
        db.session.commit()
        i1 = d1.id
    login(client)
    # Pin: validasi (rahasia, awalan, lebih dari batas) lalu simpan berurutan.
    for bad in (['InternetGatewayDevice.'], ['A.B.KeyPassphrase'], ['bad path'], [f'A.B.C{n}' for n in range(21)]):
        assert client.put('/api/acs/pins', headers=H, json={'pins': bad}).status_code == 400, bad
    assert client.put('/api/acs/pins', headers=H, json={'pins': 'x'}).status_code == 400
    r = client.put('/api/acs/pins', headers=H, json={'pins': [rx, 'InternetGatewayDevice.DeviceInfo.UpTime', rx]}).get_json()
    assert r['pins'] == [rx, 'InternetGatewayDevice.DeviceInfo.UpTime']
    assert client.get('/api/acs/pins').get_json()['pins'] == r['pins']
    pinned = client.get(f'/api/acs/devices/{i1}').get_json()['pinned']
    assert pinned[0] == {'path': rx, 'value': '-21.5', 'secret': False, 'known': True, 'updated_at': pinned[0]['updated_at']}
    assert pinned[1]['known'] is False and pinned[1]['value'] is None
    # Laporan modem diam: kumulatif per ambang hari, termasuk yang belum pernah Inform.
    rep = client.get('/api/acs/silent').get_json()
    assert rep['total'] == 3 and rep['never'] == 1
    assert {b['days']: b['count'] for b in rep['buckets']} == {1: 3, 3: 2, 7: 2, 30: 1}
    got = client.get('/api/acs/devices', query_string={'filter': 'silent', 'days': '7'}).get_json()['devices']
    assert sorted(x['serial_number'] for x in got) == ['PINSN0002', 'PINSN0003']
    assert client.get('/api/acs/devices', query_string={'filter': 'silent', 'days': 'x'}).status_code == 400
    # Izin: tamu tidak boleh mengubah pin.
    login(client, 'tamu', GUEST_PW)
    assert client.put('/api/acs/pins', headers=H, json={'pins': []}).status_code == 403


def test_tag_rules_auto_add_only(client):
    import acs_tagrules
    with app.app_context():
        a = device('RULE0001', oui='00259E', pc='EG8145V5')
        b = device('RULE0002', oui='ABCDEF', pc='F670L')
        ia, ib = a.id, b.id
        db.session.commit()
    login(client)
    bad = [{'tag': 'ZTE', 'field': 'nama', 'op': 'equals', 'value': 'x'}]
    assert client.put('/api/acs/tag-rules', headers=H, json={'rules': bad}).status_code == 400
    assert client.put('/api/acs/tag-rules', headers=H, json={'rules': [{'tag': 'a/b', 'field': 'oui', 'op': 'equals', 'value': 'x'}]}).status_code == 400
    rules = [{'tag': 'Huawei', 'field': 'oui', 'op': 'equals', 'value': '00259e'},
             {'tag': 'f670', 'field': 'product_class', 'op': 'contains', 'value': 'F67'}]
    r = client.put('/api/acs/tag-rules', headers=H, json={'rules': rules}).get_json()
    assert [x['tag'] for x in r['rules']] == ['huawei', 'f670']
    assert client.post('/api/acs/tag-rules/apply', headers=H).get_json()['added'] == 2
    assert client.post('/api/acs/tag-rules/apply', headers=H).get_json()['added'] == 0   # idempoten
    assert client.get(f'/api/acs/devices/{ia}').get_json()['device']['tags'] == ['huawei']
    assert client.get(f'/api/acs/devices/{ib}').get_json()['device']['tags'] == ['f670']
    # Tag buatan operator tidak dihapus oleh aturan.
    client.put(f'/api/acs/devices/{ia}/tags', headers=H, json={'tags': ['vip']})
    with app.app_context():
        acs_tagrules.run_cycle()
    assert client.get(f'/api/acs/devices/{ia}').get_json()['device']['tags'] == ['huawei', 'vip']


def test_presets_event_driven_actions(client):
    import acs_presets
    from models import AcsDeviceEvent, AcsDeviceTag, AcsPreset
    with app.app_context():
        a = device('PRE0001', oui='00259E', pc='EG8145V5')
        b = device('PRE0002', oui='ABCDEF', pc='F670L')
        a.manufacturer, b.manufacturer = 'Huawei', 'ZTE'
        ia, ib = a.id, b.id
        db.session.commit()
    login(client)
    # Validasi.
    bad = {'name': 'x', 'events': '9 NOPE', 'actions': [{'type': 'add_tag', 'tag': 'a'}]}
    assert client.post('/api/acs/presets', headers=H, json=bad).status_code == 400
    assert client.post('/api/acs/presets', headers=H, json={'name': 'x', 'actions': [{'type': 'set_param'}]}).status_code == 400
    assert client.post('/api/acs/presets', headers=H, json={'name': 'x'}).status_code == 400
    body = {'name': 'Tag Huawei baru', 'events': '0 BOOTSTRAP,1 BOOT', 'manufacturers': 'huawei',
            'actions': [{'type': 'add_tag', 'tag': 'Baru'}, {'type': 'remove_tag', 'tag': 'lama'}]}
    p = client.post('/api/acs/presets', headers=H, json=body).get_json()['preset']
    assert p['mode'] == 'dry_run' and p['enabled'] is False and p['actions'][0]['tag'] == 'baru'
    pid = p['id']
    # Event SEBELUM preset diaktifkan tidak diputar ulang; event setelahnya diproses sekali.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        db.session.add(AcsDeviceEvent(device_id=ia, code='0 BOOTSTRAP', at=now))
        db.session.commit()
    # Aktifkan dry_run: hanya menghitung.
    assert client.put(f'/api/acs/presets/{pid}', headers=H, json={'enabled': True}).get_json()['preset']['enabled']
    with app.app_context():
        db.session.add_all([AcsDeviceEvent(device_id=ia, code='1 BOOT', at=now), AcsDeviceEvent(device_id=ib, code='1 BOOT', at=now),
                            AcsDeviceEvent(device_id=ia, code='2 PERIODIC', at=now)])
        db.session.commit()
        st = acs_presets.run_cycle()
        assert st['matched'] == 1 and st['executed'] == 0
        assert AcsDeviceTag.query.count() == 0
    # apply butuh konfirmasi, lalu hanya event baru.
    assert client.put(f'/api/acs/presets/{pid}', headers=H, json={'mode': 'apply'}).status_code == 400
    r = client.put(f'/api/acs/presets/{pid}', headers=H, json={'mode': 'apply', 'confirm': 'AKTIFKAN PRESET'}).get_json()
    assert r['preset']['mode'] == 'apply'
    with app.app_context():
        assert acs_presets.run_cycle()['executed'] == 0           # tidak memutar ulang riwayat
        db.session.add_all([AcsDeviceEvent(device_id=ia, code='1 BOOT', at=now), AcsDeviceEvent(device_id=ib, code='1 BOOT', at=now)])
        db.session.commit()
        assert acs_presets.run_cycle()['executed'] == 1           # hanya Huawei yang cocok
        assert acs_presets.run_cycle()['executed'] == 0           # event tidak diproses dua kali
        assert [t.tag for t in AcsDeviceTag.query.all()] == ['baru']
        assert db.session.get(AcsPreset, pid).executed == 1
    prev = client.post(f'/api/acs/presets/{pid}/preview', headers=H).get_json()
    assert prev['total'] == 2 and prev['matching'] == 1
    assert client.delete(f'/api/acs/presets/{pid}', headers=H).get_json()['success']


def test_seed_defaults_once_and_manual_seed(client):
    import acs_presets
    from models import AcsPreset, AcsProvRule, SystemConfig
    with app.app_context():
        assert AcsPreset.query.count() == 0 and AcsProvRule.query.count() == 0
        n = acs_presets.seed_defaults_once()
        assert n == 6 and AcsPreset.query.count() == 6
        keys = {r.builtin_key for r in AcsProvRule.query.all()}
        assert {'acs_core', 'acs_connreq', 'acs_default', 'acs_admin', 'acs_remote_web'} <= keys
        assert all(not p.enabled and p.mode == 'dry_run' for p in AcsPreset.query.all())
        rid = {r.builtin_key: r.id for r in AcsProvRule.query.all()}
        pa = AcsPreset.query.filter_by(builtin_key='inform').one()
        assert acs_presets.load_actions(pa) == [{'type': 'run_provision', 'rule_id': rid['acs_core']}]
        # Sekali per versi: yang dihapus operator tidak dipasang ulang saat restart.
        db.session.delete(pa)
        db.session.commit()
        assert acs_presets.seed_defaults_once() == 0 and AcsPreset.query.count() == 5
        assert SystemConfig.query.filter_by(key='acs_seed_ver').one().value == '1'
    login(client)
    lst = client.get('/api/acs/presets').get_json()
    assert lst['builtins_missing'] == ['inform']
    assert client.post('/api/acs/presets/seed', headers=H).get_json()['created'] == 1
    assert client.get('/api/acs/presets').get_json()['builtins_missing'] == []


def _task(db_, key, rpc, status='completed'):
    from models import AcsTask
    t = AcsTask(device_key=key, rpc=rpc, payload='{}', status=status, created_at=datetime.now(timezone.utc).replace(tzinfo=None))
    db_.session.add(t)
    db_.session.commit()
    return t


def test_workflow_nokia_pppoe_reconciles_step_by_step(client, monkeypatch):
    import acs_workflows as aw
    import acs_client
    from models import AcsParameter, AcsWorkflow
    sent = []

    def fake_create(key, req, created_by=None, idempotency_key=None, priority=0):
        t = _task(db, key, req['rpc'])
        sent.append(req)
        return {'id': t.id}
    monkeypatch.setattr(acs_client, 'create_task', fake_create)
    monkeypatch.setattr(acs_client, 'configured', lambda: True)
    monkeypatch.setattr('routes_acs._kick', lambda d, u: ('next_inform', {}))
    with app.app_context():
        d = device('WFN0001')
        d.manufacturer = 'ALCL'
        did = d.id
        db.session.commit()
    login(client)
    pw = 'pw-' + os.urandom(6).hex()      # dibangun saat tes berjalan (bukan literal) agar tidak dianggap secret bocor
    body = {'kind': 'nokia_pppoe', 'args': {'vlan': 30, 'username': 'u@isp', 'password': pw}}
    assert client.post(f'/api/acs/devices/{did}/workflows', headers=H, json=body).status_code == 400   # tanpa konfirmasi
    bad = {**body, 'confirm': 'JALANKAN WORKFLOW', 'args': {'vlan': 9999, 'username': 'u'}}
    assert client.post(f'/api/acs/devices/{did}/workflows', headers=H, json=bad).status_code == 400
    r = client.post(f'/api/acs/devices/{did}/workflows', headers=H, json={**body, 'confirm': 'JALANKAN WORKFLOW'}).get_json()
    assert r['success'] and pw not in json.dumps(r) and r['workflow']['has_password'] is True
    assert client.post(f'/api/acs/devices/{did}/workflows', headers=H, json={**body, 'confirm': 'JALANKAN WORKFLOW'}).status_code == 409

    def P(path, val):
        with app.app_context():
            row = AcsParameter.query.filter_by(device_id=did, path=path).first()
            if row is None:
                db.session.add(AcsParameter(device_id=did, path=path, value=val, secret=False, updated_at=datetime.now(timezone.utc).replace(tzinfo=None)))
            else:
                row.value = val
            db.session.commit()

    def step():
        with app.app_context():
            w = db.session.get(AcsWorkflow, r['workflow']['id'])
            res = aw.advance(w)
            return res, w.status, w.note
    B = aw.WCD
    assert step()[0] == 'issued' and sent[-1]['rpc'] == 'GetParameterValues'      # belum ada data WAN → ambil dulu
    P(B + '1.WANPPPConnectionNumberOfEntries', '1')
    P(B + '1.X_CT-COM_WANGponLinkConfig.VLANIDMark', '10')                          # WCD lain (VLAN 10) → tambah WCD
    assert step()[0] == 'issued' and sent[-1] == {'rpc': 'AddObject', 'object': B, 'parameter_key': sent[-1]['parameter_key']}
    assert step()[0] == 'issued' and sent[-1]['rpc'] == 'GetParameterValues'      # baca ulang setelah AddObject
    P(B + '2.X_CT-COM_WANGponLinkConfig.VLANIDMark', '0')
    P(B + '2.WANPPPConnectionNumberOfEntries', '0')
    P(B + '2.WANIPConnectionNumberOfEntries', '0')
    _r = step(); assert _r[0] == 'issued', _r
    assert sent[-1]['rpc'] == 'SetParameterValues'      # Enable + Mode=2 dulu
    assert [p['name'].rsplit('.', 1)[1] for p in sent[-1]['params']] == ['Enable', 'Mode']
    assert step()[0] == 'issued' and sent[-1]['rpc'] == 'GetParameterValues'
    link = B + '2.X_CT-COM_WANGponLinkConfig.'
    P(link + 'Enable', 'true'); P(link + 'Mode', '2')
    assert step()[0] == 'issued' and sent[-1]['params'][0]['name'].endswith('VLANIDMark') and sent[-1]['params'][0]['value'] == '30'
    step()
    P(link + 'VLANIDMark', '30')
    assert step()[0] == 'issued' and sent[-1]['object'].endswith('2.WANPPPConnection.')   # PPP belum ada → tambah
    step()
    ppp = B + '2.WANPPPConnection.1.'
    for k, v in (('Enable', 'false'), ('ConnectionType', 'PPPoE_Routed'), ('NATEnabled', 'false'), ('Username', '')):
        P(ppp + k, v)
    assert step()[0] == 'issued'
    names = {p['name'].rsplit('.', 1)[1]: p['value'] for p in sent[-1]['params']}
    assert names == {'Enable': 'true', 'ConnectionType': 'IP_Routed', 'NATEnabled': 'true', 'Username': 'u@isp'}
    step()
    for k, v in (('Enable', 'true'), ('ConnectionType', 'IP_Routed'), ('NATEnabled', 'true'), ('Username', 'u@isp')):
        P(ppp + k, v)
    assert step()[0] == 'issued' and sent[-1]['params'][0]['name'].endswith('Password') and sent[-1]['params'][0]['value'] == pw
    res, status, note = step()                       # sesudah sandi terkirim langkah berikutnya menyatakan selesai
    assert (res, status) == ('done', 'done') and 'VLAN 30' in note, (res, status, note)
    assert sum(1 for q in sent if q['rpc'] == 'AddObject') == 2


def test_workflow_fh_and_zte_rules(client, monkeypatch):
    import acs_workflows as aw
    import acs_client
    from models import AcsParameter, AcsWorkflow
    sent = []
    monkeypatch.setattr(acs_client, 'create_task', lambda key, req, **kw: (sent.append(req), {'id': _task(db, key, req['rpc']).id})[1])
    monkeypatch.setattr(acs_client, 'configured', lambda: True)
    monkeypatch.setattr('routes_acs._kick', lambda d, u: ('next_inform', {}))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        a = device('WFF0001'); a.manufacturer = 'FiberHome'
        b = device('WFZ0001'); b.manufacturer = 'ZTE'
        c = device('WFX0001'); c.manufacturer = 'Huawei'
        db.session.commit()
        for path, val in (('InternetGatewayDevice.X_FH_ACL.Enable', '1'), (aw.FH_RULES + '1.Direction', '1'),
                          (aw.FH_RULES + '1.Enable', '1'), (aw.FH_RULES + '1.Protocol', 'ALL')):
            db.session.add(AcsParameter(device_id=a.id, path=path, value=val, secret=False, updated_at=now))
        wa = aw.create(a, 'fh_acl_rules', {}, None, 't')
        wb = aw.create(b, 'zte_http_wan', {}, None, 't')
        wc = aw.create(c, 'zte_http_wan', {}, None, 't')
        assert aw.create(a, 'fh_acl_rules', {}, None, 't') is None          # satu berjalan per modem per jenis
        assert aw.advance(wc) == 'done'                                      # bukan ZTE → tidak berlaku
        assert aw.advance(wa) == 'issued' and sent[-1]['rpc'] == 'AddObject' and sent[-1]['object'] == aw.FH_RULES   # Direction 0 belum ada
        assert aw.advance(wa) == 'issued' and sent[-1]['rpc'] == 'GetParameterValues'
        db.session.add(AcsParameter(device_id=a.id, path=aw.FH_RULES + '2.Direction', value='', secret=False, updated_at=now))
        db.session.commit()
        assert aw.advance(wa) == 'issued' and {p['name'].rsplit('.', 1)[1]: p['value'] for p in sent[-1]['params']} == {
            'Direction': '0', 'Enable': '1', 'Protocol': 'ALL'}
        assert aw.advance(wb) == 'issued' and sent[-1]['object'] == aw.ZTE_SC          # tabel kosong → coba tambah sekali
        aw.advance(wb)
        db.session.add(AcsParameter(device_id=b.id, path=aw.ZTE_SC + '1.ServiceType', value='', secret=False, updated_at=now))
        db.session.commit()
        assert aw.advance(wb) == 'issued' and sent[-1]['params'][0]['value'] == 'HTTP'
        # tabel yang tidak diizinkan ditolak
        w = aw.create(a, 'nokia_pppoe', {'vlan': 1, 'username': 'x'}, None, 't')
        assert w.kind == 'nokia_pppoe'


def test_preset_action_run_workflow_auto_only(client):
    import acs_presets as ap
    acts, err = ap.validate_actions([{'type': 'run_workflow', 'kind': 'fh_acl_rules'}], lambda x: (x, None))
    assert acts == [{'type': 'run_workflow', 'kind': 'fh_acl_rules'}] and err is None
    assert ap.validate_actions([{'type': 'run_workflow', 'kind': 'nokia_pppoe'}], lambda x: (x, None))[0] is None
