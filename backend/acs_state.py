"""Nilai ternormalisasi Native ACS (Phase 4) untuk dibaca NMS.

Tabel `acs_device_state` ditulis layanan ACS (Rust) dari parameter yang masuk lewat profil
vendor. Modul ini hanya membaca dan menambahkan umur/kebasian. Nilai dari OLT (SNMP/telnet)
tidak dicampur: pemanggil menampilkannya terpisah dengan sumbernya sendiri.
"""
from datetime import datetime, timezone

from helpers import utc_iso
from models import AcsDeviceState, AcsParameter

DEFAULT_INFORM_S = 3600
# Batas bawah agar interval inform yang sangat pendek (uji) tidak membuat semua nilai "basi".
MIN_STALE_S = 600

# Urutan tampilan; domain lain (bila ada) di belakang.
ORDER = ('optical.rx_power', 'optical.tx_power', 'optical.temperature',
         'wan.status', 'wan.ip', 'wan.pppoe_username',
         'wifi.ssid_24', 'wifi.enabled_24', 'wifi.clients_24',
         'wifi.ssid_5', 'wifi.enabled_5', 'wifi.clients_5',
         'lan.hosts', 'device.uptime')


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def inform_interval(device_id):
    """PeriodicInformInterval terakhir yang dilaporkan perangkat (detik) atau None."""
    p = (AcsParameter.query.filter(AcsParameter.device_id == device_id,
                                   AcsParameter.path.like('%ManagementServer.PeriodicInformInterval'))
         .first())
    try:
        v = int(p.value) if p else 0
    except (TypeError, ValueError):
        v = 0
    return v if v > 0 else None


def device_state(device_id, now=None):
    """Daftar nilai ternormalisasi + umur. `stale` = lebih tua dari 2× interval inform."""
    now = now or _now()
    interval = inform_interval(device_id)
    limit = max(2 * (interval or DEFAULT_INFORM_S), MIN_STALE_S)
    rows = AcsDeviceState.query.filter_by(device_id=device_id).all()
    rank = {d: i for i, d in enumerate(ORDER)}
    rows.sort(key=lambda r: (rank.get(r.domain, len(ORDER)), r.domain))
    out = []
    for r in rows:
        age = max(0, int((now - r.updated_at).total_seconds())) if r.updated_at else None
        out.append({
            'domain': r.domain, 'value': r.value, 'unit': r.unit, 'valid': bool(r.valid),
            'note': r.note, 'raw_value': r.raw_value, 'raw_path': r.raw_path, 'encoding': r.encoding,
            'profile_key': r.profile_key, 'profile_version': r.profile_version,
            'updated_at': utc_iso(r.updated_at), 'age_seconds': age,
            'stale': age is not None and age > limit,
        })
    return {'items': out, 'inform_interval': interval, 'stale_after_seconds': limit}


def values(device_id):
    """{domain: nilai} untuk yang valid dan tidak basi (dipakai diagnosis & AI)."""
    st = device_state(device_id)
    return {i['domain']: i['value'] for i in st['items'] if i['valid'] and not i['stale']}
