"""Phase 9 — hibrida OMCI/ACS: kunci per ONU, pemilik domain, ubah WiFi/PPPoE via ACS + verifikasi."""
import json
import os
import sys
import secrets
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_mapping
import onu_config
from app import app, db
from models import (AcsConfigChange, AcsParameter, AcsTask, ActionLog, OnuConfigLock, OnuConfigOwner, ONU)
from test_acs_mapping import H, client, device, login, onu  # noqa: F401 — fixture

WLAN = 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.{}.'
PPP = 'InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.'


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _mapped_tr098():
    o = onu('hibrida', 'HWTCC0FFEE01')
    d = device('HWTCC0FFEE01', [
        (WLAN.format(1) + 'SSID', 'Rumah'), (WLAN.format(1) + 'Enable', '1'),
        (WLAN.format(5) + 'SSID', 'Rumah-5G'), (WLAN.format(5) + 'X_HW_FrequencyBand', '5GHz'),
        (PPP + 'Username', 'lama@isp'), (PPP + 'ExternalIPAddress', '100.64.0.9'),
    ])
    d.data_model = 'tr098'
    # Parameter rahasia: hanya path-nya yang tersimpan.
    db.session.add(AcsParameter(device_id=d.id, path=WLAN.format(1) + 'PreSharedKey.1.KeyPassphrase', value='',
                                xsd_type='string', secret=True, updated_at=_now()))
    db.session.commit()
    acs_mapping.reconcile_all()
    return o.id, d.id, d.device_key


class FakeAcs:
    def __init__(self):
        self.calls, self.n = [], 100

    def __call__(self, key, req, created_by=None, idempotency_key=None, priority=0):
        self.n += 1
        self.calls.append(req)
        now = _now()
        db.session.add(AcsTask(id=self.n, device_key=key, rpc=req['rpc'], payload='{}', payload_encrypted=True,
                               status='queued', priority=0, attempts=0, max_attempts=3, created_at=now))
        return {'id': self.n, 'status': 'queued', 'delivery': 'next_inform'}


def _finish_task(tid, status='completed', fault=None):
    t = db.session.get(AcsTask, tid)
    t.status, t.fault_string = status, fault
    db.session.commit()


def test_wlan_and_pppoe_discovery_tr098_and_tr181(client):
    with app.app_context():
        _, did, _ = _mapped_tr098()
        w = onu_config.wlans(did, 'tr098')
        assert [x['key'] for x in w] == [WLAN.format(1) + 'SSID', WLAN.format(5) + 'SSID']
        assert w[0]['passphrase_path'].endswith('PreSharedKey.1.KeyPassphrase') and w[1]['passphrase_path'] is None
        assert w[1]['band'] == '5GHz'
        assert onu_config.pppoe(did, 'tr098') == {'username_path': PPP + 'Username', 'username': 'lama@isp',
                                                  'password_path': PPP + 'Password'}
        d2 = device('ALCL00000001', [
            ('Device.WiFi.SSID.1.SSID', 'A'), ('Device.WiFi.SSID.1.LowerLayers', 'Device.WiFi.Radio.2.'),
            ('Device.WiFi.Radio.2.OperatingFrequencyBand', '5GHz'),
            ('Device.WiFi.AccessPoint.3.SSIDReference', 'Device.WiFi.SSID.1.'),
            ('Device.PPP.Interface.1.Username', 'u@isp')], oui='346987', pc='G-240W-F')
        db.session.add(AcsParameter(device_id=d2.id, path='Device.WiFi.AccessPoint.3.Security.KeyPassphrase', value='',
                                    xsd_type='string', secret=True, updated_at=_now()))
        db.session.commit()
        w2 = onu_config.wlans(d2.id, 'tr181')
        assert w2[0]['band'] == '5GHz' and w2[0]['passphrase_path'] == 'Device.WiFi.AccessPoint.3.Security.KeyPassphrase'
        assert onu_config.pppoe(d2.id, 'tr181')['password_path'] == 'Device.PPP.Interface.1.Password'


