"""Pengambilan parameter otomatis Native ACS.

Layanan ACS (Rust) hanya menyimpan apa yang dikirim modem saat Inform (belasan parameter) dan hasil tugas
`GetParameterValues`. Tanpa tugas itu, RX/TX, username PPPoE, WiFi, host LAN, dll. tidak pernah terisi — GenieACS
menutup celah ini dengan "preset". Di sini NMS yang membuat tugas GPV berkala per perangkat memakai daftar
`refresh` dari profil vendor (sama seperti tombol "Ambil parameter"), tanpa Connection Request: modem
mengambilnya pada Inform berikutnya. Hanya MEMBACA dari modem; tidak mengubah konfigurasi apa pun.
"""
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func

import acs_client
from extensions import logger
from models import AcsDevice, AcsTask, SystemConfig, db

SETTING = ('acs_autorefresh_hours', 6, 0, 168)   # 0 = mati
CYCLE_LIMIT = 25            # tugas baru per siklus (cegah banjir saat ratusan modem baru masuk)
RETRY_AFTER_FAIL_H = 1      # percobaan terakhir gagal/kedaluwarsa → ulang lebih cepat
CREATED_BY = 'nms-auto'
ROOTS = {'tr098': 'InternetGatewayDevice.', 'tr181': 'Device.'}


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def hours():
    row = SystemConfig.query.filter_by(key=SETTING[0]).first()
    try:
        v = int(row.value) if row and row.value not in (None, '') else SETTING[1]
    except (TypeError, ValueError):
        v = SETTING[1]
    return max(SETTING[2], min(SETTING[3], v))


def due_devices(now=None, interval_h=None):
    """Perangkat yang baru Inform dan sudah waktunya diambil parameternya (yang belum pernah: lebih dulu)."""
    from routes_acs import ONLINE_WINDOW_S
    now = now or _now()
    interval_h = hours() if interval_h is None else interval_h
    if interval_h <= 0:
        return []
    devs = AcsDevice.query.filter(AcsDevice.last_inform_at >= now - timedelta(seconds=ONLINE_WINDOW_S),
                                  AcsDevice.data_model.in_(list(ROOTS))).all()
    if not devs:
        return []
    keys = [d.device_key for d in devs]
    last = {}
    # percobaan GPV terakhir per perangkat (status terakhir menentukan seberapa cepat diulang)
    rows = (db.session.query(AcsTask.device_key, func.max(AcsTask.id))
            .filter(AcsTask.device_key.in_(keys), AcsTask.rpc == 'GetParameterValues', AcsTask.status != 'cancelled')
            .group_by(AcsTask.device_key).all())
    ids = [tid for _, tid in rows]
    if ids:
        for t in AcsTask.query.filter(AcsTask.id.in_(ids)).all():
            last[t.device_key] = t
    out = []
    for d in devs:
        t = last.get(d.device_key)
        if t is None:
            out.append((0, d))
            continue
        if t.status in ('queued', 'running'):
            continue
        wait_h = interval_h if t.status == 'completed' else min(interval_h, RETRY_AFTER_FAIL_H)
        ref = t.finished_at or t.created_at
        if ref is None or now - ref >= timedelta(hours=wait_h):
            out.append((1, d))
    out.sort(key=lambda x: (x[0], x[1].id))
    return [d for _, d in out]


def run_cycle(now=None):
    """Satu siklus; mengembalikan {'queued': n, 'due': m, 'error': str|None}."""
    import routes_acs
    stats = {'queued': 0, 'due': 0, 'error': None}
    if not acs_client.configured():
        return stats
    due = due_devices(now)
    stats['due'] = len(due)
    bucket = int(time.time() // 3600)
    for d in due[:CYCLE_LIMIT]:
        try:
            names = routes_acs._refresh_roots(d, ROOTS[d.data_model])
            acs_client.create_task(d.device_key, {'rpc': 'GetParameterValues', 'names': names},
                                   created_by=CREATED_BY, idempotency_key=f'auto{d.id}-{bucket}')
            stats['queued'] += 1
        except acs_client.AcsUnavailable as e:   # layanan mati → hentikan siklus, coba lagi nanti
            stats['error'] = str(e)
            break
        except acs_client.AcsRejected as e:
            logger.warning('acs auto-refresh %s ditolak: %s', d.device_key, e)
    if stats['queued']:
        logger.info('acs auto-refresh: %s tugas diantrekan (%s perangkat jatuh tempo)', stats['queued'], stats['due'])
    return stats
