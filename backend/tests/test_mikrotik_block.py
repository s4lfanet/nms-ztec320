"""Blokir manual IP penyerang: penjagaan alamat, tulis/hapus address-list, dan API. Router tiruan
di tingkat protokol API, jadi perintah yang benar-benar dikirim ikut diperiksa."""
import secrets

import pytest

from app import db
from models import MikrotikDevice, MtSecEvent
import mikrotik_block as mb
import routeros_client
from tests.test_link_state import ctx  # noqa: F401
from tests.test_viewer_permissions import _user, _client

H = {'X-Requested-With': 'XMLHttpRequest'}
BAD = '45.9.20.1'


class _Router:
    def __init__(self, rule=True, writable=True):
        self.entries, self.rule, self.writable, self.sent = [], rule, writable, []

    def talk(self, *w):
        cmd, args = w[0], dict(x[1:].split('=', 1) for x in w[1:] if x.startswith('='))
        if cmd == '/ip/firewall/address-list/print':
            return [dict(e) for e in self.entries]
        if cmd == '/ip/firewall/raw/print':
            return [{'action': 'drop', 'src-address-list': mb.LIST, 'disabled': 'false'}] if self.rule else []
        if cmd == '/ip/firewall/filter/print':
            return []
        self.sent.append(w)
        if not self.writable:
            raise routeros_client.RouterOSError('not enough permissions (9)')
        if cmd.endswith('/add'):
            self.entries.append({'.id': f'*{len(self.entries) + 1}', **args})
        elif cmd.endswith('/remove'):
            self.entries = [e for e in self.entries if e['.id'] != args['.id']]
        return []

    def close(self):
        pass


def _setup(monkeypatch, router, ip=BAD):
    d = MikrotikDevice(name='CCR', host='10.0.0.1', api_user='nms', enabled=True)
    d.api_password = secrets.token_hex(6)
    db.session.add(d)
    db.session.commit()
    db.session.add(MtSecEvent(device_id=d.id, kind='login_fail', user='root', ip=ip, via='ssh'))
    db.session.commit()

    def client(dev):
        c = routeros_client.RouterOSClient(dev.host)
        c.connect = lambda: c
        c._conn = router
        return c
    monkeypatch.setattr(mb, '_client', client)
    return d


@pytest.mark.parametrize('ip', ['10.1.2.3', '192.168.1.1', '100.64.0.9', '127.0.0.1', '224.0.0.1',
                                '2001:db8::1', 'bukan', '45.9.20.0/24', ''])
def test_only_public_ipv4(ip):
    with pytest.raises(mb.BlockError):
        mb.public_ipv4(ip)


def test_block_and_unblock(ctx, monkeypatch):
    r = _Router()
    d = _setup(monkeypatch, r)
    res = mb.block(BAD, 'tian')
    assert res == [{'router': 'CCR', 'ok': True, 'error': '', 'drop_rule': True}]
    assert r.sent == [('/ip/firewall/address-list/add', '=list=nms-blokir', f'=address={BAD}', '=timeout=1d',
                       '=comment=NMS: diblokir oleh tian')]
    assert mb.block(BAD, 'tian')[0]['ok'] and len(r.entries) == 1          # tidak dobel
    assert mb.blocked()[0][0]['ip'] == BAD
    assert mb.unblock(BAD, d.id) == 1 and r.entries == []


def test_guards(ctx, monkeypatch):
    r = _Router(rule=False)
    d = _setup(monkeypatch, r)
    with pytest.raises(mb.BlockError) as e:
        mb.block('8.8.8.8', 'tian')                                        # tidak pernah menyerang
    assert e.value.status == 404
    db.session.add(MtSecEvent(device_id=d.id, kind='login_ok', user='admin', ip=BAD))
    db.session.commit()
    with pytest.raises(mb.BlockError) as e:
        mb.block(BAD, 'tian')
    assert e.value.needs_force and not r.sent
    assert mb.block(BAD, 'tian', force=True)[0]['drop_rule'] is False
    monkeypatch.setattr(mb, '_own_ips', lambda dev: {BAD})
    with pytest.raises(mb.BlockError):
        mb.block(BAD, 'tian', force=True)


def test_api(ctx, monkeypatch):
    r = _Router(writable=False)
    d = _setup(monkeypatch, r)
    admin = _client(_user('settings_ip_olts'))
    viewer = _client(_user('view_dashboard'))
    for path in ('block', 'unblock'):
        assert viewer.post(f'/api/mikrotik/security/{path}', json={'ip': BAD}, headers=H).status_code == 403
    res = admin.post('/api/mikrotik/security/block', json={'ip': BAD}, headers=H)
    assert res.status_code == 502 and 'izin write' in res.get_json()['message']
    r.writable = True
    assert admin.post('/api/mikrotik/security/block', json={'ip': BAD}, headers=H).get_json()['success']
    data = admin.get('/api/mikrotik/security/blocked').get_json()
    assert data['blocked'][0]['ip'] == BAD and 'raw add' in data['drop_rule_command']
    assert admin.post('/api/mikrotik/security/unblock', json={'ip': BAD}, headers=H).status_code == 400
    res = admin.post('/api/mikrotik/security/unblock', json={'ip': BAD, 'device_id': d.id}, headers=H)
    assert res.get_json()['removed'] == 1
