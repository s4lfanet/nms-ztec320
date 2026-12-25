"""Tag modem mode remote: ACS sumber kebenaran, tag lama NMS tidak hilang; antrean persetujuan."""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_remote  # noqa: E402
import acs_tags  # noqa: E402
from app import app  # noqa: E402
from models import AcsDeviceTag, db  # noqa: E402
from test_acs_mapping import H, client, device, login  # noqa: E402,F401


def _acs(monkeypatch, tags, calls, down=False):
    """ACS tiruan: menyimpan tag per device_key."""
    def call(method, path, json_body=None, timeout=None):
        if down:
            raise acs_client.AcsUnavailable('mati')
        calls.append((method, path.split('?')[0], json_body))
        if method == 'GET' and path.startswith('/api/v1/devices?'):
            return {'devices': [{'device_key': k, 'tags': sorted(v)} for k, v in tags.items()]}
        if method == 'POST' and path == '/api/v1/tags':
            for k in json_body['devices']:
                tags[k] = (tags.get(k, set()) | set(json_body['add'])) - set(json_body['remove'])
            return {}
        if method == 'PUT':
            tags[path.split('/')[4]] = set(json_body['tags'])
            return {}
        if path == '/api/v1/enrolment':
            return {'policy': 'approval', 'pending': [{'device_key': 'X'}]}
        return {}
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    monkeypatch.setattr(acs_client, '_call', call)


def _local(did):
    return sorted(t.tag for t in AcsDeviceTag.query.filter_by(device_id=did))


def test_old_tags_are_pushed_then_acs_wins(client, monkeypatch):
    tags, calls = {}, []
    _acs(monkeypatch, tags, calls)
    with app.app_context():
        acs_remote.save(url='http://10.0.0.5:7549', token='t' * 30)
        d = device('SNTAG1')
        db.session.add(AcsDeviceTag(device_id=d.id, tag='lama', created_at=datetime(2026, 12, 1)))
        db.session.commit()
        tags[d.device_key] = {'dari-acs'}
        acs_tags.sync()
        assert tags[d.device_key] == {'dari-acs', 'lama'} and _local(d.id) == ['dari-acs', 'lama']
        tags[d.device_key] = {'baru'}  # diubah di web ACS
        acs_tags.sync()
        assert _local(d.id) == ['baru']


def test_web_change_goes_to_acs_first(client, monkeypatch):
    tags, calls = {}, []
    _acs(monkeypatch, tags, calls)
    with app.app_context():
        acs_remote.save(url='http://10.0.0.5:7549', token='t' * 30)
        d = device('SNTAG2')
        db.session.commit()
        did, key = d.id, d.device_key
    login(client)
    r = client.put(f'/api/acs/devices/{did}/tags', json={'tags': ['vip']}, headers=H)
    assert r.status_code == 200 and tags[key] == {'vip'}
    r = client.post('/api/acs/tags/bulk', json={'device_ids': [did], 'add': ['a'], 'remove': ['vip']}, headers=H)
    assert r.status_code == 200 and tags[key] == {'a'}
    _acs(monkeypatch, tags, calls, down=True)
    r = client.put(f'/api/acs/devices/{did}/tags', json={'tags': ['z']}, headers=H)
    assert r.status_code == 503
    with app.app_context():
        assert _local(did) == ['a']


def test_enrolment_routes(client, monkeypatch):
    calls = []
    _acs(monkeypatch, {}, calls)
    with app.app_context():
        acs_remote.save(url='http://10.0.0.5:7549', token='t' * 30)
    login(client)
    assert client.get('/api/acs/enrolment').get_json()['policy'] == 'approval'
    r = client.post('/api/acs/enrolment/approve', json={'device_key': 'X'}, headers=H)
    assert r.status_code == 200 and calls[-1][1] == '/api/v1/enrolment/approve' and calls[-1][2]['device_key'] == 'X'
    assert client.post('/api/acs/enrolment/approve', json={}, headers=H).status_code == 400
