"""Lapisan kompatibel NBI GenieACS di atas Native ACS: `/api/v1/acs/nbi/*`.

Tujuan: aplikasi yang sudah bisa bicara ke GenieACS NBI (mis. Salfanet Radius) cukup mengarahkan alamat NBI
ke sini dan memakai token Bearer — bisa memilih GenieACS asli atau Native ACS NMS tanpa mengubah kodenya.

Didukung: GET /devices (query Mongo sebagian + projection + limit/skip), POST /devices/<id>/tasks
(getParameterValues, refreshObject, setParameterValues, reboot, factoryReset, addObject, deleteObject),
GET/DELETE /tasks, GET /faults. Preset/provision/virtual-parameter/file/config selalu kosong (GenieACS
punya konsep itu, Native ACS memakai Provisioning/Preset sendiri). Download firmware tidak didukung.
Aturan keamanan sama dengan `routes_api_acs`: pemilik token wajib punya izin, parameter yang boleh ditulis
dibatasi daftar `acs_config`, nilai rahasia tidak pernah dikembalikan, factory reset hanya untuk token yang
secara eksplisit memiliki kemampuan `acs:reset`."""
import base64
import json
import re
import time
from datetime import datetime, timezone

from flask import Blueprint, g, jsonify, request
from sqlalchemy import and_, false, or_, true

import acs_client
import acs_config
import routes_acs as ra
from helpers import log_action
from models import AcsDevice, AcsParameter, AcsTask, db
from routes_api_acs import _device, _locked, _need
from routes_api_v1 import api_auth

bp = Blueprint('api_acs_nbi', __name__, url_prefix='/api/v1/acs/nbi')

DEFAULT_LIMIT = 1000
MAX_NAMES = 64
_NAME_RE = re.compile(r'^[A-Za-z0-9_.\-{}]{3,256}$')
_RPC_NAME = {'GetParameterValues': 'getParameterValues', 'SetParameterValues': 'setParameterValues', 'Reboot': 'reboot',
             'FactoryReset': 'factoryReset', 'Download': 'download', 'AddObject': 'addObject', 'DeleteObject': 'deleteObject'}


@bp.before_request
def _basic_as_token():
    """Klien GenieACS memakai HTTP Basic. Di sini kata sandi Basic = token API (username bebas), sehingga Radius
    cukup mengisi username apa saja dan kata sandi = token tanpa mengubah kode klien."""
    auth = request.headers.get('Authorization', '')
    if auth.startswith('Basic '):
        try:
            _, _, token = base64.b64decode(auth[6:].strip(), validate=True).decode('utf-8').partition(':')
        except (ValueError, UnicodeDecodeError):
            return jsonify({'success': False, 'message': 'Authorization Basic tidak valid'}), 401
        request.environ['HTTP_AUTHORIZATION'] = f'Bearer {token}'


def _err(msg, code=400):
    return jsonify({'success': False, 'message': msg}), code


def _iso(dt):
    return dt.replace(tzinfo=timezone.utc).isoformat().replace('+00:00', 'Z') if dt else None


