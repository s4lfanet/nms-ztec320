"""Penerima SNMP trap dari OLT (SNMPv1 / v2c, UDP).

Idle (tidak membuka port) sampai diaktifkan di Update Sistem → Penerima trap SNMP
(SystemConfig `trap_enabled`). Mengikuti pola `flow_collector.py`: satu thread latar dari run_server.py.

Yang dilakukan:
  1. Terima paket UDP, tolak yang bukan dari sumber yang diizinkan (IP OLT terdaftar + daftar tambahan
     `trap_allowed_sources`), terlalu besar (> 8 KB), atau melewati batas laju per sumber.
  2. Dekode trap (v1 & v2c) → OID trap + varbind, beri nama untuk trap standar (coldStart, warmStart,
     linkDown, linkUp, authenticationFailure; RFC 1907/3418). Catat ke `snmp_trap_log`.
  3. Dari OLT terdaftar: picu sinkron ringan OLT itu (di-debounce `trap_resync_seconds`), sehingga status
     ONU & riwayat status diperbarui lewat jalur sync yang sudah terbukti, dan tampil lebih cepat dari
     siklus 5 menit. Sinkron 5 menit tetap jalan sebagai cadangan.

Yang SENGAJA tidak dilakukan: menebak OID trap LOS/DyingGasp enterprise ZTE lalu mengubah status ONU
langsung dari isi trap. OID/format itu belum terverifikasi dari OLT nyata. Trap enterprise tak dikenal
dicatat apa adanya (OID + varbind) di log; setelah trap nyata terlihat di sana, isi `ENTERPRISE_TRAPS`
untuk memberi nama peristiwa. Trap SNMP INFORM tidak dibalas (diperlakukan seperti trap biasa).

SystemConfig: trap_enabled (0), trap_port (env NMS_TRAP_PORT, bawaan 1162), trap_allowed_sources (CSV IP/CIDR),
trap_community (opsional, terenkripsi; kosong = tak diperiksa), trap_resync_seconds (60), trap_rate_limit (50/dtk
per sumber), trap_keep_days (7).
"""
import ipaddress
import json
import logging
import os
import socket
import threading
import time
from collections import deque

logger = logging.getLogger(__name__)

MAX_PACKET = 8192
MAX_VARBINDS = 24
MAX_VALUE_LEN = 240
KEEP_ROWS = 20000
EVENT_DEDUPE_SECONDS = 600   # OLT mengulang alarm yang belum dikonfirmasi tiap ±20 dtk (eventId sama)

DEFAULTS = {'trap_enabled': 0, 'trap_port': int(os.environ.get('NMS_TRAP_PORT', '1162') or 1162),
            'trap_resync_seconds': 60, 'trap_rate_limit': 50, 'trap_keep_days': 7}
LIMITS = {'trap_enabled': (0, 1), 'trap_port': (1, 65535), 'trap_resync_seconds': (10, 3600),
          'trap_rate_limit': (1, 1000), 'trap_keep_days': (1, 90)}

SNMP_TRAP_OID = '1.3.6.1.6.3.1.1.4.1.0'
SYS_UPTIME_OID = '1.3.6.1.2.1.1.3.0'

