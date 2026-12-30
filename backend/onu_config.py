"""Hibrida OMCI/ACS (Phase 9): kunci per ONU, kepemilikan domain, perubahan via Native ACS
dengan verifikasi baca-ulang.

Aturan hibrida OMCI/ACS:
- Satu operasi konfigurasi per ONU pada satu waktu, apa pun metodenya (409 bila terkunci).
- Domain (wifi/lan/wan) punya pemilik = metode terakhir yang berhasil mengubahnya. Mengubah
  lewat metode lain butuh konfirmasi eksplisit (`override_owner`).
- Tidak ada fallback otomatis ACS → OMCI. Hasil tak pasti tetap `unknown`, bukan gagal.
- Path TR-069 untuk perubahan diturunkan server dari parameter yang dilaporkan modem; klien
  hanya memilih kunci dari daftar yang server berikan.
- Nilai rahasia tidak pernah disimpan di tabel ini maupun di log.
"""
import functools
import json
import re
from datetime import datetime, timedelta, timezone

from flask import jsonify, request
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from models import (AcsConfigChange, AcsDeviceState, AcsParameter, AcsTask, OnuConfigLock,
                    OnuConfigOwner, db)

OMCI_TTL_S = 180
IN_FLIGHT_S = 60
ACS_TTL_MIN_S = 15 * 60
ACS_TTL_MAX_S = 6 * 3600
TERMINAL = ('verified', 'applied', 'mismatch', 'failed', 'unknown', 'expired', 'cancelled')
CONTROL = re.compile(r'[\x00-\x1f\x7f]')


class Locked(Exception):
    def __init__(self, lock):
        super().__init__('ONU sedang dikonfigurasi')
        self.lock = lock


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _user():
    try:
        return getattr(current_user, 'username', None)
    except Exception:  # noqa: BLE001 — di luar konteks permintaan
        return None


# ---------------------------------------------------------------- kunci

def lock_dict(lk):
    if not lk:
        return None
    return {'method': lk.method, 'operation': lk.operation, 'holder': lk.holder, 'ref': lk.ref,
            'acquired_at': lk.acquired_at.isoformat() + 'Z', 'expires_at': lk.expires_at.isoformat() + 'Z'}


def current_lock(onu_id):
    """Kunci aktif (yang kedaluwarsa dibuang)."""
    lk = db.session.get(OnuConfigLock, onu_id)
    if lk and lk.expires_at <= _now():
        db.session.delete(lk)
        db.session.flush()
        return None
    return lk


def acquire(onu_id, method, operation, ttl_s, ref=None):
    """Ambil kunci atau lempar `Locked`. Memanggil `resolve_pending` dulu agar kunci ACS
    yang perubahannya sudah selesai tidak menghalangi."""
    resolve_pending(onu_id)
    lk = current_lock(onu_id)
    if lk:
        raise Locked(lk)
    now = _now()
    lk = OnuConfigLock(onu_id=onu_id, method=method, operation=operation[:64], holder=_user(), ref=ref,
                       acquired_at=now, expires_at=now + timedelta(seconds=ttl_s))
    db.session.add(lk)
    try:
        db.session.flush()
    except IntegrityError:  # diambil proses lain di antara cek dan tulis
        db.session.rollback()
        raise Locked(db.session.get(OnuConfigLock, onu_id))
    return lk


def release(onu_id, method=None, ref=None):
    lk = db.session.get(OnuConfigLock, onu_id)
    if lk and (method is None or lk.method == method) and (ref is None or lk.ref == ref):
        db.session.delete(lk)
        db.session.flush()  # tanpa flush, session.get() masih mengembalikan objek yang dihapus


def locked_response(lk):
    how = 'Native ACS' if lk.method == 'acs' else 'OMCI (CLI OLT)'
    return jsonify({'success': False, 'error_code': 'onu_locked', 'lock': lock_dict(lk),
                    'message': f'ONU sedang dikonfigurasi lewat {how} ({lk.operation}). '
                               f'Tunggu sampai selesai.'}), 409


