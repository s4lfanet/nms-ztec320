"""Blokir manual IP penyerang di router MikroTik (address-list `nms-blokir`).

Satu-satunya bagian Keamanan MikroTik yang MENULIS ke router, dan hanya atas klik admin. NMS tidak
memasang aturan drop sendiri: admin menempelkan `DROP_RULE` sekali; di sini hanya diperiksa ada/tidak.
"""
import ipaddress
import logging
import socket
from datetime import timedelta

from models import MikrotikDevice, MtSecEvent
import mikrotik_security
from routeros_client import RouterOSClient

logger = logging.getLogger(__name__)

LIST = 'nms-blokir'
TIMEOUT = '1d'
DROP_RULE = (f'/ip firewall raw add chain=prerouting src-address-list={LIST} action=drop '
             f'comment="NMS: blokir manual"')
ATTACK_DAYS = 30
LOGIN_OK_DAYS = 7


class BlockError(Exception):
    def __init__(self, message, status=400, needs_force=False):
        super().__init__(message)
        self.status, self.needs_force = status, needs_force


def _client(dev):
    return RouterOSClient(dev.host, dev.api_mode, dev.api_port, dev.api_ssl,
                          dev.api_user, dev.api_password, timeout=8)


def _own_ips(dev):
    """IP server NMS ke arah router dan IP router itu sendiri."""
    out = set()
    try:
        out.add(socket.gethostbyname(dev.host))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((dev.host, 9))            # tidak mengirim paket
            out.add(s.getsockname()[0])
    except OSError:
        pass
    return out


def public_ipv4(ip):
    """IPv4 publik yang boleh diblokir; BlockError untuk selainnya."""
    try:
        a = ipaddress.ip_address((ip or '').strip())
    except ValueError:
        raise BlockError('Alamat IP tidak valid') from None
    if a.version != 4:
        raise BlockError('Blokir baru mendukung IPv4')
    if not a.is_global or a.is_multicast:
        raise BlockError('IP lokal/privat tidak bisa diblokir dari sini')
    return str(a)


def _why(e):
    text = str(e)
    if 'permission' in text.lower() or 'not allowed' in text.lower():
        return 'user API tidak punya izin write'
    return text[:150]


def _entries(cli):
    return cli.read('ip/firewall/address-list', '.id,list,address,timeout,comment', {'list': LIST}) or []


def _has_drop_rule(cli):
    for menu in ('ip/firewall/raw', 'ip/firewall/filter'):
        for r in cli.read(menu, 'action,src-address-list,disabled') or []:
            if (r.get('src-address-list') == LIST and r.get('action') == 'drop'
                    and str(r.get('disabled', '')).lower() not in ('true', 'yes')):
                return True
    return False


def block(ip, by, now=None, force=False):
    """Masukkan `ip` ke daftar blokir di setiap router yang pernah diserangnya. Return hasil per router."""
    ip = public_ipv4(ip)
    now = now or mikrotik_security._now()
    nets = mikrotik_security._parse_whitelist(mikrotik_security.get_settings()['mt_sec_whitelist'])
    if mikrotik_security._whitelisted(ip, nets):
        raise BlockError('IP ini ada di daftar pengecualian (whitelist)')
    attacked = {e.device_id for e in MtSecEvent.query.filter(
        MtSecEvent.kind == 'login_fail', MtSecEvent.ip == ip,
        MtSecEvent.created_at >= now - timedelta(days=ATTACK_DAYS))}
    devs = [d for d in MikrotikDevice.query.filter_by(enabled=True).order_by(MikrotikDevice.name)
            if d.id in attacked]
    if not devs:
        raise BlockError('Tidak ada percobaan login gagal dari IP ini pada router yang aktif', 404)
    if any(ip in _own_ips(d) for d in devs):
        raise BlockError('Itu IP server NMS atau router sendiri')
    ok = MtSecEvent.query.filter(
        MtSecEvent.kind == 'login_ok', MtSecEvent.ip == ip,
        MtSecEvent.created_at >= now - timedelta(days=LOGIN_OK_DAYS)).first()
    if ok and not force:
        raise BlockError(f'IP ini pernah BERHASIL login sebagai "{ok.user}" dalam {LOGIN_OK_DAYS} hari terakhir. '
                         'Pastikan bukan IP Anda sendiri.', 409, needs_force=True)
    results = []
    for d in devs:
        res = {'router': d.name, 'ok': False, 'error': '', 'drop_rule': None}
        try:
            with _client(d) as cli:
                if not any(r.get('address') == ip for r in _entries(cli)):
                    cli.address_list_add(LIST, ip, TIMEOUT, f'NMS: diblokir oleh {by}'[:100])
                res['ok'] = True
                try:
                    res['drop_rule'] = _has_drop_rule(cli)
                except Exception as e:
                    logger.warning('mt-block %s cek aturan drop: %s', d.host, e)
        except Exception as e:
            res['error'] = _why(e)
            logger.warning('mt-block %s: %s', d.host, e)
        results.append(res)
    return results


def unblock(ip, device_id):
    ip = public_ipv4(ip)
    d = MikrotikDevice.query.filter_by(id=device_id).first()
    if not d:
        raise BlockError('Router tidak ditemukan', 404)
    try:
        with _client(d) as cli:
            found = [r for r in _entries(cli) if r.get('address') == ip]
            for r in found:
                cli.address_list_remove(r['.id'])
    except Exception as e:
        raise BlockError(f'{d.name}: {_why(e)}', 502) from e
    return len(found)


def blocked():
    """(daftar IP terblokir, pesan gagal per router) — dibaca langsung dari router."""
    out, errors = [], []
    for d in MikrotikDevice.query.filter_by(enabled=True).order_by(MikrotikDevice.name):
        try:
            with _client(d) as cli:
                out += [{'device_id': d.id, 'router': d.name, 'ip': r.get('address', ''),
                         'timeout': r.get('timeout', ''), 'comment': r.get('comment', '')} for r in _entries(cli)]
        except Exception as e:
            errors.append(f'{d.name}: {_why(e)}')
    return out, errors
