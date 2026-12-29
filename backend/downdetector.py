"""Down Detector + DNS Monitor realtime.

Down Detector — tiap situs/layanan dicek dari DUA sudut pandang:
  * `nms`   : HTTPS dari server NMS (DNS → TCP 443 → TLS terverifikasi → HEAD /).
  * `mt:<id>`: ping NAMA DOMAIN dari tiap MikroTik lewat API RouterOS, sehingga DNS router ikut
              terukur dan hasilnya mewakili jaringan pelanggan.
Gabungan keduanya menghasilkan vonis (`verdict`): normal, lambat, down (semua sumber gagal),
`isp_issue` (normal dari NMS tetapi gagal dari MikroTik → jaringan ISP/upstream/pemblokiran),
`nms_issue` (hanya NMS yang gagal).

DNS Monitor — query A langsung (UDP/53, klien DNS minimal di modul ini) ke tiap resolver × domain:
resolver publik/kustom + DNS tiap MikroTik aktif. Jawaban NXDOMAIN/SERVFAIL/timeout dan jawaban
0.0.0.0 / privat / loopback (tanda blokir atau pembajakan DNS) ditandai.

Aman: target hanya boleh nama domain publik yang valid; HTTPS hanya ke alamat publik (anti-SSRF,
dikoneksikan ke IP yang sudah divalidasi, bukan di-resolve ulang); tidak ada kredensial dicatat.
Notifikasi: category `down_detector` (dedupe per target) lewat `check_down_detector` yang dipanggil
siklus alert; pulih → resolved + pesan pulih.

SystemConfig: dd_enabled (1), dd_interval (30 dtk, 10–300), dd_fail_threshold (3), dd_slow_ms (1500),
dns_slow_ms (300), dd_retention_hours (48).
"""
import ipaddress
import logging
import os
import random
import re
import socket
import ssl
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from models import (db, DdCheck, DdState, DdTarget, DnsCheck, DnsDomain, DnsResolver,
                    MikrotikDevice, Notification, SystemConfig)

logger = logging.getLogger(__name__)

CATEGORY = 'down_detector'
ALERT_VERDICTS = ('down', 'isp_issue')

# key, nama, host, kategori, urutan
DEFAULT_TARGETS = [
    ('facebook', 'Facebook', 'www.facebook.com', 'social', 1),
    ('instagram', 'Instagram', 'www.instagram.com', 'social', 2),
    ('whatsapp', 'WhatsApp Web', 'web.whatsapp.com', 'messaging', 3),
    ('x', 'X (Twitter)', 'x.com', 'social', 4),
    ('tiktok', 'TikTok', 'www.tiktok.com', 'social', 5),
    ('telegram', 'Telegram Web', 'web.telegram.org', 'messaging', 6),
    ('youtube', 'YouTube', 'www.youtube.com', 'video', 7),
    ('netflix', 'Netflix', 'www.netflix.com', 'video', 8),
    ('spotify', 'Spotify', 'open.spotify.com', 'video', 9),
    ('google', 'Google', 'www.google.com', 'search', 10),
    ('cloudflare', 'Cloudflare', 'www.cloudflare.com', 'cloud', 11),
    ('shopee', 'Shopee', 'shopee.co.id', 'shop', 12),
    ('tokopedia', 'Tokopedia', 'www.tokopedia.com', 'shop', 13),
    ('steam', 'Steam', 'store.steampowered.com', 'game', 14),
]
DEFAULT_DOMAINS = ['facebook.com', 'instagram.com', 'whatsapp.com', 'x.com', 'tiktok.com',
                   'youtube.com', 'google.com', 'netflix.com', 'shopee.co.id', 'detik.com']
DEFAULT_RESOLVERS = [('Google DNS', '8.8.8.8', 'public'), ('Cloudflare DNS', '1.1.1.1', 'public'),
                     ('Quad9', '9.9.9.9', 'public')]