# ---------------------------------------------------------------- pemilik

def owners(onu_id):
    return {o.domain: {'method': o.method, 'changed_at': o.changed_at.isoformat() + 'Z', 'changed_by': o.changed_by}
            for o in OnuConfigOwner.query.filter_by(onu_id=onu_id)}


def owner_of(onu_id, domain):
    o = OnuConfigOwner.query.filter_by(onu_id=onu_id, domain=domain).first()
    return o.method if o else None


def set_owner(onu_id, domain, method, by=None):
    # `_user()` bisa memuat ulang user dari database (autoflush), jadi dihitung sebelum
    # baris baru masuk sesi; kalau tidak, baris kosong ikut ter-flush (NOT NULL → 500).
    by = by or _user()
    o = OnuConfigOwner.query.filter_by(onu_id=onu_id, domain=domain).first()
    if o is None:
        o = OnuConfigOwner(onu_id=onu_id, domain=domain)
        db.session.add(o)
    o.method, o.changed_at, o.changed_by = method, _now(), by


def owner_conflict(onu_id, domain, method, override):
    """Respons 409 bila domain dimiliki metode lain dan pengguna belum mengonfirmasi."""
    cur = owner_of(onu_id, domain) if domain else None
    if cur and cur != method and not override:
        other = 'Native ACS' if cur == 'acs' else 'OMCI (CLI OLT)'
        return jsonify({'success': False, 'error_code': 'owner_conflict', 'domain': domain, 'owner': cur,
                        'message': f'Konfigurasi {domain} ONU ini terakhir diubah lewat {other}. '
                                   f'Mengubah lewat metode lain bisa saling menimpa — konfirmasi untuk lanjut.'}), 409
    return None


# ---------------------------------------------------------------- jalur OMCI

