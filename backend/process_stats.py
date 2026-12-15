"""Pemakaian CPU & memori proses NMS per thread/job latar belakang.

Dasar keputusan migrasi bertahap ke Rust: menunjukkan job mana yang benar-benar memakai CPU di
server produksi (alert monitor, poller SNMP, kolektor flow, penerima trap, permintaan web, dst.),
bukan menebak. Tampil di Update Sistem lewat `GET /api/system/health` (`process`).

NMS dijalankan satu proses (`run_server.py`, banyak thread), jadi pembacaan thread proses ini
mewakili seluruh aplikasi; proses anak (mis. Native ACS Rust) dilaporkan terpisah. 100% = satu inti
penuh (bisa lebih dari 100 di server multi-inti). Hanya membaca resource lokal; tanpa psutil
hasilnya `available: False`.
"""
import re
import threading
import time

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

MIN_WINDOW = 10.0      # detik; jendela lebih pendek memakai hasil terakhir (hindari angka berisik)
STALE = 300.0          # detik; cuplikan lebih tua dari ini → ukur ulang dengan jendela pendek

_lock = threading.Lock()
_state = {'ts': 0.0, 'cpu': {}, 'result': None}


def group_name(name):
    """Nama thread → nama kelompok yang stabil (thread permintaan web, pool, dst. digabung)."""
    n = (name or '').strip()
    if not n:
        return 'lain'
    if 'process_request_thread' in n:
        return 'web-request'
    if n == 'MainThread':
        return 'fastapi-ws'
    if re.match(r'^(Thread-\d+|ThreadPoolExecutor-\d+_\d+|asyncio_\d+|Dummy-\d+)', n):
        return 'pool-lain'
    return re.sub(r'[-_ ]\d+$', '', n)


def compute(prev_cpu, cur_cpu, names, elapsed):
    """Selisih detik CPU per thread-id → daftar kelompok [{name, cpu_pct, cpu_seconds, threads}].

    prev_cpu/cur_cpu: {thread_id: detik_cpu_kumulatif}; names: {thread_id: nama}. Thread yang baru
    muncul dihitung dari 0 (umur pendek). `cpu_pct` memakai elapsed; 100 = satu inti.
    """
    groups = {}
    for tid, secs in cur_cpu.items():
        g = groups.setdefault(group_name(names.get(tid, '')), {'name': '', 'cpu_seconds': 0.0, 'delta': 0.0, 'threads': 0})
        g['threads'] += 1
        g['cpu_seconds'] += secs
        g['delta'] += max(0.0, secs - prev_cpu.get(tid, 0.0))
    out = []
    for name, g in groups.items():
        pct = round(g['delta'] * 100.0 / elapsed, 1) if elapsed > 0 else None
        out.append({'name': name, 'cpu_pct': pct, 'cpu_seconds': round(g['cpu_seconds'], 1), 'threads': g['threads']})
    out.sort(key=lambda r: (-(r['cpu_pct'] or 0), -r['cpu_seconds'], r['name']))
    return out


def _read_threads(proc):
    return {t.id: t.user_time + t.system_time for t in proc.threads()}


def snapshot(now=None):
    """Cuplikan pemakaian proses ini + proses anak. Aman dipanggil dari mana saja."""
    if psutil is None:
        return {'available': False}
    now = now if now is not None else time.time()
    with _lock:
        if _state['result'] is not None and now - _state['ts'] < MIN_WINDOW:
            return _state['result']
        try:
            proc = psutil.Process()
            names = {t.native_id: t.name for t in threading.enumerate() if getattr(t, 'native_id', None)}
            cur = _read_threads(proc)
            first = _state['ts'] == 0.0 or now - _state['ts'] > STALE
            if first:                                    # belum ada pembanding: ukur jendela pendek
                time.sleep(0.5)
                cur2 = _read_threads(proc)
                prev, cur, elapsed = cur, cur2, 0.5
            else:
                prev, elapsed = _state['cpu'], now - _state['ts']
            threads = compute(prev, cur, names, elapsed)
            total_pct = round(sum(t['cpu_pct'] or 0 for t in threads), 1)
            children = []
            for c in proc.children(recursive=True):
                try:
                    children.append({'name': c.name(), 'pid': c.pid, 'rss': c.memory_info().rss,
                                     'cpu_pct': c.cpu_percent(interval=None)})
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            res = {'available': True, 'pid': proc.pid, 'rss': proc.memory_info().rss, 'cpus': psutil.cpu_count() or 1,
                   'window_seconds': round(elapsed, 1), 'cpu_pct_total': total_pct, 'threads': threads, 'children': children,
                   'uptime_seconds': int(now - proc.create_time())}
            _state.update(ts=time.time(), cpu=cur, result=res)
            return res
        except Exception as e:      # pembacaan proses tidak boleh merusak kartu lain
            return {'available': False, 'error': str(e)}
