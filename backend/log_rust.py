"""Server log router (syslog) berbasis Rust (`logd/`, biner `salfanet-logd`) sebagai proses anak NMS.

Bawaan MATI (SystemConfig `logd_enabled`) karena membuka port. Rust menerima & menyimpan ke SQLite
harian; Python hanya mengatur proses (di sini) dan membaca berkasnya (`routes_syslog.py`). Biner diunduh
dari rilis `logd-<hash tree logd/>` (SHA-256 diverifikasi), tanpa langkah manual di VPS.
"""
import collections
import ipaddress
import json
import os
import subprocess
import sys
import threading
import time

import release_binary as _rel
from extensions import logger

EXE = 'salfanet-logd.exe' if os.name == 'nt' else 'salfanet-logd'
RELEASE_ASSET = 'salfanet-logd-linux-x86_64'
FILE_PREFIX = 'salfanet-logd-'
TAG = 'logd'
RESTART_S = 30
HEARTBEAT_S = 60
RETRY_DOWNLOAD_S = 600

DEFAULTS = {'logd_enabled': 0, 'logd_port': 5514, 'logd_keep_days': 30, 'logd_max_mb': 5120, 'logd_allow': ''}
LIMITS = {'logd_enabled': (0, 1), 'logd_port': (1024, 65535), 'logd_keep_days': (1, 3650),
          'logd_max_mb': (100, 1024 * 1024)}


def data_dir():
    """Folder berkas log. `NMS_LOG_DIR` bila diisi; selain itu di samping data NMS."""
    if os.environ.get('NMS_LOG_DIR'):
        return os.environ['NMS_LOG_DIR']
    base = os.environ.get('NMS_DATA_DIR') or os.path.join(_rel.BACKEND, 'instance')
    return os.path.join(base, 'syslog')


def get_settings():
    from models import SystemConfig
    rows = {r.key: r.value for r in SystemConfig.query.filter(SystemConfig.key.in_(list(DEFAULTS))).all()}
    out = {}
    for k, d in DEFAULTS.items():
        v = rows.get(k)
        if k == 'logd_allow':
            out[k] = v or ''
            continue
        try:
            n = int(v) if v not in (None, '') else d
        except (TypeError, ValueError):
            n = d
        lo, hi = LIMITS[k]
        out[k] = max(lo, min(hi, n))
    return out


def _nets(text):
    """Daftar IP/CIDR yang diizinkan, dipisah koma/spasi. Kosong = hanya jaringan privat (bawaan logd)."""
    out = []
    for part in str(text).replace('\n', ',').replace(' ', ',').split(','):
        if part:
            try:
                out.append(str(ipaddress.ip_network(part, strict=False)))
            except ValueError:
                raise ValueError(f'Alamat/jaringan tidak valid: {part[:50]}') from None
    return ','.join(out)


def save_settings(data):
    """Validasi semua dulu, baru simpan. ValueError bila ada yang salah."""
    from models import db, SystemConfig
    new = {}
    for k in DEFAULTS:
        if k not in data:
            continue
        if k == 'logd_allow':
            new[k] = _nets(data[k])
            continue
        lo, hi = LIMITS[k]
        try:
            n = int(data[k])
        except (TypeError, ValueError):
            raise ValueError(f'{k} harus angka') from None
        if not lo <= n <= hi:
            raise ValueError(f'{k} harus antara {lo} dan {hi}')
        new[k] = str(n)
    for k, v in new.items():
        row = SystemConfig.query.filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.session.add(SystemConfig(key=k, value=v))
    db.session.commit()
    return sorted(new)


def resolve_binary(bin_dir, tree):
    """(path, sumber) atau (None, alasan). Tidak mengunduh."""
    env_bin = os.environ.get('LOGD_BINARY', '').strip()
    if env_bin:
        return (env_bin, 'env') if _rel._executable(env_bin) else (None, f'LOGD_BINARY tidak ditemukan: {env_bin}')
    dirs = [os.path.join(getattr(sys, '_MEIPASS', ''), 'bin')] if getattr(sys, '_MEIPASS', None) else []
    dirs += [os.path.join(_rel.REPO_ROOT, 'bin'), os.path.join(_rel.BACKEND, 'bin')]
    for d in dirs:
        if _rel._executable(os.path.join(d, EXE)):
            return os.path.join(d, EXE), 'bundled'
    dev = os.path.join(_rel.REPO_ROOT, 'logd', 'target', 'release', EXE)
    if _rel._executable(dev):
        return dev, 'local-build'
    if tree:
        p = os.path.join(bin_dir, f'{FILE_PREFIX}{tree}')
        if _rel._executable(p):
            return p, 'release'
    prev = sorted((os.path.join(bin_dir, f) for f in _rel._listdir(bin_dir)
                   if f.startswith(FILE_PREFIX) and not f.endswith('.part')), key=os.path.getmtime, reverse=True)
    prev = [p for p in prev if _rel._executable(p)]
    return (prev[0], 'previous') if prev else (None, 'biner belum tersedia')


def _bin_dir():
    inst = os.path.join(_rel.BACKEND, 'instance')
    return os.path.join(inst, 'bin') if os.path.isdir(inst) else os.path.join(_rel.BACKEND, 'bin')


