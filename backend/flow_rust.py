"""Mesin kolektor NetFlow berbasis Rust (`flowparse/`, biner `salfanet-flowd`) sebagai proses anak NMS.

Opsional dan bawaan MATI (SystemConfig `flow_rust_enabled`). Pembagian kerja:
- Rust: terima UDP, urai v5/v9/IPFIX, klasifikasi lokal/remote, agregasi per IP remote → batch JSON
  per baris di stdout tiap ~10 dtk.
- Python (tetap): pengenalan layanan (`flow_names`), penulisan DB, prune, UI. Batch digabung lewat
  `Aggregator.merge_batch`.
Bila biner tak tersedia, gagal berulang, atau tak ada detak jantung, NMS otomatis kembali ke jalur Python
(`should_run` → False → `flow_collector` membuka soket UDP sendiri). Tanpa langkah manual di VPS: biner
diunduh dari rilis `flowd-<hash tree flowparse/>` (SHA-256 diverifikasi) seperti Native ACS.
"""
import collections
import json
import os
import re
import subprocess
import sys
import threading
import time

import acs_supervisor as _acs
from extensions import logger

EXE = 'salfanet-flowd.exe' if os.name == 'nt' else 'salfanet-flowd'
RELEASE_ASSET = 'salfanet-flowd-linux-x86_64'
FILE_PREFIX = 'salfanet-flowd-'
TAG = 'flowd'
FLUSH_S = 10
HEARTBEAT_GRACE_S = 3 * FLUSH_S + 10      # tanpa batch selama ini → dianggap macet
MAX_FAILS = 3                              # gagal berulang dalam FAIL_WINDOW_S → kembali ke Python
FAIL_WINDOW_S = 600
COOLDOWN_S = 1800
RETRY_DOWNLOAD_S = 600
MAX_QUEUE = 200


def flowparse_tree(root=_acs.REPO_ROOT):
    """Hash tree git folder `flowparse/` (12 karakter) — kunci rilis biner; None tanpa git."""
    try:
        r = subprocess.run(['git', 'rev-parse', 'HEAD:flowparse'], cwd=root, capture_output=True, text=True, timeout=10,
                           check=False)
        h = r.stdout.strip()
        return h[:12] if r.returncode == 0 and re.fullmatch(r'[0-9a-f]{40,64}', h) else None
    except (OSError, subprocess.SubprocessError):
        return None


def resolve_binary(bin_dir, tree):
    """(path, sumber) atau (None, alasan). Tidak mengunduh."""
    env_bin = os.environ.get('FLOWD_BINARY', '').strip()
    if env_bin:
        return (env_bin, 'env') if _acs._executable(env_bin) else (None, f'FLOWD_BINARY tidak ditemukan: {env_bin}')
    dirs = [os.path.join(getattr(sys, '_MEIPASS', ''), 'bin')] if getattr(sys, '_MEIPASS', None) else []
    dirs += [os.path.join(_acs.REPO_ROOT, 'bin'), os.path.join(_acs.BACKEND, 'bin')]
    for d in dirs:
        if _acs._executable(os.path.join(d, EXE)):
            return os.path.join(d, EXE), 'bundled'
    dev = os.path.join(_acs.REPO_ROOT, 'flowparse', 'target', 'release', EXE)
    if _acs._executable(dev):
        return dev, 'local-build'
    if tree:
        p = os.path.join(bin_dir, f'{FILE_PREFIX}{tree}')
        if _acs._executable(p):
            return p, 'release'
    prev = sorted((os.path.join(bin_dir, f) for f in _acs._listdir(bin_dir)
                   if f.startswith(FILE_PREFIX) and not f.endswith('.part')), key=os.path.getmtime, reverse=True)
    prev = [p for p in prev if _acs._executable(p)]
    return (prev[0], 'previous') if prev else (None, 'biner belum tersedia')


def _bin_dir():
    return os.path.join(_acs.BACKEND, 'instance', 'bin') if os.path.isdir(os.path.join(_acs.BACKEND, 'instance')) \
        else os.path.join(_acs.BACKEND, 'bin')


def nets_csv(text):
    import flow_collector
    return ','.join(str(n) for n in flow_collector.parse_nets(text))