def _parse_time(v):
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000, timezone.utc).replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(v).replace('Z', '+00:00')).astimezone(timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


# ---------------------------------------------------------------- query Mongo (subset)

_DEV_COL = {'_deviceId._SerialNumber': AcsDevice.serial_number, '_deviceId._Manufacturer': AcsDevice.manufacturer,
            '_deviceId._OUI': AcsDevice.oui, '_deviceId._ProductClass': AcsDevice.product_class, '_id': AcsDevice.device_key}
_DEV_TIME = {'_lastInform': AcsDevice.last_inform_at, '_registered': AcsDevice.first_seen_at, '_lastBoot': AcsDevice.last_boot_at}


def _param_ids(path, test):
    """id perangkat yang nilai parameter `path` lolos `test(value:str)`."""
    rows = db.session.query(AcsParameter.device_id, AcsParameter.value).filter(AcsParameter.path == path,
                                                                             AcsParameter.secret.is_(False)).all()
    return [i for i, v in rows if test(v)]


def _str_test(spec):
    """Fungsi uji string dari nilai Mongo (nilai langsung, $eq, $ne, $in, $nin, $regex)."""
    if not isinstance(spec, dict):
        want = str(spec)
        return lambda v: v == want
    parts = []
    for op, arg in spec.items():
        if op == '$eq':
            parts.append(lambda v, a=str(arg): v == a)
        elif op == '$ne':
            parts.append(lambda v, a=str(arg): v != a)
        elif op == '$in':
            s = {str(x) for x in arg}
            parts.append(lambda v, s=s: v in s)
        elif op == '$nin':
            s = {str(x) for x in arg}
            parts.append(lambda v, s=s: v not in s)
        elif op == '$regex':
            flags = re.I if 'i' in str(spec.get('$options', '')) else 0
            try:
                rx = re.compile(str(arg), flags)
            except re.error:
                raise ValueError('regex tidak valid')
            parts.append(lambda v, rx=rx: bool(rx.search(v)))
        elif op == '$options':
            continue
        else:
            raise ValueError(f'operator tidak didukung: {op}')
    return lambda v: all(p(v) for p in parts)


def _time_cond(col, spec):
    if not isinstance(spec, dict):
        spec = {'$eq': spec}
    conds = []
    for op, arg in spec.items():
        t = _parse_time(arg)
        if t is None:
            raise ValueError('waktu tidak valid')
        conds.append({'$gt': col > t, '$gte': col >= t, '$lt': col < t, '$lte': col <= t, '$eq': col == t, '$ne': col != t}[op])
    return and_(*conds)


def _cond(q):
    """Ubah query Mongo (subset) ke ekspresi SQLAlchemy atas AcsDevice."""
    if not isinstance(q, dict):
        raise ValueError('query harus objek')
    out = []
    for key, spec in q.items():
        if key == '$or':
            out.append(or_(*[_cond(x) for x in spec]) if spec else false())
        elif key == '$and':
            out.append(and_(*[_cond(x) for x in spec]) if spec else true())
        elif key in _DEV_COL:
            col = _DEV_COL[key]
            if isinstance(spec, dict) and '$regex' not in spec and set(spec) <= {'$eq', '$ne', '$in', '$nin'}:
                parts = []
                for op, arg in spec.items():
                    parts.append({'$eq': lambda a: col == str(a), '$ne': lambda a: col != str(a),
                                  '$in': lambda a: col.in_([str(x) for x in a]), '$nin': lambda a: ~col.in_([str(x) for x in a])}[op](arg))
                out.append(and_(*parts))
            elif isinstance(spec, dict):
                test = _str_test(spec)
                out.append(AcsDevice.id.in_([d.id for d in AcsDevice.query.all() if test(str(getattr(d, col.key) or ''))]))
            else:
                out.append(col == str(spec))
        elif key in _DEV_TIME:
            out.append(_time_cond(_DEV_TIME[key], spec))
        elif key.startswith('VirtualParameters.') or key.startswith('_'):
            out.append(false())     # tidak ada virtual parameter di Native ACS
        else:
            path = key[:-len('._value')] if key.endswith('._value') else key
            if not _NAME_RE.match(path):
                raise ValueError(f'path tidak valid: {key[:60]}')
            out.append(AcsDevice.id.in_(_param_ids(path, _str_test(spec))))
    return and_(*out) if out else true()


# ---------------------------------------------------------------- dokumen perangkat

_INT = ('int', 'unsignedint', 'long', 'unsignedlong')


def _typed(p):
    t = (p.xsd_type or 'string').split(':')[-1].lower()
    if p.secret:
        return ''
    try:
        if t in _INT:
            return int(p.value)
        if t == 'boolean':
            return p.value.lower() in ('1', 'true')
    except ValueError:
        pass
    return p.value


def _projection(raw):
    return [x.strip() for x in (raw or '').split(',') if x.strip()]


def _keep(path, proj):
    return not proj or any(path == p or path.startswith(p + '.') or p.startswith(path + '.') for p in proj)


def _doc(d, params, proj):
    top = {'_id': d.device_key}
    if _keep('_registered', proj):
        top['_registered'] = _iso(d.first_seen_at)
    if _keep('_lastInform', proj):
        top['_lastInform'] = _iso(d.last_inform_at)
    if _keep('_lastBoot', proj):
        top['_lastBoot'] = _iso(d.last_boot_at)
    if _keep('_deviceId', proj):
        top['_deviceId'] = {'_Manufacturer': d.manufacturer, '_OUI': d.oui, '_ProductClass': d.product_class,
                            '_SerialNumber': d.serial_number}
    for p in params:
        if not _keep(p.path, proj):
            continue
        node = top
        parts = p.path.split('.')
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            node['_object'] = True
        leaf = node.setdefault(parts[-1], {})
        leaf.update({'_value': _typed(p), '_type': p.xsd_type or 'xsd:string', '_writable': bool(p.writable),
                     '_timestamp': _iso(p.updated_at)})
    return top


def _need_read():
    return _need('view_onus')


@bp.route('/devices', methods=['GET'])
@api_auth('acs:read')
def devices():
    deny = _need_read()
    if deny:
        return deny
    try:
        q = json.loads(request.args.get('query') or '{}')
        limit = min(5000, max(1, int(request.args.get('limit', DEFAULT_LIMIT))))
        skip = max(0, int(request.args.get('skip', 0)))
        cond = _cond(q)
    except (ValueError, TypeError) as e:
        return _err(str(e) or 'query tidak valid')
    proj = _projection(request.args.get('projection'))
    rows = AcsDevice.query.filter(cond).order_by(AcsDevice.id).offset(skip).limit(limit).all()
    by_dev = {}
    needs_params = not proj or any(not p.startswith('_') for p in proj)
    if needs_params and rows:
        for p in AcsParameter.query.filter(AcsParameter.device_id.in_([d.id for d in rows])).order_by(AcsParameter.path):
            by_dev.setdefault(p.device_id, []).append(p)
    return jsonify([_doc(d, by_dev.get(d.id, []), proj) for d in rows])


@bp.route('/devices/<path:ref>', methods=['DELETE'])
@api_auth('acs:write')
def device_delete(ref):
    return _err('hapus perangkat tidak didukung oleh Native ACS (perangkat dihapus otomatis bila tidak lagi melapor)', 501)


# ---------------------------------------------------------------- tugas

def _task_doc(t):
    return {'_id': str(t.id), 'device': t.device_key, 'name': _RPC_NAME.get(t.rpc, t.rpc), 'timestamp': _iso(t.created_at),
            'status': t.status, **({'fault': {'code': str(t.fault_code or ''), 'message': t.fault_string or ''}} if t.status == 'failed' else {})}


@bp.route('/devices/<path:ref>/tasks', methods=['POST'])
@api_auth('acs:write')
def post_task(ref):
    deny = _need('genieacs_manage')
    if deny:
        return deny
    d = _device(ref)
    if d is None:
        return _err('perangkat tidak ditemukan', 404)
    body = request.get_json(silent=True) or {}
    name = body.get('name')
    who = f'nbi:{g.api_token.name}'[:100]
    bucket = int(time.time() // 60)
    scope = f'nbi{g.api_token.id}-{d.id}-{name}'
    req, verify = None, None
    if name == 'getParameterValues' or name == 'refreshObject':
        raw = body.get('parameterNames') if name == 'getParameterValues' else [str(body.get('objectName') or '').rstrip('.') + '.']
        names = [n for n in (raw or []) if isinstance(n, str)]
        if not names or len(names) > MAX_NAMES or not all(_NAME_RE.match(n.rstrip('.') or '.') and (n.startswith('InternetGatewayDevice.') or n.startswith('Device.')) for n in names):
            return _err(f'parameterNames/objectName tidak valid (1-{MAX_NAMES} nama, awalan InternetGatewayDevice./Device.)')
        req = {'rpc': 'GetParameterValues', 'names': names}
    elif name == 'reboot':
        deny = _locked_or_none(d)
        if deny:
            return deny
        req = {'rpc': 'Reboot', 'command_key': f'nms-nbi-{bucket}'}
    elif name == 'factoryReset':
        if 'acs:reset' not in (g.api_token.abilities or '').split(','):
            return _err('factoryReset butuh kemampuan token "acs:reset" secara eksplisit', 403)
        deny = _locked_or_none(d)
        if deny:
            return deny
        req = {'rpc': 'FactoryReset'}
    elif name == 'setParameterValues':
        deny = _need('configure_onu')
        if deny:
            return deny
        lock = _locked_or_none(d)
        if lock:
            return lock
        items = body.get('parameterValues')
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            return _err('parameterValues harus daftar 1-20 pasang [path, nilai, tipe]')
        ps = {p.path: p for p in AcsParameter.query.filter_by(device_id=d.id)}
        edit = acs_config.editable_map(acs_config.build(d.id, d.data_model, ps))
        params, names = [], []
        for it in items:
            if not (isinstance(it, (list, tuple)) and len(it) >= 2 and isinstance(it[0], str)):
                return _err('tiap item harus berbentuk [path, nilai, tipe]')
            f = edit.get(it[0])
            if f is None:
                return _err(f'parameter tidak boleh diubah lewat Native ACS: {it[0]}')
            val, msg = acs_config.validate_value(f, it[1])
            if msg:
                return _err(msg)
            for n in [it[0]] + list(f.get('also') or []):
                params.append({'name': n, 'value': val, 'xsd_type': f['xsd']})
                if not f['secret']:
                    names.append(n)
        req = {'rpc': 'SetParameterValues', 'params': params, 'parameter_key': f'nms-nbi-{bucket}'[:32]}
        verify = names
    elif name in ('addObject', 'deleteObject'):
        deny = _need('configure_onu')
        if deny:
            return deny
        lock = _locked_or_none(d)
        if lock:
            return lock
        obj = str(body.get('objectName') or '')
        ps = {p.path: p for p in AcsParameter.query.filter_by(device_id=d.id)}
        if name == 'addObject':
            if not acs_config.addable(obj if obj.endswith('.') else obj + '.'):
                return _err(f'objek tidak boleh ditambah: {obj}')
            req = {'rpc': 'AddObject', 'object': obj if obj.endswith('.') else obj + '.', 'parameter_key': f'nms-nbi-{bucket}'[:32]}
        else:
            o = obj if obj.endswith('.') else obj + '.'
            if not acs_config.deletable(o, ps):
                return _err(f'objek tidak boleh dihapus: {obj}')
            req = {'rpc': 'DeleteObject', 'object': o, 'parameter_key': f'nms-nbi-{bucket}'[:32]}
    elif name == 'download':
        return _err('download firmware tidak didukung oleh Native ACS', 501)
    else:
        return _err('name tidak dikenal', 400)
    try:
        task = acs_client.create_task(d.device_key, req, created_by=who, idempotency_key=f'{scope}-{bucket}')
        if verify:
            acs_client.create_task(d.device_key, {'rpc': 'GetParameterValues', 'names': verify}, created_by=who,
                                   idempotency_key=f'{scope}-ver-{bucket}')
    except acs_client.AcsUnavailable as e:
        return _err(str(e), 503)
    except acs_client.AcsRejected as e:
        return _err(str(e), 400)
    log_action('acs_nbi_task', 'acs', target=d.device_key, detail=f'{who}: {name}')
    if 'connection_request' in request.args:
        ra._kick(d, who)
    return jsonify({'_id': str(task.get('id')), 'device': d.device_key, 'name': name, 'status': task.get('status', 'queued')}), 202


def _locked_or_none(d):
    r = _locked(d)
    return (jsonify({'success': False, 'message': r[0].get_json().get('error')}), r[1]) if r else None


@bp.route('/tasks', methods=['GET'])
@api_auth('acs:read')
def tasks():
    deny = _need_read()
    if deny:
        return deny
    try:
        q = json.loads(request.args.get('query') or '{}')
    except ValueError:
        return _err('query bukan JSON')
    tq = AcsTask.query
    if isinstance(q.get('device'), str):
        tq = tq.filter(AcsTask.device_key == q['device'])
    if q.get('_id') is not None and str(q['_id']).isdigit():
        tq = tq.filter(AcsTask.id == int(q['_id']))
    if q.get('name'):
        rpc = {v: k for k, v in _RPC_NAME.items()}.get(q['name'])
        tq = tq.filter(AcsTask.rpc == rpc) if rpc else tq.filter(false())
    if not q.get('_all'):
        tq = tq.filter(AcsTask.status.in_(('queued', 'running', 'unknown')))
    return jsonify([_task_doc(t) for t in tq.order_by(AcsTask.id).limit(1000).all()])


@bp.route('/tasks/<task_id>', methods=['DELETE'])
@api_auth('acs:write')
def task_delete(task_id):
    deny = _need('genieacs_manage')
    if deny:
        return deny
    if not task_id.isdigit() or db.session.get(AcsTask, int(task_id)) is None:
        return _err('tugas tidak ditemukan', 404)
    try:
        acs_client.cancel_task(int(task_id), by=f'nbi:{g.api_token.name}'[:100])
    except acs_client.AcsUnavailable as e:
        return _err(str(e), 503)
    except acs_client.AcsRejected as e:
        return _err(str(e), 409)
    return jsonify({'success': True}), 200


@bp.route('/faults', methods=['GET'])
@api_auth('acs:read')
def faults():
    deny = _need_read()
    if deny:
        return deny
    rows = AcsTask.query.filter(AcsTask.status == 'failed').order_by(AcsTask.id.desc()).limit(500).all()
    return jsonify([{'_id': f'{t.device_key}:task_{t.id}', 'device': t.device_key, 'channel': f'task_{t.id}',
                     'code': str(t.fault_code or ''), 'message': t.fault_string or '', 'detail': {},
                     'timestamp': _iso(t.finished_at or t.created_at), 'retries': t.attempts} for t in rows])


@bp.route('/faults/<path:fault_id>', methods=['DELETE'])
@api_auth('acs:write')
def fault_delete(fault_id):
    return _err('hapus fault tidak didukung; tandai ditangani di halaman Native ACS → Gangguan', 501)


# GenieACS punya konsep ini; Native ACS memakai Provisioning/Preset sendiri → daftar kosong, tulis ditolak.
@bp.route('/presets', methods=['GET'])
@bp.route('/provisions', methods=['GET'])
@bp.route('/virtual_parameters', methods=['GET'])
@bp.route('/virtual-parameters', methods=['GET'])
@bp.route('/files', methods=['GET'])
@bp.route('/config', methods=['GET'])
@api_auth('acs:read')
def empty_collections():
    return jsonify([])


@bp.route('/presets/<path:i>', methods=['PUT', 'DELETE'])
@bp.route('/provisions/<path:i>', methods=['PUT', 'DELETE'])
@bp.route('/virtual_parameters/<path:i>', methods=['PUT', 'DELETE'])
@bp.route('/virtual-parameters/<path:i>', methods=['PUT', 'DELETE'])
@bp.route('/files/<path:i>', methods=['PUT', 'DELETE'])
@bp.route('/config/<path:i>', methods=['PUT', 'DELETE'])
@api_auth('acs:write')
def unsupported_write(i):
    return _err('tidak didukung oleh Native ACS (atur Provisioning/Preset di halaman Native ACS)', 501)
