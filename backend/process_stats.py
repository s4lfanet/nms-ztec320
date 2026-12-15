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
_state = {'ts': 0.0, 'cpu': {}, 'procs': {}, 'times': None, 'disk': None, 'result': None}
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
    for pid, v in cur.items():
        ct, name, secs, rss = v[:4]
        rd, wr = (v[4], v[5]) if len(v) > 5 else (None, None)         # byte baca/tulis disk kumulatif (None = tak terbaca)
        before = prev.get(pid)
        same = bool(before) and before[0] == ct
        delta = max(0.0, secs - before[2]) if same else 0.0
        g = groups.setdefault(name, {'name': name, 'cpu_pct': 0.0, 'rss': 0, 'procs': 0, 'read_bps': None, 'write_bps': None})
        g['cpu_pct'] += delta * 100.0 / elapsed if elapsed > 0 else 0.0
        g['rss'] += rss
        g['procs'] += 1
        if same and rd is not None and len(before) > 5 and before[4] is not None and elapsed > 0:
            g['read_bps'] = (g['read_bps'] or 0.0) + max(0, rd - before[4]) / elapsed
            g['write_bps'] = (g['write_bps'] or 0.0) + max(0, wr - before[5]) / elapsed
    # urut: CPU, lalu tulis disk, lalu RAM (proses pemakai disk berat ikut naik walau CPU-nya kecil)
    out = sorted(groups.values(), key=lambda g: (-g['cpu_pct'], -(g['write_bps'] or 0), -g['rss'], g['name']))[:n]
    for g in out:
        g['cpu_pct'] = round(g['cpu_pct'], 1)
        for k in ('read_bps', 'write_bps'):
            g[k] = None if g[k] is None else int(g[k])
    return out


def _read_procs():
    out = {}
    for p in psutil.process_iter(['pid', 'name', 'create_time', 'cpu_times', 'memory_info', 'io_counters']):
        try:
            i = p.info
            t = i['cpu_times']
            io = i.get('io_counters')                    # None bila tak berhak (proses milik user lain)
            out[i['pid']] = (i['create_time'], (i['name'] or '?')[:40], t.user + t.system, i['memory_info'].rss,
                             getattr(io, 'read_bytes', None), getattr(io, 'write_bytes', None))
        except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError, AttributeError):
            continue
    return out


def cpu_breakdown(prev, cur):
    """Rincian waktu CPU server di antara dua cuplikan `psutil.cpu_times()`, dalam % dari total:
    {user, system, irq (irq+softirq), steal, iowait, idle}. Kunci yang tak ada di OS ini dilewati; None bila tak bisa dihitung.

    steal = waktu yang diambil host VPS; softirq = penanganan paket jaringan; iowait = menunggu disk.
    """
    try:
        if prev is None:
            return None
        total = sum(cur) - sum(prev)
        if total <= 0:
            return None

        def d(*names):
            got = [getattr(cur, n) - getattr(prev, n) for n in names if hasattr(cur, n) and hasattr(prev, n)]
            return None if not got else round(sum(got) * 100.0 / total, 1)
        out = {'user': d('user', 'nice'), 'system': d('system'), 'irq': d('irq', 'softirq'), 'steal': d('steal'),
               'iowait': d('iowait'), 'idle': d('idle')}
        return {k: v for k, v in out.items() if v is not None}
    except (TypeError, AttributeError):
        return None


def disk_rates(prev, cur, elapsed):
    """Laju disk seluruh server dari dua `psutil.disk_io_counters()`: {read_bps, write_bps, util_pct (Linux busy_time)}."""
    try:
        if prev is None or cur is None or elapsed <= 0:
            return None
        out = {'read_bps': int(max(0, cur.read_bytes - prev.read_bytes) / elapsed),
               'write_bps': int(max(0, cur.write_bytes - prev.write_bytes) / elapsed)}
        if hasattr(cur, 'busy_time') and hasattr(prev, 'busy_time'):
            out['util_pct'] = round(min(100.0, max(0, cur.busy_time - prev.busy_time) / (elapsed * 10.0)), 1)
        return out
    except (TypeError, AttributeError):
        return None


def _disk_counters():
    try:
        return psutil.disk_io_counters()
    except (OSError, AttributeError, RuntimeError):
        return None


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
            cur, cur_procs, cur_times, cur_disk = _read_threads(proc), _read_procs(), psutil.cpu_times(), _disk_counters()
            first = _state['ts'] == 0.0 or now - _state['ts'] > STALE
            if first:                                    # belum ada pembanding: ukur jendela pendek
                time.sleep(0.5)
                prev, prev_procs, prev_times, prev_disk = cur, cur_procs, cur_times, cur_disk
                cur, cur_procs, cur_times, cur_disk = _read_threads(proc), _read_procs(), psutil.cpu_times(), _disk_counters()
                elapsed = 0.5
            else:
                prev, prev_procs, prev_times, prev_disk, elapsed = _state['cpu'], _state['procs'], _state['times'], _state['disk'], now - _state['ts']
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
                   'cpu_breakdown': cpu_breakdown(prev_times, cur_times), 'disk': disk_rates(prev_disk, cur_disk, elapsed),
                   'uptime_seconds': int(now - proc.create_time())}
            _state.update(ts=time.time(), cpu=cur, procs=cur_procs, times=cur_times, disk=cur_disk, result=res)
            return res
        except Exception as e:      # pembacaan proses tidak boleh merusak kartu lain
            return {'available': False, 'error': str(e)}
