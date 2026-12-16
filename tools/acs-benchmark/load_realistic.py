"""Uji beban Native ACS dengan modem berparameter banyak (realistis), lintas platform (psutil).

  python tools/acs-benchmark/load_realistic.py <jumlah_cpe> <parameter_tambahan> [--keep-log FILE]
  contoh: python tools/acs-benchmark/load_realistic.py 1000 2700

Fase: cold, warm, lalu satu tugas GetParameterValues pohon penuh per CPE (seperti pengambilan
otomatis NMS). Hasil JSON ke stdout: CPU ACS, RSS puncak, ukuran DB, tugas selesai/gagal.
Butuh: cargo build --release (di acs/), node + npm ci (tools/cpe-simulator), pip install psutil.
Database sementara (SQLite) — JANGAN diarahkan ke produksi. Angka dipengaruhi simulator yang
berjalan di mesin yang sama.
"""
import sys, os, re, time, json, subprocess, tempfile, shutil, sqlite3
from concurrent.futures import ThreadPoolExecutor
import psutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_benchmark as rb
rb.BIN = os.path.join(rb.ROOT, 'acs', 'target', 'release', 'salfanet-acs' + ('.exe' if os.name == 'nt' else ''))
rb.ddl = lambda kind: open(os.path.join(rb.ROOT, 'acs', 'schema', f'{kind}.sql'), encoding='utf-8').read()

_orig = subprocess.Popen
def _pp(*a, **k):
    if 'env' in k and k['env'] and 'ACS_DATABASE_URL' in k['env']:
        k['env'] = {**k['env'], 'ACS_LOG': 'info'}
    return _orig(*a, **k)
subprocess.Popen = _pp
N = int(sys.argv[1]); EXTRA = int(sys.argv[2]); CONC = 100

def sim(acs, extra, count=N):
    t = subprocess.run(['node', rb.SIM, '--acs', acs.cwmp, '--count', str(count), '--once', '--concurrency', str(CONC),
        '--seed', '11', '--user', acs.user, '--pass', acs.pw, '--timeout', '120000', '--extra-params', str(extra)],
        capture_output=True, text=True, timeout=3000, encoding='utf-8', errors='replace')
    m = rb.SIM_RE.search(t.stdout)
    if not m: raise RuntimeError(t.stdout[-300:] + t.stderr[-300:])
    k = ['informs','sessions','rpcs','errors','p50','p95','p99','wall','rate']
    return dict(zip(k, [float(x) if x != '-' else None for x in m.groups()]))

def sample(acs, fn):
    """Jalankan fn() sambil mencuplik CPU% & RSS proses ACS tiap 0,25 dtk."""
    p = psutil.Process(acs.p.pid); c0 = p.cpu_times(); peak = 0; cpu_samples = []
    stop = False
    import threading
    def mon():
        nonlocal peak
        last = p.cpu_times(); lt = time.time()
        while not stop:
            time.sleep(0.5)
            try:
                ct = p.cpu_times(); now = time.time()
                cpu_samples.append(((ct.user+ct.system)-(last.user+last.system))/(now-lt)*100)
                last, lt = ct, now
                peak = max(peak, p.memory_info().rss)
            except psutil.Error: break
    th = threading.Thread(target=mon); th.start()
    t0 = time.time(); r = fn(); wall = time.time()-t0
    stop = True; th.join()
    c1 = p.cpu_times()
    return r, {'wall_s': round(wall,1), 'acs_cpu_s': round((c1.user+c1.system)-(c0.user+c0.system),2),
               'cpu_avg_pct_of_1core': round(((c1.user+c1.system)-(c0.user+c0.system))/wall*100,0),
               'cpu_peak_pct_of_1core': round(max(cpu_samples or [0]),0), 'rss_peak_mb': round(peak/1048576,1)}

tmp = tempfile.mkdtemp(prefix='acsload-')
try:
    os.chdir(tmp)  # URL relatif: sqlx di Windows gagal membuka 'sqlite:///C:/...'
    rb.prepare_sqlite('nms.db'); url = 'sqlite:///nms.db'
    acs = rb.Acs(url, 17547, os.path.join(tmp, 'acs.log'))
    out = {'cpus_logical': psutil.cpu_count(), 'n': N, 'extra_params': EXTRA}
    r, s = sample(acs, lambda: sim(acs, EXTRA)); out['cold'] = {**r, **s}
    r, s = sample(acs, lambda: sim(acs, EXTRA)); out['warm'] = {**r, **s}
    db = url.replace('sqlite:///', '')
    dms = dict(rb.iter_dm('sqlite', url)); keys = list(dms)
    def enqueue():
        with ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda k: acs.call('POST', '/api/v1/tasks', {'device_key': k, 'created_by': 'load',
                'request': {'rpc': 'GetParameterValues', 'names': ['Device.' if dms[k] == 'tr181' else 'InternetGatewayDevice.']}})['id'], keys))
    _, s = sample(acs, enqueue); out['enqueue_full_tree'] = s
    r, s = sample(acs, lambda: sim(acs, EXTRA)); out['full_tree_gpv'] = {**r, **s}
    con = sqlite3.connect(db)
    out['tasks_completed'] = con.execute("select count(*) from acs_tasks where status='completed'").fetchone()[0]
    out['tasks_failed'] = con.execute("select count(*) from acs_tasks where status not in ('completed','queued')").fetchone()[0]
    out['params_rows'] = con.execute('select count(*) from acs_parameters').fetchone()[0]
    out['failed_rows'] = [list(r) for r in con.execute("select id,device_key,status,attempts,fault_code,fault_string,substr(coalesce(result,''),1,150) from acs_tasks where status not in ('completed','queued')").fetchall()]
    out['attempt_rows'] = [list(r) for r in con.execute("select task_id,outcome,substr(coalesce(detail,''),1,200) from acs_task_attempts where task_id in (select id from acs_tasks where status not in ('completed','queued')) limit 12").fetchall()]
    con.close()
    out['db_mb'] = round(os.path.getsize(db)/1048576,1); out['wal_mb'] = round(os.path.getsize(db+'-wal')/1048576,1) if os.path.exists(db+'-wal') else 0
    # setelah selesai (diam)
    time.sleep(3); out['rss_idle_mb'] = round(psutil.Process(acs.p.pid).memory_info().rss/1048576,1)
    acs.stop()
    if '--keep-log' in sys.argv:
        shutil.copy(os.path.join(tmp, 'acs.log'), sys.argv[sys.argv.index('--keep-log') + 1])
    out['log_errors'] = open(os.path.join(tmp,'acs.log'),encoding='utf-8',errors='replace').read().count(' ERROR')
    print(json.dumps(out, indent=1))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
