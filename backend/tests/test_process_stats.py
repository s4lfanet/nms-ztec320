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
    monkeypatch.setattr(ps, '_state', {'ts': 0.0, 'cpu': {}, 'procs': {}, 'times': None, 'disk': None, 'result': None})
    stop = threading.Event()
    t = threading.Thread(target=lambda: [sum(range(2000)) for _ in iter(lambda: stop.is_set(), True)], name='uji-beban', daemon=True)
    t.start()
    try:
        a = ps.snapshot()
        assert a['available'] and a['rss'] > 0 and a['cpus'] >= 1
        assert any(r['name'] == 'uji-beban' and r['cpu_pct'] > 0 for r in a['threads'])
        assert a['top'] and all({'name', 'cpu_pct', 'rss', 'procs'} <= set(r) for r in a['top'])
        assert ps.snapshot() is a                     # jendela < MIN_WINDOW → hasil sama
        later = ps.snapshot(now=time.time() + ps.MIN_WINDOW + 1)
        assert later is not a and later['window_seconds'] >= ps.MIN_WINDOW
    finally:
        stop.set()


def test_tanpa_psutil_tidak_error(monkeypatch):
    monkeypatch.setattr(ps, 'psutil', None)
    assert ps.snapshot() == {'available': False}


def test_compute_top_menggabungkan_nama_dan_mengabaikan_pid_baru_dipakai_ulang():
    prev = {10: (1.0, 'mariadbd', 100.0, 500), 20: (1.0, 'nginx', 5.0, 10), 21: (1.0, 'nginx', 5.0, 10), 30: (1.0, 'lama', 1.0, 1)}
    cur = {10: (1.0, 'mariadbd', 112.0, 500), 20: (1.0, 'nginx', 6.0, 10), 21: (1.0, 'nginx', 6.5, 10),
           30: (2.0, 'baru', 50.0, 1), 40: (3.0, 'lahir', 2.0, 7)}          # pid 30 dipakai ulang; pid 40 baru
    top = ps.compute_top(prev, cur, 10.0)
    by = {r['name']: r for r in top}
    assert top[0]['name'] == 'mariadbd' and by['mariadbd']['cpu_pct'] == 120.0
    assert by['nginx']['cpu_pct'] == 25.0 and by['nginx']['procs'] == 2 and by['nginx']['rss'] == 20
    assert by['baru']['cpu_pct'] == 0.0 and by['lahir']['cpu_pct'] == 0.0     # tak ada pembanding yang sah
    assert len(ps.compute_top(prev, cur, 10.0, n=2)) == 2


def test_iowait_pct():
    T = type('T', (), {})
    def mk(io, rest):
        t = T(); t.iowait = io; t.rest = rest
        return t
    class Times(tuple):
        iowait = 0
    a, b = Times((0, 0)), Times((10, 90)); a.iowait, b.iowait = 0, 10
    assert ps._iowait_pct(a, b) == 10.0
    assert ps._iowait_pct(None, b) is None


class _T(tuple):
    pass


def _times(**kw):
    t = _T(kw.values())
    for k, v in kw.items():
        setattr(t, k, v)
    return t


def test_cpu_breakdown_persen_dari_total():
    a = _times(user=100, nice=0, system=50, idle=800, iowait=10, irq=0, softirq=5, steal=35)
    b = _times(user=140, nice=0, system=90, idle=860, iowait=30, irq=0, softirq=15, steal=65)
    r = ps.cpu_breakdown(a, b)                       # total selisih = 40+40+60+20+10+30 = 200
    assert r == {'user': 20.0, 'system': 20.0, 'irq': 5.0, 'steal': 15.0, 'iowait': 10.0, 'idle': 30.0}
    assert ps.cpu_breakdown(None, b) is None and ps.cpu_breakdown(a, a) is None


def test_cpu_breakdown_tanpa_kunci_linux():
    a, b = _times(user=0, system=0, idle=0), _times(user=10, system=10, idle=80)
    assert ps.cpu_breakdown(a, b) == {'user': 10.0, 'system': 10.0, 'idle': 80.0}


def test_disk_rates():
    a = _times(read_bytes=0, write_bytes=0, busy_time=0)
    b = _times(read_bytes=2_000_000, write_bytes=6_000_000, busy_time=2500)
    assert ps.disk_rates(a, b, 10.0) == {'read_bps': 200_000, 'write_bps': 600_000, 'util_pct': 25.0}
    assert ps.disk_rates(None, b, 10.0) is None and ps.disk_rates(a, b, 0) is None


def test_compute_top_laju_disk_per_proses():
    prev = {1: (1.0, 'sqlite-app', 1.0, 10, 100, 1000), 2: (1.0, 'diam', 1.0, 10, None, None)}
    cur = {1: (1.0, 'sqlite-app', 1.1, 10, 600, 21000), 2: (1.0, 'diam', 1.0, 10, None, None)}
    top = {r['name']: r for r in ps.compute_top(prev, cur, 10.0)}
    assert top['sqlite-app']['write_bps'] == 2000 and top['sqlite-app']['read_bps'] == 50
    assert top['diam']['write_bps'] is None                     # io_counters tak terbaca → tak dikarang
