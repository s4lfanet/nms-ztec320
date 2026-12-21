"""Provisioning otomatis Native ACS: mesin (plan/evaluate/run_cycle) + API."""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_provision as prov
from models import AcsDevice, AcsParameter, AcsProvRule, AcsProvState, AcsTask, SystemConfig, db
from test_acs_mapping import H, client, login  # noqa: F401  (fixture)

MS = 'InternetGatewayDevice.ManagementServer.'


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _dev(serial, params, model='tr098'):
    now = _now()
    d = AcsDevice(device_key=f'00259E-EG8145V5-{serial}', oui='00259E', product_class='EG8145V5',
                  serial_number=serial, manufacturer='Huawei', inform_count=1, first_seen_at=now,
                  last_inform_at=now, data_model=model)
    db.session.add(d)
    db.session.flush()
    for p, v in params.items():
        db.session.add(AcsParameter(device_id=d.id, path=p, value=v, xsd_type='string', secret=False, updated_at=now))
    db.session.add(AcsTask(device_key=d.device_key, rpc='GetParameterValues', status='completed', created_at=now))
    db.session.flush()
    return d


def _cfg(k, v):
    db.session.add(SystemConfig(key=k, value=v))


def _rule(**kw):
    r = AcsProvRule(name='uji', enabled=True, mode=kw.pop('mode', 'dry_run'), created_at=_now(), updated_at=_now(),
                    params=json.dumps(kw.pop('params')), vars=json.dumps(kw.pop('vars', {})), **kw)
    db.session.add(r)
    db.session.flush()
    return r


def test_plan_only_changes_what_differs_and_skips_absent_paths(client):
    with client.application.app_context():
        _cfg('acs_public_url', 'http://acs.example:7547')
        d = _dev('A1', {MS + 'URL': 'http://old', MS + 'PeriodicInformEnable': 'true'})
        r = _rule(params=[prov._p(MS + 'URL', '{acs_url}'), prov._p(MS + 'PeriodicInformEnable', 'true', 'boolean'),
                          prov._p(MS + 'Username', '{acs_user}')])
        pl = prov.plan(r, d, prov.device_params(d.id), prov.system_vars())
        assert [c['path'] for c in pl['changes']] == [MS + 'URL']
        assert pl['ok'] == 1           # boolean sudah sama
        assert not pl['skipped']       # Username tidak dilaporkan modem → bukan "variabel kosong"


def test_blocked_until_variables_filled_and_secret_never_in_preview(client):
    with client.application.app_context():
        prov.seed_builtins('t')
        r = AcsProvRule.query.filter_by(builtin_key='acs_admin').first()
        base = 'InternetGatewayDevice.UserInterface.X_HW_WebUserInfo.1.'
        d = _dev('A2', {base + 'UserName': 'x', base + 'Password': ''})
        st, todo, note = prov.evaluate(r, d, prov.device_params(d.id), prov.system_vars(), None)
        assert st == 'blocked' and 'admin_user' in note
        r.vars = json.dumps({'admin_user': prov.store_var('admin_user', 'ops', False),
                             'admin_pass': prov.store_var('admin_pass', 'S3cretPw!', True)})
        db.session.commit()
        pv = prov.preview(r)
        assert pv['would_change'] == 1
        assert 'S3cretPw!' not in json.dumps(pv)
        assert r.vars.count('S3cretPw!') == 0          # tersimpan terenkripsi


def test_dry_run_never_creates_tasks_and_apply_sends_once(client, monkeypatch):
    with client.application.app_context():
        _cfg('acs_public_url', 'http://acs.example:7547')
        d = _dev('A3', {MS + 'URL': 'http://old'})
        dry = _rule(mode='dry_run', params=[prov._p(MS + 'URL', '{acs_url}')])
        db.session.commit()
        sent = []
        monkeypatch.setattr(acs_client, 'configured', lambda: True)
        monkeypatch.setattr(acs_client, 'create_task', lambda key, req, **kw: sent.append((req, kw)) or {'id': 900 + len(sent)})
        prov.run_cycle()
        assert sent == []
        assert AcsProvState.query.filter_by(rule_id=dry.id).one().status == 'dry_run'
        dry.mode = 'apply'
        db.session.commit()
        prov.run_cycle()
        assert sent and sent[0][0]['rpc'] == 'SetParameterValues'
        assert sent[0][0]['params'] == [{'name': MS + 'URL', 'value': 'http://acs.example:7547', 'xsd_type': 'string'}]
        assert sent[0][1]['created_by'] == 'nms-prov'
        n = len(sent)
        st = AcsProvState.query.filter_by(rule_id=dry.id).one()
        assert st.status == 'pending' and st.attempts == 1


