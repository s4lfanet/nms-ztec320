#!/usr/bin/env python3
"""Benchmark Native ACS (Phase 14) — angka nyata, bukan perkiraan.

Menjalankan binari `salfanet-acs` (release) terhadap database KOSONG (DDL `acs/schema/*.sql`) lalu
simulator CPE (`tools/cpe-simulator/simulate-cpe.js --once`) untuk tiap jumlah CPE:

  cold   — semua CPE baru (0 BOOTSTRAP + 1 BOOT = 2 sesi/CPE, INSERT perangkat + parameter)
  warm   — CPE yang sama mengulang (UPDATE, parameter tak berubah tidak ditulis ulang)
  tasks  — 1 tugas GetParameterValues per CPE diantrekan lewat API internal, lalu satu putaran
           Inform; diukur laju antre, laju sesi, dan semua tugas harus `completed`

Hasil: JSON (untuk dokumen) + ringkasan di stdout. Contoh:

  python3 tools/acs-benchmark/run_benchmark.py --db sqlite --counts 16,100,1000 --out /tmp/b.json
  python3 tools/acs-benchmark/run_benchmark.py --db postgres --pg-url postgresql://postgres@127.0.0.1/acsbench

JANGAN arahkan ke database produksi: skrip MENGHAPUS tabel ACS di database tujuan.
"""
import argparse
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
BIN = os.path.join(ROOT, 'acs', 'target', 'release', 'salfanet-acs')
SIM = os.path.join(ROOT, 'tools', 'cpe-simulator', 'simulate-cpe.js')
ACS_TABLES = ['acs_task_attempts', 'acs_tasks', 'acs_device_state', 'acs_parameters', 'acs_device_events', 'acs_devices']
# Tabel NMS yang dirujuk FK oleh tabel ACS milik NMS tidak diperlukan layanan; hanya DDL ACS.


def ddl(kind):
    return open(os.path.join(ROOT, 'acs', 'schema', f'{kind}.sql')).read()


def prepare_sqlite(path):
    for suf in ('', '-wal', '-shm'):
        if os.path.exists(path + suf):
            os.unlink(path + suf)
    con = sqlite3.connect(path)
    con.execute('PRAGMA journal_mode=WAL')  # sama dengan NMS (app.py mengaktifkan WAL)
    con.executescript(ddl('sqlite'))
    con.commit()
    con.close()
    return f'sqlite:///{path}'


def prepare_postgres(url):
    import psycopg2  # noqa: WPS433 (hanya untuk mode postgres)
    con = psycopg2.connect(url)
    con.autocommit = True
    cur = con.cursor()
    for t in ACS_TABLES:
        cur.execute(f'DROP TABLE IF EXISTS {t} CASCADE')
    cur.execute(ddl('postgres'))
    con.close()
    return url


def count_rows(db_kind, url, sql):
    if db_kind == 'sqlite':
        con = sqlite3.connect(url.replace('sqlite:///', ''))
        try:
            return con.execute(sql).fetchone()[0]
        finally:
            con.close()
    import psycopg2
    con = psycopg2.connect(url)
    try:
        cur = con.cursor()
        cur.execute(sql)
        return cur.fetchone()[0]
    finally:
        con.close()


def db_size(db_kind, url):
    if db_kind == 'sqlite':
        p = url.replace('sqlite:///', '')
        return sum(os.path.getsize(p + s) for s in ('', '-wal') if os.path.exists(p + s))
    import psycopg2
    con = psycopg2.connect(url)
    try:
        cur = con.cursor()
        cur.execute('SELECT pg_database_size(current_database())')
        return cur.fetchone()[0]
    finally:
        con.close()


def proc_stats(pid):
    """(rss_peak_kb, cpu_seconds) dari /proc."""
    hwm = 0
    with open(f'/proc/{pid}/status') as f:
        for line in f:
            if line.startswith('VmHWM:'):
                hwm = int(line.split()[1])
    with open(f'/proc/{pid}/stat') as f:
        parts = f.read().rsplit(')', 1)[1].split()
    tck = os.sysconf('SC_CLK_TCK')
    return hwm, (int(parts[11]) + int(parts[12])) / tck