_HOST_RE = re.compile(r'^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$')
_cycle_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Konfigurasi & validasi
# ---------------------------------------------------------------------------
def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def cfg_int(key, default, lo, hi):
    row = SystemConfig.query.filter_by(key=key).first()
    try:
        v = int(float(row.value)) if row and row.value not in (None, '') else default
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def settings():
    return {
        'enabled': cfg_int('dd_enabled', 1, 0, 1) == 1,
        'interval': cfg_int('dd_interval', 30, 10, 300),
        'fail_threshold': cfg_int('dd_fail_threshold', 3, 1, 20),
        'slow_ms': cfg_int('dd_slow_ms', 1500, 100, 30000),
        'dns_slow_ms': cfg_int('dns_slow_ms', 300, 20, 10000),
        'retention_hours': cfg_int('dd_retention_hours', 48, 1, 24 * 30),
    }


SETTING_KEYS = {'enabled': ('dd_enabled', 0, 1), 'interval': ('dd_interval', 10, 300),
                'fail_threshold': ('dd_fail_threshold', 1, 20), 'slow_ms': ('dd_slow_ms', 100, 30000),
                'dns_slow_ms': ('dns_slow_ms', 20, 10000), 'retention_hours': ('dd_retention_hours', 1, 24 * 30)}


def save_settings(data):
    """Validasi ketat; kembalikan (ok, pesan)."""
    for field, (key, lo, hi) in SETTING_KEYS.items():
        if field not in data:
            continue
        v = data[field]
        if isinstance(v, bool):
            v = int(v)
        if not isinstance(v, int) or not lo <= v <= hi:
            return False, f'{field} harus bilangan bulat {lo}–{hi}'
        row = SystemConfig.query.filter_by(key=key).first()
        if row:
            row.value = str(v)
        else:
            db.session.add(SystemConfig(key=key, value=str(v)))
    return True, ''


def valid_host(h):
    """Nama domain publik yang valid (bukan IP, bukan localhost/.local/.internal)."""
    h = (h or '').strip().lower().rstrip('.')
    if not _HOST_RE.match(h):
        return None
    if h.endswith(('.local', '.localhost', '.internal', '.lan', '.home', '.corp')):
        return None
    return h


def valid_resolver_ip(ip):
    """IPv4 unicast yang bukan loopback/link-local/multicast/0.0.0.0 (IP privat BOLEH: DNS ISP/router)."""
    try:
        a = ipaddress.IPv4Address((ip or '').strip())
    except ValueError:
        return None
    if a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved:
        return None
    return str(a)