# Trap standar (RFC 1907 / 3418): OID → (event, label)
STANDARD_TRAPS = {
    '1.3.6.1.6.3.1.1.5.1': ('cold_start', 'coldStart (perangkat restart penuh)'),
    '1.3.6.1.6.3.1.1.5.2': ('warm_start', 'warmStart (perangkat restart)'),
    '1.3.6.1.6.3.1.1.5.3': ('link_down', 'linkDown (port turun)'),
    '1.3.6.1.6.3.1.1.5.4': ('link_up', 'linkUp (port naik)'),
    '1.3.6.1.6.3.1.1.5.5': ('auth_failure', 'authenticationFailure (community salah)'),
}
# Trap enterprise ZTE C320 V2.1.0 — hanya yang terverifikasi dari trap nyata (3 Des 2026):
# alarm ONU muncul (.23, eventLevel=major) lalu dipulihkan (.24, eventLevel=cleared) dengan eventId yang
# sama; status ONU di database ikut berubah dyinggasp → online. Jenis persisnya (LOS / dying-gasp /
# offline) belum dibedakan, jadi labelnya sengaja umum. Varbind: ...500.10.2.3.3.1.{2 deskripsi, 1 model,
# 3 nama, 18 serial}.<ifIndex>.<onuId>.
# `...500.20.3.1.1` (minor) = alarm kode 36610 "Onu Uni lan los": port LAN di ONU kehilangan link (ONU tetap
# online). Terverifikasi dari OLT: eventId trap = "Alarm ID" di `show alarm pool alarm-id <id>` (737100/2/4/6 →
# `<gpon-onu_1/1/2:46> port:1..4 Onu Uni lan los`); varbind ...500.20.2.3.2.1.1.<ifIndex>.<onuId>.<port LAN> = 1.
ENTERPRISE_TRAPS = {
    '1.3.6.1.4.1.3902.1082.500.10.3.1.23': ('onu_alarm', 'alarm ONU (ONU mati)'),
    '1.3.6.1.4.1.3902.1082.500.10.3.1.24': ('onu_alarm_clear', 'alarm ONU dipulihkan (ONU kembali)'),
    '1.3.6.1.4.1.3902.1082.500.20.3.1.1': ('onu_lan_los', 'port LAN ONU kehilangan link (Onu Uni lan los)'),
}
# auth_failure: bukan perubahan status; onu_lan_los: ONU tetap online, sinkron tidak akan mengubah apa pun
NO_RESYNC_EVENTS = {'auth_failure', 'onu_lan_los'}


# ── dekode paket ────────────────────────────────────────────────────────────

def split_community(community):
    """ZTE menempelkan metadata alarm ke community: '<community>@eventId=737060@eventLevel=minor@confirm@<waktu>'
    (terlihat di trap nyata C320). Return (community_asli, [('@eventId','737060'), ('@eventLevel','minor'), ...]).
    Community biasa tanpa '@' dikembalikan apa adanya."""
    base, _, rest = (community or '').partition('@')
    meta = []
    for tok in rest.split('@'):
        k, eq, v = tok.partition('=')
        if eq and k in ('eventId', 'eventLevel'):
            meta.append(('@' + k, v[:40]))
        elif tok == 'confirm':
            meta.append(('@confirm', '1'))
    return base, meta


def _val(v):
    try:
        s = v.prettyPrint()
    except Exception:
        s = str(v)
    return s if len(s) <= MAX_VALUE_LEN else s[:MAX_VALUE_LEN] + '…'