SIM_RE = re.compile(r'informs=(\d+) sessions=(\d+) rpcs=(\d+) errors=(\d+) p50=([\d.-]+)ms p95=([\d.-]+)ms '
                    r'p99=([\d.-]+)ms wall=([\d.]+)s rate=([\d.]+)/s')


def run_sim(acs_url, count, conc, seed, user, pw):
    t = subprocess.run(['node', SIM, '--acs', acs_url, '--count', str(count), '--once', '--concurrency', str(conc),
                        '--seed', str(seed), '--user', user, '--pass', pw, '--timeout', '60000'],
                       capture_output=True, text=True, timeout=3600)
    m = SIM_RE.search(t.stdout)
    if not m:
        raise RuntimeError(f'output simulator tak dikenal: {t.stdout[-300:]} {t.stderr[-300:]}')
    k = ['informs', 'sessions', 'rpcs', 'errors', 'p50_ms', 'p95_ms', 'p99_ms', 'wall_s', 'sessions_per_s']
    out = {}
    for key, v in zip(k, m.groups()):
        out[key] = None if v == '-' else (float(v) if '.' in v or key.endswith(('_ms', '_s')) else int(v))
    return out


class Acs:
    def __init__(self, db_url, port_base, log_path):
        self.token = secrets.token_hex(16)
        self.user, self.pw = 'bench', secrets.token_hex(8)
        self.api = f'http://127.0.0.1:{port_base + 1}'
        self.cwmp = f'http://127.0.0.1:{port_base}/'
        env = dict(os.environ, ACS_DATABASE_URL=db_url, ACS_INTERNAL_TOKEN=self.token,
                   ACS_INTERNAL_BIND=f'127.0.0.1:{port_base + 1}', ACS_CWMP_BIND=f'127.0.0.1:{port_base}',
                   ACS_CWMP_USERNAME=self.user, ACS_CWMP_PASSWORD=self.pw,
                   # Semua CPE simulator dari satu IP → batas per IP dimatikan untuk benchmark.
                   ACS_CWMP_INFORMS_PER_MIN='0', ACS_CWMP_MAX_SESSIONS='20000', ACS_MAX_CONCURRENT='4096',
                   ACS_DB_MAX_CONNECTIONS=os.environ.get('ACS_DB_MAX_CONNECTIONS', '5'), ACS_LOG='warn')
        env.pop('DATABASE_URL', None)
        self.log = open(log_path, 'w')
        self.p = subprocess.Popen([BIN], env=env, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                if urllib.request.urlopen(self.api + '/readyz', timeout=1).status == 200:
                    return
            except Exception:  # noqa: BLE001
                time.sleep(0.1)
        raise RuntimeError('layanan ACS tidak siap')

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.api + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'})
        return json.loads(urllib.request.urlopen(req, timeout=30).read())

    def stop(self):
        self.p.terminate()
        self.p.wait(30)
        self.log.close()


def bench_count(args, count, port_base):
    tmp = tempfile.mkdtemp(prefix='acsbench-')
    try:
        url = prepare_sqlite(os.path.join(tmp, 'nms.db')) if args.db == 'sqlite' else prepare_postgres(args.pg_url)
        acs = Acs(url, port_base, os.path.join(tmp, 'acs.log'))
        conc = min(args.concurrency, count)
        res = {'count': count, 'concurrency': conc}
        try:
            for phase in ('cold', 'warm'):
                _, cpu0 = proc_stats(acs.p.pid)
                r = run_sim(acs.cwmp, count, conc, args.seed, acs.user, acs.pw)
                rss, cpu1 = proc_stats(acs.p.pid)
                r['acs_cpu_s'] = round(cpu1 - cpu0, 2)
                r['acs_rss_peak_mb'] = round(rss / 1024, 1)
                res[phase] = r
            keys = [row[0] for row in iter_keys(args.db, url)]
            names_by_dm = {'tr098': ['InternetGatewayDevice.DeviceInfo.'], 'tr181': ['Device.DeviceInfo.']}
            dms = dict(iter_dm(args.db, url))
            t0 = time.perf_counter()
            with ThreadPoolExecutor(8) as ex:
                ids = list(ex.map(lambda k: acs.call('POST', '/api/v1/tasks', {
                    'device_key': k, 'request': {'rpc': 'GetParameterValues', 'names': names_by_dm.get(dms.get(k), ['Device.DeviceInfo.'])},
                    'created_by': 'bench'})['id'], keys))
            enq = time.perf_counter() - t0
            _, cpu0 = proc_stats(acs.p.pid)
            r = run_sim(acs.cwmp, count, conc, args.seed, acs.user, acs.pw)
            rss, cpu1 = proc_stats(acs.p.pid)
            r['acs_cpu_s'] = round(cpu1 - cpu0, 2)
            r['acs_rss_peak_mb'] = round(rss / 1024, 1)
            r['tasks_enqueued'] = len(ids)
            r['enqueue_per_s'] = round(len(ids) / enq, 1)
            r['tasks_completed'] = count_rows(args.db, url, "SELECT COUNT(*) FROM acs_tasks WHERE status = 'completed'")
            res['tasks'] = r
            res['devices'] = count_rows(args.db, url, 'SELECT COUNT(*) FROM acs_devices')
            res['parameters'] = count_rows(args.db, url, 'SELECT COUNT(*) FROM acs_parameters')
            res['db_bytes'] = db_size(args.db, url)
            if args.db == 'sqlite':
                p = url.replace('sqlite:///', '')
                res['sqlite_main_bytes'] = os.path.getsize(p)
                res['sqlite_wal_bytes'] = os.path.getsize(p + '-wal') if os.path.exists(p + '-wal') else 0
            res['acs_log_errors'] = open(os.path.join(tmp, 'acs.log')).read().count(' ERROR')
        finally:
            acs.stop()
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def iter_keys(kind, url):
    return _rows(kind, url, 'SELECT device_key FROM acs_devices ORDER BY id')


def iter_dm(kind, url):
    return _rows(kind, url, 'SELECT device_key, data_model FROM acs_devices')


def _rows(kind, url, sql):
    if kind == 'sqlite':
        con = sqlite3.connect(url.replace('sqlite:///', ''))
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()
    import psycopg2
    con = psycopg2.connect(url)
    try:
        cur = con.cursor()
        cur.execute(sql)
        return cur.fetchall()
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', choices=['sqlite', 'postgres'], default='sqlite')
    ap.add_argument('--pg-url')
    ap.add_argument('--counts', default='16,100,1000')
    ap.add_argument('--concurrency', type=int, default=100)
    ap.add_argument('--seed', type=int, default=11)
    ap.add_argument('--out')
    a = ap.parse_args()
    if a.db == 'postgres' and not a.pg_url:
        ap.error('--pg-url wajib untuk postgres')
    if not os.path.exists(BIN):
        sys.exit(f'binari belum ada: {BIN} (cd acs && cargo build --release)')
    results = []
    for i, n in enumerate(int(x) for x in a.counts.split(',')):
        r = bench_count(a, n, 28000 + i * 10)
        results.append(r)
        c, w, t = r['cold'], r['warm'], r['tasks']
        print(f"[{a.db}] n={n:>6} cold {c['sessions_per_s']:>7}/s p95 {c['p95_ms']}ms err {c['errors']} | "
              f"warm {w['sessions_per_s']:>7}/s p95 {w['p95_ms']}ms | tasks {t['tasks_completed']}/{t['tasks_enqueued']} "
              f"{t['sessions_per_s']}/s enq {t['enqueue_per_s']}/s | rss {t['acs_rss_peak_mb']}MB db {r['db_bytes'] // 1024}KB",
              flush=True)
    meta = {'db': a.db, 'cpus': os.cpu_count(), 'concurrency': a.concurrency,
            'kernel': os.uname().release, 'when': time.strftime('%Y-%m-%d %H:%M:%S')}
    if a.out:
        json.dump({'meta': meta, 'results': results}, open(a.out, 'w'), indent=2)


if __name__ == '__main__':
    main()