class Manager:
    """Satu-satunya pemilik proses logd; dipanggil dari thread `log-server`."""

    def __init__(self, bin_dir=None, log_dir=None, tree_fn=lambda: _rel.git_tree('logd'), popen=subprocess.Popen):
        self.bin_dir, self.log_dir, self.tree_fn, self.popen = bin_dir, log_dir, tree_fn, popen
        self.proc = self.sig = self.binary = None
        self.reader = None
        self.queue = collections.deque(maxlen=100)
        self.state, self.message = 'off', ''
        self.stats = {}
        self.last_seen = self.retry_at = 0.0
        self._dl_thread, self._dl_retry, self._dl_error = None, 0.0, ''
        self._tree_val, self._tree_at = None, 0.0

    def status(self):
        return {'state': self.state, 'message': self.message, **self.stats}

    def _ensure_binary(self, now):
        bin_dir = self.bin_dir or _bin_dir()
        if now - self._tree_at > 300:
            self._tree_val, self._tree_at = self.tree_fn(), now
        tree = self._tree_val
        path, src = resolve_binary(bin_dir, tree)
        if path and src != 'previous':
            self.binary = path
            return
        downloading = self._dl_thread and self._dl_thread.is_alive()
        if tree and not downloading and now >= self._dl_retry:
            self._dl_retry = now + RETRY_DOWNLOAD_S
            self._dl_thread = threading.Thread(target=self._download, args=(bin_dir, tree), daemon=True,
                                               name='logd-download')
            self._dl_thread.start()
            downloading = True
        self.binary = path          # versi lama tetap dipakai selama yang baru diunduh
        if not path:
            self.state = 'downloading' if downloading else 'unavailable'
            self.message = 'mengunduh biner logd' if downloading else (self._dl_error or src)

    def _download(self, bin_dir, tree):
        try:
            _rel.download(bin_dir, tree, asset=RELEASE_ASSET, tag=TAG, file_prefix=FILE_PREFIX)
            self._dl_error = ''
        except Exception as e:  # unduhan tak boleh menjatuhkan thread
            self._dl_error = str(e)[:200]
            logger.warning('logd: unduhan gagal: %s', e)

    def _read(self, proc):
        try:
            for line in proc.stdout:
                try:
                    self.queue.append(json.loads(line))
                except ValueError:
                    continue
        except (OSError, ValueError):
            pass

    def _start(self, cfg, now):
        env = {k: v for k, v in os.environ.items() if k in ('PATH', 'SYSTEMROOT', 'TMPDIR', 'TEMP')}
        env.update(LOGD_DIR=self.log_dir or data_dir(), LOGD_PORT=str(cfg['logd_port']),
                   LOGD_KEEP_DAYS=str(cfg['logd_keep_days']), LOGD_MAX_MB=str(cfg['logd_max_mb']),
                   LOGD_ALLOW=cfg['logd_allow'])
        self.queue.clear()
        self.stats = {}
        self.proc = self.popen([self.binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=env, text=True, bufsize=1)
        self.sig = self._sig(cfg)
        self.last_seen = now
        self.state, self.message = 'starting', ''
        self.reader = threading.Thread(target=self._read, args=(self.proc,), daemon=True, name='logd-reader')
        self.reader.start()

    def _sig(self, cfg):
        return (self.binary,) + tuple(cfg[k] for k in ('logd_port', 'logd_keep_days', 'logd_max_mb', 'logd_allow'))

    def stop(self):
        p, self.proc = self.proc, None
        if not p:
            return
        try:
            p.stdin.close()             # logd keluar sendiri saat stdin tertutup
        except OSError:
            pass
        try:
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
                p.wait(timeout=3)
            except Exception:
                pass

    def _drain(self, now):
        while self.queue:
            m = self.queue.popleft()
            t = m.get('type')
            self.last_seen = now
            if t == 'hello':
                self.state, self.message = 'running', ''
            elif t == 'stats':
                self.stats = {k: m.get(k) for k in ('received', 'stored', 'dropped', 'rejected', 'full')}
                if not m.get('full'):
                    self.state, self.message = 'running', ''
                else:
                    self.state, self.message = 'full', 'batas ukuran penuh oleh log hari ini; log baru dibuang'
            elif t in ('warn', 'error'):
                self.message = str(m.get('msg', ''))[:200]

    def tick(self, cfg, now=None):
        now = now or time.time()
        if not cfg['logd_enabled']:
            self.stop()
            self.state, self.message, self.stats, self.retry_at = 'off', '', {}, 0.0
            return
        if not _rel.platform_supported() and not os.environ.get('LOGD_BINARY'):
            self.state, self.message = 'unsupported', 'biner hanya tersedia untuk Linux x86_64'
            return
        self._ensure_binary(now)
        if not self.binary:
            return
        if self.proc and self.sig != self._sig(cfg):
            self.stop()
            self.retry_at = 0.0
        if not self.proc:
            if now < self.retry_at:
                return
            try:
                self._start(cfg, now)
            except OSError as e:
                self.state, self.message = 'error', f'tidak bisa menjalankan logd: {e}'[:200]
                self.retry_at = now + RESTART_S
            return
        self._drain(now)
        dead = self.proc.poll() is not None
        if dead or now - self.last_seen > HEARTBEAT_S:
            code = self.proc.returncode
            if dead and self.reader:
                self.reader.join(timeout=2)     # pesan penyebab (mis. port terpakai) mungkin belum terbaca
                self._drain(now)
            reason = self.message or (f'logd berhenti (kode {code})' if dead else 'logd tidak merespons')
            self.stop()
            self.state, self.message = 'error', reason
            self.retry_at = now + RESTART_S
            logger.error('logd gagal: %s', reason)


MANAGER = Manager()


def run_log_server(app):
    """Thread latar (run_server.py). Idle sampai diaktifkan di halaman Log Router."""
    from models import db
    logger.info('log server thread started')
    while True:
        try:
            with app.app_context():
                cfg = get_settings()
                db.session.remove()
            MANAGER.tick(cfg)
        except Exception:
            logger.exception('log server loop')
        time.sleep(3)