def ensure_seed():
    """Idempoten: tambah target/domain/resolver bawaan yang belum ada (tak menimpa ubahan admin)."""
    changed = False
    for key, name, host, cat, sort in DEFAULT_TARGETS:
        if not DdTarget.query.filter_by(key=key).first():
            db.session.add(DdTarget(key=key, name=name, host=host, category=cat, builtin=True, sort=sort))
            changed = True
    for d in DEFAULT_DOMAINS:
        if not DnsDomain.query.filter_by(domain=d).first():
            db.session.add(DnsDomain(domain=d, builtin=True))
            changed = True
    for name, ip, kind in DEFAULT_RESOLVERS:
        if not DnsResolver.query.filter_by(ip=ip).first():
            db.session.add(DnsResolver(name=name, ip=ip, kind=kind, builtin=True))
            changed = True
    if changed:
        db.session.commit()


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------
def probe_https(host, timeout=8.0):
    """HTTPS dari server NMS. → {ok, latency_ms, detail}. Sertifikat diverifikasi; status 5xx = gagal."""
    t0 = time.monotonic()
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        return {'ok': False, 'latency_ms': None, 'detail': f'DNS gagal: {e.strerror or e}'[:200]}
    ip = None
    for fam, _t, _p, _c, sa in infos:
        try:
            if ipaddress.ip_address(sa[0]).is_global:
                ip = (fam, sa)
                break
        except ValueError:
            continue
    if ip is None:
        return {'ok': False, 'latency_ms': None, 'detail': 'DNS menghasilkan alamat non-publik (diblokir)'}
    fam, sa = ip
    sock = None
    try:
        raw = socket.socket(fam, socket.SOCK_STREAM)
        raw.settimeout(timeout)
        raw.connect(sa)
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        sock.sendall(f'HEAD / HTTP/1.1\r\nHost: {host}\r\nUser-Agent: SalfaNMS-DownDetector/1\r\n'
                     f'Accept: */*\r\nConnection: close\r\n\r\n'.encode())
        head = b''
        while b'\r\n' not in head and len(head) < 1024:
            chunk = sock.recv(256)
            if not chunk:
                break
            head += chunk
        ms = round((time.monotonic() - t0) * 1000, 1)
        m = re.match(rb'HTTP/\d(?:\.\d)? (\d{3})', head)
        if not m:
            return {'ok': False, 'latency_ms': ms, 'detail': 'balasan bukan HTTP'}
        code = int(m.group(1))
        if code >= 500:
            return {'ok': False, 'latency_ms': ms, 'detail': f'HTTP {code}'}
        return {'ok': True, 'latency_ms': ms, 'detail': f'HTTP {code}'}
    except ssl.SSLError as e:
        return {'ok': False, 'latency_ms': None, 'detail': f'TLS: {getattr(e, "reason", None) or e}'[:200]}
    except socket.timeout:
        return {'ok': False, 'latency_ms': None, 'detail': f'timeout {int(timeout)} dtk'}
    except OSError as e:
        return {'ok': False, 'latency_ms': None, 'detail': f'{e.strerror or e}'[:200]}
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def probe_router(cli, host):
    """Ping nama domain dari router (DNS router ikut dipakai). → {ok, latency_ms, detail}."""
    try:
        r = cli.ping(host, count=2)
    except Exception as e:  # RouterOSError, timeout, dst.
        return {'ok': False, 'latency_ms': None, 'detail': f'API: {e}'[:200], 'api_error': True}
    if r.get('received', 0) > 0 or (r.get('loss_pct', 100.0) < 100.0):
        return {'ok': True, 'latency_ms': r.get('avg_rtt_ms'), 'detail': f'loss {r.get("loss_pct", 0):g}%'}
    return {'ok': False, 'latency_ms': None,
            'detail': 'tidak ada balasan (DNS router gagal, situs down, atau ICMP diblokir)'}


# --- klien DNS minimal (UDP) -------------------------------------------------
_RCODES = {0: 'NOERROR', 1: 'FORMERR', 2: 'SERVFAIL', 3: 'NXDOMAIN', 4: 'NOTIMP', 5: 'REFUSED'}


def build_query(domain, qid):
    labels = b''.join(bytes([len(p)]) + p.encode('ascii') for p in domain.rstrip('.').split('.'))
    return struct.pack('>HHHHHH', qid, 0x0100, 1, 0, 0, 0) + labels + b'\x00' + struct.pack('>HH', 1, 1)


def _skip_name(buf, pos):
    while True:
        if pos >= len(buf):
            raise ValueError('nama terpotong')
        b = buf[pos]
        if b == 0:
            return pos + 1
        if b & 0xC0 == 0xC0:
            return pos + 2
        pos += 1 + b


def parse_response(buf, qid):
    """→ (rcode_name, [ip A])  atau ValueError bila bukan balasan valid untuk query ini."""
    if len(buf) < 12:
        raise ValueError('balasan terlalu pendek')
    rid, flags, qd, an, _ns, _ar = struct.unpack('>HHHHHH', buf[:12])
    if rid != qid or not flags & 0x8000:
        raise ValueError('balasan tidak cocok')
    rcode = flags & 0xF
    pos = 12
    for _ in range(qd):
        pos = _skip_name(buf, pos) + 4
    ips = []
    for _ in range(an):
        pos = _skip_name(buf, pos)
        if pos + 10 > len(buf):
            raise ValueError('record terpotong')
        typ, _cls, _ttl, rdlen = struct.unpack('>HHIH', buf[pos:pos + 10])
        pos += 10
        if pos + rdlen > len(buf):
            raise ValueError('rdata terpotong')
        if typ == 1 and rdlen == 4:
            ips.append(str(ipaddress.IPv4Address(buf[pos:pos + 4])))
        pos += rdlen
    return _RCODES.get(rcode, f'RCODE{rcode}'), ips