def test_converges_to_ok_when_modem_reports_target(client, monkeypatch):
    with client.application.app_context():
        _cfg('acs_public_url', 'http://acs.example:7547')
        d = _dev('A4', {MS + 'URL': 'http://acs.example:7547'})
        r = _rule(mode='apply', params=[prov._p(MS + 'URL', '{acs_url}')])
        db.session.commit()
        monkeypatch.setattr(acs_client, 'configured', lambda: True)
        monkeypatch.setattr(acs_client, 'create_task', lambda *a, **k: (_ for _ in ()).throw(AssertionError('tidak boleh')))
        prov.run_cycle()
        assert AcsProvState.query.filter_by(rule_id=r.id).one().status == 'ok'


def test_failed_after_max_attempts_same_definition(client):
    with client.application.app_context():
        _cfg('acs_public_url', 'http://acs.example:7547')
        d = _dev('A5', {MS + 'URL': 'http://old'})
        r = _rule(mode='apply', params=[prov._p(MS + 'URL', '{acs_url}')])
        sysv = prov.system_vars()
        st = AcsProvState(device_id=d.id, rule_id=r.id, rule_hash=prov.rule_hash(r, sysv), attempts=prov.MAX_ATTEMPTS,
                          status='pending', applied_at=_now())
        status, todo, note = prov.evaluate(r, d, prov.device_params(d.id), sysv, st)
        assert status == 'failed' and todo == []


# ---------- API ----------

def test_api_seed_create_and_apply_requires_confirmation(client):
    login(client)
    r = client.post('/api/acs/provision/seed', headers=H)
    assert r.json['created'] == 6
    rules = client.get('/api/acs/provision/rules').json['rules']
    core = next(x for x in rules if x['builtin_key'] == 'acs_core')
    assert core['mode'] == 'dry_run' and core['enabled'] is False
    r = client.put(f'/api/acs/provision/rules/{core["id"]}', headers=H, json={'enabled': True, 'mode': 'apply'})
    assert r.status_code == 400 and 'AKTIFKAN PROVISIONING' in r.json['message']
    r = client.put(f'/api/acs/provision/rules/{core["id"]}', headers=H,
                   json={'enabled': True, 'mode': 'apply', 'confirm': 'AKTIFKAN PROVISIONING'})
    assert r.status_code == 200 and r.json['rule']['mode'] == 'apply'


def test_api_secret_vars_masked_and_blank_keeps_old(client):
    login(client)
    rid = client.post('/api/acs/provision/rules', headers=H, json={
        'name': 'x', 'vars': {'pw': {'value': 'Rahasia123', 'secret': True}},
        'params': [{'path': '{root}.ManagementServer.Password', 'value': '{pw}', 'secret': True}]}).json['rule']['id']
    body = client.get('/api/acs/provision/rules').text
    assert 'Rahasia123' not in body
    r = client.put(f'/api/acs/provision/rules/{rid}', headers=H, json={'vars': {'pw': {'value': '', 'secret': True}}})
    assert r.status_code == 200
    with client.application.app_context():
        rule = db.session.get(AcsProvRule, rid)
        assert prov.var_value(prov.load_vars(rule)['pw']) == 'Rahasia123'


def test_api_validation_rejects_bad_input(client):
    login(client)
    bad = [
        {'name': 'a', 'params': [{'path': 'Foo.Bar', 'value': 'x'}]},
        {'name': 'a', 'params': [{'path': '{root}.A.B', 'value': 'plain', 'secret': True}]},   # rahasia harus variabel
        {'name': 'a', 'params': [{'path': '{root}.A.B', 'value': 'x\ny'}]},
        {'name': 'a', 'vars': {'acs_url': {'value': 'x'}}},                                   # nama sistem
        {'name': ''},
    ]
    for b in bad:
        assert client.post('/api/acs/provision/rules', headers=H, json=b).status_code == 400, b


def test_api_permissions_and_settings(client):
    login(client, 'tamu', __import__('test_acs_mapping').GUEST_PW)
    assert client.post('/api/acs/provision/seed', headers=H).status_code in (401, 403)
    client.post('/api/auth/logout', headers=H)
    login(client)
    assert client.put('/api/acs/provision/settings', headers=H, json={'acs_url': 'ftp://x'}).status_code == 400
    r = client.put('/api/acs/provision/settings', headers=H, json={'acs_url': 'http://acs.example:7547'})
    assert r.json['acs_url'] == 'http://acs.example:7547'