def test_wifi_change_via_acs_locks_onu_and_verifies_by_readback(client, monkeypatch):
    fake = FakeAcs()
    monkeypatch.setattr(acs_client, 'create_task', fake)
    with app.app_context():
        oid, did, _ = _mapped_tr098()
    login(client)
    pw = secrets.token_hex(6)
    r = client.post(f'/api/onu/{oid}/acs/config', headers=H, json={
        'domain': 'wifi', 'key': WLAN.format(1) + 'SSID', 'ssid': 'Rumah-Baru', 'password': pw})
    assert r.status_code == 200, r.get_json()
    ch = r.get_json()['change']
    assert ch['status'] == 'pending' and ch['expected'] == {WLAN.format(1) + 'SSID': 'Rumah-Baru'} and ch['secrets'] == 1
    spv, ver = fake.calls
    assert {p['name'] for p in spv['params']} == {WLAN.format(1) + 'SSID', WLAN.format(1) + 'PreSharedKey.1.KeyPassphrase'}
    assert ver == {'rpc': 'GetParameterValues', 'names': [WLAN.format(1) + 'SSID']}
    # Rahasia tidak tersimpan di perubahan maupun log.
    with app.app_context():
        assert pw not in AcsConfigChange.query.first().expected
        assert all(pw not in (a.detail or '') for a in ActionLog.query.all())
    # Selama tertunda: perubahan kedua dan jalur OMCI ditolak 409.
    r2 = client.post(f'/api/onu/{oid}/acs/config', headers=H, json={'domain': 'wifi', 'key': WLAN.format(1) + 'SSID', 'ssid': 'X'})
    assert r2.status_code == 409 and r2.get_json()['error_code'] == 'onu_locked'
    r3 = client.post(f'/api/onu/{oid}/section-config', headers=H, json={'section': 'wifi', 'data': {}})
    assert r3.status_code == 409 and r3.get_json()['lock']['method'] == 'acs'
    assert client.post(f'/api/onu/{oid}/acs/action', headers=H, json={'action': 'reboot'}).status_code == 409
    # Modem menjalankan SPV, baca-ulang menunjukkan nilai baru → verified, kunci lepas, pemilik = acs.
    with app.app_context():
        _finish_task(101)
        _finish_task(102)
        p = AcsParameter.query.filter_by(device_id=did, path=WLAN.format(1) + 'SSID').first()
        p.value = 'Rumah-Baru'
        db.session.commit()
    g = client.get(f'/api/onu/{oid}/acs').get_json()['config']
    assert g['changes'][0]['status'] == 'verified' and g['lock'] is None
    assert g['owners']['wifi']['method'] == 'acs'
    assert g['wlans'][0]['can_set_password'] is True and 'passphrase_path' not in g['wlans'][0]


def test_readback_mismatch_and_secret_only_and_failed(client, monkeypatch):
    fake = FakeAcs()
    monkeypatch.setattr(acs_client, 'create_task', fake)
    with app.app_context():
        oid, _, _ = _mapped_tr098()
    login(client)
    client.post(f'/api/onu/{oid}/acs/config', headers=H, json={'domain': 'wifi', 'key': WLAN.format(1) + 'SSID', 'ssid': 'Beda'})
    with app.app_context():
        _finish_task(101)
        _finish_task(102)  # nilai di DB tetap 'Rumah'
    c = client.get(f'/api/onu/{oid}/acs').get_json()['config']['changes'][0]
    assert c['status'] == 'mismatch' and 'berbeda' in c['detail']
    # Hanya password → tidak bisa dibaca ulang → 'applied'.
    client.post(f'/api/onu/{oid}/acs/config', headers=H, json={'domain': 'wifi', 'key': WLAN.format(1) + 'SSID',
                                                               'password': secrets.token_hex(6), 'override_owner': True})
    assert len(fake.calls) == 3  # SPV saja, tanpa GPV verifikasi
    with app.app_context():
        _finish_task(103)
    assert client.get(f'/api/onu/{oid}/acs').get_json()['config']['changes'][0]['status'] == 'applied'
    # SPV gagal → failed, kunci lepas.
    client.post(f'/api/onu/{oid}/acs/config', headers=H, json={'domain': 'wifi', 'key': WLAN.format(1) + 'SSID', 'ssid': 'Lagi'})
    with app.app_context():
        _finish_task(104, 'failed', 'Invalid arguments')
    cfg = client.get(f'/api/onu/{oid}/acs').get_json()['config']
    assert cfg['changes'][0]['status'] == 'failed' and cfg['lock'] is None


def test_owner_conflict_requires_explicit_override(client, monkeypatch):
    monkeypatch.setattr(acs_client, 'create_task', FakeAcs())
    with app.app_context():
        oid, _, _ = _mapped_tr098()
        onu_config.set_owner(oid, 'wifi', 'omci', by='admin')
        db.session.commit()
    login(client)
    body = {'domain': 'wifi', 'key': WLAN.format(1) + 'SSID', 'ssid': 'Baru'}
    r = client.post(f'/api/onu/{oid}/acs/config', headers=H, json=body)
    assert r.status_code == 409 and r.get_json()['error_code'] == 'owner_conflict'
    assert client.post(f'/api/onu/{oid}/acs/config', headers=H, json={**body, 'override_owner': True}).status_code == 200


def test_omci_path_checks_owner_and_releases_lock(client):
    with app.app_context():
        oid, _, _ = _mapped_tr098()
        onu_config.set_owner(oid, 'wifi', 'acs', by='admin')
        db.session.commit()
    login(client)
    r = client.post(f'/api/onu/{oid}/section-config', headers=H, json={'section': 'wifi', 'data': {}})
    assert r.status_code == 409 and r.get_json()['owner'] == 'acs'
    # Dengan konfirmasi, permintaan diteruskan ke endpoint (OLT tanpa CLI → gagal biasa),
    # kunci dilepas dan pemilik tidak berubah karena tidak sukses.
    r = client.post(f'/api/onu/{oid}/section-config', headers=H, json={'section': 'wifi', 'data': {}, 'override_owner': True})
    assert r.status_code == 200 and r.get_json()['success'] is False
    with app.app_context():
        assert db.session.get(OnuConfigLock, oid) is None
        assert onu_config.owner_of(oid, 'wifi') == 'acs'
    # Domain lain (acl) tidak diperiksa pemiliknya.
    assert client.post(f'/api/onu/{oid}/section-config', headers=H, json={'section': 'acl', 'data': {}}).status_code == 200


