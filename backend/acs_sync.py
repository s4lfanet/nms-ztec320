"""Sinkronisasi salinan data ACS terpisah (mode remote) ke tabel `acs_*` lokal.

ACS terpisah adalah sumber kebenaran dan pemberi `id`. NMS menyimpan salinan baca dengan `id` yang sama
(`GET /api/v1/sync/{tabel}` di native-acs-rust ≥ 0.3.0) sehingga modul NMS yang membaca `acs_*` dan tabel NMS
yang merujuk `acs_devices.id` tidak perlu berubah. Urutan induk → anak; upsert menurut `id`; baris yang
bentrok pada kunci unik tetapi ber-`id` lain (sisa ACS lokal lama) dihapus dulu agar salinan konsisten.
Kursor `since` = `server_time` ACS pada siklus sebelumnya dikurangi tumpang-tindih; tabel append-only
(`events`, `attempts`) memakai `after_id`. Penghapusan parameter dicerminkan setelah tugas terkait selesai, penghapusan modem tiap `MIRROR_EVERY_S`; riwayat lama dibuang dengan retensi yang
sama seperti ACS. Bila server ACS berganti, lihat `acs_identity`.
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import acs_client
import acs_identity
import acs_remote
import acs_tags
from extensions import logger
from models import (AcsDevice, AcsDeviceEvent, AcsDeviceState, AcsParameter, AcsTask, AcsTaskAttempt,
                    SystemConfig, db)

PAGE = 1000
OVERLAP_S = 120
STATUS_KEY = 'acs_sync_status'
CURSOR_KEY = 'acs_sync_cursor'
MAX_PAGES = 200  # 200k baris per tabel per siklus; sisanya siklus berikutnya
_LOCK = threading.RLock()  # poller dan permintaan web tidak menulis salinan bersamaan

# tabel API → (model, kolom unik alternatif, kolom waktu, kolom boolean)
TABLES = {
    'devices': (AcsDevice, ('device_key',)),
    'parameters': (AcsParameter, ('device_id', 'path')),
    'state': (AcsDeviceState, ('device_id', 'domain')),
    'events': (AcsDeviceEvent, ()),
    'tasks': (AcsTask, ('idempotency_key',)),
    'attempts': (AcsTaskAttempt, ()),
}
ORDER = ['devices', 'parameters', 'state', 'events', 'tasks', 'attempts']
APPEND_ONLY = {'events', 'attempts'}


def _cfg(key):
    row = SystemConfig.query.filter_by(key=key).first()
    return row.value if row and row.value else ''


def _put(key, value):
    row = SystemConfig.query.filter_by(key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(SystemConfig(key=key, value=value))


def status():
    try:
        return json.loads(_cfg(STATUS_KEY) or '{}')
    except ValueError:
        return {}


def _cursors():
    try:
        return json.loads(_cfg(CURSOR_KEY) or '{}')
    except ValueError:
        return {}


def _convert(model, row):
    out = {}
    for col in model.__table__.columns:
        if col.name not in row:
            continue
        v = row[col.name]
        if v is not None:
            t = col.type.python_type
            if t is datetime:
                v = datetime.strptime(str(v)[:19], '%Y-%m-%d %H:%M:%S')
            elif t is bool:
                v = bool(v)
        out[col.name] = v
    return out


def upsert_rows(table, rows):
    """Upsert halaman baris (dict dari API) menurut id. Mengembalikan jumlah baris."""
    model, uniq = TABLES[table]
    n = 0
    for raw in rows:
        data = _convert(model, raw)
        rid = data.get('id')
        if rid is None:
            continue
        obj = db.session.get(model, rid)
        # `id` bisa dipakai ulang di ACS setelah modem dihapus, jadi baris yang sudah ada pun bisa berpindah kunci.
        moved = obj is None or any(c in data and getattr(obj, c) != data[c] for c in uniq)
        if moved and uniq and all(data.get(c) is not None for c in uniq):
            clash = model.query.filter_by(**{c: data[c] for c in uniq}).first()
            if clash is not None and clash.id != rid:
                db.session.delete(clash)
                db.session.flush()
        if obj is None:
            obj = model(id=rid)
            db.session.add(obj)
        for k, v in data.items():
            setattr(obj, k, v)
        n += 1
    return n


def _fmt(dt):
    return dt.strftime('%Y-%m-%d %H:%M:%S')


class IdentityChanged(Exception):
    """Perangkat dari ACS tidak cocok dengan salinan lokal (server ACS berganti)."""


def fetch_table(table, cursor):
    """Ambil halaman-halaman satu tabel tanpa menyimpan. Mengembalikan (baris, kursor_baru)."""
    since = cursor.get('since')
    after_id = int(cursor.get('after_id') or 0)
    out, offset, server_time, max_id = [], 0, None, after_id
    for _ in range(MAX_PAGES):
        page = acs_client.sync_get(table, since=None if table in APPEND_ONLY else since,
                                   after_id=after_id if table in APPEND_ONLY else 0,
                                   limit=PAGE, offset=offset)
        rows = page.get('rows') or []
        server_time = server_time or page.get('server_time')
        out.extend(rows)
        for r in rows:
            max_id = max(max_id, int(r.get('id') or 0))
        if len(rows) < PAGE:
            break
        offset += PAGE
    new = dict(cursor)
    if table in APPEND_ONLY:
        new['after_id'] = max_id
    elif server_time:
        base = datetime.strptime(server_time[:19], '%Y-%m-%d %H:%M:%S')
        new['since'] = _fmt(base - timedelta(seconds=OVERLAP_S))
    return out, new


def store_table(table, rows):
    total = 0
    for i in range(0, len(rows), PAGE):
        total += upsert_rows(table, rows[i:i + PAGE])
        db.session.commit()
    return total


def _fix_sequences():
    """PostgreSQL: setelah insert ber-id eksplisit, sejajarkan urutan id."""
    if db.engine.dialect.name != 'postgresql':
        return
    for model, _ in TABLES.values():
        t = model.__tablename__
        db.session.execute(db.text(
            f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE((SELECT MAX(id) FROM {t}), 1))"))
    db.session.commit()


def reset_cursors():
    """Alamat server berubah: tarik ulang semuanya pada siklus berikutnya. Pemanggil melakukan commit."""
    _put(CURSOR_KEY, '')


# ---- cermin penghapusan -------------------------------------------------------------------------
# Ekspor sinkronisasi hanya memuat baris yang ada. Setelah tugas yang bisa MENGHAPUS parameter selesai
# (GetParameterValues membuang klien lama; DeleteObject membuang objek), daftar parameter modem itu
# dicocokkan dengan ACS.
PRUNE_PENDING_KEY = 'acs_prune_pending'
PRUNE_PER_CYCLE = 40
DETAIL_PARAM_LIMIT = 5000   # batas jawaban detail ACS
DETAIL_SECRET_LIMIT = 500


def _finished_keys(rows):
    """device_key yang baru saja menyelesaikan tugas pengubah daftar parameter."""
    done = [r for r in rows if r.get('status') == 'completed' and r.get('rpc') in ('GetParameterValues', 'DeleteObject')]
    if not done:
        return set()
    known = {i for (i,) in db.session.query(AcsTask.id).filter(AcsTask.id.in_([r['id'] for r in done]),
                                                              AcsTask.status == 'completed')}
    return {r['device_key'] for r in done if r['id'] not in known}


def mirror_deletions(device_key):
    """Buang parameter lokal yang sudah tidak ada di ACS. Mengembalikan jumlah yang dibuang."""
    d = AcsDevice.query.filter_by(device_key=device_key).first()
    if d is None:
        return 0
    from urllib.parse import quote
    try:
        detail = acs_client.device_detail(quote(device_key, safe=''))
    except acs_client.AcsRejected as e:
        if e.status == 404:
            return 0
        raise
    params = detail.get('parameters') or []
    secrets = detail.get('secret_paths') or []
    if len(params) >= DETAIL_PARAM_LIMIT:
        return 0  # daftar terpotong: tidak aman dipakai untuk menghapus
    keep = {p['path'] for p in params} | set(secrets)
    gone = [p.id for p in AcsParameter.query.filter_by(device_id=d.id)
            if p.path not in keep and not (p.secret and len(secrets) >= DETAIL_SECRET_LIMIT)]
    for i in range(0, len(gone), 500):
        AcsParameter.query.filter(AcsParameter.id.in_(gone[i:i + 500])).delete(synchronize_session=False)
    return len(gone)


def _mirror_pending(new_keys):
    try:
        keys = set(json.loads(_cfg(PRUNE_PENDING_KEY) or '[]'))
    except ValueError:
        keys = set()
    keys |= new_keys
    batch = sorted(keys)[:PRUNE_PER_CYCLE]
    for k in batch:
        mirror_deletions(k)
        keys.discard(k)
    _put(PRUNE_PENDING_KEY, json.dumps(sorted(keys)))
    db.session.commit()


MIRROR_EVERY_S = 300
_last_mirror = 0.0


def mirror_devices():
    """Buang modem yang sudah dihapus di ACS. Daftar kosong tidak dipercaya. Mengembalikan jumlahnya."""
    rows, _ = fetch_table('devices', {})
    keep = {r.get('device_key') for r in rows}
    if not keep:
        return 0
    gone = [d for d in AcsDevice.query.all() if d.device_key not in keep]
    if gone:
        acs_identity.forget(gone)
        db.session.commit()
    return len(gone)


# ---- retensi: sama dengan ACS (persist.rs, tasks.rs) ---------------------------------------------
EVENT_DAYS, PERIODIC_DAYS, TASK_DAYS, AUTO_TASK_DAYS = 30, 1, 90, 14
PRUNE_EVERY_S = 3600
_last_prune = 0.0


def prune_history(now=None):
    """Buang riwayat yang di ACS juga sudah dibuang, agar DB NMS tidak tumbuh tanpa batas."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    ev = AcsDeviceEvent.query.filter(
        (AcsDeviceEvent.at < now - timedelta(days=EVENT_DAYS))
        | ((AcsDeviceEvent.code == '2 PERIODIC') & (AcsDeviceEvent.at < now - timedelta(days=PERIODIC_DAYS)))
    ).delete(synchronize_session=False)
    old = db.session.query(AcsTask.id).filter(
        AcsTask.finished_at.isnot(None),
        (AcsTask.finished_at < now - timedelta(days=TASK_DAYS))
        | ((AcsTask.created_by == 'acs-auto') & (AcsTask.status == 'completed')
           & (AcsTask.finished_at < now - timedelta(days=AUTO_TASK_DAYS))))
    AcsTaskAttempt.query.filter(AcsTaskAttempt.task_id.in_(old)).delete(synchronize_session=False)
    tasks = AcsTask.query.filter(AcsTask.id.in_(old)).delete(synchronize_session=False)
    db.session.commit()
    return ev, tasks


