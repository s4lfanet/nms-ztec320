"""Provisioning otomatis Native ACS — pengganti preset/provision GenieACS.

Aturan = kondisi (data model, pabrikan, produk) + daftar parameter yang harus disetel. Tiap siklus NMS
membandingkan parameter yang SUDAH dibaca dari modem (`acs_parameters`) dengan nilai yang diinginkan dan
hanya mengirim tugas `SetParameterValues` untuk yang berbeda (idempoten — tidak mengulang terus seperti
`too_many_commits` di GenieACS). Prinsip keamanan:

- hanya parameter yang DILAPORKAN modem yang disetel (kecuali ditandai `optional: false`), jadi path
  vendor lain tidak pernah dikirim ke modem yang salah;
- aturan baru selalu mulai `dry_run` (hanya menghitung "akan diubah"), `apply` harus dipilih eksplisit;
- nilai rahasia (password) dienkripsi, tidak pernah dikirim ke tampilan/log, dan tidak bisa dibaca ulang
  dari modem → disetel ulang hanya bila definisi aturan berubah atau modem factory reset (BOOTSTRAP baru);
- satu tugas per aturan per perangkat (SPV atomik: parameter yang ditolak satu aturan tidak menggagalkan
  aturan lain); gagal berulang (nilai tak berubah setelah `MAX_ATTEMPTS`) → status `failed`, berhenti.
"""
import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone

import acs_client
from extensions import logger
from models import (AcsDevice, AcsParameter, AcsProvRule, AcsProvState, AcsDeviceMap, AcsTask, SystemConfig,
                    db, decrypt_field, encrypt_field)

CYCLE_TASK_LIMIT = 20     # perangkat dengan tugas baru per siklus
CHECK_LIMIT = 60          # perangkat yang diperiksa per siklus (bergilir)
MAX_ATTEMPTS = 3
CREATED_BY = 'nms-prov'
XSD = ('string', 'boolean', 'unsignedInt', 'int')
VAR_RE = re.compile(r'\{([a-z_0-9]+)\}')
SYSTEM_VARS = ('root', 'acs_url', 'acs_user', 'acs_pass', 'cr_user', 'cr_pass', 'wan_name')
ROOTS = {'tr098': 'InternetGatewayDevice', 'tr181': 'Device'}

_IGD = 'InternetGatewayDevice.'


def _p(path, value, typ='string', secret=False, **kw):
    d = {'path': path, 'value': value, 'type': typ, 'secret': secret, 'optional': True}
    d.update(kw)
    return d


_MS = '{root}.ManagementServer.'
_USER_PATHS = [  # dari virtual parameter userAdmin / userPassword GenieACS asli
    ('X_CU_Function.Web.UserName', 'X_CU_Function.Web.UserPassword'),
    ('UserInterface.X_ZTE-COM_WebUserInfo.UserName', 'UserInterface.X_ZTE-COM_WebUserInfo.UserPassword'),
    ('UserInterface.X_HW_WebUserInfo.1.UserName', 'UserInterface.X_HW_WebUserInfo.1.Password'),
    ('DeviceInfo.X_FH_Account.X_FH_WebUserInfo.WebUsername', 'DeviceInfo.X_FH_Account.X_FH_WebUserInfo.WebPassword'),
    ('User.2.Username', 'User.2.Password'),
    ('DeviceInfo.X_CT-COM_TeleComAccount.UserAccount.2.UserName', 'DeviceInfo.X_CT-COM_TeleComAccount.UserAccount.2.Password'),
    ('X_ZTE-COM_UserInterface.X_ZTE-COM_WebUserInfo.UserName', 'X_ZTE-COM_UserInterface.X_ZTE-COM_WebUserInfo.UserPassword'),
    ('X_Authentication.Account.UserName', 'X_Authentication.Account.Password'),
]
_SUPER_PATHS = [  # superAdmin / superPassword
    ('X_CU_Function.Web.AdminName', 'X_CU_Function.Web.AdminPassword'),
    ('UserInterface.X_ZTE-COM_WebUserInfo.AdminName', 'UserInterface.X_ZTE-COM_WebUserInfo.AdminPassword'),
    ('UserInterface.X_HW_WebUserInfo.2.UserName', 'UserInterface.X_HW_WebUserInfo.2.Password'),
    ('DeviceInfo.X_CMCC_TeleComAccount.Username', 'DeviceInfo.X_CMCC_TeleComAccount.Password'),
    ('DeviceInfo.X_FH_Account.X_FH_WebUserInfo.WebSuperUsername', 'DeviceInfo.X_FH_Account.X_FH_WebUserInfo.WebSuperPassword'),
    ('User.1.Username', 'User.1.Password'),
    ('DeviceInfo.X_CT-COM_TeleComAccount.UserAccount.1.UserName', 'DeviceInfo.X_CT-COM_TeleComAccount.UserAccount.1.Password'),
    ('X_ZTE-COM_UserInterface.X_ZTE-COM_WebUserInfo.AdminName', 'X_ZTE-COM_UserInterface.X_ZTE-COM_WebUserInfo.AdminPassword'),
    ('X_Authentication.WebAccount.UserName', 'X_Authentication.WebAccount.Password'),
]
_HW_SKIP = 'EG8041V5,HS8145C5,EG8141A5,HG8245H5,HG8145V5'


