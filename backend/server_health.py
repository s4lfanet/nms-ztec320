"""Kesehatan server NMS: CPU, RAM, disk, dan load rata-rata, dengan ambang peringatan yang bisa diatur.

Tampil di halaman Update Sistem (kartu "Status job latar belakang") lewat `GET /api/system/health`,
dan dikirim sebagai alert (kategori `server_health`) dari siklus alert bila melewati ambang.

Memakai psutil bila tersedia; tanpa psutil memakai cadangan ringan (/proc, os.getloadavg,
shutil.disk_usage) supaya halaman tidak rusak — nilai yang tidak bisa dibaca bernilai None.

Alert: CPU & load harus melewati ambang berturut-turut `srv_cycles` siklus alert (lonjakan sesaat
diabaikan); RAM & disk menunggu 2 siklus (disk dan RAM jarang naik-turun cepat). Pulih → resolved +
pesan pulih. Hanya membaca resource server; tidak menyentuh OLT/jaringan.

SystemConfig (batas di LIMITS): srv_cpu_warn/crit (%), srv_mem_warn/crit (%), srv_disk_warn/crit (%),
srv_load_warn/crit (load 5 menit PER INTI), srv_alert_enabled (1), srv_cycles (3).
"""
import logging
import os
import shutil
import threading
import time

logger = logging.getLogger(__name__)

try:
    import psutil
except ImportError:  # pragma: no cover - cadangan bila belum terpasang
    psutil = None

DEFAULTS = {
    'srv_cpu_warn': 80, 'srv_cpu_crit': 95,
    'srv_mem_warn': 85, 'srv_mem_crit': 95,
    'srv_disk_warn': 85, 'srv_disk_crit': 95,
    'srv_load_warn': 1.5, 'srv_load_crit': 3.0,
    'srv_alert_enabled': 1, 'srv_cycles': 3,
}
LIMITS = {
    'srv_cpu_warn': (10, 100), 'srv_cpu_crit': (10, 100),
    'srv_mem_warn': (10, 100), 'srv_mem_crit': (10, 100),
    'srv_disk_warn': (10, 100), 'srv_disk_crit': (10, 100),
    'srv_load_warn': (0.1, 20), 'srv_load_crit': (0.1, 20),
    'srv_alert_enabled': (0, 1), 'srv_cycles': (1, 20),
}
METRICS = ('cpu', 'mem', 'disk', 'load')
LABELS = {'cpu': 'CPU', 'mem': 'RAM', 'disk': 'Disk', 'load': 'Load'}
# siklus berturut-turut sebelum alert; cpu/load memakai `srv_cycles`
_FIXED_CYCLES = {'mem': 2, 'disk': 2}
CATEGORY = 'server_health'

_boot = time.time()

# ── CPU: rata-rata atas jendela waktu, BUKAN sampel sesaat ──────────────────
# Sampel 0,25–1 dtk sangat berisik (di VPS 4 inti: 40–92% padahal rata-rata 5 dtk 16–52% dan beban ±50%),
# dan permintaan API itu sendiri ikut mengisi sampel → status "Peringatan" palsu & alert CPU palsu.
# Kini CPU = rata-rata sejak pembacaan sebelumnya (jendela ≥ CPU_MIN_WINDOW dtk). Bila belum pernah dibaca /
# data > CPU_STALE dtk, ambil satu sampel `interval` dtk (blokir sebentar) sebagai dasar.
CPU_MIN_WINDOW = 10
CPU_STALE = 180
_cpu_lock = threading.Lock()
_cpu_state = {'ts': 0.0, 'times': None, 'pct': None}


def _cpu_busy_total(t):
    """(sibuk, total) dari psutil.cpu_times(); guest sudah termasuk di user → jangan dihitung dua kali."""
    d = t._asdict()
    total = sum(v for k, v in d.items() if k not in ('guest', 'guest_nice'))
    idle = d.get('idle', 0) + d.get('iowait', 0)
    return total - idle, total


def cpu_pct_between(t0, t1):
    """% CPU sibuk di antara dua cuplikan cpu_times (None bila tak ada selisih)."""
    b0, tot0 = _cpu_busy_total(t0)
    b1, tot1 = _cpu_busy_total(t1)
    if tot1 - tot0 <= 0:
        return None
    return round(max(0.0, min(100.0, (b1 - b0) * 100.0 / (tot1 - tot0))), 1)


def cpu_percent(interval=3.0, now=None):
    """Rata-rata % CPU atas jendela waktu (lihat komentar di atas). None bila psutil tak ada."""
    if psutil is None:
        return None
    now = now if now is not None else time.time()
    with _cpu_lock:
        st = _cpu_state
        if st['times'] is not None and now - st['ts'] < CPU_MIN_WINDOW and st['pct'] is not None:
            return st['pct']                                   # terlalu dekat: pakai nilai terakhir
        if st['times'] is None or now - st['ts'] > CPU_STALE:
            t0 = psutil.cpu_times()
            time.sleep(max(0.05, interval))
            t1 = psutil.cpu_times()
            st.update(ts=time.time(), times=t1, pct=cpu_pct_between(t0, t1))
            return st['pct']
        t1 = psutil.cpu_times()
        pct = cpu_pct_between(st['times'], t1)
        st.update(ts=now, times=t1, pct=pct if pct is not None else st['pct'])
        return st['pct']


