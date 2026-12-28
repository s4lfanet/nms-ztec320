"""Galat 500: pencarian global, detail OLT API v1, status link per OLT, dan pindah ONU."""
from tests.test_api_v1 import _create_token, _login, app, client  # noqa: F401


def _auth(client, path):
    token = _create_token(client)
    return client.get(path, headers={'Authorization': f'Bearer {token}'})


def test_pencarian_global_menemukan_onu_lewat_posisi(client):
    from models import ONU, db
    _login(client)
    with client.application.app_context():
        onu = db.session.get(ONU, 1)
        posisi = onu.onu_id_str
    resp = client.get(f'/api/search?q={posisi}')
    assert resp.status_code == 200
    assert 1 in [o['id'] for o in resp.get_json()['results']['onus']]


def test_detail_olt_api_v1(client):
    resp = _auth(client, '/api/v1/olts/1')
    assert resp.status_code == 200
    assert resp.get_json()['data']['id'] == 1


def test_status_link_disaring_per_olt(client):
    from models import OnuLinkState, db
    with client.application.app_context():
        db.session.add(OnuLinkState(onu_id=1, link_state='ok'))
        db.session.commit()
    resp = _auth(client, '/api/v1/link-states?olt_id=1')
    assert resp.status_code == 200
    assert [r['onu_id'] for r in resp.get_json()['data']] == [1]
    assert _auth(client, '/api/v1/link-states?olt_id=999').get_json()['data'] == []


def test_pindah_onu_tersimpan_ke_database(client, monkeypatch):
    """OLT ditiru; yang diuji: database ikut diperbarui setelah OLT diubah."""
    import routes_onu
    import snmp_collector
    from models import ONU, db

    class OltTiruan:
        def deregister_onu(self, *a, **k):
            return True, 'ok'

        register_onu = configure_onu_profile = deregister_onu

    monkeypatch.setattr(routes_onu, '_zte_cli_unsupported', lambda olt: None)
    monkeypatch.setattr(snmp_collector, 'create_cli_collector', lambda olt: OltTiruan())
    with client.application.app_context():
        onu = db.session.get(ONU, 1)
        onu.frame, onu.slot, onu.port, onu.onu_id = 1, 2, 3, 4
        onu.olt.telnet_enabled, onu.olt.cli_username = True, 'uji'
        db.session.commit()
    _login(client)
    resp = client.post('/api/onu/1/migrate', json={'card': 5, 'pon': 6},
                       headers={'X-Requested-With': 'XMLHttpRequest'})
    assert resp.status_code == 200 and resp.get_json()['success'], resp.data
    with client.application.app_context():
        onu = db.session.get(ONU, 1)
        assert (onu.slot, onu.port, onu.onu_id) == (5, 6, 1)


def test_user_bukan_super_admin_melihat_semua_olt(client):
    """Pencarian dan API v1: semua OLT terlihat; daftar user tetap khusus super admin."""
    import hashlib
    from models import ApiToken, Role, User, db

    with client.application.app_context():
        role = Role(name='Teknisi', permissions='view_onus')
        db.session.add(role)
        db.session.flush()
        user = User(username='teknisi', full_name='Teknisi', role_id=role.id)
        user.set_password('-'.join(('uji', 'teknisi')))
        db.session.add(user)
        db.session.flush()
        raw = '-'.join(('token', 'teknisi'))
        db.session.add(ApiToken(name='t', token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                prefix='t', user_id=user.id, abilities='olts:read'))
        db.session.commit()

    resp = client.get('/api/v1/olts', headers={'Authorization': f'Bearer {raw}'})
    assert resp.status_code == 200
    assert [o['id'] for o in resp.get_json()['data']] == [1]
    assert client.get('/api/v1/onus', headers={'Authorization': f'Bearer {raw}'}).status_code == 403

    login = client.post('/api/auth/login', json={'username': 'teknisi', 'password': '-'.join(('uji', 'teknisi'))},
                        headers={'X-Requested-With': 'XMLHttpRequest'})
    assert login.status_code == 200, login.data
    results = client.get('/api/search?q=10.0.0').get_json()['results']
    assert [o['id'] for o in results['olts']] == [1]
    assert 'users' not in results
