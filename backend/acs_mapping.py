"""Pemetaan ONU (inventaris OLT) ↔ perangkat Native ACS (`acs_devices`).

Tingkat keyakinan (dari bukti terkuat):

* ``exact``    — serial TR-069 = serial GPON ONU setelah normalisasi (huruf besar,
                 tanpa pemisah, bentuk heksa ``48575443…`` = ASCII ``HWTC…``).
* ``high``     — MAC WAN/PPPoE modem = caller-id sesi PPPoE ONU, atau = serial
                 ONU EPON yang berupa MAC.
* ``possible`` — hanya username PPPoE sama, atau MAC selisih 1 oktet terakhir.
                 TIDAK ditautkan otomatis; ditampilkan untuk ditinjau.
* ``ambiguous``— bukti terkuat cocok ke lebih dari satu ONU (atau beberapa
                 perangkat menunjuk ONU yang sama). Tidak ditautkan.

Aturan: hanya ``exact``/``high`` yang ditautkan otomatis, satu ONU ↔ satu
perangkat. Tautan manual (``pinned``) tidak pernah diubah otomatis. Tautan
otomatis yang buktinya hilang ditandai ``stale`` — tidak dihapus diam-diam;
tautan baru hanya menggantikannya bila buktinya ``exact``/``high``. IP tidak
pernah dipakai sebagai identitas. Semua perubahan dicatat di ``acs_map_history``.
"""
import re
from collections import defaultdict
from datetime import datetime, timezone

from models import (AcsDevice, AcsDeviceMap, AcsMapHistory, AcsParameter, ONU, OnuLinkState, db)

AUTO = ('exact', 'high')
RANK = {'exact': 3, 'high': 2, 'possible': 1}

_HEX_RE = re.compile(r'^[0-9A-F]+$')
_MAC_PARAM_RE = re.compile(
    r'(WANPPPConnection|WANIPConnection|PPP\.Interface|IP\.Interface|Ethernet\.Interface|Ethernet\.Link)\.\d+\.MACAddress$')
_USER_PARAM_RE = re.compile(r'(WANPPPConnection|PPP\.Interface)\.\d+\.Username$')


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def normalize_serial(sn):
    """Bentuk kanonik serial GPON: ``VVVVXXXXXXXX`` (4 huruf vendor + 8 heksa).

    ``48575443ABCD1234`` → ``HWTCABCD1234``; ``zteg-c8a1b2c3`` → ``ZTEGC8A1B2C3``.
    Serial lain dikembalikan huruf besar tanpa spasi/pemisah."""
    s = re.sub(r'[\s:\-_.]', '', (sn or '')).upper()
    if len(s) == 16 and _HEX_RE.match(s):
        try:
            vendor = bytes.fromhex(s[:8]).decode('ascii')
        except (ValueError, UnicodeDecodeError):
            vendor = ''
        if len(vendor) == 4 and vendor.isalpha():
            return vendor.upper() + s[8:]
    return s


def normalize_mac(v):
    h = re.sub(r'[^0-9a-fA-F]', '', v or '').lower()
    return h if len(h) == 12 and h != '000000000000' else ''


def _mac_near(a, b):
    """MAC sama kecuali selisih 1 pada oktet terakhir (pola umum WAN vs PON)."""
    return a[:10] == b[:10] and abs(int(a[10:], 16) - int(b[10:], 16)) == 1


def device_evidence(device, params):
    """Bukti dari perangkat ACS: serial, MAC WAN, username PPPoE (dari parameter tersimpan)."""
    macs, users = set(), set()
    for p in params:
        if _MAC_PARAM_RE.search(p.path):
            m = normalize_mac(p.value)
            if m:
                macs.add(m)
        elif _USER_PARAM_RE.search(p.path) and p.value.strip():
            users.add(p.value.strip().lower())
    return {'serial': normalize_serial(device.serial_number), 'macs': macs, 'users': users}


class OnuIndex:
    """Indeks ONU untuk pencocokan cepat (satu kali per rekonsiliasi)."""

    def __init__(self):
        self.by_serial = defaultdict(set)
        self.by_mac = defaultdict(set)
        self.by_user = defaultdict(set)
        self.by_mac_prefix = defaultdict(set)  # 5 oktet pertama → MAC lengkap (untuk ±1)
        for onu_id, sn, pppoe in db.session.query(ONU.id, ONU.serial_number, ONU.pppoe):
            n = normalize_serial(sn)
            if n:
                self.by_serial[n].add(onu_id)
            m = normalize_mac(sn)  # ONU EPON: serial = MAC
            if m:
                self.by_mac[m].add(onu_id)
            if pppoe and pppoe.strip():
                self.by_user[pppoe.strip().lower()].add(onu_id)
        for onu_id, caller, user in db.session.query(OnuLinkState.onu_id, OnuLinkState.caller_id, OnuLinkState.pppoe_user):
            m = normalize_mac(caller)
            if m:
                self.by_mac[m].add(onu_id)
            if user and user.strip():
                self.by_user[user.strip().lower()].add(onu_id)
        for m in self.by_mac:
            self.by_mac_prefix[m[:10]].add(m)