# ── pembacaan ───────────────────────────────────────────────────────────────

def _read_meminfo():
    """Cadangan tanpa psutil (Linux)."""
    try:
        info = {}
        with open('/proc/meminfo') as fh:
            for ln in fh:
                k, _, v = ln.partition(':')
                info[k] = int(v.split()[0]) * 1024
        total = info['MemTotal']
        avail = info.get('MemAvailable', info.get('MemFree', 0))
        return total, avail
    except Exception:
        return None, None


def _mounts():
    """Titik mount yang relevan: partisi root dan partisi folder database/instance (tanpa duplikat)."""
    here = os.path.dirname(os.path.abspath(__file__))
    cands = ['/', os.path.join(here, 'instance'), here]
    out, seen = [], set()
    for p in cands:
        try:
            dev = os.stat(p).st_dev
        except OSError:
            continue
        if dev in seen:
            continue
        seen.add(dev)
        out.append(p)
    return out


def snapshot(cpu_interval=3.0):
    """Kondisi server sekarang. `cpu_interval` = lama sampel dasar CPU bila belum ada data segar (detik, blokir)."""
    snap = {'psutil': psutil is not None, 'cpus': os.cpu_count() or 1,
            'cpu_pct': None, 'mem': None, 'swap_pct': None, 'load': None, 'disks': [], 'uptime_seconds': None}
    if psutil is not None:
        try:
            snap['cpu_pct'] = cpu_percent(cpu_interval)
        except Exception as e:
            logger.debug('cpu_percent failed: %s', e)
        try:
            vm = psutil.virtual_memory()
            snap['mem'] = {'total': vm.total, 'used': vm.total - vm.available, 'pct': round(vm.percent, 1)}
            snap['swap_pct'] = round(psutil.swap_memory().percent, 1)
        except Exception as e:
            logger.debug('memory failed: %s', e)
        try:
            snap['uptime_seconds'] = int(time.time() - psutil.boot_time())
        except Exception:
            pass
    else:
        total, avail = _read_meminfo()
        if total:
            used = total - (avail or 0)
            snap['mem'] = {'total': total, 'used': used, 'pct': round(used * 100.0 / total, 1)}
    try:
        l1, l5, l15 = os.getloadavg()
        snap['load'] = {'l1': round(l1, 2), 'l5': round(l5, 2), 'l15': round(l15, 2),
                        'per_core': round(l5 / snap['cpus'], 2)}
    except (OSError, AttributeError):
        pass     # Windows: tanpa load average
    for path in _mounts():
        try:
            du = shutil.disk_usage(path)
            snap['disks'].append({'path': path, 'total': du.total, 'used': du.used, 'free': du.free,
                                  'pct': round(du.used * 100.0 / du.total, 1) if du.total else None})
        except OSError:
            continue
    return snap


# ── ambang ──────────────────────────────────────────────────────────────────

def _cfg_all():
    from models import SystemConfig
    rows = {r.key: r.value for r in SystemConfig.query.filter(SystemConfig.key.like('srv_%')).all()}
    out = {}
    for k, dflt in DEFAULTS.items():
        try:
            out[k] = float(rows[k]) if rows.get(k) not in (None, '') else dflt
        except (TypeError, ValueError):
            out[k] = dflt
        lo, hi = LIMITS[k]
        out[k] = min(hi, max(lo, out[k]))
    return out


def thresholds():
    return _cfg_all()


def save_thresholds(data):
    """Validasi & simpan ambang dari dict {kunci: nilai}. Return (ok, pesan, nilai_tersimpan)."""
    from models import db, SystemConfig
    cur = _cfg_all()
    new = dict(cur)
    for k, v in (data or {}).items():
        if k not in DEFAULTS:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return False, f'{k}: harus berupa angka', cur
        lo, hi = LIMITS[k]
        if not (lo <= fv <= hi):
            return False, f'{k}: harus {lo}-{hi}', cur
        new[k] = fv
    for m in METRICS:
        if new[f'srv_{m}_warn'] >= new[f'srv_{m}_crit']:
            return False, f'{LABELS[m]}: ambang peringatan harus lebih kecil dari ambang kritis', cur
    for k, v in new.items():
        if v == cur[k] and k not in (data or {}):
            continue
        sval = str(int(v)) if float(v).is_integer() else str(v)
        row = SystemConfig.query.filter_by(key=k).first()
        if row:
            row.value = sval
        else:
            db.session.add(SystemConfig(key=k, value=sval))
    db.session.commit()
    return True, '', new