def omci_guard(domain_of):
    """Dekorator endpoint OMCI: kunci selama permintaan, cek pemilik, catat pemilik bila sukses.
    `domain_of(data)` → 'wifi'|'lan'|'wan'|None (None = kunci saja)."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(onu_id, *a, **kw):
            data = request.get_json(silent=True) or {}
            domain = domain_of(data) if request.method != 'DELETE' else domain_of({'_delete': True})
            conflict = owner_conflict(onu_id, domain, 'omci', bool(data.get('override_owner')))
            if conflict:
                return conflict
            try:
                acquire(onu_id, 'omci', f'{request.method} {request.path.rsplit("/", 1)[-1]}', OMCI_TTL_S)
                db.session.commit()
            except Locked as e:
                return locked_response(e.lock)
            try:
                resp = fn(onu_id, *a, **kw)
            finally:
                _release_safely(onu_id)
            res, status = (resp if isinstance(resp, tuple) else (resp, 200))[:2]
            body = res.get_json(silent=True) if hasattr(res, 'get_json') else None
            if domain and status == 200 and isinstance(body, dict) and body.get('success'):
                set_owner(onu_id, domain, 'omci')
                db.session.commit()
            return resp
        return wrapper
    return deco


def _release_safely(onu_id):
    """Lepas kunci OMCI. Pekerjaan endpoint yang sudah di-commit tidak disentuh; bila sesi
    dalam keadaan gagal, sesi dibersihkan dulu lalu kunci dilepas di transaksi baru."""
    try:
        release(onu_id, 'omci')
        db.session.commit()
    except Exception:  # noqa: BLE001
        db.session.rollback()
        release(onu_id, 'omci')
        db.session.commit()


# ---------------------------------------------------------------- penemuan path dari modem

def _params(device_id):
    return {p.path: p for p in AcsParameter.query.filter_by(device_id=device_id)}


def _band(text):
    t = (text or '').lower().replace(' ', '')
    if '5g' in t or t.startswith('5'):
        return '5GHz'
    if '2.4' in t or '2,4' in t or t.startswith('2'):
        return '2.4GHz'
    return None


def wlans(device_id, data_model):
    """WLAN yang dilaporkan modem: [{key, ssid, band, passphrase_path|None, enable_path|None}].
    `key` = path SSID; semua path berasal dari acs_parameters."""
    ps = _params(device_id)
    state = {s.domain: s.raw_path for s in AcsDeviceState.query.filter_by(device_id=device_id)}
    out = []
    if data_model == 'tr098':
        rx = re.compile(r'^(InternetGatewayDevice\.LANDevice\.\d+\.WLANConfiguration\.\d+\.)SSID$')
        for path in sorted(ps, key=_natural):
            m = rx.match(path)
            if not m:
                continue
            base = m.group(1)
            pp = next((base + c for c in ('PreSharedKey.1.KeyPassphrase', 'PreSharedKey.1.PreSharedKey', 'KeyPassphrase')
                       if base + c in ps), None)
            band = next((_band(p.value) for k, p in ps.items()
                         if k.startswith(base) and k.endswith('FrequencyBand') and '.' not in k[len(base):]), None)
            if not band:
                band = '2.4GHz' if state.get('wifi.ssid_24') == path else '5GHz' if state.get('wifi.ssid_5') == path else None
            out.append({'key': path, 'ssid': ps[path].value, 'band': band, 'passphrase_path': pp,
                        'enable_path': base + 'Enable' if base + 'Enable' in ps else None})
    elif data_model == 'tr181':
        rx = re.compile(r'^Device\.WiFi\.SSID\.(\d+)\.SSID$')
        refs = {p.value.rstrip('.'): k for k, p in ps.items() if re.match(r'^Device\.WiFi\.AccessPoint\.\d+\.SSIDReference$', k)}
        for path in sorted(ps, key=_natural):
            m = rx.match(path)
            if not m:
                continue
            n = m.group(1)
            ssid_obj = f'Device.WiFi.SSID.{n}'
            ap = refs.get(ssid_obj)
            ap_base = ap[:-len('SSIDReference')] if ap else f'Device.WiFi.AccessPoint.{n}.'
            pp = ap_base + 'Security.KeyPassphrase' if ap_base + 'Security.KeyPassphrase' in ps else None
            radio = (ps.get(f'{ssid_obj}.LowerLayers').value if ps.get(f'{ssid_obj}.LowerLayers') else '').rstrip('.')
            band = _band(ps[f'{radio}.OperatingFrequencyBand'].value) if radio and f'{radio}.OperatingFrequencyBand' in ps else None
            out.append({'key': path, 'ssid': ps[path].value, 'band': band, 'passphrase_path': pp,
                        'enable_path': f'{ssid_obj}.Enable' if f'{ssid_obj}.Enable' in ps else None})
    return out


def pppoe(device_id, data_model):
    """{username_path, username, password_path} atau None. Path Password = saudara Username."""
    ps = _params(device_id)
    st = AcsDeviceState.query.filter_by(device_id=device_id, domain='wan.pppoe_username').first()
    pat = (r'^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+\.WANPPPConnection\.\d+\.Username$'
           if data_model == 'tr098' else r'^Device\.PPP\.Interface\.\d+\.Username$')
    cands = [st.raw_path] if st and re.match(pat, st.raw_path or '') else []
    cands += sorted((k for k in ps if re.match(pat, k) and ps[k].value), key=_natural)
    for path in cands:
        if path in ps:
            return {'username_path': path, 'username': ps[path].value,
                    'password_path': path[:-len('Username')] + 'Password'}
    return None


def _natural(s):
    return [int(x) if x.isdigit() else x for x in s.split('.')]


# ---------------------------------------------------------------- perubahan via ACS

def validate_wifi(ssid, password):
    if ssid is not None and (not 1 <= len(ssid) <= 32 or CONTROL.search(ssid)):
        return 'SSID harus 1–32 karakter tanpa karakter kontrol'
    if password is not None and (not 8 <= len(password) <= 63 or CONTROL.search(password)):
        return 'Password WiFi harus 8–63 karakter'
    if ssid is None and password is None:
        return 'tidak ada yang diubah'
    return None


def validate_pppoe(username, password):
    if username is not None and (not 1 <= len(username) <= 64 or CONTROL.search(username) or ' ' in username):
        return 'Username PPPoE harus 1–64 karakter tanpa spasi'
    if password is not None and (not 1 <= len(password) <= 64 or CONTROL.search(password)):
        return 'Password PPPoE harus 1–64 karakter'
    if username is None and password is None:
        return 'tidak ada yang diubah'
    return None


def acs_lock_ttl(interval):
    return max(ACS_TTL_MIN_S, min(ACS_TTL_MAX_S, 2 * (interval or 3600)))


def change_dict(c):
    return {'id': c.id, 'domain': c.domain, 'status': c.status, 'detail': c.detail,
            'expected': json.loads(c.expected or '{}'), 'previous': json.loads(c.previous or '{}'),
            'secrets': c.secrets, 'created_by': c.created_by,
            'created_at': c.created_at.isoformat() + 'Z' if c.created_at else None,
            'finished_at': c.finished_at.isoformat() + 'Z' if c.finished_at else None}


def _finish(c, status, detail=None):
    c.status, c.detail, c.finished_at = status, (detail or '')[:256] or None, _now()
    release(c.onu_id, 'acs', ref=c.id)
    if status in ('verified', 'applied'):
        set_owner(c.onu_id, c.domain, 'acs', by=c.created_by)


COPY_WAIT_S = 900


def _awaiting_copy(c):
    """Tugas dibuat di server ACS terpisah dan salinannya belum sampai."""
    import acs_remote
    return bool(c.created_at) and (_now() - c.created_at).total_seconds() < COPY_WAIT_S and acs_remote.active()


def resolve(c):
    """Perbarui status perubahan dari status tugas di DB (dibaca, tanpa memanggil layanan)."""
    if c.status in TERMINAL:
        return c
    if c.spv_task_id is None:
        # Sedang dikirim ke layanan ACS oleh permintaan lain (commit dilakukan sebelum panggilan).
        if c.created_at and (_now() - c.created_at).total_seconds() < IN_FLIGHT_S:
            return c
        _finish(c, 'failed', 'tugas SPV tidak pernah dibuat')
        return c
    spv = db.session.get(AcsTask, c.spv_task_id)
    if spv is None and _awaiting_copy(c):
        return c
    if spv is None:
        _finish(c, 'failed', 'tugas SPV tidak ditemukan')
        return c
    if spv.status in ('failed', 'unknown', 'expired', 'cancelled'):
        detail = spv.fault_string or {'unknown': 'sesi putus setelah perintah terkirim — cek modem sebelum mengulang'}.get(spv.status)
        _finish(c, spv.status, detail)
        return c
    if spv.status != 'completed':
        return c
    expected = json.loads(c.expected or '{}')
    if not expected:  # hanya rahasia: tak bisa dibaca ulang
        _finish(c, 'applied', 'nilai rahasia diterima modem (tidak bisa dibaca ulang)')
        return c
    ver = db.session.get(AcsTask, c.verify_task_id) if c.verify_task_id else None
    if ver is None and c.verify_task_id and _awaiting_copy(c):
        return c
    if ver is None or ver.status in ('failed', 'unknown', 'expired', 'cancelled'):
        _finish(c, 'unknown', 'modem menerima perubahan, tetapi baca-ulang gagal')
        return c
    if ver.status != 'completed':
        return c
    got = {p.path: p.value for p in AcsParameter.query.filter(AcsParameter.device_id == c.device_id,
                                                              AcsParameter.path.in_(list(expected)))}
    bad = [k for k, v in expected.items() if got.get(k) != v]
    if bad:
        _finish(c, 'mismatch', f'nilai setelah baca-ulang berbeda: {", ".join(bad)[:200]}')
    else:
        _finish(c, 'verified')
    return c


def resolve_pending(onu_id):
    for c in AcsConfigChange.query.filter(AcsConfigChange.onu_id == onu_id,
                                          AcsConfigChange.status == 'pending').all():
        resolve(c)