def _admin_params():
    out = []
    for u, pw in _USER_PATHS:
        out += [_p(_IGD + u, '{admin_user}'), _p(_IGD + pw, '{admin_pass}', secret=True)]
    for u, pw in _SUPER_PATHS:
        out += [_p(_IGD + u, '{super_user}'), _p(_IGD + pw, '{super_pass}', secret=True)]
    out.append(_p(_IGD + 'DeviceInfo.X_CT-COM_TeleComAccount.Password', '{super_pass}', secret=True))
    return out


def _remote_web_params():
    hw = _IGD + 'X_HW_Security.'
    fh = _IGD + 'X_FH_'
    zte = _IGD + 'Firewall.'
    sc = zte + 'X_ZTE-COM_ServiceControl.IPV4ServiceControl.1.'
    out = [
        # Huawei
        _p(_IGD + 'UserInterface.X_HW_WebUserInfo.1.Enable', 'true', 'boolean'),
        _p(_IGD + 'UserInterface.X_HW_WebUserInfo.2.Enable', 'true', 'boolean'),
        _p(hw + 'AclServices.SSHWanEnable', 'true', 'boolean'),
        _p(hw + 'AclServices.HTTPWanEnable', 'true', 'boolean'),
        _p(hw + 'AclServices.TELNETWanEnable', 'true', 'boolean'),
        _p(hw + 'X_HW_FirewallLevel', 'User-defined', products='8245H5'),
        _p(hw + 'X_HW_FirewallLevel', 'Disabled', skip_products='8245H5'),
        _p(hw + 'Dosfilter.IcmpEchoReplyEn', '0'),
        _p(hw + 'AclServices.WanAccess.1.Enable', '1', skip_products=_HW_SKIP),
        _p(hw + 'AclServices.WanAccess.1.Protocol', 'HTTP', skip_products=_HW_SKIP),
        _p(hw + 'AclServices.WanAccess.1.WanName', '{wan_name}', skip_products=_HW_SKIP),
        # FiberHome
        _p(fh + 'FireWall.REMOTEACCEnable', 'true', 'boolean'),
        _p(fh + 'Remoteweblogin.webloginenable', '1'),
        _p(_IGD + 'UserInterface.X_FH_WebUserInfo.RemoteAccess', '1'),
        _p(fh + 'ACL.Enable', '1'),
        _p(fh + 'ACL.Rule.1.Direction', '1'),
        _p(fh + 'ACL.Rule.1.Enable', '1'),
        _p(fh + 'ACL.Rule.1.Protocol', 'ALL'),
        # CMCC
        _p(_IGD + 'X_CMCC_Security.FirewallEnable', 'FALSE'),
        _p(_IGD + 'X_CMCC_Security.FirewallLevel', '0'),
        # ZTE
        _p(zte + 'Enable', 'false', 'boolean', manufacturers='ZTE'),
        _p(zte + 'Config', 'Low', manufacturers='ZTE'),
        _p(sc + 'Enable', 'true', 'boolean', manufacturers='ZTE'),
        _p(sc + 'Mode', 'Accept', manufacturers='ZTE'),
        _p(sc + 'Ingress', 'WAN_ALL', manufacturers='ZTE'),
        _p(sc + 'ServiceType', 'HTTP', manufacturers='ZTE'),
    ]
    for t in ('WANIPConnection', 'WANPPPConnection'):  # Nokia / Alcatel-Lucent (ALCL): web GUI dari WAN
        base = _IGD + f'WANDevice.1.WANConnectionDevice.*.{t}.*.X_ALU-COM_WanAccessCfg.'
        out += [_p(base + 'HttpDisabled', 'false', 'boolean', manufacturers='ALCL,Alcatel,Nokia'),
                _p(base + 'HttpsDisabled', 'false', 'boolean', manufacturers='ALCL,Alcatel,Nokia')]
    return out