# ---- siklus --------------------------------------------------------------------------------------
def _cycle(counts):
    cursors = _cursors()

    def done(table):
        _put(CURSOR_KEY, json.dumps(cursors))
        db.session.commit()

    rows, cursors['devices'] = fetch_table('devices', cursors.get('devices') or {})
    if acs_identity.conflicts(rows):
        raise IdentityChanged()
    counts['devices'] = store_table('devices', rows)
    acs_identity.restore()
    done('devices')
    # Tugas diambil SEBELUM parameter tetapi disimpan SESUDAHNYA: tugas yang terlihat selesai pasti
    # sudah punya hasil di salinan lokal (verifikasi perubahan konfigurasi membaca keduanya).
    tasks, task_cursor = fetch_table('tasks', cursors.get('tasks') or {})
    for t in ('parameters', 'state', 'events'):
        rows, cursors[t] = fetch_table(t, cursors.get(t) or {})
        counts[t] = store_table(t, rows)
        done(t)
    finished = _finished_keys(tasks)
    _mirror_pending(finished)
    counts['tasks'] = store_table('tasks', tasks)
    cursors['tasks'] = task_cursor
    done('tasks')
    rows, cursors['attempts'] = fetch_table('attempts', cursors.get('attempts') or {})
    counts['attempts'] = store_table('attempts', rows)
    done('attempts')


