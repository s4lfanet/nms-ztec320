"""Kesehatan server NMS: ambang, alert berturut-turut, API."""
from datetime import datetime, timezone

import pytest

import server_health as sh
from app import db
from models import Notification, SystemConfig
from tests.test_link_state import ctx  # noqa: F401
from tests.test_viewer_permissions import _client, _user


def _snap(cpu=10.0, mem=40.0, disk=50.0, load=0.2, cpus=4):
    return {'psutil': True, 'cpus': cpus, 'cpu_pct': cpu, 'swap_pct': 0.0, 'uptime_seconds': 100,
            'mem': {'total': 8 << 30, 'used': 3 << 30, 'pct': mem},
            'load': {'l1': load * cpus, 'l5': load * cpus, 'l15': load * cpus, 'per_core': load},
            'disks': [{'path': '/', 'total': 100, 'used': int(disk), 'free': 100 - int(disk), 'pct': disk}]}


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_snapshot_nyata_berbentuk_benar():
    s = sh.snapshot(cpu_interval=0.05)
    assert s['cpus'] >= 1 and s['disks'] and 0 <= s['disks'][0]['pct'] <= 100
    assert s['mem'] and 0 < s['mem']['pct'] <= 100 and s['mem']['total'] > 0
    if s['cpu_pct'] is not None:
        assert 0 <= s['cpu_pct'] <= 100


def test_level_dan_evaluate():
    assert sh.level_for(None, 80, 95) is None
    assert [sh.level_for(v, 80, 95) for v in (10, 79.9, 80, 94.9, 95, 100)] == ['ok', 'ok', 'warn', 'warn', 'crit', 'crit']
    cfg = dict(sh.DEFAULTS)
    ev = sh.evaluate(_snap(cpu=85, mem=96, disk=50, load=0.2), cfg)
    assert (ev['cpu']['level'], ev['mem']['level'], ev['disk']['level'], ev['load']['level']) == ('warn', 'crit', 'ok', 'ok')
    # disk: partisi terpenuh yang dinilai
    snap = _snap()
    snap['disks'].append({'path': '/data', 'total': 100, 'used': 97, 'free': 3, 'pct': 97.0})
    ev = sh.evaluate(snap, cfg)
    assert ev['disk']['level'] == 'crit' and ev['disk']['path'] == '/data'
    # load per inti: 4 inti, load 5 mnt 8 → 2.0x → warn (1.5), belum kritis (3.0)
    assert sh.evaluate(_snap(load=2.0), cfg)['load']['level'] == 'warn'


def test_ambang_tersimpan_dijepit_dan_divalidasi(ctx):
    cfg = sh.thresholds()
    assert cfg['srv_cpu_warn'] == 80 and cfg['srv_cycles'] == 3
    ok, msg, new = sh.save_thresholds({'srv_cpu_warn': 70, 'srv_cpu_crit': 90, 'srv_load_warn': 2.5})
    assert ok and new['srv_cpu_warn'] == 70 and new['srv_load_warn'] == 2.5
    assert sh.thresholds()['srv_cpu_crit'] == 90
    for bad in ({'srv_cpu_warn': 99, 'srv_cpu_crit': 90},        # warn >= crit
                {'srv_mem_warn': 'abc'}, {'srv_disk_warn': 5}, {'srv_cycles': 0}):
        ok, msg, cur = sh.save_thresholds(bad)
        assert not ok and msg
    assert sh.thresholds()['srv_cpu_warn'] == 70        # gagal tidak mengubah apa pun


def _run(snap, now=None):
    n, a = [], []
    sh.check_server_health(now or _now(), n, a, snap=snap)
    db.session.commit()
    return n, a


def test_alert_cpu_hanya_bila_bertahan_beberapa_siklus(ctx):
    hot = _snap(cpu=97)
    assert _run(hot) == ([], [])                  # siklus 1
    assert _run(hot) == ([], [])                  # siklus 2
    n, a = _run(hot)                              # siklus 3 (srv_cycles default 3)
    assert len(n) == 1 and len(a) == 1
    assert n[0]['severity'] == 'critical' and n[0]['category'] == 'server_health'
    assert 'CPU' in a[0]['title'] and '97%' in a[0]['message'] and a[0]['type'] == 'server_health'
    db.session.add(Notification(**{k: v for k, v in n[0].items()})); db.session.commit()
    assert _run(hot) == ([], [])                  # sudah terbuka: tidak diulang


def test_lonjakan_sesaat_tidak_mengalert(ctx):
    for snap in (_snap(cpu=97), _snap(cpu=97), _snap(cpu=20), _snap(cpu=97), _snap(cpu=97)):
        n, a = _run(snap)
        assert not a                              # hitungan reset oleh siklus normal


def test_disk_dan_ram_alert_setelah_dua_siklus_lalu_pulih(ctx):
    bad = _snap(disk=96, mem=50)
    assert _run(bad) == ([], [])
    n, a = _run(bad)
    assert len(n) == 1 and 'Disk' in a[0]['title'] and '/' in a[0]['message']
    db.session.add(Notification(**n[0])); db.session.commit()
    n2, a2 = _run(_snap(disk=60))                 # pulih
    assert not n2 and len(a2) == 1 and a2[0]['is_recovery'] and a2[0]['type'] == 'server_health_recovery'
    assert Notification.query.filter_by(category='server_health').one().resolved is True


def test_alert_bisa_dimatikan(ctx):
    db.session.add(SystemConfig(key='srv_alert_enabled', value='0')); db.session.commit()
    for _ in range(4):
        assert _run(_snap(cpu=99, disk=99, mem=99)) == ([], [])


