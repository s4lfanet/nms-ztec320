"""Sinkronisasi salinan data ACS terpisah: upsert ber-id, kursor, bentrok kunci unik, status."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_remote  # noqa: E402
import acs_sync  # noqa: E402
from app import app  # noqa: E402
from models import AcsDevice, AcsParameter, AcsTask, db  # noqa: E402
from test_acs_mapping import client  # noqa: E402,F401

DEV = {'id': 7, 'device_key': 'AABBCC-F670L-ZTEG1', 'oui': 'AABBCC', 'product_class': 'F670L', 'serial_number': 'ZTEG1',
       'manufacturer': 'ZTE', 'model_name': None, 'software_version': None, 'hardware_version': None, 'data_model': 'tr098',
       'conn_req_url': None, 'last_ip': '10.0.0.9', 'inform_count': 3, 'first_seen_at': '2026-12-20 10:00:00',
       'last_inform_at': '2026-12-21 20:00:00', 'last_boot_at': None, 'last_bootstrap_at': None, 'profile_key': None,
       'profile_version': None, 'profile_status': None, 'mac_address': None}
PARAM = {'id': 70, 'device_id': 7, 'path': 'X.Y', 'value': 'v1', 'xsd_type': 'string', 'writable': 1, 'secret': 0,
         'updated_at': '2026-12-21 20:00:00'}
TASK = {'id': 5, 'device_key': 'AABBCC-F670L-ZTEG1', 'rpc': 'Reboot', 'payload': '{}', 'payload_encrypted': 0,
        'status': 'queued', 'priority': 0, 'idempotency_key': 'k1', 'attempts': 0, 'max_attempts': 3, 'not_before': None,
        'expires_at': None, 'created_at': '2026-12-21 20:00:00', 'claimed_at': None, 'finished_at': None, 'result': None,
        'fault_code': None, 'fault_string': None, 'created_by': 'x'}


def _fake(data, calls):
    def sync_get(table, since=None, after_id=0, limit=1000, offset=0):
        calls.append((table, since, after_id, offset))
        return {'table': table, 'rows': data.get(table, []) if offset == 0 else [], 'server_time': '2026-12-21 21:00:00'}
    return sync_get


def test_sync_cycle_upserts_and_keeps_ids(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    calls = []
    monkeypatch.setattr(acs_client, 'sync_get', _fake({'devices': [DEV], 'parameters': [PARAM], 'tasks': [TASK]}, calls))
    with app.app_context():
        acs_remote.save(url='http://10.0.0.5:7549', token='t' * 30)
        # sisa ACS lokal lama: id lain, kunci unik sama → harus digantikan
        db.session.add(AcsDevice(id=1, device_key=DEV['device_key'], oui='AABBCC', product_class='F670L',
                                 serial_number='ZTEG1', manufacturer='ZTE'))
        db.session.commit()
        st = acs_sync.run_cycle()
        assert st['ok'] and st['counts']['devices'] == 1 and st['counts']['parameters'] == 1
        d = AcsDevice.query.filter_by(device_key=DEV['device_key']).all()
        assert [x.id for x in d] == [7] and d[0].last_inform_at.year == 2026
        p = db.session.get(AcsParameter, 70)
        assert p.value == 'v1' and p.writable is True and p.secret is False
        assert db.session.get(AcsTask, 5).idempotency_key == 'k1'
        # siklus kedua: since = server_time - 120 dtk; idempoten (tanpa duplikat)
        calls.clear()
        PARAM2 = dict(PARAM, value='v2')
        monkeypatch.setattr(acs_client, 'sync_get', _fake({'devices': [DEV], 'parameters': [PARAM2]}, calls))
        st = acs_sync.run_cycle()
        assert st['ok'] and AcsParameter.query.count() == 1 and db.session.get(AcsParameter, 70).value == 'v2'
        assert ('devices', '2026-12-21 20:58:00', 0, 0) in calls
        assert acs_sync.status()['ok'] is True
        # error ACS: status gagal, data lama utuh
        def boom(*a, **k):
            raise acs_client.AcsUnavailable('mati')
        monkeypatch.setattr(acs_client, 'sync_get', boom)
        st = acs_sync.run_cycle()
        assert not st['ok'] and 'mati' in st['error'] and AcsDevice.query.count() == 1
        acs_remote.clear()
        assert acs_sync.run_cycle() is None  # bukan mode remote: tidak berbuat apa-apa
        AcsParameter.query.delete(); AcsTask.query.delete(); AcsDevice.query.delete()
        db.session.commit()


def test_migrate_pushes_all_tables_and_is_guarded(client, monkeypatch):
    import acs_migrate
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    posts = []
    monkeypatch.setattr(acs_client, 'sync_get', lambda *a, **k: {'rows': []})
    monkeypatch.setattr(acs_client, 'sync_post', lambda t, rows: posts.append((t, rows)) or {'imported': len(rows)})
    monkeypatch.setattr(acs_client, 'overview', lambda: {'devices': {'total': 1, 'online': 0}})
    with app.app_context():
        assert acs_migrate.run()['ok'] is False  # bukan mode remote
        acs_remote.save(url='http://10.0.0.5:7549', token='t' * 30)
        acs_sync.upsert_rows('devices', [DEV])
        acs_sync.upsert_rows('parameters', [PARAM])
        db.session.commit()
        res = acs_migrate.run()
        assert res['ok'] and res['sent']['devices'] == 1 and res['sent']['parameters'] == 1 and res['remote_total'] == 1
        order = [t for t, _ in posts]
        assert order == ['devices', 'parameters']
        d = posts[0][1][0]
        assert d['id'] == 7 and d['last_inform_at'] == '2026-12-21 20:00:00'
        assert posts[1][1][0]['writable'] == 1 and posts[1][1][0]['secret'] == 0

        def boom(*a):
            raise acs_client.AcsRejected(401, 'token ditolak')
        monkeypatch.setattr(acs_client, 'overview', boom)
        assert acs_migrate.run()['ok'] is False
        acs_remote.clear()
        AcsParameter.query.delete(); AcsDevice.query.delete()
        db.session.commit()