def _sync_tags(counts):
    """Kegagalan sinkron tag tidak menggagalkan sinkron data; dicoba lagi pada siklus berikutnya."""
    try:
        counts['tags'] = acs_tags.sync()
    except Exception as e:
        db.session.rollback()
        logger.warning('acs sync tag gagal: %s', e)


def refresh_tasks():
    """Segera setelah mengirim/membatalkan perintah: salin tugas yang masih berjalan atau dibatalkan,
    agar langsung tampil. Tugas selesai menunggu siklus penuh (lihat `_cycle`). Tidak melempar."""
    if not acs_remote.active():
        return
    try:
        with _LOCK:
            rows, _ = fetch_table('tasks', _cursors().get('tasks') or {})
            store_table('tasks', [r for r in rows if r.get('status') in ('queued', 'running', 'cancelled')])
    except Exception as e:  # perintah sudah terkirim; salinan menyusul di siklus berikutnya
        db.session.rollback()
        logger.warning('acs refresh tugas gagal: %s', e)


def run_cycle():
    """Satu siklus sinkronisasi. Tidak melempar; hasil disimpan di `status()`."""
    global _last_prune, _last_mirror
    if not acs_remote.active():
        return None
    counts, error = {}, None
    with _LOCK:
        try:
            try:
                _cycle(counts)
            except IdentityChanged:
                db.session.rollback()
                acs_identity.rebase()
                _put(CURSOR_KEY, '')
                _put(PRUNE_PENDING_KEY, '')
                db.session.commit()
                _cycle(counts)
            _sync_tags(counts)
            if time.time() - _last_mirror >= MIRROR_EVERY_S:
                _last_mirror = time.time()
                counts['removed'] = mirror_devices()
            _fix_sequences()
            if time.time() - _last_prune > PRUNE_EVERY_S:
                _last_prune = time.time()
                prune_history()
        except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
            db.session.rollback()
            error = str(e)
        except Exception as e:  # kegagalan data: jangan hentikan poller
            db.session.rollback()
            logger.warning('acs sync gagal: %s', e)
            error = f'{e.__class__.__name__}: {str(e)[:160]}'
        st = {'at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), 'ok': error is None,
              'error': error, 'counts': counts}
        _put(STATUS_KEY, json.dumps(st))
        db.session.commit()
    return st
