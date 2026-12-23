"""Identitas modem saat server ACS dipasang ulang, diganti, atau dipulihkan dari cadangan.

`id` perangkat hanya berlaku di satu database ACS; identitas tetap adalah `device_key`. Data milik NMS
(tautan ONU, label, tag, login Connection Request) dirujuk lewat `id`, jadi bila sebuah `id` tiba-tiba
menunjuk modem lain, data itu disimpan menurut `device_key`, salinan lama dibuang, lalu dipasang lagi
saat modem yang sama muncul di server baru.
"""
import json
from datetime import datetime, timezone

from extensions import logger
from models import (AcsConfigChange, AcsDevice, AcsDeviceCr, AcsDeviceEvent, AcsDeviceLabel, AcsDeviceMap,
                    AcsDeviceState, AcsDeviceTag, AcsFaultAck, AcsParameter, AcsTask, AcsTaskAttempt, ONU,
                    SystemConfig, db)

PARKED_KEY = 'acs_parked_meta'


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parked():
    row = SystemConfig.query.filter_by(key=PARKED_KEY).first()
    try:
        return json.loads(row.value) if row and row.value else {}
    except ValueError:
        return {}


def _save(data):
    row = SystemConfig.query.filter_by(key=PARKED_KEY).first()
    if row is None:
        row = SystemConfig(key=PARKED_KEY)
        db.session.add(row)
    row.value = json.dumps(data) if data else ''


def conflicts(rows):
    """True bila baris perangkat dari ACS tidak cocok dengan salinan lokal (id sama, modem lain, atau sebaliknya)."""
    ids = {r['id']: r.get('device_key') for r in rows if r.get('id') is not None}
    if not ids:
        return False
    for d in AcsDevice.query.filter(AcsDevice.id.in_(list(ids))):
        if d.device_key != ids[d.id]:
            return True
    keys = {k: i for i, k in ids.items() if k}
    return any(d.id != keys[d.device_key] for d in AcsDevice.query.filter(AcsDevice.device_key.in_(list(keys))))


def rebase():
    """Simpan data NMS menurut `device_key`, lalu kosongkan salinan lama. Pemanggil melakukan commit."""
    import onu_config
    store = parked()
    keys = dict(db.session.query(AcsDevice.id, AcsDevice.device_key))
    for did, key in keys.items():
        m = {}
        label = AcsDeviceLabel.query.filter_by(device_id=did).first()
        if label:
            m['label'] = label.label
        tags = [t.tag for t in AcsDeviceTag.query.filter_by(device_id=did)]
        if tags:
            m['tags'] = tags
        cr = AcsDeviceCr.query.filter_by(device_id=did).first()
        if cr:
            m['cr'] = [cr.username, cr._password_enc]  # tetap terenkripsi
        mp = AcsDeviceMap.query.filter_by(device_id=did).first()
        if mp:
            m['map'] = [mp.onu_id, mp.confidence, mp.reason, bool(mp.pinned), mp.linked_by]
        if m:
            store[key] = m
    for ch in AcsConfigChange.query.all():
        if ch.status == 'pending':
            ch.status, ch.detail, ch.finished_at = 'unknown', 'server ACS berganti sebelum hasil diterima', _now()
            onu_config.release(ch.onu_id, 'acs', ref=ch.id)
        ch.device_id, ch.spv_task_id, ch.verify_task_id = 0, None, None
    for model in (AcsDeviceMap, AcsDeviceLabel, AcsDeviceTag, AcsDeviceCr, AcsFaultAck, AcsTaskAttempt, AcsTask,
                  AcsDeviceEvent, AcsDeviceState, AcsParameter, AcsDevice):
        model.query.delete(synchronize_session=False)
    _save(store)
    db.session.flush()
    gone = (AcsDevice, AcsParameter, AcsDeviceState, AcsDeviceEvent, AcsTask, AcsTaskAttempt, AcsDeviceMap,
            AcsDeviceLabel, AcsDeviceTag, AcsDeviceCr, AcsFaultAck)
    for obj in list(db.session.identity_map.values()):
        if isinstance(obj, gone):
            db.session.expunge(obj)  # id yang sama akan dipakai modem lain
    logger.warning('acs: server ACS berbeda dari salinan lokal; salinan dibuat ulang (%d modem berdata disimpan)',
                   len(store))


def restore():
    """Pasang lagi data NMS untuk modem yang sudah muncul. Pemanggil melakukan commit."""
    store = parked()
    if not store:
        return 0
    found = AcsDevice.query.filter(AcsDevice.device_key.in_(list(store))).all()
    for d in found:
        m = store.pop(d.device_key)
        now = _now()
        if m.get('label') and not AcsDeviceLabel.query.filter_by(device_id=d.id).first():
            db.session.add(AcsDeviceLabel(device_id=d.id, label=m['label'], updated_at=now))
        for tag in m.get('tags') or []:
            if not AcsDeviceTag.query.filter_by(device_id=d.id, tag=tag).first():
                db.session.add(AcsDeviceTag(device_id=d.id, tag=tag, created_at=now))
        if m.get('cr') and not AcsDeviceCr.query.filter_by(device_id=d.id).first():
            cr = AcsDeviceCr(device_id=d.id, username=m['cr'][0], updated_at=now)
            cr._password_enc = m['cr'][1]
            db.session.add(cr)
        if m.get('map'):
            onu_id, confidence, reason, pinned, by = m['map']
            taken = AcsDeviceMap.query.filter((AcsDeviceMap.onu_id == onu_id) | (AcsDeviceMap.device_id == d.id)).first()
            if not taken and db.session.get(ONU, onu_id) is not None:
                db.session.add(AcsDeviceMap(device_id=d.id, onu_id=onu_id, confidence=confidence, reason=reason,
                                            pinned=pinned, stale=False, linked_at=now, linked_by=by))
        db.session.flush()
    _save(store)
    return len(found)