BUILTINS = [
    {'key': 'acs_core', 'name': 'ACS & Connection Request',
     'desc': 'ACS URL, username/password ACS, Connection Request, Inform berkala (preset "inform" GenieACS).',
     'vars': {'inform_interval': {'value': '300', 'secret': False}},
     'params': [
         _p(_MS + 'URL', '{acs_url}'), _p(_MS + 'Username', '{acs_user}'),
         _p(_MS + 'Password', '{acs_pass}', secret=True),
         _p(_MS + 'ConnectionRequestUsername', '{cr_user}'),
         _p(_MS + 'ConnectionRequestPassword', '{cr_pass}', secret=True),
         _p(_MS + 'PeriodicInformEnable', 'true', 'boolean'),
         _p(_MS + 'PeriodicInformInterval', '{inform_interval}', 'unsignedInt')]},
    {'key': 'acs_connreq', 'name': 'Connection Request saja',
     'desc': 'Hanya kredensial Connection Request (preset "connreq" GenieACS multitab). Tidak mengubah URL/akun ACS atau interval '
             'Inform. Pakai bila "ACS & Connection Request" tidak diaktifkan; nilainya sama, jadi aman dipasang bersamaan.',
     'vars': {},
     'params': [_p(_MS + 'ConnectionRequestUsername', '{cr_user}'),
                _p(_MS + 'ConnectionRequestPassword', '{cr_pass}', secret=True)]},
    {'key': 'acs_default', 'name': 'Bawaan Huawei (default)',
     'desc': 'Bagian provision "default" GenieACS multitab yang menulis ke modem: kosongkan X_HW_VenderClassID pada WAN IP Huawei. '
             'Refresh parameter/VP-nya sudah ditangani auto-refresh dan preset "default".',
     'vars': {},
     'params': [_p(_IGD + 'WANDevice.1.WANConnectionDevice.1.WANIPConnection.1.X_HW_VenderClassID', '', manufacturers='huawei')]},
    {'key': 'acs_admin', 'name': 'User & super admin modem',
     'desc': 'Akun admin web modem per vendor (virtual parameter userAdmin/superAdmin GenieACS). Isi variabel dulu.',
     'vars': {'admin_user': {'value': '', 'secret': False}, 'admin_pass': {'value': '', 'secret': True},
              'super_user': {'value': '', 'secret': False}, 'super_pass': {'value': '', 'secret': True}},
     'params': _admin_params()},
    {'key': 'acs_ntp', 'name': 'Waktu (NTP)',
     'desc': 'Aktifkan NTP dan isi server waktu di modem (zona waktu tidak diubah).',
     'vars': {'ntp_server': {'value': 'id.pool.ntp.org', 'secret': False}},
     'params': [_p('{root}.Time.Enable', 'true', 'boolean'), _p('{root}.Time.NTPServer1', '{ntp_server}')]},
    {'key': 'acs_remote_web', 'name': 'Akses web remote (WAN)',
     'desc': 'Buka web modem dari WAN: ACL/firewall per vendor (preset "remoteweb" GenieACS). Tanpa pembuatan aturan ACL baru.',
     'vars': {}, 'params': _remote_web_params()},
]


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------------ definisi aturan

def _split(s):
    return [x.strip().lower() for x in (s or '').split(',') if x.strip()]


def load_vars(rule):
    try:
        return json.loads(rule.vars or '{}')
    except ValueError:
        return {}


def load_params(rule):
    try:
        return json.loads(rule.params or '[]')
    except ValueError:
        return []


def var_value(v):
    val = (v or {}).get('value') or ''
    return decrypt_field(val) if (v or {}).get('secret') and val else val


def store_var(name, value, secret):
    return {'value': encrypt_field(value) if (secret and value) else value, 'secret': bool(secret)}


def system_vars():
    cfg = {c.key: c.value for c in SystemConfig.query.filter(SystemConfig.key.like('acs_%')).all()}
    dec = lambda k: decrypt_field(cfg.get(k) or '') if cfg.get(k) else ''  # noqa: E731
    return {'acs_url': (cfg.get('acs_public_url') or '').strip(), 'acs_user': cfg.get('acs_cwmp_username') or '',
            'acs_pass': dec('acs_cwmp_password_enc'), 'cr_user': cfg.get('acs_cr_username') or '',
            'cr_pass': dec('acs_cr_password_enc')}


