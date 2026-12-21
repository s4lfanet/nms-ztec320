"""Sinkronisasi salinan data ACS terpisah (mode remote) ke tabel `acs_*` lokal.

ACS terpisah adalah sumber kebenaran dan pemberi `id`. NMS menyimpan salinan baca dengan `id` yang sama
(`GET /api/v1/sync/{tabel}` di native-acs-rust ≥ 0.3.0) sehingga modul NMS yang membaca `acs_*` dan tabel NMS
yang merujuk `acs_devices.id` tidak perlu berubah. Urutan induk → anak; upsert menurut `id`; baris yang
bentrok pada kunci unik tetapi ber-`id` lain (sisa ACS lokal lama) dihapus dulu agar salinan konsisten.
Kursor `since` = `server_time` ACS pada siklus sebelumnya dikurangi tumpang-tindih; tabel append-only
(`events`, `attempts`) memakai `after_id`. Penghapusan baris di ACS (retensi) tidak ikut disalin.
"""
import json
from datetime import datetime, timedelta, timezone

import acs_client
import acs_remote
from extensions import logger
from models import (AcsDevice, AcsDeviceEvent, AcsDeviceState, AcsParameter, AcsTask, AcsTaskAttempt,
                    SystemConfig, db)

PAGE = 1000
OVERLAP_S = 120
STATUS_KEY = 'acs_sync_status'
CURSOR_KEY = 'acs_sync_cursor'
MAX_PAGES = 200  # 200k baris per tabel per siklus; sisanya siklus berikutnya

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
        if obj is None and uniq and all(data.get(c) is not None for c in uniq):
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


def sync_table(table, cursor):
    """Tarik satu tabel sampai habis. Mengembalikan (jumlah, kursor_baru)."""
    since = cursor.get('since')
    after_id = int(cursor.get('after_id') or 0)
    total, offset, server_time, max_id = 0, 0, None, after_id
    for _ in range(MAX_PAGES):
        page = acs_client.sync_get(table, since=None if table in APPEND_ONLY else since,
                                   after_id=after_id if table in APPEND_ONLY else 0,
                                   limit=PAGE, offset=offset)
        rows = page.get('rows') or []
        server_time = server_time or page.get('server_time')
        total += upsert_rows(table, rows)
        db.session.commit()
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
    return total, new


def _fix_sequences():
    """PostgreSQL: setelah insert ber-id eksplisit, sejajarkan urutan id."""
    if db.engine.dialect.name != 'postgresql':
        return
    for model, _ in TABLES.values():
        t = model.__tablename__
        db.session.execute(db.text(
            f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE((SELECT MAX(id) FROM {t}), 1))"))
    db.session.commit()


def run_cycle():
    """Satu siklus sinkronisasi. Tidak melempar; hasil disimpan di `status()`."""
    if not acs_remote.active():
        return None
    cursors = _cursors()
    counts, error = {}, None
    try:
        for t in ORDER:
            n, cursors[t] = sync_table(t, cursors.get(t) or {})
            counts[t] = n
            _put(CURSOR_KEY, json.dumps(cursors))
            db.session.commit()
        _fix_sequences()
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
