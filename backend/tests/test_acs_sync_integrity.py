"""Integritas salinan ACS: server ACS berganti, penghapusan, retensi, dan tugas yang belum tersalin."""
from datetime import datetime, timedelta, timezone

import acs_client
import acs_identity
import acs_migrate
import acs_remote
import acs_sync
import onu_config
import routes_acs
from models import (AcsConfigChange, AcsDevice, AcsDeviceEvent, AcsDeviceLabel, AcsDeviceTag, AcsParameter,
                    AcsTask, AcsTaskAttempt, SystemConfig, db)
from app import app
from test_acs_mapping import client  # noqa: F401
from test_acs_sync import DEV, PARAM, TASK, _fake

_MODELS = (AcsDeviceLabel, AcsDeviceTag, AcsTaskAttempt, AcsTask, AcsDeviceEvent, AcsParameter, AcsDevice,
           AcsConfigChange)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _reset():
    acs_remote.clear()
    for m in _MODELS:
        m.query.delete()
    SystemConfig.query.filter(SystemConfig.key.like('acs_%')).delete(synchronize_session=False)
    db.session.commit()


def _setup(monkeypatch, data):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    acs_remote.save(url='http://10.0.0.5:7549', token='t' * 30)
    monkeypatch.setattr(acs_client, 'sync_get', _fake(data, []))
    monkeypatch.setattr(acs_client, 'device_detail', lambda key: {'parameters': [], 'secret_paths': []})


def test_rebuilt_acs_does_not_move_metadata_to_another_modem(client, monkeypatch):
    other = dict(DEV, device_key='DDEEFF-X-NEW1', serial_number='NEW1')
    with app.app_context():
        _setup(monkeypatch, {'devices': [DEV]})
        assert acs_sync.run_cycle()['ok']
        db.session.add(AcsDeviceLabel(device_id=7, label='Rumah Budi', updated_at=_now()))
        db.session.add(AcsDeviceTag(device_id=7, tag='vip', created_at=_now()))
        db.session.commit()
        # server baru: id 7 dipakai modem lain
        monkeypatch.setattr(acs_client, 'sync_get', _fake({'devices': [other]}, []))
        assert acs_sync.run_cycle()['ok']
        assert db.session.get(AcsDevice, 7).device_key == other['device_key']
        assert AcsDeviceLabel.query.count() == 0 and AcsDeviceTag.query.count() == 0
        assert DEV['device_key'] in acs_identity.parked()
        # modem lama muncul lagi dengan id baru: datanya kembali
        monkeypatch.setattr(acs_client, 'sync_get', _fake({'devices': [other, dict(DEV, id=8)]}, []))
        assert acs_sync.run_cycle()['ok']
        assert AcsDeviceLabel.query.filter_by(device_id=8).one().label == 'Rumah Budi'
        assert AcsDeviceTag.query.filter_by(device_id=8).one().tag == 'vip'
        assert acs_identity.parked() == {}
        _reset()


def test_changing_server_url_resets_cursors(client, monkeypatch):
    with app.app_context():
        _setup(monkeypatch, {'devices': [DEV]})
        acs_sync.run_cycle()
        assert acs_sync._cursors()
        acs_remote.save(url='http://10.0.0.6:7549', token=None)
        db.session.commit()
        assert acs_sync._cursors() == {}
        _reset()


def test_deleted_parameters_are_mirrored(client, monkeypatch):
    done = dict(TASK, rpc='DeleteObject', status='completed', finished_at='2026-12-21 20:00:00')
    with app.app_context():
        _setup(monkeypatch, {'devices': [DEV], 'parameters': [PARAM, dict(PARAM, id=71, path='X.Gone')]})
        acs_sync.run_cycle()
        monkeypatch.setattr(acs_client, 'sync_get', _fake({'tasks': [done]}, []))
        monkeypatch.setattr(acs_client, 'device_detail',
                            lambda key: {'parameters': [{'path': PARAM['path']}], 'secret_paths': []})
        assert acs_sync.run_cycle()['ok']
        assert [p.path for p in AcsParameter.query.all()] == [PARAM['path']]
        _reset()


def test_old_history_is_pruned_like_acs(client):
    with app.app_context():
        db.session.add(AcsDevice(id=1, device_key='K', oui='A', product_class='B', serial_number='C'))
        for i, (code, days) in enumerate([('2 PERIODIC', 2), ('2 PERIODIC', 0), ('1 BOOT', 2), ('1 BOOT', 31)], 1):
            db.session.add(AcsDeviceEvent(id=i, device_id=1, code=code, at=_now() - timedelta(days=days)))
        db.session.commit()
        acs_sync.prune_history()
        assert sorted(e.id for e in AcsDeviceEvent.query.all()) == [2, 3]
        _reset()


