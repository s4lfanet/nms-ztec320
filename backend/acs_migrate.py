"""Migrasi satu kali: salin data ACS lokal NMS ke ACS terpisah (mode remote), `id` dipertahankan.

Aman diulang (upsert ber-id di sisi ACS) dan tidak mengubah/menghapus data lokal NMS — data lokal tetap
menjadi salinan baca yang sama persis dengan yang akan disinkronkan balik, jadi `device_id` di tabel NMS
tetap valid. Setelah migrasi, modem harus diarahkan ke URL ACS baru (di luar cakupan NMS), dan ACS baru
harus memakai `CREDENTIAL_ENCRYPTION_KEY`/`SECRET_KEY` yang sama bila ada payload tugas terenkripsi.
"""
import json

import acs_client
import acs_identity
import acs_remote
from acs_sync import ORDER, TABLES
from extensions import logger

BATCH = 500
MAX_BYTES = 900_000  # ACS menolak badan permintaan > 1 MiB (ACS_MAX_BODY_BYTES bawaan)


def _fmt(v):
    from datetime import datetime
    if isinstance(v, datetime):
        return v.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(v, bool):
        return int(v)
    return v


def _rows(model, after_id):
    return model.query.filter(model.id > after_id).order_by(model.id).limit(BATCH).all()


def _chunks(rows):
    """Potong satu batch agar tiap kiriman tetap di bawah batas ukuran ACS."""
    chunk, size = [], 0
    for r in rows:
        n = len(json.dumps(r)) + 1
        if chunk and size + n > MAX_BYTES:
            yield chunk
            chunk, size = [], 0
        chunk.append(r)
        size += n
    if chunk:
        yield chunk


def _remote_conflicts():
    """True bila ACS tujuan sudah berisi modem yang `id`-nya bentrok dengan data lokal (akan tertimpa)."""
    offset = 0
    while True:
        rows = acs_client.sync_get('devices', since=None, after_id=0, limit=BATCH, offset=offset).get('rows') or []
        if acs_identity.conflicts(rows):
            return True
        if len(rows) < BATCH:
            return False
        offset += BATCH


def run():
    """Kirim semua tabel (devices → attempts). Mengembalikan {'ok', 'sent', 'remote_total', 'local_total', 'error'}."""
    if not acs_remote.active():
        return {'ok': False, 'error': 'mode ACS terpisah belum aktif (isi URL + token dan simpan dulu)'}
    sent = {}
    try:
        acs_client.overview()  # gagal cepat bila ACS tidak terjangkau / token salah
        if _remote_conflicts():
            return {'ok': False, 'sent': sent, 'error': 'ACS tujuan sudah berisi modem lain dengan id yang sama; '
                    'migrasi dibatalkan agar datanya tidak tertimpa. Pakai ACS dengan database kosong.'}
        for t in ORDER:
            model = TABLES[t][0]
            cols = [c.name for c in model.__table__.columns]
            n, last = 0, 0
            while True:
                batch = _rows(model, last)
                if not batch:
                    break
                for part in _chunks([{c: _fmt(getattr(o, c)) for c in cols} for o in batch]):
                    acs_client.sync_post(t, part)
                n += len(batch)
                last = batch[-1].id
            sent[t] = n
        from models import AcsDevice
        remote_total = (acs_client.overview().get('devices') or {}).get('total')
        return {'ok': True, 'sent': sent, 'local_total': AcsDevice.query.count(), 'remote_total': remote_total}
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        logger.warning('acs migrasi gagal: %s', e)
        return {'ok': False, 'sent': sent, 'error': str(e)}