def rule_hash(rule, sysv):
    body = {'m': [rule.data_model, rule.manufacturers, rule.products, rule.skip_products],
            'p': load_params(rule), 'v': {k: var_value(v) for k, v in load_vars(rule).items()},
            's': {k: sysv.get(k, '') for k in ('acs_url', 'acs_user', 'acs_pass', 'cr_user', 'cr_pass')}}
    return hashlib.sha1(json.dumps(body, sort_keys=True).encode()).hexdigest()


def applies_to(rule, d):
    if rule.data_model and rule.data_model != d.data_model:
        return False
    man = _split(rule.manufacturers)
    if man and not any(m in (d.manufacturer or '').lower() for m in man):
        return False
    prod = f'{d.product_class or ""} {d.model_name or ""}'.lower()
    if _split(rule.products) and not any(p in prod for p in _split(rule.products)):
        return False
    if any(p in prod for p in _split(rule.skip_products)):
        return False
    return True


def _param_applies(item, d):
    prod = f'{d.product_class or ""} {d.model_name or ""}'.lower()
    man = _split(item.get('manufacturers'))
    if man and not any(m in (d.manufacturer or '').lower() for m in man):
        return False
    only = _split(item.get('products'))
    if only and not any(p in prod for p in only):
        return False
    return not any(p in prod for p in _split(item.get('skip_products')))


def wan_name(params):
    """WAN pertama yang punya IP (format Huawei AclServices.WanAccess: wan1.<i>.ip1 / wan1.<i>.ppp1)."""
    best = None
    for path, (val, _s) in params.items():
        m = re.match(r'^InternetGatewayDevice\.WANDevice\.1\.WANConnectionDevice\.(\d+)\.(WANIPConnection|WANPPPConnection)\.1\.ExternalIPAddress$', path)
        if m and val and val != '0.0.0.0':
            n = int(m.group(1))
            cand = (n, f'wan1.{n}.{"ip1" if m.group(2) == "WANIPConnection" else "ppp1"}')
            if best is None or cand < best:
                best = cand
    return best[1] if best else None


def _resolve(text, ctx):
    """Ganti {var}; None bila ada variabel yang belum terisi."""
    missing = []

    def sub(m):
        v = ctx.get(m.group(1))
        if v in (None, ''):
            missing.append(m.group(1))
            return ''
        return str(v)
    out = VAR_RE.sub(sub, text or '')
    return (None, missing) if missing else (out, [])


def _same(cur, want, typ):
    if cur is None:
        return False
    c, w = str(cur).strip(), str(want).strip()
    if typ == 'boolean':
        norm = {'1': 'true', 'true': 'true', '0': 'false', 'false': 'false'}
        return norm.get(c.lower(), c) == norm.get(w.lower(), w)
    if typ in ('int', 'unsignedInt'):
        try:
            return int(float(c)) == int(float(w))
        except ValueError:
            return False
    return c == w


def _expand(path, params):
    if '*' not in path:
        return [path]
    rx = re.compile('^' + re.escape(path).replace(r'\*', r'[^.]+') + '$')
    return sorted(p for p in params if rx.match(p))


def plan(rule, d, params, sysv):
    """Rencana satu aturan untuk satu perangkat.
    params: {path: (value, secret)}. Return {'changes': [...], 'ok': n, 'skipped': [var...], 'secret_pending': bool}
    changes: non-rahasia yang berbeda + semua rahasia (yang diterapkan hanya bila state mengizinkan)."""
    ctx = {k: v for k, v in sysv.items()}
    ctx['root'] = ROOTS.get(d.data_model, 'InternetGatewayDevice')
    ctx['wan_name'] = wan_name(params)
    for k, v in load_vars(rule).items():
        ctx[k] = var_value(v)
    changes, ok, skipped = [], 0, set()
    for item in load_params(rule):
        if not _param_applies(item, d):
            continue
        path_t, pm = _resolve(item.get('path', ''), ctx)
        if path_t is None:
            skipped.update(pm)
            continue
        optional = item.get('optional', True)
        paths = [x for x in _expand(path_t, params) if x in params or not optional]
        if not paths:
            continue      # modem tidak melaporkan parameter ini → bukan untuk modem ini
        val, vm = _resolve(str(item.get('value', '')), ctx)
        if val is None:
            skipped.update(vm)
            continue
        typ = item.get('type') if item.get('type') in XSD else 'string'
        for path in paths:
            cur, sec = params.get(path, (None, False))
            secret = bool(item.get('secret')) or bool(sec)
            if secret:
                changes.append({'path': path, 'value': val, 'type': typ, 'secret': True})
            elif _same(cur, val, typ):
                ok += 1
            else:
                changes.append({'path': path, 'value': val, 'type': typ, 'secret': False})
    return {'changes': changes, 'ok': ok, 'skipped': sorted(skipped)}


