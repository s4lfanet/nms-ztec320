"""Pengaturan ACS remote: simpan terenkripsi, token tak pernah dikembalikan, prioritas koneksi, uji koneksi."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acs_client  # noqa: E402
import acs_remote  # noqa: E402
from app import app  # noqa: E402
from models import SystemConfig  # noqa: E402
from test_acs_mapping import client, login  # noqa: E402,F401

H = {'X-Requested-With': 'XMLHttpRequest'}


def _tok():
    return 'x' * 8 + 'abcdefghijklmnopqrstuvwxyz'


def test_remote_settings_lifecycle(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    login(client)
    assert client.get('/api/acs/remote', headers=H).get_json()['active'] is False
    # validasi
    assert client.post('/api/acs/remote', json={'url': 'ftp://x', 'token': _tok()}, headers=H).status_code == 400
    assert client.post('/api/acs/remote', json={'url': 'http://h:7549/api', 'token': _tok()}, headers=H).status_code == 400
    assert client.post('/api/acs/remote', json={'url': 'http://h:7549', 'token': 'pendek'}, headers=H).status_code == 400
    r = client.post('/api/acs/remote', json={'url': 'http://10.0.0.5:7549/', 'token': _tok()}, headers=H).get_json()
    assert r['active'] and r['url'] == 'http://10.0.0.5:7549' and r['token_set'] and 'token' not in r
    with app.app_context():
        raw = SystemConfig.query.filter_by(key=acs_remote.TOKEN_KEY).first().value
        assert raw and _tok() not in raw  # terenkripsi
        assert acs_client._conn() == ('http://10.0.0.5:7549', _tok())
    # token kosong = pertahankan token lama, URL berubah
    r = client.post('/api/acs/remote', json={'url': 'https://acs.example:7549', 'token': ''}, headers=H).get_json()
    assert r['url'] == 'https://acs.example:7549' and r['token_set']
    # env menang
    monkeypatch.setenv('ACS_INTERNAL_TOKEN', 'e' * 30)
    assert client.get('/api/acs/remote', headers=H).get_json()['env_override'] is True
    monkeypatch.delenv('ACS_INTERNAL_TOKEN')
    r = client.post('/api/acs/remote', json={'clear': True}, headers=H).get_json()
    assert not r['active'] and not r['token_set'] and r['url'] == ''


def test_remote_test_connection(client, monkeypatch):
    monkeypatch.delenv('ACS_INTERNAL_TOKEN', raising=False)
    login(client)
    seen = {}

    def fake(url, token):
        seen.update(url=url, token=token)
        if token.startswith('bad'):
            raise acs_client.AcsRejected(401, 'token ditolak')
        return {'version': '0.3.0'}
    monkeypatch.setattr(acs_client, 'probe', fake)
    r = client.post('/api/acs/remote/test', json={'url': 'http://h:7549', 'token': _tok()}, headers=H).get_json()
    assert r['success'] and r['info']['version'] == '0.3.0' and seen['url'] == 'http://h:7549'
    r = client.post('/api/acs/remote/test', json={'url': 'http://h:7549', 'token': 'bad' + _tok()}, headers=H).get_json()
    assert not r['success'] and 'ditolak' in r['error']
    assert client.post('/api/acs/remote/test', json={'url': 'http://h:7549'}, headers=H).status_code == 400  # tanpa token
    # token tersimpan dipakai bila body kosong
    client.post('/api/acs/remote', json={'url': 'http://h:7549', 'token': _tok()}, headers=H)
    client.post('/api/acs/remote/test', json={}, headers=H)
    assert seen['token'] == _tok()
    client.post('/api/acs/remote', json={'clear': True}, headers=H)
