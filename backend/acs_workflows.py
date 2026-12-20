"""Workflow Native ACS — padanan provision GenieACS multitab yang membuat OBJEK (nokia_pppoe, ACL FiberHome Direction 0,
aturan web ZTE `IPV4ServiceControl`), yang tidak bisa dilakukan aturan Provision (hanya SetParameterValues).

Cara kerja = REKONSILIASI: tiap siklus membaca kondisi modem dari `acs_parameters`, menentukan SATU langkah berikutnya
(SetParameterValues / AddObject / refresh), mengirimnya, menunggu selesai, lalu membaca ulang. Karena keputusan selalu dari
kondisi terkini, workflow aman diulang (tidak menumpuk objek), dan batas langkah/waktu menghentikan yang macet.
Keamanan: dibuat eksplisit oleh operator (izin configure_onu + konfirmasi) atau lewat aksi preset (yang mulai dry-run);
password PPPoE dienkripsi, tidak pernah dikembalikan API/log; satu workflow berjalan per modem per jenis; maks 24 langkah
dan 30 menit; AddObject dibatasi pada tabel yang ada di daftar putih di bawah.
"""
import json
import re
from datetime import datetime, timedelta, timezone

import acs_client
from acs_provision import _same, device_params
from extensions import logger
from models import AcsDevice, AcsTask, AcsWorkflow, db, decrypt_field, encrypt_field

KINDS = ('nokia_pppoe', 'fh_acl_rules', 'zte_http_wan')
MAX_STEPS = 24
MAX_AGE = timedelta(minutes=30)
CYCLE_LIMIT = 20
CREATED_BY = 'nms-workflow'
COOLDOWN = timedelta(hours=24)       # workflow otomatis (preset) yang sudah selesai tidak dibuat ulang dalam jangka ini
WCD = 'InternetGatewayDevice.WANDevice.1.WANConnectionDevice.'
FH_RULES = 'InternetGatewayDevice.X_FH_ACL.Rule.'
ZTE_SC = 'InternetGatewayDevice.Firewall.X_ZTE-COM_ServiceControl.IPV4ServiceControl.'
_ADD_OK = [re.compile(r'^' + re.escape(WCD) + r'$'),
           re.compile(r'^' + re.escape(WCD) + r'\d+\.WANPPPConnection\.$'),
           re.compile(r'^' + re.escape(FH_RULES) + r'$'),
           re.compile(r'^' + re.escape(ZTE_SC) + r'$')]


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _v(P, path):
    t = P.get(path)
    return t[0] if t else None


def _int(x):
    try:
        return int(str(x).strip())
    except (TypeError, ValueError):
        return None


def _bool(x):
    return str(x).strip().lower() in ('1', 'true')


def _rows(P, table, leaf):
    """{indeks: nilai} untuk `table<N>.leaf`."""
    pat = re.compile(r'^' + re.escape(table) + r'(\d+)\.' + re.escape(leaf) + r'$')
    out = {}
    for k, (val, _s) in P.items():
        m = pat.match(k)
        if m:
            out[int(m.group(1))] = val
    return out


def _spv(items, note):
    return {'op': 'spv', 'items': items, 'note': note}


def _add(table, note):
    return {'op': 'add', 'table': table, 'note': note}


def _done(note):
    return {'op': 'done', 'note': note}


def _fail(note):
    return {'op': 'fail', 'note': note}


def _diff(P, items):
    return [it for it in items if not _same(_v(P, it[0]), it[1], it[2])]


