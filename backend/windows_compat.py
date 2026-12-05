"""Penyesuaian agar skrip cron (auto_sync.py dll.) bisa jalan di Windows.

Skrip itu dibuat untuk Linux: `import fcntl`, file kunci di /tmp, `os.getuid()`. Di Windows tak ada
semuanya. `install()` memasang pengganti SEBELUM skrip dijalankan; di Linux/macOS tidak melakukan apa-apa.
Kunci file dibuat no-op karena penjadwal internal (job_scheduler) sudah mencegah dua proses yang sama
berjalan bersamaan.
"""
import builtins
import os
import sys
import tempfile
import types

_installed = False


def map_tmp_path(path, tmpdir=None):
    """'/tmp/x.lock' → '<folder sementara>/x.lock'; path lain dikembalikan apa adanya."""
    if isinstance(path, str) and (path.startswith('/tmp/') or path == '/tmp'):
        return os.path.join(tmpdir or tempfile.gettempdir(), path[5:])
    return path


def _fake_fcntl():
    m = types.ModuleType('fcntl')
    m.LOCK_SH, m.LOCK_EX, m.LOCK_NB, m.LOCK_UN = 1, 2, 4, 8
    m.flock = lambda fd, op: None
    m.lockf = lambda fd, op, *a, **k: None
    return m


def install(force=False):
    """Pasang pengganti fcntl/getuid/path /tmp. Aman dipanggil berulang."""
    global _installed
    if _installed or not (force or os.name == 'nt'):
        return False
    _installed = True
    sys.modules.setdefault('fcntl', _fake_fcntl())
    if not hasattr(os, 'getuid'):
        os.getuid = lambda: 0
    # hitung SEKARANG: gettempdir() sendiri memanggil open()/os.open() — setelah dipatch akan buntu (kunci tempfile)
    tmp = tempfile.gettempdir()
    _orig_open = builtins.open

    def _open(file, *a, **k):
        return _orig_open(map_tmp_path(file, tmp), *a, **k)

    builtins.open = _open
    _orig_os_open = os.open
    os.open = lambda path, *a, **k: _orig_os_open(map_tmp_path(path), *a, **k)
    return True
