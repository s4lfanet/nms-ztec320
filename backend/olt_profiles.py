"""Profil OLT per file (backend/profiles/*.yaml).

OID, tabel status, parameter pengindeksan/daya, dan aturan pemilihan model dipindah dari kode
`snmp_core.py` ke berkas YAML per model: ZTE C320 (GPON), C300 (GPON) dan C300 EPON (ETGO/ETGOB).
Algoritma (cara walk, parse index, gabung data) TETAP di kode; yang pindah hanya DATA.

Perilaku hasil harus identik dengan sebelum dipindah — dibuktikan `tests/test_olt_profiles.py`
terhadap foto `tests/snapshots/zte_snmp_core.json` yang dibuat dari kode lama.

Pemilihan profil OLT (`select_olt_profile`), berurutan:
  1. model OLT (substring tanpa beda huruf besar/kecil — sama seperti `'C300' in model` yang lama)
  2. sysObjectID (awalan, mis. 1.3.6.1.4.1.3902.1082.1001.300. = C300)
  3. sysDescr (regex, mis. "C300 Version V2.1.0 ...")
Klasifikasi tipe kartu (`card_kind`): awalan GTG/GTC = GPON, ETG = EPON.

Profil rusak (YAML salah, OID bukan angka bertitik, kunci peta bukan bilangan bulat) membuat
impor gagal dengan pesan jelas — sengaja, supaya OID yang salah tidak diam-diam dipakai di sync.
"""
import os
import re
import threading

try:
    import yaml
except ImportError as e:  # pragma: no cover - dipasang lewat requirements.txt
    raise ImportError('PyYAML dibutuhkan untuk profil OLT (pip install -r requirements.txt)') from e

PROFILES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'profiles')
_OID_RE = re.compile(r'^\d+(\.\d+)+$')
_LOCK = threading.Lock()
_CACHE = None


class ProfileError(Exception):
    pass


class Profile:
    def __init__(self, data, path=''):
        self.path = path
        self.id = data['id']
        self.vendor = data.get('vendor', '')
        self.family = data.get('family', '')
        self.kind = data.get('kind', '')
        self.priority = int(data.get('priority', 100))
        self.description = data.get('description', '')
        self.match = data.get('match') or {}
        self.card_types = [str(x).upper() for x in (data.get('card_types') or [])]
        self.ifname_prefixes = [str(x).lower() for x in (data.get('ifname_prefixes') or [])]
        self.oids = dict(data.get('oids') or {})
        self.maps = data.get('maps') or {}
        self.power = data.get('power') or {}
        self.pon_index = data.get('pon_index') or {}

    # ── data ──
    def oid(self, name):
        try:
            return self.oids[name]
        except KeyError:
            raise ProfileError(f'profil {self.id}: OID {name} tidak ada') from None

    def lookup(self, map_name, value):
        """Nilai peta status. Tidak ada → `default` (atau `default_template` dengan {value})."""
        m = self.maps.get(map_name)
        if m is None:
            raise ProfileError(f'profil {self.id}: peta {map_name} tidak ada')
        vals = m.get('values') or {}
        if value in vals:
            return vals[value]
        if 'default_template' in m:
            return m['default_template'].format(value=value)
        return m.get('default')

    # ── pencocokan ──
    def matches_model(self, model):
        up = (model or '').upper()
        return any(str(p).upper() in up for p in (self.match.get('models') or []))

    def matches_sys_object_id(self, oid):
        o = (oid or '').strip().lstrip('.')
        return bool(o) and any(o.startswith(str(p).lstrip('.')) for p in (self.match.get('sys_object_id') or []))

    def matches_sys_descr(self, descr):
        d = descr or ''
        return bool(d) and any(re.search(p, d, re.I) for p in (self.match.get('sys_descr') or []))

    def __repr__(self):
        return f'<Profile {self.id}>'


