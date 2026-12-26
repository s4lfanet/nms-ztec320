"""Log Router: biner logd asli menerima syslog UDP, lalu dicari lewat API. Dilewati bila biner belum dibangun."""
import os
import socket
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import log_rust
from app import app
from models import SystemConfig, db
from test_acs_mapping import H, client, login  # noqa: E402,F401

BIN = os.path.join(log_rust._rel.REPO_ROOT, 'logd', 'target', 'release', log_rust.EXE)


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _wait(cond, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def test_settings_validation(client):
    with app.app_context():
        assert log_rust.get_settings()['logd_enabled'] == 0
        with pytest.raises(ValueError):
            log_rust.save_settings({'logd_port': 80})
        with pytest.raises(ValueError):
            log_rust.save_settings({'logd_port': 5600, 'logd_allow': 'bukan-ip'})
        assert log_rust.get_settings()['logd_port'] == 5514        # tidak ada yang tersimpan sebagian
        log_rust.save_settings({'logd_allow': '203.0.113.5 10.1.2.3/8'})
        assert log_rust.get_settings()['logd_allow'] == '203.0.113.5/32,10.0.0.0/8'
        SystemConfig.query.filter(SystemConfig.key.like('logd_%')).delete(synchronize_session=False)
        db.session.commit()


@pytest.mark.skipif(not os.access(BIN, os.X_OK), reason='biner logd belum dibangun')
def test_receive_and_search(tmp_path, monkeypatch, client):
    import routes_syslog
    monkeypatch.setenv('NMS_LOG_DIR', str(tmp_path))
    monkeypatch.setenv('LOGD_BINARY', BIN)
    port = _free_port()
    cfg = dict(log_rust.DEFAULTS, logd_enabled=1, logd_port=port)
    mgr = log_rust.Manager(tree_fn=lambda: None)

    def tick_until(state):
        def step():
            mgr.tick(cfg)
            return mgr.state == state
        return _wait(step)

    try:
        assert tick_until('running'), mgr.status()
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for i in range(5):
            out.sendto(f'pppoe,info user{i} logged in'.encode(), ('127.0.0.1', port))
        out.sendto(b'system,error,critical login failure for user admin from 10.0.0.9', ('127.0.0.1', port))
        assert _wait(lambda: len(routes_syslog.search()[0]) == 6)
        rows, cursor, partial = routes_syslog.search(limit=4)
        assert len(rows) == 4 and cursor and not partial
        assert rows[0]['severity'] == 2
        assert len(routes_syslog.search(cursor=cursor)[0]) == 2
        assert [r['msg'] for r in routes_syslog.search(q='10.0.0.9')[0]] == [rows[0]['msg']]
        assert len(routes_syslog.search(q='logg', severity=6)[0]) == 5
        assert routes_syslog.search(severity=3)[0][0]['topics'] == 'system,error,critical'
        assert routes_syslog.search(q='"; DROP TABLE log; --')[0] == []
        assert routes_syslog.search(src='192.0.2.1')[0] == []
        assert routes_syslog.search(since=int(time.time()) + 60)[0] == []
        with app.app_context():
            src = routes_syslog.sources()
        assert src[0]['src'] == '127.0.0.1' and src[0]['count'] == 6

        # Dibersihkan saat server berjalan: kosong, lalu log baru tetap tersimpan.
        assert routes_syslog.clear(keep_days=1) == 0            # hari ini dipertahankan
        assert routes_syslog.clear() == 1 and routes_syslog.search()[0] == []
        out.sendto(b'pppoe,info sesudah dibersihkan', ('127.0.0.1', port))
        assert _wait(lambda: [r['msg'] for r in routes_syslog.search()[0]] == ['sesudah dibersihkan'])

        # Port terpakai: pesannya sampai ke UI, bukan diam.
        other = log_rust.Manager(tree_fn=lambda: None)
        assert _wait(lambda: (other.tick(cfg), other.state == 'error')[1])
        assert str(port) in other.message
        other.stop()
    finally:
        mgr.stop()


def test_api(tmp_path, monkeypatch, client):
    monkeypatch.setenv('NMS_LOG_DIR', str(tmp_path))
    for path in ('/api/syslog/status', '/api/syslog/search'):
        assert client.get(path).status_code in (401, 302)
    login(client)
    r = client.get('/api/syslog/status').get_json()
    assert r['success'] and r['settings']['logd_enabled'] == 0 and r['days'] == 0
    assert client.get('/api/syslog/search?q=x').get_json()['rows'] == []
    r = client.post('/api/syslog/settings', json={'logd_keep_days': 0}, headers=H)
    assert r.status_code == 400
    old = tmp_path / 'logs-2020-01-01.db'
    old.write_bytes(b'')
    assert client.post('/api/syslog/clear', json={}, headers=H).status_code == 400      # tanpa keep_days
    assert client.post('/api/syslog/clear', json={'keep_days': -1}, headers=H).status_code == 400
    assert old.exists()
    r = client.post('/api/syslog/clear', json={'keep_days': 7}, headers=H).get_json()
    assert r['removed'] == 1 and not old.exists()
