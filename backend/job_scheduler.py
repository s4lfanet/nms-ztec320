"""Penjadwal pekerjaan latar di dalam aplikasi (pengganti cron).

Dipakai di Windows (aplikasi mandiri) dan Docker, yang tidak punya cron. Di VPS Linux cron tetap dipakai —
penjadwal ini hanya jalan bila env NMS_INTERNAL_SCHEDULER=1.

Tiap pekerjaan dijalankan sebagai PROSES TERPISAH (sama seperti cron): `python auto_sync.py`, atau bila
dibekukan PyInstaller: `<exe> --run-script auto_sync`. Satu pekerjaan tidak dijalankan lagi selama
proses sebelumnya masih berjalan, dan proses yang melewati batas waktu dihentikan.
"""
import logging
import os
import subprocess
import sys
import threading
import time

logger = logging.getLogger(__name__)

# nama skrip → (interval detik, batas waktu detik)
JOBS = {
    'auto_sync': (300, 1800),
    'traffic_poller': (300, 900),
    'auto_backup': (3600, 1800),
    'db_backup': (3600, 1800),
}


def build_command(script, frozen=None, executable=None, base_dir=None):
    """Perintah untuk menjalankan satu skrip pekerjaan."""
    frozen = getattr(sys, 'frozen', False) if frozen is None else frozen
    exe = executable or sys.executable
    if frozen:
        return [exe, '--run-script', script]
    base = base_dir or os.path.dirname(os.path.abspath(__file__))
    return [exe, os.path.join(base, f'{script}.py')]


class Scheduler:
    def __init__(self, jobs=None, popen=subprocess.Popen, clock=time.monotonic):
        self.jobs = dict(jobs or JOBS)
        self._popen = popen
        self._clock = clock
        self._next = {n: 0.0 for n in self.jobs}      # langsung jalan saat mulai
        self._running = {}                            # nama → (proc, mulai)
        self.stop = threading.Event()

    def tick(self):
        """Satu putaran: hentikan yang kelamaan, bersihkan yang selesai, mulai yang jatuh tempo."""
        now = self._clock()
        for name, (proc, started) in list(self._running.items()):
            if proc.poll() is not None:
                del self._running[name]
            elif now - started > self.jobs[name][1]:
                logger.warning('pekerjaan %s melewati batas waktu — dihentikan', name)
                try:
                    proc.kill()
                except Exception:
                    pass
                del self._running[name]
        for name, (interval, _timeout) in self.jobs.items():
            if name in self._running or now < self._next[name]:
                continue
            self._next[name] = now + interval
            try:
                proc = self._popen(build_command(name), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self._running[name] = (proc, now)
                logger.info('pekerjaan %s dimulai', name)
            except Exception as e:
                logger.error('gagal memulai %s: %s', name, e)

    def run(self, first_delay=20):
        if self.stop.wait(first_delay):
            return
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as e:
                logger.error('penjadwal: %s', e)
            self.stop.wait(15)


def run_job_scheduler(app=None):
    if os.environ.get('NMS_INTERNAL_SCHEDULER', '0') != '1':
        return
    logger.info('Penjadwal internal aktif (sync/trafik/backup)')
    Scheduler().run()