def parse_trap(data):
    """Dekode paket UDP → {'version','community','trap_oid','varbinds':[(oid,val)]} atau None bila
    bukan trap SNMPv1/v2c yang valid. Tidak pernah melempar."""
    if not data or len(data) > MAX_PACKET:
        return None
    try:
        from pyasn1.codec.ber import decoder
        from pysnmp.proto import api
        ver = int(api.decodeMessageVersion(data))
        if ver not in (api.SNMP_VERSION_1, api.SNMP_VERSION_2C):
            return None
        mod = api.PROTOCOL_MODULES[ver]
        msg, rest = decoder.decode(data, asn1Spec=mod.Message())
        community = str(mod.apiMessage.get_community(msg)) if hasattr(mod.apiMessage, 'get_community') \
            else str(mod.apiMessage.getCommunity(msg))
        pdu = mod.apiMessage.get_pdu(msg) if hasattr(mod.apiMessage, 'get_pdu') else mod.apiMessage.getPDU(msg)
        community, meta = split_community(community)
        out = {'version': 'v1' if ver == api.SNMP_VERSION_1 else 'v2c', 'community': community,
               'trap_oid': '', 'varbinds': list(meta)}
        if ver == api.SNMP_VERSION_1:
            if not pdu.isSameTypeWith(mod.TrapPDU()):
                return None
            ent = str(mod.apiTrapPDU.get_enterprise(pdu) if hasattr(mod.apiTrapPDU, 'get_enterprise')
                      else mod.apiTrapPDU.getEnterprise(pdu))
            gen = int(mod.apiTrapPDU.get_generic_trap(pdu) if hasattr(mod.apiTrapPDU, 'get_generic_trap')
                      else mod.apiTrapPDU.getGenericTrap(pdu))
            spec = int(mod.apiTrapPDU.get_specific_trap(pdu) if hasattr(mod.apiTrapPDU, 'get_specific_trap')
                       else mod.apiTrapPDU.getSpecificTrap(pdu))
            # RFC 3584: generic 0..5 → snmpTraps.(n+1); enterpriseSpecific(6) → enterprise.0.specific
            out['trap_oid'] = f'1.3.6.1.6.3.1.1.5.{gen + 1}' if gen < 6 else f'{ent}.0.{spec}'
            vbs = mod.apiTrapPDU.get_varbinds(pdu) if hasattr(mod.apiTrapPDU, 'get_varbinds') else mod.apiTrapPDU.getVarBinds(pdu)
        else:
            if not pdu.isSameTypeWith(mod.SNMPv2TrapPDU()) and not pdu.isSameTypeWith(mod.InformRequestPDU()):
                return None
            vbs = mod.apiPDU.get_varbinds(pdu) if hasattr(mod.apiPDU, 'get_varbinds') else mod.apiPDU.getVarBinds(pdu)
        for oid, val in list(vbs)[:MAX_VARBINDS + 2]:
            o, v = str(oid), _val(val)
            if o == SNMP_TRAP_OID:
                out['trap_oid'] = v
            elif len(out['varbinds']) < MAX_VARBINDS + len(meta):
                out['varbinds'].append((o, v))
        return out if out['trap_oid'] else None
    except Exception as e:
        logger.debug('trap parse failed: %s', e)
        return None


def classify(trap_oid):
    """(event, label) untuk OID trap; tak dikenal → ('unknown', '')."""
    t = (trap_oid or '').lstrip('.')
    if t in STANDARD_TRAPS:
        return STANDARD_TRAPS[t]
    if t in ENTERPRISE_TRAPS:
        return ENTERPRISE_TRAPS[t]
    return 'unknown', ''


# ── sumber diizinkan & batas laju ──────────────────────────────────────────

def parse_sources(text):
    """'10.0.0.1, 10.1.0.0/24' → daftar ip_network; entri salah dibuang."""
    nets = []
    for tok in (text or '').replace(';', ',').replace('\n', ',').split(','):
        tok = tok.strip()
        if not tok:
            continue
        try:
            nets.append(ipaddress.ip_network(tok, strict=False))
        except ValueError:
            continue
    return nets


def source_allowed(ip, olt_ips, nets):
    if ip in olt_ips:
        return True
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in nets)


class RateLimiter:
    """Maks `limit` paket per detik per sumber (jendela 1 detik)."""
    def __init__(self):
        self._win = {}

    def allow(self, ip, limit, now=None):
        now = int(now if now is not None else time.time())
        w = self._win.get(ip)
        if not w or w[0] != now:
            if len(self._win) > 2048:
                self._win.clear()
            self._win[ip] = [now, 1]
            return True
        w[1] += 1
        return w[1] <= limit


# ── pengaturan ──────────────────────────────────────────────────────────────

def get_settings():
    from models import SystemConfig, decrypt_field
    keys = list(DEFAULTS) + ['trap_allowed_sources', 'trap_community']
    rows = {r.key: r.value for r in SystemConfig.query.filter(SystemConfig.key.in_(keys)).all()}
    out = {}
    for k, d in DEFAULTS.items():
        try:
            n = int(rows[k]) if rows.get(k) not in (None, '') else d
        except (TypeError, ValueError):
            n = d
        lo, hi = LIMITS[k]
        out[k] = max(lo, min(hi, n))
    out['trap_allowed_sources'] = rows.get('trap_allowed_sources') or ''
    enc = rows.get('trap_community') or ''
    out['trap_community'] = (decrypt_field(enc) if enc else '') or ''
    return out