def evaluate(ev, idx):
    """Klasifikasi satu perangkat → (classification, onu_id|None, candidates).

    candidates: [{onu_id, confidence, reason}] terurut dari bukti terkuat."""
    cands = {}

    def add(onu_ids, conf, reason):
        for oid in onu_ids:
            cur = cands.get(oid)
            if cur is None or RANK[conf] > RANK[cur['confidence']]:
                cands[oid] = {'onu_id': oid, 'confidence': conf, 'reason': reason}

    if ev['serial']:
        add(idx.by_serial.get(ev['serial'], ()), 'exact', f"serial {ev['serial']}")
    for m in ev['macs']:
        add(idx.by_mac.get(m, ()), 'high', f'MAC {m}')
        for other in idx.by_mac_prefix.get(m[:10], ()):
            if _mac_near(m, other):
                add(idx.by_mac[other], 'possible', f'MAC {m} ≈ {other}')
    for u in ev['users']:
        add(idx.by_user.get(u, ()), 'possible', f'PPPoE {u}')

    ordered = sorted(cands.values(), key=lambda c: (-RANK[c['confidence']], c['onu_id']))
    if not ordered:
        return 'unmapped', None, []
    best = ordered[0]['confidence']
    top = [c for c in ordered if c['confidence'] == best]
    if len(top) > 1:
        return 'ambiguous', None, ordered
    if best in AUTO:
        return best, top[0]['onu_id'], ordered
    return 'possible', None, ordered


def _history(onu_id, device_key, action, confidence=None, by_user=None, note=None):
    db.session.add(AcsMapHistory(onu_id=onu_id, device_key=device_key, action=action, confidence=confidence,
                                 by_user=by_user, note=(note or '')[:256] or None, at=_now()))


def _params_by_device(device_ids):
    out = defaultdict(list)
    if not device_ids:
        return out
    q = AcsParameter.query.filter(AcsParameter.device_id.in_(device_ids), AcsParameter.secret.is_(False))
    for p in q:
        out[p.device_id].append(p)
    return out


def reconcile_all(by_user=None):
    """Mencocokkan semua perangkat ACS ke ONU. Idempoten. Mengembalikan ringkasan."""
    idx = OnuIndex()
    devices = AcsDevice.query.all()
    params = _params_by_device([d.id for d in devices])
    # Tautan ke ONU yang sudah dihapus (mis. register ulang/hapus lewat sinkron) → lepaskan, jangan dibiarkan menggantung.
    live = {i for (i,) in db.session.query(ONU.id)}
    for m in AcsDeviceMap.query.all():
        if m.onu_id not in live:
            _history(m.onu_id, _device_key(m.device_id), 'unlink', m.confidence, by_user, 'ONU sudah dihapus')
            db.session.delete(m)
    db.session.flush()
    maps = {m.device_id: m for m in AcsDeviceMap.query.all()}
    onu_taken = {m.onu_id: m for m in maps.values()}
    now = _now()
    stats = defaultdict(int)

    results = {}
    for d in devices:
        results[d.id] = evaluate(device_evidence(d, params.get(d.id, [])), idx)

    # Beberapa perangkat yang sama-sama yakin menunjuk ONU yang sama → semuanya ambigu.
    claims = defaultdict(list)
    for dev_id, (cls, onu_id, _) in results.items():
        if cls in AUTO:
            claims[onu_id].append(dev_id)
    contested = {oid for oid, devs in claims.items() if len(devs) > 1}

    by_id = {d.id: d for d in devices}
    for dev_id, (cls, onu_id, _) in results.items():
        d = by_id[dev_id]
        if cls in AUTO and onu_id in contested:
            cls, onu_id = 'ambiguous', None
        current = maps.get(dev_id)

        if current is not None:
            if current.pinned:
                stats['manual'] += 1
                continue
            if cls in AUTO and onu_id == current.onu_id:
                current.checked_at = now
                current.confidence = cls
                if current.stale:
                    current.stale = False
                    _history(current.onu_id, d.device_key, 'restore', cls, by_user, 'bukti kembali cocok')
                stats['kept'] += 1
                continue
            if not current.stale:
                current.stale = True
                current.checked_at = now
                _history(current.onu_id, d.device_key, 'stale', current.confidence, by_user,
                         'bukti tidak lagi cocok' if cls == 'unmapped' else f'bukti sekarang: {cls}')
                stats['stale'] += 1
            if not (cls in AUTO and onu_id != current.onu_id):
                continue
            # Bukti kuat menunjuk ONU lain: lepaskan tautan basi, lanjut menautkan di bawah.
            _history(current.onu_id, d.device_key, 'unlink', current.confidence, by_user, 'diganti tautan baru')
            onu_taken.pop(current.onu_id, None)
            db.session.delete(current)
            db.session.flush()
            maps.pop(dev_id, None)

        if cls not in AUTO:
            stats[cls] += 1
            continue
        holder = onu_taken.get(onu_id)
        if holder is not None:
            if holder.pinned or not holder.stale:
                # ONU sudah tertaut kuat ke perangkat lain → jangan rebut; tampilkan sebagai konflik.
                stats['conflict'] += 1
                continue
            old_key = _device_key(holder.device_id)
            _history(onu_id, old_key, 'replace', holder.confidence, by_user, f'diganti {d.device_key}')
            maps.pop(holder.device_id, None)
            db.session.delete(holder)
            db.session.flush()
        reason = next((c['reason'] for c in results[dev_id][2] if c['onu_id'] == onu_id), '')
        m = AcsDeviceMap(onu_id=onu_id, device_id=dev_id, confidence=cls, reason=reason[:256], pinned=False,
                         stale=False, linked_at=now, linked_by=by_user, checked_at=now)
        db.session.add(m)
        maps[dev_id] = m
        onu_taken[onu_id] = m
        _history(onu_id, d.device_key, 'link', cls, by_user, reason)
        stats['linked'] += 1
    db.session.commit()
    stats['devices'] = len(devices)
    return dict(stats)