def suspicious_answer(ips):
    """Jawaban publik seharusnya IP global; 0.0.0.0/privat/loopback = blokir atau pembajakan DNS."""
    for ip in ips:
        a = ipaddress.IPv4Address(ip)
        if a.is_unspecified or a.is_loopback or a.is_private or a.is_link_local:
            return True
    return False


def dns_query(resolver_ip, domain, timeout=2.5, port=53):
    qid = random.randint(0, 0xFFFF)
    t0 = time.monotonic()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(build_query(domain, qid), (resolver_ip, port))
        while True:
            data, addr = s.recvfrom(1500)
            if addr[0] != resolver_ip:
                continue
            ms = round((time.monotonic() - t0) * 1000, 1)
            try:
                rcode, ips = parse_response(data, qid)
            except ValueError:
                continue  # paket asing; tunggu sampai timeout
            ok = rcode == 'NOERROR' and bool(ips)
            flag = 'suspect' if ips and suspicious_answer(ips) else ''
            detail = '' if ok else (rcode if rcode != 'NOERROR' else 'tanpa jawaban A')
            return {'ok': ok and not flag, 'latency_ms': ms, 'rcode': rcode, 'answers': ','.join(ips[:4]),
                    'flag': flag, 'detail': ('jawaban mencurigakan (blokir/pembajakan DNS?)' if flag else detail)}
    except socket.timeout:
        return {'ok': False, 'latency_ms': None, 'rcode': 'TIMEOUT', 'answers': '', 'flag': '',
                'detail': f'timeout {timeout:g} dtk'}
    except OSError as e:
        return {'ok': False, 'latency_ms': None, 'rcode': 'ERROR', 'answers': '', 'flag': '',
                'detail': f'{e.strerror or e}'[:200]}
    finally:
        s.close()


# ---------------------------------------------------------------------------
# Status & vonis
# ---------------------------------------------------------------------------
def apply_result(target_id, source, res, now, threshold, slow_ms):
    """Catat DdCheck dan perbarui DdState (debounce: 'down' baru setelah `threshold` gagal beruntun)."""
    db.session.add(DdCheck(target_id=target_id, source=source, ts=now, ok=bool(res['ok']),
                           latency_ms=res.get('latency_ms'), detail=(res.get('detail') or '')[:200]))
    st = DdState.query.filter_by(target_id=target_id, source=source).first()
    if st is None:
        st = DdState(target_id=target_id, source=source, status='unknown', fails=0)
        db.session.add(st)
    prev_good = st.status in ('up', 'slow')
    if res['ok']:
        st.fails = 0
        lat = res.get('latency_ms')
        st.status = 'slow' if (lat is not None and lat > slow_ms) else 'up'
    else:
        st.fails = (st.fails or 0) + 1
        st.status = 'down' if st.fails >= threshold else 'degraded'
    if st.since is None or prev_good != (st.status in ('up', 'slow')):
        st.since = now
    st.updated_at, st.latency_ms, st.detail = now, res.get('latency_ms'), (res.get('detail') or '')[:200]


def verdict(states):
    """states: {source: status}. → ok|slow|degraded|down|isp_issue|nms_issue|unknown."""
    known = {k: v for k, v in states.items() if v != 'unknown'}
    if not known:
        return 'unknown'
    up = {k for k, v in known.items() if v in ('up', 'slow')}
    down = {k for k, v in known.items() if v == 'down'}
    if down and not up:
        return 'down'
    if down and up:
        return 'nms_issue' if down == {'nms'} else 'isp_issue'
    if any(v == 'degraded' for v in known.values()):
        return 'degraded'
    if any(v == 'slow' for v in known.values()):
        return 'slow'
    return 'ok'