def save_settings(data):
    """Simpan pengaturan. Community tidak pernah dikembalikan API (hanya `has_community`)."""
    from models import db, SystemConfig, encrypt_field
    changed = []

    def put(k, v):
        row = SystemConfig.query.filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.session.add(SystemConfig(key=k, value=v))
        changed.append(k)

    for k in DEFAULTS:
        if k in data:
            try:
                n = int(data[k])
            except (TypeError, ValueError):
                return False, f'{k}: harus berupa angka'
            lo, hi = LIMITS[k]
            if not (lo <= n <= hi):
                return False, f'{k}: harus {lo}-{hi}'
            put(k, str(n))
    if 'trap_allowed_sources' in data:
        raw = str(data['trap_allowed_sources'] or '')
        toks = [t.strip() for t in raw.replace(';', ',').replace('\n', ',').split(',') if t.strip()]
        good = [str(n) for n in parse_sources(raw)]
        if len(good) != len(toks):
            return False, 'trap_allowed_sources: ada IP/CIDR yang tidak valid'
        put('trap_allowed_sources', ', '.join(toks))
    if 'trap_community' in data:
        c = str(data['trap_community'] or '').strip()
        if len(c) > 64:
            return False, 'trap_community: maks 64 karakter'
        put('trap_community', encrypt_field(c) if c else '')
    db.session.commit()
    return True, ''


# ── pemrosesan ──────────────────────────────────────────────────────────────

_state = {'bound': None, 'received': 0, 'stored': 0, 'duplicates': 0, 'dropped_unknown': 0, 'dropped_rate': 0,
          'dropped_community': 0, 'dropped_invalid': 0, 'resyncs': 0, 'last_at': None,
          'unknown_sources': deque(maxlen=8), 'error': None}
_last_resync = {}
_seen_events = {}
_limiter = RateLimiter()
_lock = threading.Lock()
_stop = threading.Event()      # hanya untuk tes: menghentikan loop run_trap_receiver


def status():
    with _lock:
        s = dict(_state)
        s['unknown_sources'] = list(_state['unknown_sources'])
    return s


def _olt_ip_map():
    from models import OLT
    return {o.ip_address: o.id for o in OLT.query.with_entities(OLT.id, OLT.ip_address).all() if o.ip_address}


def _maybe_resync(app, olt_id, cfg, now):
    last = _last_resync.get(olt_id, 0)
    if now - last < cfg['trap_resync_seconds']:
        return False
    _last_resync[olt_id] = now
    try:
        from services_sync import start_single_sync
        start_single_sync(app, olt_id, light=True)
        with _lock:
            _state['resyncs'] += 1
        return True
    except Exception as e:
        logger.warning('trap resync olt %s failed: %s', olt_id, e)
        from models import db
        db.session.rollback()
        return False


def _is_duplicate_event(ip, trap, now):
    """Pengulangan alarm ZTE yang sama (eventId dalam metadata community) dalam EVENT_DEDUPE_SECONDS:
    tidak dicatat ulang dan tidak memicu sinkron lagi. Trap tanpa eventId tidak pernah dianggap duplikat. Kunci menyertakan OID trap: alarm muncul (.23) dan pulih (.24) memakai eventId sama."""
    eid = dict(trap['varbinds']).get('@eventId')
    if not eid:
        return False
    key = (ip, eid, trap.get('trap_oid', ''))   # 'muncul' & 'pulih' berbagi eventId → bedakan lewat OID
    last = _seen_events.get(key)
    if last is not None and now - last < EVENT_DEDUPE_SECONDS:
        return True
    if len(_seen_events) > 2000:
        for k in [k for k, t in _seen_events.items() if now - t >= EVENT_DEDUPE_SECONDS]:
            del _seen_events[k]
    _seen_events[key] = now
    return False