# ---------------------------------------------------------------- jenis workflow
def plan_nokia(d, P, args, st):
    if (d.manufacturer or '').upper() != 'ALCL':
        return _done('bukan Nokia/ALCL — tidak berlaku')
    vlan, user = int(args['vlan']), args['username']
    if not any(k.startswith(WCD) for k in P):
        return {'op': 'refresh', 'names': [WCD], 'note': 'ambil data WAN'}
    vl = _rows(P, WCD, 'X_CT-COM_WANGponLinkConfig.VLANIDMark')
    idx = next((i for i, v in sorted(vl.items()) if _int(v) == vlan), None)
    if idx is None:   # pakai WCD kosong (VLAN 0, tanpa koneksi) sisa percobaan sebelumnya
        for i, v in sorted(vl.items()):
            if _int(v) == 0 and _int(_v(P, f'{WCD}{i}.WANPPPConnectionNumberOfEntries')) == 0 \
                    and _int(_v(P, f'{WCD}{i}.WANIPConnectionNumberOfEntries')) == 0:
                idx = i
                break
    if idx is None:
        if st.get('adds_wcd', 0) >= 1:
            return _fail('WANConnectionDevice baru tidak muncul setelah ditambah')
        st['adds_wcd'] = st.get('adds_wcd', 0) + 1
        return _add(WCD, 'tambah WANConnectionDevice')
    wcd = f'{WCD}{idx}.'
    link = wcd + 'X_CT-COM_WANGponLinkConfig.'
    if not (_bool(_v(P, link + 'Enable')) and _int(_v(P, link + 'Mode')) == 2):   # Mode tagged dulu, baru VLAN
        return _spv([(link + 'Enable', 'true', 'boolean'), (link + 'Mode', '2', 'unsignedInt')], 'aktifkan link, mode tagged')
    if _int(_v(P, link + 'VLANIDMark')) != vlan:
        return _spv([(link + 'VLANIDMark', str(vlan), 'unsignedInt')], f'set VLAN {vlan}')
    ppp = wcd + 'WANPPPConnection.'
    pidx = sorted({int(m.group(1)) for k in P for m in [re.match(re.escape(ppp) + r'(\d+)\.', k)] if m})
    if not pidx:
        if st.get('adds_ppp', 0) >= 1:
            return _fail('WANPPPConnection baru tidak muncul setelah ditambah')
        st['adds_ppp'] = st.get('adds_ppp', 0) + 1
        return _add(ppp, 'tambah WANPPPConnection')
    p1 = f'{ppp}{pidx[0]}.'
    want = [(p1 + 'Enable', 'true', 'boolean'), (p1 + 'ConnectionType', 'IP_Routed', 'string'),
            (p1 + 'NATEnabled', 'true', 'boolean'), (p1 + 'Username', user, 'string')]
    if (p1 + 'X_D0542D_ServiceList') in P:
        want.append((p1 + 'X_D0542D_ServiceList', 'INTERNET', 'string'))
    todo = _diff(P, want)
    if todo:
        return _spv(todo, 'set parameter PPPoE')
    if args.get('has_password') and not st.get('pw_set'):
        st['pw_set'] = True
        return {'op': 'spv', 'items': [(p1 + 'Password', None, 'string')], 'secret': True, 'note': 'set password PPPoE'}
    return _done(f'WAN PPPoE siap (WCD {idx}, VLAN {vlan})')


def plan_fh(d, P, args, st):
    if 'InternetGatewayDevice.X_FH_ACL.Enable' not in P:
        return _done('bukan FiberHome / tabel ACL tidak ada — tidak berlaku')
    dirs, ena, pro = (_rows(P, FH_RULES, leaf) for leaf in ('Direction', 'Enable', 'Protocol'))
    for want in ('1', '0'):
        have = next((i for i, v in sorted(dirs.items()) if str(v) == want), None)
        if have is None:
            blank = next((i for i, v in sorted(dirs.items()) if str(v or '') == ''), None)
            if blank is not None:
                return _spv([(f'{FH_RULES}{blank}.Direction', want, 'string'), (f'{FH_RULES}{blank}.Enable', '1', 'string'),
                             (f'{FH_RULES}{blank}.Protocol', 'ALL', 'string')], f'isi aturan ACL Direction {want}')
            if st.get('adds', 0) >= 2:
                return _fail('aturan ACL baru tidak muncul setelah ditambah')
            st['adds'] = st.get('adds', 0) + 1
            return _add(FH_RULES, f'tambah aturan ACL (Direction {want})')
        todo = _diff(P, [(f'{FH_RULES}{have}.Enable', '1', 'string'), (f'{FH_RULES}{have}.Protocol', 'ALL', 'string')])
        if todo:
            return _spv(todo, f'rapikan aturan ACL Direction {want}')
    return _done('aturan ACL FiberHome (Direction 1 & 0) siap')