VERDICT_TEXT = {
    'down': 'Down di semua sumber pengecekan (kemungkinan situs/layanan bermasalah di sisinya).',
    'isp_issue': 'Normal dari server NMS, tetapi gagal dari MikroTik: periksa upstream/peering ISP, DNS router, atau pemblokiran.',
}


# ---------------------------------------------------------------------------
# Siklus
# ---------------------------------------------------------------------------
def _router_probe_all(dev, hosts_by_target):
    """Satu koneksi API per router; ping semua target. → {target_id: result} atau (None, error)."""
    from routeros_client import RouterOSClient
    out = {}
    try:
        with RouterOSClient(dev['host'], dev['api_mode'], dev['api_port'], dev['api_ssl'],
                            dev['api_user'], dev['api_password'], timeout=20) as cli:
            for tid, host in hosts_by_target.items():
                r = probe_router(cli, host)
                if r.get('api_error') and 'timed out' in r['detail'].lower():
                    break  # koneksi macet: hentikan router ini pada siklus ini
                out[tid] = r
    except Exception as e:
        return None, f'{e}'[:200]
    return out, None


def run_cycle(app=None, only_dns=False):
    """Satu putaran Down Detector + DNS. Aman dipanggil bersamaan (lock; yang kedua dilewati)."""
    if not _cycle_lock.acquire(blocking=False):
        return {'skipped': True}
    try:
        ensure_seed()
        s = settings()
        now = _now()
        summary = {'targets': 0, 'dns': 0}
        targets = [] if only_dns else DdTarget.query.filter_by(enabled=True).all()
        devs = MikrotikDevice.query.filter_by(enabled=True).all()
        dev_info = [{'id': d.id, 'name': d.name, 'host': d.host, 'api_mode': d.api_mode, 'api_port': d.api_port,
                     'api_ssl': d.api_ssl, 'api_user': d.api_user, 'api_password': d.api_password} for d in devs]
        resolvers = [(r.ip, r.name) for r in DnsResolver.query.filter_by(enabled=True).all()]
        resolvers += [(d['host'], f'{d["name"]} (MikroTik)') for d in dev_info if valid_resolver_ip(d['host'])]
        domains = [d.domain for d in DnsDomain.query.filter_by(enabled=True).all()]
        tinfo = [(t.id, t.host, t.check_http, t.check_icmp) for t in targets]
        db.session.commit()  # lepas transaksi sebelum I/O jaringan

        with ThreadPoolExecutor(max_workers=16) as ex:
            http_f = {tid: ex.submit(probe_https, host) for tid, host, ch, _ci in tinfo if ch}
            icmp_hosts = {tid: host for tid, host, _ch, ci in tinfo if ci}
            rt_f = {d['id']: ex.submit(_router_probe_all, d, icmp_hosts) for d in dev_info} if icmp_hosts else {}
            dns_f = {(ip, dom): ex.submit(dns_query, ip, dom) for ip, _n in resolvers for dom in domains}
            http_r = {tid: f.result() for tid, f in http_f.items()}
            rt_r = {did: f.result() for did, f in rt_f.items()}
            dns_r = {k: f.result() for k, f in dns_f.items()}

        now = _now()
        for tid, r in http_r.items():
            apply_result(tid, 'nms', r, now, s['fail_threshold'], s['slow_ms'])
            summary['targets'] += 1
        for did, (res, err) in rt_r.items():
            src = f'mt:{did}'
            if res is None:
                # router tidak terjangkau: bukan salah situs — tandai unknown, alert mikrotik_down yang menangani
                for tid in icmp_hosts:
                    st = DdState.query.filter_by(target_id=tid, source=src).first()
                    if st is None:
                        st = DdState(target_id=tid, source=src)
                        db.session.add(st)
                    st.status, st.detail, st.updated_at = 'unknown', f'router tidak terjangkau: {err}'[:200], now
                continue
            for tid, r in res.items():
                apply_result(tid, src, r, now, s['fail_threshold'], s['slow_ms'])
        for (ip, dom), r in dns_r.items():
            db.session.add(DnsCheck(resolver=ip, domain=dom, ts=now, ok=bool(r['ok']), latency_ms=r.get('latency_ms'),
                                    rcode=r.get('rcode', ''), answers=r.get('answers', ''), flag=r.get('flag', ''),
                                    detail=(r.get('detail') or '')[:200]))
            summary['dns'] += 1
        db.session.commit()
        return summary
    finally:
        _cycle_lock.release()