def _validate(data, path):
    if not isinstance(data, dict) or not data.get('id'):
        raise ProfileError(f'{path}: bukan profil (tanpa id)')
    pid = data['id']
    for name, val in (data.get('oids') or {}).items():
        if not isinstance(val, str) or not _OID_RE.match(val):
            raise ProfileError(f'{pid}: OID {name} tidak valid: {val!r}')
    for mname, m in (data.get('maps') or {}).items():
        for k in (m.get('values') or {}):
            if not isinstance(k, int):
                raise ProfileError(f'{pid}: peta {mname} kunci {k!r} harus bilangan bulat')
    for p in (data.get('match') or {}).get('sys_descr') or []:
        try:
            re.compile(p)
        except re.error as e:
            raise ProfileError(f'{pid}: regex sys_descr {p!r} salah: {e}') from None


def load_all(force=False):
    """{id: Profile} dari semua *.yaml di PROFILES_DIR (di-cache)."""
    global _CACHE
    with _LOCK:
        if _CACHE is not None and not force:
            return _CACHE
        out = {}
        for fn in sorted(os.listdir(PROFILES_DIR)):
            if not fn.endswith(('.yaml', '.yml')):
                continue
            path = os.path.join(PROFILES_DIR, fn)
            with open(path, encoding='utf-8') as fh:
                try:
                    data = yaml.safe_load(fh)
                except yaml.YAMLError as e:
                    raise ProfileError(f'{fn}: YAML salah: {e}') from None
            _validate(data, fn)
            if data['id'] in out:
                raise ProfileError(f'{fn}: id {data["id"]} ganda')
            out[data['id']] = Profile(data, path)
        _CACHE = out
        return out


def get_profile(profile_id):
    try:
        return load_all()[profile_id]
    except KeyError:
        raise ProfileError(f'profil {profile_id} tidak ditemukan di {PROFILES_DIR}') from None


def _olt_level():
    """Profil tingkat OLT (punya aturan `match`), urut prioritas."""
    ps = [p for p in load_all().values() if p.match]
    return sorted(ps, key=lambda p: (p.priority, p.id))


def select_olt_profile(model=None, sys_descr=None, sys_object_id=None):
    """Profil untuk satu OLT, atau None bila tak dikenali. Urutan: model → sysObjectID → sysDescr."""
    profs = _olt_level()
    for p in profs:
        if p.matches_model(model):
            return p
    for p in profs:
        if p.matches_sys_object_id(sys_object_id):
            return p
    for p in profs:
        if p.matches_sys_descr(sys_descr):
            return p
    return None


def is_c300(model, sys_descr=None, sys_object_id=None):
    """Setara `'C300' in (model or 'C320').upper()` yang lama; sysObjectID/sysDescr hanya dipakai
    bila model kosong atau tidak dikenali. Model kosong bernilai 'C320' (bawaan lama)."""
    prof = select_olt_profile(model or 'C320', sys_descr, sys_object_id)
    return bool(prof and prof.family == 'c300')


def card_kind(card_type):
    """'gpon' | 'epon' | None dari awalan tipe kartu (GTG*/GTC* = GPON, ETG* = EPON)."""
    ct = (card_type or '').upper()
    best, best_len = None, 0
    for p in load_all().values():
        for pre in p.card_types:
            if ct.startswith(pre) and len(pre) > best_len:
                best, best_len = p.kind, len(pre)
    return best


def is_service_card(card_type):
    """Kartu layanan PON (GPON atau EPON). Setara startswith(('GTG','GTC','ETG')) yang lama."""
    return card_kind(card_type) in ('gpon', 'epon')


def is_epon_card(card_type):
    """Kartu EPON. Setara startswith('ETG') yang lama."""
    return card_kind(card_type) == 'epon'


def pon_ifname_pattern():
    """Pola regex nama port PON di ifName: gpon_1/S/P, epon_olt-1/S/P (urut prioritas profil)."""
    prefixes = []
    for p in sorted(load_all().values(), key=lambda p: (p.priority, p.id)):
        for x in p.ifname_prefixes:
            if x not in prefixes:
                prefixes.append(x)
    return '(?:' + '|'.join(prefixes) + r')[_-](?:olt[_-])?(\d+)/(\d+)/(\d+)'