def plan_zte(d, P, args, st):
    if (d.manufacturer or '').upper() != 'ZTE':
        return _done('bukan ZTE — tidak berlaku')
    st_ = _rows(P, ZTE_SC, 'ServiceType')
    ing = _rows(P, ZTE_SC, 'Ingress')
    ok = next((i for i, v in sorted(st_.items()) if str(v) == 'HTTP' and str(ing.get(i)) == 'WAN_ALL'), None)
    if ok is None:
        blank = next((i for i, v in sorted(st_.items()) if str(v or '') == ''), None)
        if blank is None:
            if st.get('adds', 0) >= 1:
                return _fail('aturan layanan baru tidak muncul (modem mungkin tidak mendukung)')
            st['adds'] = st.get('adds', 0) + 1
            return _add(ZTE_SC, 'tambah aturan layanan HTTP dari WAN')
        ok = blank
        items = [(f'{ZTE_SC}{ok}.ServiceType', 'HTTP', 'string'), (f'{ZTE_SC}{ok}.Ingress', 'WAN_ALL', 'string'),
                 (f'{ZTE_SC}{ok}.Mode', 'Accept', 'string'), (f'{ZTE_SC}{ok}.Enable', 'true', 'boolean')]
        return _spv(items, 'isi aturan HTTP dari WAN')
    todo = _diff(P, [(f'{ZTE_SC}{ok}.Mode', 'Accept', 'string'), (f'{ZTE_SC}{ok}.Enable', 'true', 'boolean')])
    return _spv(todo, 'rapikan aturan HTTP') if todo else _done('aturan web ZTE dari WAN siap')


PLANNERS = {'nokia_pppoe': plan_nokia, 'fh_acl_rules': plan_fh, 'zte_http_wan': plan_zte}


# ---------------------------------------------------------------- API internal
def validate_args(kind, raw, d):
    """→ (args bersih, secret|None, galat)."""
    if kind not in KINDS:
        return None, None, 'jenis workflow tidak dikenal'
    if kind != 'nokia_pppoe':
        return {}, None, None
    if (d.manufacturer or '').upper() != 'ALCL':
        return None, None, 'WAN PPPoE ini hanya untuk modem Nokia/ALCL'
    raw = raw or {}
    vlan = _int(raw.get('vlan'))
    user = str(raw.get('username') or '').strip()
    pw = raw.get('password')
    if vlan is None or not 1 <= vlan <= 4094:
        return None, None, 'VLAN harus 1–4094'
    if not user or len(user) > 64 or any(ord(c) < 32 for c in user):
        return None, None, 'username PPPoE wajib (maks 64 karakter)'
    if pw is not None and (not isinstance(pw, str) or len(pw) > 64 or any(ord(c) < 32 for c in pw)):
        return None, None, 'password PPPoE tidak valid'
    return {'vlan': vlan, 'username': user, 'has_password': bool(pw)}, (pw or None), None


def create(d, kind, args, secret, by, auto=False):
    """Buat workflow; satu yang berjalan per modem per jenis. Otomatis (preset): lewati bila baru selesai (cooldown)."""
    run = AcsWorkflow.query.filter_by(device_id=d.id, kind=kind, status='running').first()
    if run is not None:
        return None
    if auto:
        last = (AcsWorkflow.query.filter_by(device_id=d.id, kind=kind).filter(AcsWorkflow.status.in_(('done', 'failed')))
                .order_by(AcsWorkflow.id.desc()).first())
        if last is not None and last.finished_at and _now() - last.finished_at < COOLDOWN:
            return None
    now = _now()
    w = AcsWorkflow(device_id=d.id, kind=kind, args=json.dumps(args), secret=encrypt_field(secret) if secret else None,
                    state='{}', status='running', created_at=now, updated_at=now, created_by=by)
    db.session.add(w)
    db.session.commit()
    return w