def prune():
    cutoff = _now() - timedelta(hours=settings()['retention_hours'])
    DdCheck.query.filter(DdCheck.ts < cutoff).delete(synchronize_session=False)
    DnsCheck.query.filter(DnsCheck.ts < cutoff).delete(synchronize_session=False)
    db.session.commit()


def handled_by_rust():
    """True bila pemantau ini sudah dijalankan backend Rust (s4lfanet/nms_rust)."""
    names = os.environ.get('NMS_RUST_POLLERS', '').split(',')
    return 'downdetector' in (n.strip() for n in names)


def run_down_detector(app):
    """Thread latar belakang (dipasang di run_server.py)."""
    if handled_by_rust():
        logger.info('down-detector dijalankan backend Rust (NMS_RUST_POLLERS); utas Python tidak jalan')
        return
    with app.app_context():
        logger.info('down-detector started')
        last_prune = 0.0
        time.sleep(25)
        while True:
            interval = 30
            try:
                s = settings()
                interval = s['interval']
                if s['enabled']:
                    run_cycle(app)
                if time.time() - last_prune > 3600:
                    last_prune = time.time()
                    prune()
            except Exception as e:
                db.session.rollback()
                logger.warning('down-detector cycle failed: %s', e)
            time.sleep(interval)


# ---------------------------------------------------------------------------
# Alert (dipanggil siklus alert)
# ---------------------------------------------------------------------------
def _open(target_id):
    return Notification.query.filter_by(category=CATEGORY, target_type='dd', target_id=target_id,
                                        resolved=False).first()


def target_states(target_id):
    return {s.source: s.status for s in DdState.query.filter_by(target_id=target_id).all()}


def check_down_detector(now, notifications_to_create, alerts_to_send):
    if not settings()['enabled']:
        return
    for t in DdTarget.query.filter_by(enabled=True).all():
        v = verdict(target_states(t.id))
        notif = _open(t.id)
        base = {'olt_id': None, 'olt_name': t.name, 'olt_ip': t.host, 'target_type': 'dd', 'target_id': t.id}
        if v in ALERT_VERDICTS and not notif:
            title = f'🔴 {t.name} down' if v == 'down' else f'🟠 {t.name} bermasalah dari jaringan ISP'
            msg = (f'{title.split(" ", 1)[0]} DOWN DETECTOR\n\nLayanan: {t.name} ({t.host})\n'
                   f'{VERDICT_TEXT[v]}\n\nSumber: {", ".join(f"{k}={x}" for k, x in sorted(target_states(t.id).items()))}')
            sev = 'critical' if v == 'down' else 'warning'
            notifications_to_create.append({'olt_id': None, 'onu_id': None, 'severity': sev, 'category': CATEGORY,
                                            'title': title, 'message': msg, 'target_roles': '',
                                            'target_type': 'dd', 'target_id': t.id})
            alerts_to_send.append(dict(base, type=CATEGORY, severity=sev, title=title, message=msg, is_recovery=False))
        elif v not in ALERT_VERDICTS and v != 'unknown' and notif:
            notif.resolved, notif.resolved_at, notif.is_read = True, now, True
            alerts_to_send.append(dict(base, type=CATEGORY + '_recovery', severity='info',
                                       title=f'✅ {t.name} pulih', message=f'✅ {t.name} ({t.host}) kembali normal.',
                                       is_recovery=True))