# ------------------------------------------------------------------ data perangkat

def device_params(device_id):
    rows = (db.session.query(AcsParameter.path, AcsParameter.value, AcsParameter.secret)
            .filter(AcsParameter.device_id == device_id).all())
    return {p: (v, bool(s)) for p, v, s in rows}


def candidate_devices(now=None, limit=None):
    """Perangkat online dengan data model dikenal dan parameter sudah pernah diambil (GPV selesai)."""
    from routes_acs import ONLINE_WINDOW_S
    now = now or _now()
    done = {k for (k,) in db.session.query(AcsTask.device_key).filter(
        AcsTask.rpc == 'GetParameterValues', AcsTask.status == 'completed').distinct()}
    q = AcsDevice.query.filter(AcsDevice.last_inform_at >= now - timedelta(seconds=ONLINE_WINDOW_S),
                               AcsDevice.data_model.in_(list(ROOTS)))
    devs = [d for d in q.order_by(AcsDevice.id).all() if d.device_key in done]
    return devs[:limit] if limit else devs


def _secret_due(state, h, d):
    """Rahasia disetel bila belum pernah, definisi berubah, atau modem factory reset sesudah penerapan."""
    if state is None or state.rule_hash != h or state.applied_at is None:
        return True
    return bool(d.last_bootstrap_at and d.last_bootstrap_at > state.applied_at)


def evaluate(rule, d, params, sysv, state):
    """(status, changes, note) tanpa efek samping. `changes` = yang HARUS dikirim sekarang."""
    h = rule_hash(rule, sysv)
    pl = plan(rule, d, params, sysv)
    due_secret = _secret_due(state, h, d)
    todo = [c for c in pl['changes'] if not c['secret'] or due_secret]
    if not todo:
        if pl['skipped'] and not pl['ok'] and not pl['changes']:
            return 'blocked', [], 'variabel belum diisi: ' + ', '.join(pl['skipped'])
        return 'ok', [], ('variabel kosong dilewati: ' + ', '.join(pl['skipped'])) if pl['skipped'] else None
    if state is not None and state.rule_hash == h and state.attempts >= MAX_ATTEMPTS:
        return 'failed', [], f'nilai tidak berubah setelah {MAX_ATTEMPTS} percobaan: ' + ', '.join(c['path'].rsplit('.', 1)[-1] for c in todo[:5])
    note = f'{len(todo)} parameter: ' + ', '.join(c['path'].split('.', 2)[-1][-40:] for c in todo[:4])
    return 'dry_run' if rule.mode != 'apply' else 'applied', todo, note


# ------------------------------------------------------------------ siklus

def _active_task(state):
    if state is None or state.task_id is None:
        return False
    t = db.session.get(AcsTask, state.task_id)
    return t is not None and t.status in ('queued', 'running')


