"""Phase 7 — pemetaan ONU ↔ perangkat Native ACS."""
import json
import os
import secrets
import sys
import tempfile
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