def test_omci_success_records_first_owner(client, monkeypatch):
    """Sukses OMCI pertama (belum ada baris pemilik) tidak boleh 500, walau user harus
    dimuat ulang dari database sesudah commit kunci."""
    login(client)
    with app.app_context():
        oid, _, _ = _mapped_tr098()
        o = db.session.get(ONU, oid)
        o.olt.telnet_enabled, o.olt.cli_username = True, 'u'
        db.session.commit()

    class Cli:
        def _connect(self):
            return self

        def _send_command(self, *a, **kw):
            return ''

        def close(self):
            pass

    monkeypatch.setattr('snmp_collector.create_cli_collector', lambda olt: Cli())
    r = client.delete(f'/api/onu/{oid}/wan-service/1', headers=H)
    assert r.status_code == 200 and r.get_json()['success'], r.get_data(as_text=True)
    with app.app_context():
        assert onu_config.owner_of(oid, 'wan') == 'omci'
        assert db.session.get(OnuConfigLock, oid) is None


def test_pppoe_change_needs_confirm_and_snapshots_previous(client, monkeypatch):
    fake = FakeAcs()
    monkeypatch.setattr(acs_client, 'create_task', fake)
    with app.app_context():
        oid, _, _ = _mapped_tr098()
    login(client)
    body = {'domain': 'wan', 'username': 'baru@isp', 'password': secrets.token_hex(5)}
    assert client.post(f'/api/onu/{oid}/acs/config', headers=H, json=body).status_code == 400
    assert client.post(f'/api/onu/{oid}/acs/config', headers=H, json={**body, 'username': 'ada spasi', 'confirm': 'UBAH PPPOE'}).status_code == 400
    r = client.post(f'/api/onu/{oid}/acs/config', headers=H, json={**body, 'confirm': 'UBAH PPPOE'})
    assert r.status_code == 200
    ch = r.get_json()['change']
    assert ch['previous'] == {PPP + 'Username': 'lama@isp'} and ch['expected'] == {PPP + 'Username': 'baru@isp'}
    assert {p['name'] for p in fake.calls[0]['params']} == {PPP + 'Username', PPP + 'Password'}


def test_unknown_wlan_key_and_permissions(client, monkeypatch):
    monkeypatch.setattr(acs_client, 'create_task', FakeAcs())
    with app.app_context():
        oid, _, _ = _mapped_tr098()
    login(client)
    r = client.post(f'/api/onu/{oid}/acs/config', headers=H, json={'domain': 'wifi', 'key': 'InternetGatewayDevice.X.SSID', 'ssid': 'Y'})
    assert r.status_code == 409
    r = client.post(f'/api/onu/{oid}/acs/config', headers=H, json={'domain': 'wifi', 'key': WLAN.format(1) + 'SSID', 'ssid': 'x' * 33})
    assert r.status_code == 400


def test_expired_acs_lock_is_taken_over_and_onu_delete_cleans_up(client):
    with app.app_context():
        oid, _, _ = _mapped_tr098()
        db.session.add(OnuConfigLock(onu_id=oid, method='acs', operation='ubah wifi', acquired_at=_now() - timedelta(hours=8),
                                     expires_at=_now() - timedelta(minutes=1)))
        db.session.commit()
        assert onu_config.current_lock(oid) is None
        onu_config.acquire(oid, 'omci', 'uji', 60)
        onu_config.set_owner(oid, 'wifi', 'omci')
        db.session.commit()
        from helpers import delete_onu_dependents
        delete_onu_dependents([oid])
        db.session.commit()
        assert db.session.get(OnuConfigLock, oid) is None and OnuConfigOwner.query.count() == 0
        assert db.session.get(ONU, oid) is not None


def test_service_down_cancels_change_and_releases_lock(client, monkeypatch):
    def down(*a, **k):
        raise acs_client.AcsUnavailable('layanan Native ACS tidak dapat dihubungi')
    monkeypatch.setattr(acs_client, 'create_task', down)
    with app.app_context():
        oid, _, _ = _mapped_tr098()
    login(client)
    r = client.post(f'/api/onu/{oid}/acs/config', headers=H, json={'domain': 'wifi', 'key': WLAN.format(1) + 'SSID', 'ssid': 'Baru'})
    assert r.status_code == 503
    with app.app_context():
        assert AcsConfigChange.query.count() == 0 and db.session.get(OnuConfigLock, oid) is None
