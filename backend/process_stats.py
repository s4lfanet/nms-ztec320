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
_state = {'ts': 0.0, 'cpu': {}, 'procs': {}, 'times': None, 'result': None}
TOP_N = 8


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


def compute_top(prev, cur, elapsed, n=TOP_N):
    """Pemakaian CPU seluruh proses server, digabung per nama (mis. banyak worker nginx → satu baris).

    prev/cur: {pid: (create_time, nama, detik_cpu, rss)}. Hanya nama proses, bukan baris perintah
    (baris perintah bisa memuat sandi/token). 100 = satu inti penuh.
    """
    groups = {}
    for pid, (ct, name, secs, rss) in cur.items():
        before = prev.get(pid)
        delta = max(0.0, secs - before[2]) if before and before[0] == ct else 0.0
        g = groups.setdefault(name, {'name': name, 'cpu_pct': 0.0, 'rss': 0, 'procs': 0})
        g['cpu_pct'] += delta * 100.0 / elapsed if elapsed > 0 else 0.0
        g['rss'] += rss
        g['procs'] += 1
    out = sorted(groups.values(), key=lambda g: (-g['cpu_pct'], -g['rss'], g['name']))[:n]
    for g in out:
        g['cpu_pct'] = round(g['cpu_pct'], 1)
    return out


def _read_procs():
    out = {}
    for p in psutil.process_iter(['pid', 'name', 'create_time', 'cpu_times', 'memory_info']):
        try:
            i = p.info
            t = i['cpu_times']
            out[i['pid']] = (i['create_time'], (i['name'] or '?')[:40], t.user + t.system, i['memory_info'].rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError, AttributeError):
            continue
    return out


def _iowait_pct(prev, cur):
    """Persen waktu CPU menunggu disk di antara dua cuplikan `psutil.cpu_times()` (Linux); None bila tak ada."""
    try:
        if prev is None or not hasattr(cur, 'iowait'):
            return None
        total = sum(cur) - sum(prev)
        return round((cur.iowait - prev.iowait) * 100.0 / total, 1) if total > 0 else None
    except (TypeError, AttributeError):
        return None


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
            cur, cur_procs, cur_times = _read_threads(proc), _read_procs(), psutil.cpu_times()
            first = _state['ts'] == 0.0 or now - _state['ts'] > STALE
            if first:                                    # belum ada pembanding: ukur jendela pendek
                time.sleep(0.5)
                prev, prev_procs, prev_times = cur, cur_procs, cur_times
                cur, cur_procs, cur_times = _read_threads(proc), _read_procs(), psutil.cpu_times()
                elapsed = 0.5
            else:
                prev, prev_procs, prev_times, elapsed = _state['cpu'], _state['procs'], _state['times'], now - _state['ts']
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
                   'top': compute_top(prev_procs, cur_procs, elapsed), 'iowait_pct': _iowait_pct(prev_times, cur_times),
                   'uptime_seconds': int(now - proc.create_time())}
            _state.update(ts=time.time(), cpu=cur, procs=cur_procs, times=cur_times, result=res)
            return res
        except Exception as e:      # pembacaan proses tidak boleh merusak kartu lain
            return {'available': False, 'error': str(e)}
