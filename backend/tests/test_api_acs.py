"""API eksternal Native ACS (/api/v1/acs): token Bearer, kemampuan, izin pemilik, tugas aman."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
from app import app, db  # noqa: E402
from models import AcsParameter, AcsTask, ApiToken, Role, User  # noqa: E402
from test_acs_mapping import GUEST_PW, client, device  # noqa: E402,F401

SSID = 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID'


def _token(abilities='*', user='admin'):
    with app.app_context():
        u = User.query.filter_by(username=user).first()
        raw = ApiToken.generate_token()
        db.session.add(ApiToken(name='integrasi', token_hash=ApiToken.hash_token(raw), prefix=raw[:12],
                                user_id=u.id, abilities=abilities))
        db.session.commit()
    return {'Authorization': f'Bearer {raw}'}


def _seed():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    d1 = device('HWTC0000A001', params=[(SSID, 'RumahA'), ('InternetGatewayDevice.DeviceInfo.UpTime', '99')])
    d1.mac_address, d1.data_model = 'AA:BB:CC:DD:EE:01', 'tr098'
    d2 = device('ZTEG0000B002', oui='F46D04', pc='F670L')
    d2.last_inform_at = now - timedelta(days=3)
    db.session.add(AcsParameter(device_id=d1.id, path='InternetGatewayDevice.X.Password', value='', xsd_type='string',
                                secret=True, updated_at=now))
    db.session.add(AcsTask(id=1, device_key=d1.device_key, rpc='Reboot', payload='{}', payload_encrypted=False,
                           status='completed', priority=0, attempts=1, max_attempts=3, created_at=now))
    db.session.commit()
    return d1.id, d1.device_key


def test_auth_abilities_and_shape(client):
    with app.app_context():
        _seed()
    assert client.get('/api/v1/acs/devices').status_code == 401
    assert client.get('/api/v1/acs/devices', headers={'Authorization': 'Bearer salah'}).status_code == 401
    only_write = _token('acs:write')
    assert client.get('/api/v1/acs/devices', headers=only_write).status_code == 403
    r = client.get('/api/v1/acs/devices', headers=_token('acs:read'))
    j = r.get_json()
    assert r.status_code == 200 and j['success'] and j['meta']['total'] == 2 and j['error'] is None
    assert {d['serial_number'] for d in j['data']} == {'HWTC0000A001', 'ZTEG0000B002'}
    assert j['data'][0].keys() >= {'device_key', 'online', 'mac_address', 'tags'}


def test_filters_detail_and_secret_params(client):
    with app.app_context():
        did, key = _seed()
    h = _token('acs:read')
    g = lambda u: client.get('/api/v1/acs/' + u, headers=h).get_json()  # noqa: E731
    assert [d['serial_number'] for d in g('devices?mac=aa-bb-cc-dd-ee-01')['data']] == ['HWTC0000A001']
    assert [d['serial_number'] for d in g('devices?online=false')['data']] == ['ZTEG0000B002']
    assert g('devices?model=tidak-ada')['meta']['total'] == 0
    assert client.get('/api/v1/acs/devices?page=x', headers=h).status_code == 400
    for ref in (str(did), key, 'HWTC0000A001'):
        assert g(f'devices/{ref}')['data']['device_key'] == key
    assert client.get('/api/v1/acs/devices/nope', headers=h).status_code == 404
    p = g(f'devices/{did}?params=InternetGatewayDevice.')['data']['parameters']
    assert p[SSID]['value'] == 'RumahA'
    assert p['InternetGatewayDevice.X.Password']['secret'] is True and p['InternetGatewayDevice.X.Password']['value'] is None
    assert 'parameters' not in g(f'devices/{did}')['data']
    assert g('tasks')['data'][0]['id'] == 1 and g(f'devices/{did}/tasks')['data'][0]['rpc'] == 'Reboot'
    assert client.get('/api/v1/acs/tasks/999', headers=h).status_code == 404


def test_write_tasks_tags_and_guards(client, monkeypatch):
    with app.app_context():
        did, key = _seed()
    sent = []
    monkeypatch.setattr(acs_client, 'create_task', lambda k, req, **kw: (sent.append((req, kw.get('created_by'))), {'id': 50 + len(sent)})[1])
    monkeypatch.setattr('routes_acs._kick', lambda d, u: ('next_inform', {}))
    w = _token('acs:write')
    post = lambda body, h=w: client.post(f'/api/v1/acs/devices/{did}/tasks', json=body, headers=h)  # noqa: E731
    # CSRF tidak berlaku untuk Bearer; kemampuan baca saja ditolak
    assert post({'name': 'reboot'}, _token('acs:read')).status_code == 403
    assert post({'name': 'factoryReset'}).status_code == 400
    r = post({'name': 'reboot'})
    assert r.status_code == 200 and r.get_json()['data']['delivery'] == 'next_inform'
    assert sent[-1][0]['rpc'] == 'Reboot' and sent[-1][1] == 'api:integrasi'
    # set parameter: hanya yang ada di daftar boleh-ubah, tervalidasi
    assert post({'name': 'setParameterValues', 'parameterValues': [['InternetGatewayDevice.DeviceInfo.UpTime', '1']]}).status_code == 400
    assert post({'name': 'setParameterValues', 'parameterValues': []}).status_code == 400
    assert post({'name': 'setParameterValues', 'parameterValues': ['salah']}).status_code == 400
    n = len(sent)
    r = post({'name': 'setParameterValues', 'parameterValues': [[SSID, 'RumahBaru']]})
    assert r.status_code == 200
    assert sent[n][0]['rpc'] == 'SetParameterValues' and sent[n][0]['params'][0]['value'] == 'RumahBaru'
    assert sent[n + 1][0]['rpc'] == 'GetParameterValues'
    # tag
    t = client.post(f'/api/v1/acs/devices/{did}/tags', json={'add': ['Lantai 2', 'uji'], 'remove': []}, headers=w)
    assert t.get_json()['data']['tags'] == ['lantai 2', 'uji']
    t = client.post(f'/api/v1/acs/devices/{did}/tags', json={'add': [], 'remove': ['uji']}, headers=w)
    assert t.get_json()['data']['tags'] == ['lantai 2']
    assert client.post(f'/api/v1/acs/devices/{did}/tags', json={'add': ['!!'], 'remove': []}, headers=w).status_code == 400
    assert client.get('/api/v1/acs/tags', headers=_token('acs:read')).get_json()['data'] == [{'tag': 'lantai 2', 'count': 1}]


def test_owner_permission_required(client):
    with app.app_context():
        _seed()
        role = Role(name='Tanpa ACS', description='x', permissions='view_onus', is_system=False)
        db.session.add(role)
        db.session.flush()
        u = User(username='pemantau', full_name='P', is_super_admin=False, role_id=role.id)
        u.set_password(GUEST_PW)
        db.session.add(u)
        db.session.commit()
    h = _token('*', 'pemantau')
    assert client.get('/api/v1/acs/devices', headers=h).status_code == 200
    r = client.post('/api/v1/acs/devices/1/tasks', json={'name': 'reboot'}, headers=h)
    assert r.status_code == 403 and 'genieacs_manage' in r.get_json()['error']
