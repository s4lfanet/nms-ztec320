"""Menu Integrasi ACS: hanya ACS yang dipilih yang aktif."""
import secrets

import acs_provider
import genieacs_client
from app import app
from models import db, SystemConfig, User
from tests.test_link_state import ctx  # noqa: F401

H = {'X-Requested-With': 'XMLHttpRequest'}


def test_pilihan_menentukan_acs_yang_aktif(ctx):
    u = User(username='p' + secrets.token_hex(3), full_name='p', is_super_admin=True)
    u.set_password(secrets.token_hex(8))
    db.session.add(u); db.session.commit()
    auth_client = app.test_client()
    with auth_client.session_transaction() as sess:
        sess['_user_id'] = str(u.id); sess['_fresh'] = True

    assert acs_provider.current() == 'native'          # belum ada pengaturan apa pun
    db.session.add(SystemConfig(key='genieacs_nbi_url', value='http://acs:7557'))
    db.session.commit()
    assert acs_provider.current() == 'genieacs'        # pemasangan lama tetap GenieACS
    assert genieacs_client.configured()
    r = auth_client.post('/api/acs/provider', json={'provider': 'native'}, headers=H)
    assert r.get_json()['provider'] == 'native'
    assert auth_client.get('/api/genieacs/status').get_json()['configured'] is False
    assert auth_client.post('/api/acs/provider', json={'provider': 'genieacs'}, headers=H).status_code == 200
    assert auth_client.get('/api/genieacs/status').get_json()['configured'] is True
    assert auth_client.post('/api/acs/provider', json={'provider': 'lain'}, headers=H).status_code == 400
