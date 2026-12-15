import threading
import time

import process_stats as ps


def test_group_name_menggabungkan_thread_umum():
    assert ps.group_name('Thread-7 (process_request_thread)') == 'web-request'
    assert ps.group_name('MainThread') == 'fastapi-ws'
    assert ps.group_name('Thread-3 (run)') == 'pool-lain'
    assert ps.group_name('ThreadPoolExecutor-0_2') == 'pool-lain'
    assert ps.group_name('link-poller') == 'link-poller'
    assert ps.group_name('flow-worker-3') == 'flow-worker'
    assert ps.group_name('') == 'lain'


def test_compute_selisih_cpu_per_kelompok_dan_urutan():
    prev = {1: 10.0, 2: 5.0, 3: 0.0}
    cur = {1: 12.0, 2: 5.5, 3: 0.2, 4: 0.3}          # thread 4 baru: dihitung dari 0
    names = {1: 'snmp-poller', 2: 'alert-monitor', 3: 'Thread-9 (process_request_thread)', 4: 'Thread-10 (process_request_thread)'}
    out = ps.compute(prev, cur, names, elapsed=10.0)
    by = {r['name']: r for r in out}
    assert by['snmp-poller']['cpu_pct'] == 20.0
    assert by['alert-monitor']['cpu_pct'] == 5.0
    assert by['web-request']['cpu_pct'] == 5.0 and by['web-request']['threads'] == 2
    assert out[0]['name'] == 'snmp-poller'           # terurut menurun menurut CPU
    assert ps.compute({}, {1: 1.0}, {}, elapsed=0)[0]['cpu_pct'] is None


def test_snapshot_membaca_proses_ini_dan_memakai_cache(monkeypatch):
    if ps.psutil is None:
        return
    monkeypatch.setattr(ps, '_state', {'ts': 0.0, 'cpu': {}, 'result': None})
    stop = threading.Event()
    t = threading.Thread(target=lambda: [sum(range(2000)) for _ in iter(lambda: stop.is_set(), True)], name='uji-beban', daemon=True)
    t.start()
    try:
        a = ps.snapshot()
        assert a['available'] and a['rss'] > 0 and a['cpus'] >= 1
        assert any(r['name'] == 'uji-beban' and r['cpu_pct'] > 0 for r in a['threads'])
        assert ps.snapshot() is a                     # jendela < MIN_WINDOW → hasil sama
        later = ps.snapshot(now=time.time() + ps.MIN_WINDOW + 1)
        assert later is not a and later['window_seconds'] >= ps.MIN_WINDOW
    finally:
        stop.set()


def test_tanpa_psutil_tidak_error(monkeypatch):
    monkeypatch.setattr(ps, 'psutil', None)
    assert ps.snapshot() == {'available': False}