def test_change_stays_pending_while_task_copy_is_missing(client, monkeypatch):
    with app.app_context():
        _setup(monkeypatch, {})
        c = AcsConfigChange(onu_id=1, device_id=7, domain='wifi', spv_task_id=999, expected='{}',
                            previous='{}', status='pending', created_at=_now())
        db.session.add(c)
        db.session.commit()
        assert onu_config.resolve(c).status == 'pending'
        c.created_at = _now() - timedelta(seconds=onu_config.COPY_WAIT_S + 5)
        assert onu_config.resolve(c).status == 'failed'
        _reset()


def test_online_window_follows_inform_interval(client):
    assert routes_acs._online_window(None) == 7200
    assert routes_acs._online_window(30) == 180
    assert routes_acs._online_window(300) == 660
    assert routes_acs._online_window(10 ** 6) == 172800


def test_migrate_refuses_conflicting_target_and_splits_large_batches(client, monkeypatch):
    with app.app_context():
        monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
        acs_remote.save(url='http://10.0.0.5:7549', token='t' * 30)
        acs_sync.upsert_rows('devices', [DEV])
        db.session.commit()
        posts = []
        monkeypatch.setattr(acs_client, 'overview', lambda: {'devices': {'total': 1}})
        monkeypatch.setattr(acs_client, 'sync_post', lambda t, rows: posts.append(rows))
        monkeypatch.setattr(acs_client, 'sync_get',
                            lambda *a, **k: {'rows': [dict(DEV, device_key='lain')]})
        assert acs_migrate.run()['ok'] is False and posts == []
        _reset()
    big = [{'id': i, 'value': 'x' * 100_000} for i in range(30)]
    parts = list(acs_migrate._chunks(big))
    assert sum(len(p) for p in parts) == 30 and max(len(p) for p in parts) <= 9


def test_reused_row_ids_do_not_break_sync(client, monkeypatch):
    """Modem dihapus di ACS lalu mendaftar lagi: `id` parameter yang sama bisa menunjuk path lain."""
    a, b = dict(PARAM, id=70, path='X.A', value='1'), dict(PARAM, id=71, path='X.B', value='2')
    with app.app_context():
        _setup(monkeypatch, {'devices': [DEV], 'parameters': [a, b]})
        assert acs_sync.run_cycle()['ok']
        monkeypatch.setattr(acs_client, 'sync_get', _fake(
            {'devices': [DEV], 'parameters': [dict(b, id=70), dict(a, id=71)]}, []))
        st = acs_sync.run_cycle()
        assert st['ok'], st
        assert {p.id: (p.path, p.value) for p in AcsParameter.query.all()} == {70: ('X.B', '2'), 71: ('X.A', '1')}
        _reset()


def test_device_removed_in_acs_is_removed_here(client, monkeypatch):
    other = dict(DEV, id=8, device_key='DDEEFF-X-LAIN', serial_number='LAIN')
    with app.app_context():
        monkeypatch.setattr(acs_sync, 'MIRROR_EVERY_S', 0)
        _setup(monkeypatch, {'devices': [DEV, other], 'parameters': [PARAM], 'tasks': [TASK]})
        assert acs_sync.run_cycle()['ok']
        for did, label in ((7, 'Rumah Budi'), (8, 'Kantor')):
            db.session.add(AcsDeviceLabel(device_id=did, label=label, updated_at=_now()))
        db.session.add(AcsConfigChange(onu_id=1, device_id=7, domain='wifi', spv_task_id=1, expected='{}',
                                       previous='{}', status='pending', created_at=_now()))
        db.session.commit()
        # Jawaban kosong tidak dipercaya.
        monkeypatch.setattr(acs_client, 'sync_get', _fake({}, []))
        assert acs_sync.run_cycle()['ok'] and AcsDevice.query.count() == 2

        monkeypatch.setattr(acs_client, 'sync_get', _fake({'devices': [other]}, []))
        assert acs_sync.run_cycle()['ok']
        assert [d.id for d in AcsDevice.query.all()] == [8]
        assert AcsParameter.query.count() == 0 and AcsTask.query.count() == 0
        assert [x.label for x in AcsDeviceLabel.query.all()] == ['Kantor']
        assert AcsConfigChange.query.one().status == 'unknown'
        # Mendaftar lagi: label NMS kembali.
        monkeypatch.setattr(acs_client, 'sync_get', _fake({'devices': [DEV, other]}, []))
        assert acs_sync.run_cycle()['ok']
        assert AcsDeviceLabel.query.filter_by(device_id=7).one().label == 'Rumah Budi'
        assert acs_identity.parked() == {}
        _reset()
