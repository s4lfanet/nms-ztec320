"""Lapisan kompatibel NBI GenieACS (/api/v1/acs/nbi) — bentuk dokumen, query Mongo subset, tugas, faults."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
from app import app, db  # noqa: E402
from models import AcsParameter, AcsTask, ApiToken, User  # noqa: E402
from test_acs_mapping import client, device  # noqa: E402,F401

B = '/api/v1/acs/nbi'
SSID = 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID'
PPP = 'InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.Username'


def _token(abilities='*'):
    with app.app_context():
        u = User.query.filter_by(username='admin').first()
        raw = ApiToken.generate_token()
        db.session.add(ApiToken(name='radius', token_hash=ApiToken.hash_token(raw), prefix=raw[:12], user_id=u.id, abilities=abilities))
        db.session.commit()
    return {'Authorization': f'Bearer {raw}'}


def _seed():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    d1 = device('HWTC0000A001', params=[(SSID, 'RumahA'), (PPP, 'budi@isp'), ('InternetGatewayDevice.DeviceInfo.UpTime', '99')])
    d1.data_model = 'tr098'
    for p in AcsParameter.query.filter_by(device_id=d1.id):
        p.writable = True
        if p.path.endswith('UpTime'):
            p.xsd_type, p.writable = 'xsd:unsignedInt', False
    db.session.add(AcsParameter(device_id=d1.id, path='InternetGatewayDevice.X.Pass', value='', xsd_type='string', secret=True, updated_at=now))
    d2 = device('ZTEG0000B002', oui='F46D04', pc='F670L', params=[(PPP, 'ani@isp')])
    d2.last_inform_at = now - timedelta(days=3)
    db.session.add(AcsTask(id=1, device_key=d1.device_key, rpc='Reboot', payload='{}', payload_encrypted=False, status='queued',
                           priority=0, attempts=0, max_attempts=3, created_at=now))
    db.session.add(AcsTask(id=2, device_key=d2.device_key, rpc='SetParameterValues', payload='{}', payload_encrypted=False, status='failed',
                           priority=0, attempts=3, max_attempts=3, created_at=now, fault_code=9007, fault_string='Invalid value'))
    db.session.commit()
    return d1.device_key, d2.device_key


def _q(client, h, query=None, **kw):
    args = {'query': json.dumps(query)} if query is not None else {}
    args.update(kw)
    return client.get(B + '/devices', query_string=args, headers=h)


def test_document_shape_projection_and_auth(client):
    with app.app_context():
        k1, k2 = _seed()
    assert client.get(B + '/devices').status_code == 401
    h = _token('acs:read')
    docs = _q(client, h).get_json()
    assert {d['_id'] for d in docs} == {k1, k2}
    d1 = next(d for d in docs if d['_id'] == k1)
    assert d1['_deviceId']['_SerialNumber'] == 'HWTC0000A001' and d1['_lastInform'].endswith('Z')
    assert d1['InternetGatewayDevice']['LANDevice']['1']['WLANConfiguration']['1']['SSID']['_value'] == 'RumahA'
    up = d1['InternetGatewayDevice']['DeviceInfo']['UpTime']
    assert up['_value'] == 99 and up['_type'] == 'xsd:unsignedInt'
    assert d1['InternetGatewayDevice']['X']['Pass']['_value'] == ''           # rahasia tidak pernah keluar
    # projection: hanya subtree yang diminta
    p = _q(client, h, {'_id': k1}, projection='_id,InternetGatewayDevice.DeviceInfo').get_json()[0]
    assert set(p) == {'_id', 'InternetGatewayDevice'} and [k for k in p['InternetGatewayDevice'] if k != '_object'] == ['DeviceInfo']
    top = _q(client, h, {'_id': k1}, projection='_id,_lastInform').get_json()[0]
    assert set(top) == {'_id', '_lastInform'}


def test_query_subset(client):
    with app.app_context():
        k1, k2 = _seed()
    h = _token('acs:read')
    ids = lambda q, **kw: sorted(d['_id'] for d in _q(client, h, q, **kw).get_json())  # noqa: E731
    assert ids({'_id': k1}) == [k1]
    assert ids({'_id': {'$in': [k1, k2]}}) == sorted([k1, k2])
    assert ids({'_deviceId._SerialNumber': 'ZTEG0000B002'}) == [k2]
    assert ids({PPP: 'budi@isp'}) == [k1]
    assert ids({PPP + '._value': 'ani@isp'}) == [k2]
    assert ids({'$or': [{PPP: 'budi@isp'}, {PPP + '._value': 'budi@isp'}]}) == [k1]   # pola device-by-username Radius
    assert ids({PPP: {'$regex': '^ANI', '$options': 'i'}}) == [k2]
    cut = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    assert ids({'_lastInform': {'$gt': cut}}) == [k1]
    assert ids({'$and': [{'_lastInform': {'$lt': cut}}, {PPP: 'ani@isp'}]}) == [k2]
    assert ids({'VirtualParameters.pppUsername': 'budi@isp'}) == []
    assert len(_q(client, h, {}, limit=1).get_json()) == 1
    assert _q(client, h, {'x': {'$weird': 1}}).status_code == 400
    assert client.get(B + '/devices', query_string={'query': 'bukan json'}, headers=h).status_code == 400


def test_tasks_post_list_and_guards(client, monkeypatch):
    with app.app_context():
        k1, k2 = _seed()
    sent = []
    monkeypatch.setattr(acs_client, 'create_task', lambda k, req, **kw: (sent.append((k, req, kw.get('created_by'))), {'id': 10 + len(sent), 'status': 'queued'})[1])
    monkeypatch.setattr('routes_acs._kick', lambda d, u: ('next_inform', {}))
    w = _token('acs:write')
    post = lambda dev, body, h=w, qs='connection_request': client.post(f'{B}/devices/{dev}/tasks?{qs}', json=body, headers=h)  # noqa: E731
    assert post(k1, {'name': 'reboot'}, _token('acs:read')).status_code == 403
    r = post(k1, {'name': 'getParameterValues', 'parameterNames': ['InternetGatewayDevice.DeviceInfo.']})
    assert r.status_code == 202 and r.get_json()['name'] == 'getParameterValues' and sent[-1][1]['rpc'] == 'GetParameterValues'
    assert post(k1, {'name': 'getParameterValues', 'parameterNames': ['Salah.Awalan']}).status_code == 400
    assert post(k1, {'name': 'refreshObject', 'objectName': 'InternetGatewayDevice.LANDevice.1'}).status_code == 202
    assert sent[-1][1]['names'] == ['InternetGatewayDevice.LANDevice.1.']
    assert post(k1, {'name': 'reboot'}).status_code == 202 and sent[-1][1]['rpc'] == 'Reboot' and sent[-1][2] == 'nbi:radius'
    # factory reset butuh kemampuan eksplisit acs:reset ('*' tidak cukup)
    assert post(k1, {'name': 'factoryReset'}).status_code == 403
    n = len(sent)
    assert post(k1, {'name': 'factoryReset'}, _token('acs:write,acs:reset')).status_code == 202 and sent[n][1]['rpc'] == 'FactoryReset'
    # set parameter: tervalidasi daftar boleh-ubah
    n = len(sent)
    assert post(k1, {'name': 'setParameterValues', 'parameterValues': [['InternetGatewayDevice.DeviceInfo.UpTime', 1, 'xsd:unsignedInt']]}).status_code == 400
    r = post(k1, {'name': 'setParameterValues', 'parameterValues': [[SSID, 'Baru', 'xsd:string']]})
    assert r.status_code == 202 and sent[n][1]['rpc'] == 'SetParameterValues' and sent[n + 1][1]['rpc'] == 'GetParameterValues'
    assert post(k1, {'name': 'download', 'fileName': 'x'}).status_code == 501
    assert post(k1, {'name': 'apaan'}).status_code == 400
    assert post('tidak-ada', {'name': 'reboot'}).status_code == 404
    # daftar tugas & fault
    rt = client.get(B + '/tasks', query_string={'query': json.dumps({'device': k1})}, headers=_token('acs:read')).get_json()
    assert [t['name'] for t in rt] == ['reboot'] and rt[0]['_id'] == '1' and rt[0]['device'] == k1
    fl = client.get(B + '/faults', headers=_token('acs:read')).get_json()
    assert fl[0]['code'] == '9007' and fl[0]['device'] == k2 and fl[0]['message'] == 'Invalid value'


def test_cancel_task_and_unsupported_collections(client, monkeypatch):
    with app.app_context():
        _seed()
    called = []
    monkeypatch.setattr(acs_client, 'cancel_task', lambda i, by=None: called.append(i))
    w, r = _token('acs:write'), _token('acs:read')
    assert client.delete(B + '/tasks/1', headers=w).status_code == 200 and called == [1]
    assert client.delete(B + '/tasks/999', headers=w).status_code == 404
    for coll in ('presets', 'provisions', 'virtual_parameters', 'files', 'config'):
        assert client.get(f'{B}/{coll}', headers=r).get_json() == []
        assert client.put(f'{B}/{coll}/x', json={}, headers=w).status_code == 501
    assert client.delete(B + '/devices/abc', headers=w).status_code == 501
    assert client.delete(B + '/faults/abc', headers=w).status_code == 501


def test_basic_auth_password_is_token(client):
    import base64
    with app.app_context():
        _seed()
    h = _token('acs:read,acs:write')
    tok = h['Authorization'][7:]
    basic = {'Authorization': 'Basic ' + base64.b64encode(f'radius:{tok}'.encode()).decode()}
    assert client.get(B + '/devices', headers=basic).status_code == 200
    bad = {'Authorization': 'Basic ' + base64.b64encode(b'radius:salah').decode()}
    assert client.get(B + '/devices', headers=bad).status_code == 401
    assert client.get(B + '/devices', headers={'Authorization': 'Basic !!!'}).status_code == 401
    # tulis lewat Basic tidak terhambat CSRF (tanpa header X-Requested-With)
    assert client.delete(B + '/tasks/999', headers=basic).status_code == 404
