"""Kartu akses NBI: aktif → token tampil sekali, bisa dipakai lewat Basic; nonaktif/buat ulang mencabut yang lama."""
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # noqa: E402
from models import ApiToken  # noqa: E402
from test_acs_mapping import client, login  # noqa: E402,F401


def test_nbi_access_lifecycle(client):
    login(client)
    r = client.get('/api/acs/nbi-access', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 200 and r.get_json()['enabled'] is False
    r = client.post('/api/acs/nbi-access', json={'enabled': True}, headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()
    pw = r['password']
    assert r['enabled'] and r['username'] == 'radius' and pw.startswith('snms_')
    again = client.get('/api/acs/nbi-access', headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()
    assert again['enabled'] and 'password' not in again
    basic = {'Authorization': 'Basic ' + base64.b64encode(f'radius:{pw}'.encode()).decode()}
    anon = app.test_client()
    assert anon.get('/api/v1/acs/nbi/devices', headers=basic).status_code == 200
    new = client.post('/api/acs/nbi-access', json={'enabled': True}, headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()['password']
    assert new != pw and anon.get('/api/v1/acs/nbi/devices', headers=basic).status_code == 401
    client.post('/api/acs/nbi-access', json={'enabled': False}, headers={'X-Requested-With': 'XMLHttpRequest'})
    basic2 = {'Authorization': 'Basic ' + base64.b64encode(f'radius:{new}'.encode()).decode()}
    assert anon.get('/api/v1/acs/nbi/devices', headers=basic2).status_code == 401