def test_api_health_dan_atur_ambang(ctx):
    admin = _user('all_olt', super_admin=True)
    c = _client(admin)
    r = c.get('/api/system/health', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 200
    d = r.get_json()
    assert d['success'] and 'jobs' in d and 'backup' in d
    assert 'available' in d['process']      # kartu pemakaian proses NMS (psutil ada → tersedia)
    assert set(d['server']['metrics']) == {'cpu', 'mem', 'disk', 'load'}
    assert d['server']['thresholds']['srv_cpu_warn'] == 80
    r = c.put('/api/system/server-thresholds', json={'srv_mem_warn': 70, 'srv_mem_crit': 92},
              headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 200 and r.get_json()['thresholds']['srv_mem_warn'] == 70
    r = c.put('/api/system/server-thresholds', json={'srv_mem_warn': 99, 'srv_mem_crit': 92},
              headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 400 and not r.get_json()['success']


def test_non_super_admin_ditolak(ctx):
    c = _client(_user('view_dashboard'))
    for method, path in (('get', '/api/system/health'), ('put', '/api/system/server-thresholds')):
        r = getattr(c, method)(path, headers={'X-Requested-With': 'XMLHttpRequest'})
        assert r.status_code in (401, 403), (path, r.status_code)


# ── CPU: rata-rata atas jendela waktu (bukan sampel sesaat) ──────────────────

from collections import namedtuple

LinuxTimes = namedtuple('scputimes', 'user nice system idle iowait irq softirq steal guest guest_nice')
WinTimes = namedtuple('scputimes', 'user system idle interrupt dpc')


def test_cpu_pct_between_linux_dan_windows():
    a = LinuxTimes(100, 0, 50, 800, 50, 0, 0, 0, 20, 0)
    b = LinuxTimes(160, 0, 70, 880, 50, 0, 0, 0, 50, 0)       # +60 user, +20 system, +80 idle; guest ikut user
    assert sh.cpu_pct_between(a, b) == 50.0                    # 80 sibuk dari 160 total; guest tidak dihitung dua kali
    assert sh.cpu_pct_between(a, a) is None                    # tanpa selisih
    w0, w1 = WinTimes(10, 10, 80, 0, 0), WinTimes(40, 20, 130, 0, 0)
    assert sh.cpu_pct_between(w0, w1) == 44.4                  # 40 sibuk dari 90 total
    iow0, iow1 = LinuxTimes(0, 0, 0, 0, 0, 0, 0, 0, 0, 0), LinuxTimes(0, 0, 0, 50, 50, 0, 0, 0, 0, 0)
    assert sh.cpu_pct_between(iow0, iow1) == 0.0               # iowait = menganggur, bukan sibuk


class FakePsutil:
    """cpu_times() yang bisa diatur: tiap panggilan mengembalikan nilai berikutnya; `calls` mencatat jumlahnya."""
    def __init__(self, seq):
        self.seq, self.calls = list(seq), 0

    def cpu_times(self):
        self.calls += 1
        return self.seq.pop(0)


def _reset_cpu():
    sh._cpu_state.update(ts=0.0, times=None, pct=None)


def test_cpu_rata_rata_jendela_dan_cache(monkeypatch):
    _reset_cpu()
    monkeypatch.setattr(sh.time, 'sleep', lambda s: None)
    t = lambda busy, idle: LinuxTimes(busy, 0, 0, idle, 0, 0, 0, 0, 0, 0)
    fake = FakePsutil([t(0, 0), t(25, 75),          # pembacaan pertama: dua cuplikan → 25%
                       t(25 + 10, 75 + 90)])        # 60 dtk kemudian: +10 sibuk dari 100 → 10%
    monkeypatch.setattr(sh, 'psutil', fake)
    first = sh.cpu_percent(3.0, now=1000.0)
    assert first == 25.0 and fake.calls == 2
    base = sh._cpu_state['ts']
    assert sh.cpu_percent(3.0, now=base + 5) == 25.0 and fake.calls == 2          # < 10 dtk: pakai nilai terakhir, tanpa pembacaan
    assert sh.cpu_percent(3.0, now=base + 60) == 10.0 and fake.calls == 3         # jendela 60 dtk
    _reset_cpu()


def test_cpu_data_basi_diambil_ulang_dan_psutil_tak_ada(monkeypatch):
    _reset_cpu()
    monkeypatch.setattr(sh.time, 'sleep', lambda s: None)
    t = lambda busy, idle: LinuxTimes(busy, 0, 0, idle, 0, 0, 0, 0, 0, 0)
    fake = FakePsutil([t(0, 0), t(50, 50), t(60, 140), t(60 + 5, 140 + 5)])
    monkeypatch.setattr(sh, 'psutil', fake)
    assert sh.cpu_percent(3.0, now=1000.0) == 50.0
    base = sh._cpu_state['ts']
    assert sh.cpu_percent(3.0, now=base + sh.CPU_STALE + 50) == 50.0                # basi → dua cuplikan baru (5/10)
    assert fake.calls == 4
    monkeypatch.setattr(sh, 'psutil', None)
    assert sh.cpu_percent(3.0) is None
    _reset_cpu()


def test_lonjakan_sesaat_tidak_membuat_peringatan_cpu(monkeypatch):
    """Sebelumnya sampel 0,25 dtk (40–92%) langsung memberi 'Peringatan'; kini yang dinilai rata-rata jendela."""
    cfg = dict(sh.DEFAULTS)
    assert sh.evaluate(_snap(cpu=16.3), cfg)['cpu']['level'] == 'ok'
    assert sh.evaluate(_snap(cpu=None), cfg)['cpu']['level'] is None