def _finish(w, status, note):
    w.status, w.note, w.finished_at, w.updated_at = status, (note or '')[:300], _now(), _now()
    db.session.commit()


def _task_state(task_id):
    t = db.session.get(AcsTask, task_id) if task_id else None
    return t


def advance(w):
    """Satu langkah untuk satu workflow. → 'wait' | 'issued' | 'done' | 'failed'."""
    now = _now()
    d = db.session.get(AcsDevice, w.device_id)
    if d is None:
        _finish(w, 'failed', 'modem tidak ditemukan')
        return 'failed'
    if now - w.created_at > MAX_AGE:
        _finish(w, 'failed', 'melebihi batas waktu 30 menit (modem tidak merespons?)')
        return 'failed'
    t = _task_state(w.last_task_id)
    if t is not None:
        if t.status in ('queued', 'running'):
            return 'wait'
        if t.status != 'completed':
            _finish(w, 'failed', f'tugas {t.rpc} gagal: {(t.fault_string or t.status)}'[:300])
            return 'failed'
    st = json.loads(w.state or '{}')
    args = json.loads(w.args or '{}')
    if st.get('refresh'):
        names = st.pop('refresh')
        step = {'op': 'refresh', 'names': names, 'note': 'baca ulang kondisi modem'}
    else:
        if w.steps >= MAX_STEPS:
            _finish(w, 'failed', 'melebihi batas langkah')
            return 'failed'
        step = PLANNERS[w.kind](d, device_params(d.id), {**args, **({'pw': 1} if w.secret else {})}, st)
    op = step['op']
    if op in ('done', 'fail'):
        _finish(w, 'done' if op == 'done' else 'failed', step['note'])
        return 'done' if op == 'done' else 'failed'
    key = f'wf{w.id}-{w.steps}'
    try:
        if op == 'refresh':
            req = {'rpc': 'GetParameterValues', 'names': step['names']}
        elif op == 'add':
            if not any(r.match(step['table']) for r in _ADD_OK):
                _finish(w, 'failed', 'tabel tidak diizinkan')
                return 'failed'
            req = {'rpc': 'AddObject', 'object': step['table'], 'parameter_key': f'nms-wf-{w.id}'[:32]}
            st['refresh'] = [step['table']]
        else:
            params = []
            for path, val, typ in step['items']:
                if val is None and step.get('secret'):
                    val = decrypt_field(w.secret)
                params.append({'name': path, 'value': val, 'xsd_type': typ})
            req = {'rpc': 'SetParameterValues', 'params': params, 'parameter_key': f'nms-wf-{w.id}'[:32]}
            if not step.get('secret'):
                st['refresh'] = [p[0] for p in step['items']]
        task = acs_client.create_task(d.device_key, req, created_by=CREATED_BY, idempotency_key=key)
    except acs_client.AcsUnavailable:
        return 'wait'          # layanan ACS mati: coba lagi siklus berikutnya
    except acs_client.AcsRejected as e:
        _finish(w, 'failed', f'ditolak: {e}')
        return 'failed'
    w.last_task_id, w.steps, w.note, w.updated_at = task.get('id'), w.steps + 1, step['note'][:300], now
    w.state = json.dumps(st)
    db.session.commit()
    try:
        import routes_acs
        routes_acs._kick(d, CREATED_BY)        # best-effort; gagal → tugas jalan di Inform berikutnya
    except Exception as e:
        logger.debug('acs workflow kick gagal: %s', e)
    return 'issued'


def run_cycle():
    stats = {'running': 0, 'issued': 0, 'done': 0, 'failed': 0}
    if not acs_client.configured():
        return stats
    for w in AcsWorkflow.query.filter_by(status='running').order_by(AcsWorkflow.id).limit(CYCLE_LIMIT).all():
        stats['running'] += 1
        r = advance(w)
        if r in stats:
            stats[r] += 1
    if stats['issued'] or stats['done'] or stats['failed']:
        logger.info('acs workflows: %s', stats)
    return stats
