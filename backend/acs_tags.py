"""Tag modem pada mode remote: Native ACS adalah sumber kebenaran, NMS menyimpan salinannya.

Perubahan dari NMS dikirim ke ACS lebih dulu. Tag yang baru ada di NMS (sebelum sinkron tag, sesudah server
ACS berganti, atau sesudah modem mendaftar ulang) dikirim sekali ke ACS sebelum salinan dicocokkan, supaya
tidak hilang.
"""
import json
from datetime import datetime, timezone
from urllib.parse import quote

import acs_client
from models import AcsDevice, AcsDeviceTag, SystemConfig, db

PUSH_KEY = 'acs_tags_push'      # device_key yang tagnya masih harus dikirim ke ACS
SERVER_KEY = 'acs_tags_server'  # server yang sudah menerima tag lama NMS
PAGE = 1000


def _get(key):
    row = SystemConfig.query.filter_by(key=key).first()
    return row.value if row and row.value else ''


def _put(key, value):
    row = SystemConfig.query.filter_by(key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(SystemConfig(key=key, value=value))


def _pending():
    try:
        return set(json.loads(_get(PUSH_KEY) or '[]'))
    except ValueError:
        return set()


def queue(keys):
    """Tandai tag modem ini untuk dikirim ke ACS. Pemanggil melakukan commit."""
    if keys:
        _put(PUSH_KEY, json.dumps(sorted(_pending() | set(keys))))


def change(device_keys, add, remove):
    """Tambah/hapus tag di ACS."""
    if device_keys:
        acs_client._call('POST', '/api/v1/tags', {'devices': list(device_keys), 'add': add, 'remove': remove})


def replace(device_key, tags):
    """Ganti seluruh tag satu modem di ACS."""
    acs_client._call('PUT', f'/api/v1/devices/{quote(device_key, safe="")}/tags', {'tags': tags})


def push_pending():
    """Kirim tag yang baru ada di NMS. Hanya menambah, tidak menghapus tag di ACS."""
    keys = _pending()
    if not keys:
        return
    by_tag = {}
    rows = (db.session.query(AcsDevice.device_key, AcsDeviceTag.tag)
            .join(AcsDeviceTag, AcsDeviceTag.device_id == AcsDevice.id))
    for key, tag in rows:
        if key in keys:
            by_tag.setdefault(tag, []).append(key)
    for tag, devices in sorted(by_tag.items()):
        for i in range(0, len(devices), PAGE):
            change(devices[i:i + PAGE], [tag], [])
    _put(PUSH_KEY, '')
    db.session.commit()


def _remote():
    """{device_key: {tag}} seluruh modem di ACS."""
    out, page = {}, 1
    while True:
        data = acs_client._call('GET', f'/api/v1/devices?per_page={PAGE}&page={page}',
                                timeout=acs_client.SYNC_TIMEOUT)
        rows = data.get('devices') or []
        for r in rows:
            out[r.get('device_key')] = set(r.get('tags') or [])
        if len(rows) < PAGE:
            return out
        page += 1


def sync():
    """Kirim tag tertunda lalu samakan salinan dengan ACS. Mengembalikan jumlah tag yang berubah."""
    server = acs_client.base_url()
    if _get(SERVER_KEY) != server:
        queue([k for (k,) in db.session.query(AcsDevice.device_key)
               .join(AcsDeviceTag, AcsDeviceTag.device_id == AcsDevice.id).distinct()])
        _put(SERVER_KEY, server)
        db.session.commit()
    push_pending()
    remote = _remote()
    ids = dict(db.session.query(AcsDevice.device_key, AcsDevice.id))
    local = {}
    for t in AcsDeviceTag.query.all():
        local.setdefault(t.device_id, {})[t.tag] = t
    now, changed = datetime.now(timezone.utc).replace(tzinfo=None), 0
    for key, tags in remote.items():
        did = ids.get(key)
        if did is None:
            continue
        have = local.get(did, {})
        for tag in tags - set(have):
            db.session.add(AcsDeviceTag(device_id=did, tag=tag, created_at=now, created_by='acs'))
            changed += 1
        for tag in set(have) - tags:
            db.session.delete(have[tag])
            changed += 1
    db.session.commit()
    return changed