def test_device_detail_survives_link_to_deleted_onu(client):
    from models import AcsDeviceMap, ONU
    login(client)
    with client.application.app_context():
        d = _dev('A9', {})
        db.session.add(AcsDeviceMap(device_id=d.id, onu_id=99999, confidence='exact', reason='x', linked_at=_now(), checked_at=_now()))
        db.session.commit()
        did = d.id
    r = client.get(f'/api/acs/devices/{did}')
    assert r.status_code == 200 and r.json['device']['map'] is None


def test_wifi_password_alias_merged_into_one_field(client):
    import acs_config
    b = 'InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.'
    with client.application.app_context():
        d = _dev('A10', {b + 'SSID': 'x', b + 'KeyPassphrase': '', b + 'PreSharedKey.1.KeyPassphrase': '',
                         b + 'PreSharedKey.1.PreSharedKey': ''})
        secs = acs_config.build(d.id, 'tr098')
        names = [f['name'] for s in secs for f in s['fields']]
        assert names.count(b + 'PreSharedKey.1.KeyPassphrase') == 1
        assert b + 'KeyPassphrase' not in names and b + 'PreSharedKey.1.PreSharedKey' not in names
        main = next(f for s in secs for f in s['fields'] if f['label'] == 'KeyPassphrase')
        assert main['also'] == [b + 'KeyPassphrase']


def test_device_cr_credentials_stored_encrypted_and_sent_first(client, monkeypatch):
    login(client)
    with client.application.app_context():
        d = _dev('A11', {})
        db.session.commit()
        did = d.id
    r = client.put(f'/api/acs/devices/{did}/cr', headers=H, json={'username': 'modem1', 'password': 'pw-rahasia'})
    assert r.status_code == 200 and r.json == {'success': True, 'username': 'modem1', 'has_password': True}
    assert 'pw-rahasia' not in client.get(f'/api/acs/devices/{did}/cr').text
    assert client.put(f'/api/acs/devices/{did}/cr', headers=H, json={'username': 'a"b', 'password': 'x'}).status_code == 400
    with client.application.app_context():
        from models import AcsDeviceCr
        row = AcsDeviceCr.query.filter_by(device_id=did).one()
        assert 'pw-rahasia' not in row._password_enc and row.password == 'pw-rahasia'
        seen = {}
        monkeypatch.setattr(acs_client, 'connection_request', lambda i, by=None, credentials=None: seen.update(c=credentials) or {'status': 'sent'})
        import routes_acs
        assert routes_acs._kick(db.session.get(AcsDevice, did), 'u')[0] == 'connection_request'
        assert seen['c'] == [{'username': 'modem1', 'password': 'pw-rahasia'}]
    assert client.delete(f'/api/acs/devices/{did}/cr', headers=H).json['has_password'] is False


def test_reconcile_drops_link_to_deleted_onu(client):
    import acs_mapping
    from models import AcsDeviceMap
    with client.application.app_context():
        d = _dev('A12', {})
        db.session.add(AcsDeviceMap(device_id=d.id, onu_id=424242, confidence='high', reason='x', linked_at=_now(), checked_at=_now()))
        db.session.commit()
        acs_mapping.reconcile_all()
        assert AcsDeviceMap.query.filter_by(device_id=d.id).count() == 0


def test_device_label_set_search_and_shown(client):
    login(client)
    with client.application.app_context():
        d = _dev('A13', {})
        db.session.commit()
        did = d.id
    assert client.put(f'/api/acs/devices/{did}/label', headers=H, json={'label': 'Rumah Pak Budi'}).json['label'] == 'Rumah Pak Budi'
    assert client.get(f'/api/acs/devices/{did}').json['device']['label'] == 'Rumah Pak Budi'
    lst = client.get('/api/acs/devices?q=budi').json['devices']
    assert [x['id'] for x in lst] == [did] and lst[0]['label'] == 'Rumah Pak Budi'
    assert client.put(f'/api/acs/devices/{did}/label', headers=H, json={'label': 'x\ny'}).status_code == 400
    assert client.put(f'/api/acs/devices/{did}/label', headers=H, json={'label': ''}).json['label'] is None
    assert client.get('/api/acs/devices?q=budi').json['devices'] == []