def level_for(value, warn, crit):
    """'ok' | 'warn' | 'crit' | None (tidak terbaca)."""
    if value is None:
        return None
    if value >= crit:
        return 'crit'
    if value >= warn:
        return 'warn'
    return 'ok'


def evaluate(snap, cfg):
    """{metrik: {'value','unit','level','warn','crit', ...}} dari snapshot + ambang."""
    out = {}
    out['cpu'] = {'value': snap.get('cpu_pct'), 'unit': '%'}
    out['mem'] = {'value': (snap.get('mem') or {}).get('pct'), 'unit': '%'}
    disks = [d for d in snap.get('disks', []) if d.get('pct') is not None]
    worst = max(disks, key=lambda d: d['pct']) if disks else None
    out['disk'] = {'value': worst['pct'] if worst else None, 'unit': '%', 'path': worst['path'] if worst else None}
    out['load'] = {'value': (snap.get('load') or {}).get('per_core'), 'unit': 'x'}
    for m in METRICS:
        out[m]['warn'] = cfg[f'srv_{m}_warn']
        out[m]['crit'] = cfg[f'srv_{m}_crit']
        out[m]['level'] = level_for(out[m]['value'], out[m]['warn'], out[m]['crit'])
    return out


def status():
    """Untuk API: snapshot + level + ambang."""
    snap = snapshot()
    cfg = _cfg_all()
    return {'snapshot': snap, 'metrics': evaluate(snap, cfg), 'thresholds': cfg}


# ── alert (dipanggil siklus alert) ─────────────────────────────────────────

def _get_count(key):
    from models import SystemConfig
    row = SystemConfig.query.filter_by(key=key).first()
    try:
        return int(row.value) if row and row.value else 0
    except (TypeError, ValueError):
        return 0


def _set_count(key, n):
    from models import db, SystemConfig
    row = SystemConfig.query.filter_by(key=key).first()
    if row:
        row.value = str(n)
    else:
        db.session.add(SystemConfig(key=key, value=str(n)))


def check_server_health(now, notifications_to_create, alerts_to_send, snap=None):
    """Alert bila CPU/RAM/disk/load melewati ambang beberapa siklus berturut-turut; pesan pulih saat normal."""
    from models import Notification
    cfg = _cfg_all()
    if not cfg['srv_alert_enabled']:
        return
    snap = snap or snapshot()
    ev = evaluate(snap, cfg)
    need = {'cpu': int(cfg['srv_cycles']), 'load': int(cfg['srv_cycles']), **_FIXED_CYCLES}
    for idx, m in enumerate(METRICS, start=1):
        e = ev[m]
        lvl = e['level']
        key = f'srv_bad_{m}'
        bad = lvl in ('warn', 'crit')
        n = (_get_count(key) + 1) if bad else 0
        _set_count(key, n)
        notif = Notification.query.filter_by(category=CATEGORY, target_type='server',
                                             target_id=idx, resolved=False).first()
        val = e['value']
        shown = f'{val:.0f}%' if e['unit'] == '%' and val is not None else (f'{val:.2f}x' if val is not None else '-')
        base = {'olt_id': None, 'olt_name': 'Server NMS', 'olt_ip': '', 'target_type': 'server', 'target_id': idx}
        if bad and n >= need[m] and not notif:
            sev = 'critical' if lvl == 'crit' else 'warning'
            where = f' ({e["path"]})' if m == 'disk' and e.get('path') else ''
            unit_line = (f'{LABELS[m]}{where}: {shown} (peringatan {e["warn"]:g}, kritis {e["crit"]:g})'
                         if m != 'load' else
                         f'Load 5 menit per inti: {shown} (peringatan {e["warn"]:g}x, kritis {e["crit"]:g}x, {snap["cpus"]} inti)')
            title = f'{"🔴" if lvl == "crit" else "🟠"} Server NMS: {LABELS[m]} tinggi ({shown})'
            msg = (f'{"🔴" if lvl == "crit" else "🟠"} KESEHATAN SERVER NMS\n\n{unit_line}\n'
                   f'Bertahan {n} siklus pemeriksaan berturut-turut.\n\n'
                   f'⚠️ Server yang kehabisan sumber daya memperlambat sync OLT, poller, dan alert. '
                   f'Cek proses yang memakai sumber daya, ruang disk (backup/log), dan memori.')
            notifications_to_create.append({'olt_id': None, 'onu_id': None, 'severity': sev, 'category': CATEGORY,
                                            'title': title, 'message': msg, 'target_roles': '',
                                            'target_type': 'server', 'target_id': idx})
            alerts_to_send.append(dict(base, type=CATEGORY, severity=sev, title=title, message=msg, is_recovery=False))
        elif lvl == 'ok' and notif:
            notif.resolved, notif.resolved_at, notif.is_read = True, now, True
            alerts_to_send.append(dict(base, type=CATEGORY + '_recovery', severity='info',
                                       title=f'✅ Server NMS: {LABELS[m]} normal',
                                       message=f'✅ {LABELS[m]} server NMS kembali normal ({shown}).',
                                       is_recovery=True))
