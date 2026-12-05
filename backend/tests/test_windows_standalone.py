"""Tes untuk aplikasi Windows mandiri: penjadwal internal, penyesuaian Windows, launcher."""
import os
import subprocess
import sys
import textwrap

import job_scheduler as js
import windows_app as wa
import windows_compat as wc


class FakeProc:
    def __init__(self, done=False):
        self.done, self.killed = done, False

    def poll(self):
        return 0 if self.done else None

    def kill(self):
        self.killed = True


def test_build_command_biasa_dan_beku():
    cmd = js.build_command('auto_sync', frozen=False, executable='/usr/bin/python3', base_dir='/app')
    assert cmd == ['/usr/bin/python3', os.path.join('/app', 'auto_sync.py')]
    assert js.build_command('auto_sync', frozen=True, executable='C:/x/NMS.exe') == ['C:/x/NMS.exe', '--run-script', 'auto_sync']


def test_scheduler_jalan_sekali_lalu_tunggu_interval(monkeypatch):
    t = [0.0]
    procs = []
    monkeypatch.setattr(js, 'build_command', lambda n, **k: [n])
    s = js.Scheduler(jobs={'a': (300, 1000)}, popen=lambda c, **k: procs.append(FakeProc()) or procs[-1], clock=lambda: t[0])
    s.tick()
    assert len(procs) == 1
    procs[0].done = True
    t[0] = 100
    s.tick()
    assert len(procs) == 1            # belum jatuh tempo
    t[0] = 301
    s.tick()
    assert len(procs) == 2


def test_scheduler_tidak_tumpang_tindih_dan_hentikan_yang_macet(monkeypatch):
    t = [0.0]
    procs = []
    monkeypatch.setattr(js, 'build_command', lambda n, **k: [n])
    s = js.Scheduler(jobs={'a': (10, 100)}, popen=lambda c, **k: procs.append(FakeProc()) or procs[-1], clock=lambda: t[0])
    s.tick()
    t[0] = 50
    s.tick()
    assert len(procs) == 1            # masih jalan → tidak dimulai lagi
    t[0] = 101
    s.tick()
    assert procs[0].killed and len(procs) == 2


def test_scheduler_nonaktif_tanpa_env(monkeypatch):
    monkeypatch.delenv('NMS_INTERNAL_SCHEDULER', raising=False)
    called = []
    monkeypatch.setattr(js, 'Scheduler', lambda: called.append(1))
    js.run_job_scheduler()
    assert called == []


def test_map_tmp_path():
    assert wc.map_tmp_path('/tmp/auto_sync.lock', tmpdir='C:/T') == os.path.join('C:/T', 'auto_sync.lock')
    assert wc.map_tmp_path('/var/x') == '/var/x'
    assert wc.map_tmp_path(5) == 5


def test_compat_menyediakan_fcntl_dan_getuid():
    """Dijalankan di proses terpisah agar tidak mengubah open()/os global tes lain."""
    code = textwrap.dedent('''
        import os, sys, windows_compat as wc
        sys.modules.pop('fcntl', None)
        assert wc.install(force=True) is True
        import fcntl
        fcntl.flock(0, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert os.getuid() in (0, os.getuid())
        f = open('/tmp/nms_compat_test.lock', 'w'); f.close()
        print('ok')
    ''')
    r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert r.returncode == 0 and 'ok' in r.stdout, r.stderr


def test_ensure_env_file_membuat_rahasia_sekali(tmp_path):
    p = wa.ensure_env_file(tmp_path / 'data')
    first = p.read_text()
    assert 'SECRET_KEY=' in first and 'INTERNAL_API_KEY=' in first
    assert (tmp_path / 'data' / 'instance' / 'backups').is_dir()
    wa.ensure_env_file(tmp_path / 'data')
    assert p.read_text() == first     # tidak diganti saat dijalankan lagi


def test_run_script_menolak_nama_asing():
    assert wa.run_script('rm -rf') == 2