def _device_key(device_id):
    d = db.session.get(AcsDevice, device_id)
    return d.device_key if d else f'#{device_id}'


class MapConflict(Exception):
    pass


def manual_link(device_id, onu_id, by_user, replace=False):
    """Tautan manual (pinned). Konflik → MapConflict kecuali ``replace``."""
    d = db.session.get(AcsDevice, device_id)
    onu = db.session.get(ONU, onu_id)
    if d is None or onu is None:
        raise LookupError('perangkat atau ONU tidak ditemukan')
    by_dev = AcsDeviceMap.query.filter_by(device_id=device_id).first()
    by_onu = AcsDeviceMap.query.filter_by(onu_id=onu_id).first()
    if by_dev is not None and by_dev is by_onu:
        if not by_dev.pinned:
            by_dev.pinned, by_dev.confidence, by_dev.stale = True, 'manual', False
            by_dev.linked_by, by_dev.checked_at = by_user, _now()
            _history(onu_id, d.device_key, 'link', 'manual', by_user, 'dikunci manual')
            db.session.commit()
        return by_dev
    others = [m for m in (by_dev, by_onu) if m is not None]
    if others and not replace:
        raise MapConflict('ONU atau perangkat sudah tertaut ke pasangan lain; ganti tautan lama?')
    for m in others:
        _history(m.onu_id, _device_key(m.device_id), 'replace', m.confidence, by_user, 'diganti tautan manual')
        db.session.delete(m)
    db.session.flush()
    m = AcsDeviceMap(onu_id=onu_id, device_id=device_id, confidence='manual', reason='ditautkan manual',
                     pinned=True, stale=False, linked_at=_now(), linked_by=by_user, checked_at=_now())
    db.session.add(m)
    _history(onu_id, d.device_key, 'link', 'manual', by_user, 'tautan manual')
    db.session.commit()
    return m


def unlink(onu_id, by_user):
    m = AcsDeviceMap.query.filter_by(onu_id=onu_id).first()
    if m is None:
        return False
    _history(onu_id, _device_key(m.device_id), 'unlink', m.confidence, by_user, 'dilepas manual')
    db.session.delete(m)
    db.session.commit()
    return True


def candidates_for_onu(onu_id, idx=None):
    """Perangkat ACS yang buktinya menunjuk ONU ini (untuk ONU yang belum tertaut)."""
    idx = idx or OnuIndex()
    devices = AcsDevice.query.all()
    params = _params_by_device([d.id for d in devices])
    out = []
    for d in devices:
        _, _, cands = evaluate(device_evidence(d, params.get(d.id, [])), idx)
        for c in cands:
            if c['onu_id'] == onu_id:
                out.append({'device_id': d.id, 'device_key': d.device_key, 'confidence': c['confidence'],
                            'reason': c['reason']})
    out.sort(key=lambda c: -RANK[c['confidence']])
    return out