def run_cycle(now=None):
    stats = {'checked': 0, 'queued': 0, 'dry': 0, 'error': None}
    rules = AcsProvRule.query.filter_by(enabled=True).order_by(AcsProvRule.id).all()
    if not rules:
        return stats
    can_send = acs_client.configured()
    sysv = system_vars()
    devs = candidate_devices(now)
    if not devs:
        return stats
    # Bergilir: yang paling lama tidak diperiksa dulu (perangkat tanpa state paling awal).
    last = {did: ts for did, ts in db.session.query(AcsProvState.device_id, db.func.min(AcsProvState.checked_at))
            .filter(AcsProvState.rule_id.in_([r.id for r in rules])).group_by(AcsProvState.device_id)}
    devs.sort(key=lambda d: (last.get(d.id) is not None, last.get(d.id) or datetime.min, d.id))
    import onu_config
    sent_devices = 0
    bucket = int(time.time() // 3600)
    now = now or _now()
    for d in devs[:CHECK_LIMIT]:
        stats['checked'] += 1
        m = AcsDeviceMap.query.filter_by(device_id=d.id).first()
        if m is not None and (m.stale or onu_config.current_lock(m.onu_id)):
            continue
        params = device_params(d.id)
        states = {s.rule_id: s for s in AcsProvState.query.filter_by(device_id=d.id).all()}
        for rule in rules:
            if not applies_to(rule, d):
                continue
            st = states.get(rule.id)
            if _active_task(st):
                continue
            status, todo, note = evaluate(rule, d, params, sysv, st)
            h = rule_hash(rule, sysv)
            if st is None:
                st = AcsProvState(device_id=d.id, rule_id=rule.id, rule_hash=h, attempts=0)
                db.session.add(st)
            st.checked_at, st.note = now, note
            if status == 'dry_run':
                st.status = 'dry_run'
                stats['dry'] += 1
            elif status == 'applied':
                if not can_send or sent_devices >= CYCLE_TASK_LIMIT:
                    st.status = 'dry_run'    # belum dikirim (layanan mati / batas siklus) — dicoba lagi nanti
                    continue
                try:
                    st.attempts = (st.attempts + 1) if st.rule_hash == h and st.applied_at else 1
                    st.rule_hash, st.applied_at = h, now
                    db.session.commit()      # lepas kunci tulis SQLite sebelum memanggil layanan ACS
                    task = acs_client.create_task(
                        d.device_key,
                        {'rpc': 'SetParameterValues', 'parameter_key': f'nms-prov-{rule.id}'[:32],
                         'params': [{'name': c['path'], 'value': c['value'], 'xsd_type': c['type']} for c in todo]},
                        created_by=CREATED_BY, idempotency_key=f'prov{rule.id}-{d.id}-{h[:8]}-{st.attempts}-{bucket}')
                    st.task_id, st.status = task.get('id'), 'pending'
                    names = [c['path'] for c in todo if not c['secret']]
                    if names:
                        acs_client.create_task(d.device_key, {'rpc': 'GetParameterValues', 'names': names[:100]},
                                               created_by=CREATED_BY,
                                               idempotency_key=f'provv{rule.id}-{d.id}-{h[:8]}-{st.attempts}-{bucket}')
                    stats['queued'] += 1
                    sent_devices += 1
                except acs_client.AcsUnavailable as e:
                    stats['error'] = str(e)
                    st.status = 'dry_run'
                    db.session.commit()
                    return stats
                except acs_client.AcsRejected as e:
                    st.status, st.note = 'failed', str(e)[:300]
            else:
                st.status = status      # ok | blocked | failed
                if status == 'ok' and st.rule_hash != h:
                    st.rule_hash = h
                    st.attempts = 0
        db.session.commit()
    if stats['queued'] or stats['dry']:
        logger.info('acs provisioning: %s diperiksa, %s tugas, %s menunggu penerapan', stats['checked'], stats['queued'], stats['dry'])
    return stats


def preview(rule, limit=400):
    """Simulasi tanpa efek samping: berapa perangkat yang akan diubah oleh aturan ini."""
    sysv = system_vars()
    out = {'devices': 0, 'would_change': 0, 'ok': 0, 'blocked': 0, 'failed': 0, 'sample': []}
    for d in candidate_devices(limit=limit):
        if not applies_to(rule, d):
            continue
        out['devices'] += 1
        st = AcsProvState.query.filter_by(device_id=d.id, rule_id=rule.id).first()
        status, todo, note = evaluate(rule, d, device_params(d.id), sysv, st)
        if status in ('dry_run', 'applied'):
            out['would_change'] += 1
            if len(out['sample']) < 30:
                out['sample'].append({'device_id': d.id, 'serial': d.serial_number,
                                      'model': d.model_name or d.product_class,
                                      'changes': [{'path': c['path'], 'value': None if c['secret'] else c['value'],
                                                   'secret': c['secret']} for c in todo[:12]]})
        elif status in out:
            out[status] += 1
        else:
            out['ok'] += 1
    return out


def seed_builtins(by=None):
    have = {r.builtin_key for r in AcsProvRule.query.filter(AcsProvRule.builtin_key.isnot(None)).all()}
    now, n = _now(), 0
    for b in BUILTINS:
        if b['key'] in have:
            continue
        db.session.add(AcsProvRule(builtin_key=b['key'], name=b['name'], enabled=False, mode='dry_run',
                                   params=json.dumps(b['params']), vars=json.dumps(b['vars']),
                                   created_at=now, updated_at=now, updated_by=by))
        n += 1
    db.session.commit()
    return n