class Manager:
    """Satu-satunya pemilik proses flowd. Dipanggil dari thread `flow-collector` (tanpa kunci khusus)."""

    def __init__(self, bin_dir=None, tree_fn=flowparse_tree, popen=subprocess.Popen, downloader=None):
        self.bin_dir = bin_dir
        self.tree_fn = tree_fn
        self.popen = popen
        self.downloader = downloader or (lambda d, t: _acs.download(d, t, asset=RELEASE_ASSET, tag=TAG, file_prefix=FILE_PREFIX))
        self.proc = None
        self.sig = None
        self.queue = collections.deque(maxlen=MAX_QUEUE)
        self.fails = []
        self.disabled_until = 0.0
        self.binary = None
        self.state = 'off'
        self.message = ''
        self.last_batch = 0.0
        self.started = 0.0
        self._dl_thread = None
        self._dl_retry = 0.0
        self._dl_error = ''
        self._tree_val, self._tree_at = None, 0.0

    # ---- status untuk UI
    def status(self):
        return {'state': self.state, 'message': self.message, 'pid': self.proc.pid if self.proc else None,
                'last_batch_age': int(time.time() - self.last_batch) if self.last_batch else None}

    # ---- keputusan: apakah Rust memegang port UDP sekarang?
    def should_run(self, cfg, now=None):
        now = now or time.time()
        if not (cfg.get('flow_enabled') and cfg.get('flow_rust_enabled')):
            self.state, self.message = 'off', ''
            return False
        if now < self.disabled_until:
            self.state = 'fallback'
            self.message = self.message or 'flowd gagal berulang; memakai jalur Python sementara'
            return False
        if not _acs.platform_supported() and not os.environ.get('FLOWD_BINARY'):
            self.state, self.message = 'unsupported', 'platform tanpa biner rilis; memakai jalur Python'
            return False
        self._ensure_binary(now)
        return bool(self.binary)

    def _tree(self, now):
        if now - self._tree_at > 300:            # `git rev-parse` jangan dijalankan tiap detik
            self._tree_val, self._tree_at = self.tree_fn(), now
        return self._tree_val

    def _ensure_binary(self, now):
        if self.binary and _acs._executable(self.binary):
            return
        bin_dir = self.bin_dir or _bin_dir()
        tree = self._tree(now)
        path, src = resolve_binary(bin_dir, tree)
        if path:
            self.binary = path
            return
        self.binary = None
        if self._dl_thread and self._dl_thread.is_alive():
            self.state, self.message = 'downloading', 'mengunduh biner flowd'
            return
        if tree and now >= self._dl_retry:
            self._dl_retry = now + RETRY_DOWNLOAD_S
            self.state, self.message = 'downloading', 'mengunduh biner flowd'
            self._dl_thread = threading.Thread(target=self._download, args=(bin_dir, tree), daemon=True, name='flowd-download')
            self._dl_thread.start()
        else:
            self.state = 'unavailable'
            self.message = self._dl_error or src

    def _download(self, bin_dir, tree):
        try:
            self.downloader(bin_dir, tree)
            self._dl_error = ''
            self._dl_retry = 0.0
        except Exception as e:       # unduhan tak boleh menjatuhkan kolektor
            self._dl_error = str(e)[:200]
            logger.warning('flowd: unduhan gagal: %s', e)

    # ---- proses
    def _env(self, cfg):
        env = {k: v for k, v in os.environ.items() if k in ('PATH', 'SYSTEMROOT', 'TMPDIR', 'TEMP')}
        env.update(FLOWD_PORT=str(cfg['flow_port']), FLOWD_NETS=nets_csv(cfg['flow_local_nets']),
                   FLOWD_FLUSH_SECS=str(FLUSH_S))
        return env

    def _start(self, cfg, now):
        self.queue.clear()
        self.proc = self.popen([self.binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               env=self._env(cfg), text=True, bufsize=1)
        self.sig = (cfg['flow_port'], nets_csv(cfg['flow_local_nets']), self.binary)
        self.started = self.last_batch = now
        self.state, self.message = 'starting', ''
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True, name='flowd-reader').start()
        logger.info('flowd started pid=%s udp/%s', self.proc.pid, cfg['flow_port'])

    def _reader(self, proc):
        try:
            for line in proc.stdout:
                try:
                    self.queue.append(json.loads(line))
                except ValueError:
                    continue
        except (OSError, ValueError):
            pass

    def stop(self):
        p, self.proc = self.proc, None
        if not p:
            return
        try:
            p.stdin.close()                   # flowd keluar sendiri saat stdin tertutup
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
        self.queue.clear()

    def _fail(self, reason, now):
        logger.error('flowd gagal: %s', reason)
        self.stop()
        self.fails = [t for t in self.fails if now - t < FAIL_WINDOW_S] + [now]
        self.message = reason[:200]
        if len(self.fails) >= MAX_FAILS:
            self.disabled_until = now + COOLDOWN_S
            self.fails = []
            self.state = 'fallback'
            logger.error('flowd gagal %dx → kembali ke jalur Python selama %d menit', MAX_FAILS, COOLDOWN_S // 60)
        else:
            self.state = 'error'

    def poll(self, cfg, agg, note_exporter, now=None):
        """Dipanggil tiap putaran thread flow-collector. Menjalankan/menghentikan flowd dan menggabungkan batch."""
        now = now or time.time()
        if not (cfg and cfg.get('flow_enabled') and cfg.get('flow_rust_enabled')) or not self.binary or now < self.disabled_until:
            self.stop()
            return
        want_sig = (cfg['flow_port'], nets_csv(cfg['flow_local_nets']), self.binary)
        if self.proc and self.sig != want_sig:
            self.stop()                       # port/jaringan lokal/biner berubah → mulai ulang
        if not self.proc:
            try:
                self._start(cfg, now)
            except OSError as e:
                self._fail(f'tidak bisa menjalankan flowd: {e}', now)
            return
        while self.queue:
            m = self.queue.popleft()
            t = m.get('type')
            if t == 'hello':
                self.state, self.message = 'running', ''
            elif t == 'batch':
                self.last_batch = now
                self.state, self.message = 'running', ''
                agg.merge_batch(m)
                for ip, (ver, packets, flows) in (m.get('exp') or {}).items():
                    note_exporter(ip, ver, packets, flows)
            elif t == 'error':
                return self._fail(m.get('msg') or 'flowd melaporkan error', now)
        if self.proc.poll() is not None:
            return self._fail(f'flowd berhenti (kode {self.proc.returncode})', now)
        if now - self.last_batch > HEARTBEAT_GRACE_S:
            return self._fail('flowd tidak mengirim detak jantung', now)


MANAGER = Manager()
