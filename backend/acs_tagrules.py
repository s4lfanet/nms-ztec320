"""Aturan tag otomatis Native ACS (setara "preset auto-tag" ala GenieACS, tanpa skrip).

Aturan = {tag, field, op, value}; modem yang cocok mendapat tag itu. Hanya MENAMBAH tag (tidak pernah menghapus atau
menimpa tag buatan operator) dan hanya menyentuh tabel `acs_device_tag` milik NMS — tidak ada yang dikirim ke modem.
Dijalankan berkala oleh poller dan saat tombol "Terapkan sekarang" ditekan.
"""
import json
from datetime import datetime, timezone

from sqlalchemy import func

from models import AcsDevice, AcsDeviceTag, SystemConfig, db

KEY = 'acs_tag_rules'
MAX_RULES = 30
FIELDS = {'manufacturer': AcsDevice.manufacturer, 'oui': AcsDevice.oui,
          'product_class': AcsDevice.product_class, 'model_name': AcsDevice.model_name}
OPS = ('equals', 'contains')
CREATED_BY = 'nms-rule'


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def load():
    row = SystemConfig.query.filter_by(key=KEY).first()
    try:
        v = json.loads(row.value) if row and row.value else []
    except ValueError:
        return []
    return [r for r in v if isinstance(r, dict)][:MAX_RULES]


def validate(raw, norm_tags):
    """→ (aturan bersih, galat). `norm_tags` = fungsi normalisasi tag dari routes_acs_admin."""
    if not isinstance(raw, list):
        return None, 'rules harus berupa daftar'
    if len(raw) > MAX_RULES:
        return None, f'maksimal {MAX_RULES} aturan'
    out = []
    for r in raw:
        if not isinstance(r, dict):
            return None, 'setiap aturan harus objek'
        field, op = r.get('field'), r.get('op')
        value = str(r.get('value') or '').strip()
        if field not in FIELDS or op not in OPS:
            return None, 'field/op tidak dikenal'
        if not value or len(value) > 64:
            return None, 'nilai aturan wajib diisi (maks 64 karakter)'
        tags, err = norm_tags([r.get('tag')])
        if err or len(tags) != 1:
            return None, err or 'tag aturan wajib diisi'
        out.append({'tag': tags[0], 'field': field, 'op': op, 'value': value})
    return out, None


def save(rules):
    row = SystemConfig.query.filter_by(key=KEY).first()
    if row is None:
        row = SystemConfig(key=KEY, value='')
        db.session.add(row)
    row.value = json.dumps(rules)
    db.session.commit()


def _like_escape(s):
    return s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def apply(rules=None, max_tags=20):
    """Terapkan aturan ke semua modem yang cocok dan belum bertag itu. → jumlah tag yang ditambahkan."""
    rules = load() if rules is None else rules
    added = 0
    for r in rules:
        col = FIELDS.get(r.get('field'))
        if col is None:
            continue
        v = str(r.get('value') or '')
        cond = (func.lower(col) == v.lower()) if r.get('op') == 'equals' else col.ilike(f'%{_like_escape(v)}%', escape='\\')
        have = db.session.query(AcsDeviceTag.device_id).filter(AcsDeviceTag.tag == r['tag'])
        count = (db.session.query(AcsDeviceTag.device_id, func.count(AcsDeviceTag.id).label('n'))
                 .group_by(AcsDeviceTag.device_id).subquery())
        q = (db.session.query(AcsDevice.id).outerjoin(count, count.c.device_id == AcsDevice.id)
             .filter(cond, AcsDevice.id.notin_(have), func.coalesce(count.c.n, 0) < max_tags))
        for (did,) in q.all():
            db.session.add(AcsDeviceTag(device_id=did, tag=r['tag'], created_at=_now(), created_by=CREATED_BY))
            added += 1
    if added:
        db.session.commit()
    return added


def run_cycle():
    n = apply()
    if n:
        from extensions import logger
        logger.info('acs tag rules: %s tag ditambahkan', n)
    return n