def handle_packet(app, data, ip, cfg, olt_map, nets, now=None):
    """Proses satu paket dari `ip`. Return 'stored' | 'duplicate' | 'unknown_source' | 'rate' | 'invalid' | 'community'."""
    from models import db, SnmpTrapLog
    now = now if now is not None else time.time()
    with _lock:
        _state['received'] += 1
    if not source_allowed(ip, olt_map, nets):
        with _lock:
            _state['dropped_unknown'] += 1
            if ip not in _state['unknown_sources']:
                _state['unknown_sources'].append(ip)
        return 'unknown_source'
    if not _limiter.allow(ip, cfg['trap_rate_limit'], now):
        with _lock:
            _state['dropped_rate'] += 1
        return 'rate'
    trap = parse_trap(data)
    if not trap:
        with _lock:
            _state['dropped_invalid'] += 1
        return 'invalid'
    if cfg['trap_community'] and trap['community'] != cfg['trap_community']:
        with _lock:
            _state['dropped_community'] += 1
        return 'community'
    if _is_duplicate_event(ip, trap, now):
        with _lock:
            _state['duplicates'] += 1
        return 'duplicate'
    event, label = classify(trap['trap_oid'])
    olt_id = olt_map.get(ip)
    resync = False
    if olt_id and event not in NO_RESYNC_EVENTS:
        resync = _maybe_resync(app, olt_id, cfg, now)
    db.session.add(SnmpTrapLog(source_ip=ip, olt_id=olt_id, version=trap['version'], trap_oid=trap['trap_oid'],
                               event=event, label=label, resync=resync,
                               varbinds=json.dumps(trap['varbinds'], ensure_ascii=False)))
    db.session.commit()
    with _lock:
        _state['stored'] += 1
        _state['last_at'] = time.time()
    return 'stored'


def prune(keep_days=7):
    from datetime import datetime, timedelta, timezone
    from models import db, SnmpTrapLog
    cut = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=keep_days)
    SnmpTrapLog.query.filter(SnmpTrapLog.received_at < cut).delete(synchronize_session=False)
    n = SnmpTrapLog.query.count()
    if n > KEEP_ROWS:
        ids = [r[0] for r in SnmpTrapLog.query.with_entities(SnmpTrapLog.id)
               .order_by(SnmpTrapLog.id.asc()).limit(n - KEEP_ROWS).all()]
        SnmpTrapLog.query.filter(SnmpTrapLog.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()


def run_trap_receiver(app):
    """Thread latar (run_server.py). Idle sampai `trap_enabled`=1; membuka UDP hanya saat diaktifkan."""
    from models import db
    with app.app_context():
        logger.info('trap receiver thread started')
        sock = None
        cfg, olt_map, nets = None, {}, []
        last_cfg = last_prune = 0.0
        while not _stop.is_set():
            try:
                now = time.time()
                if cfg is None or now - last_cfg > 30:
                    last_cfg = now
                    cfg = get_settings()
                    olt_map = _olt_ip_map()
                    nets = parse_sources(cfg['trap_allowed_sources'])
                    want = cfg['trap_port'] if cfg['trap_enabled'] else None
                    if want != _state['bound']:
                        if sock:
                            sock.close()
                            sock = None
                        _state['bound'], _state['error'] = want, None
                        if want:
                            try:
                                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                                sock.bind(('0.0.0.0', want))
                                sock.settimeout(1.0)
                                logger.info('trap receiver listening on udp/%s', want)
                            except OSError as e:
                                logger.error('trap receiver cannot bind udp/%s: %s', want, e)
                                _state['bound'], _state['error'] = None, str(e)
                                sock = None
                if sock is None:
                    _stop.wait(5)
                    continue
                try:
                    data, addr = sock.recvfrom(MAX_PACKET + 1)
                except socket.timeout:
                    data = None
                if data is not None:
                    handle_packet(app, data, addr[0], cfg, olt_map, nets)
                if time.time() - last_prune > 3600:
                    last_prune = time.time()
                    prune(cfg['trap_keep_days'])
            except Exception as e:
                db.session.rollback()
                logger.error('trap receiver error: %s', e)
                _stop.wait(2)
        if sock:
            sock.close()
            _state['bound'] = None
