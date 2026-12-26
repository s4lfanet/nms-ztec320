"""Log Router: status, pengaturan, dan pencarian log yang disimpan `salfanet-logd` (SQLite per hari)."""
import os
import re
import socket
import sqlite3
import time
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

import log_rust
from helpers import log_action, permission_required
from models import MikrotikDevice, SnmpDevice

bp = Blueprint('syslog', __name__)

_FILE = re.compile(r'logs-(\d{4}-\d{2}-\d{2})\.db')
MAX_LIMIT = 500
QUERY_SECONDS = 10


def _files():
    """[(hari, path)] terbaru dulu."""
    d = log_rust.data_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    found = [(m.group(1), os.path.join(d, n)) for n in names if (m := _FILE.fullmatch(n))]
    return sorted(found, reverse=True)


def _connect(path, deadline):
    conn = sqlite3.connect(path, timeout=5)
    conn.execute('PRAGMA query_only=ON')
    conn.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
    return conn


def _size(path):
    total = 0
    for p in (path, path + '-wal'):
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


def _names():
    """IP → nama perangkat yang sudah terdaftar di NMS."""
    out = {}
    for d in SnmpDevice.query.all():
        for ip in (d.host, getattr(d, 'flow_ip', None)):
            if ip:
                out[ip.strip()] = d.name
    for m in MikrotikDevice.query.all():
        if m.host:
            out[m.host.strip()] = m.name
    return out


def fts_query(text):
    """Teks bebas → query FTS5 aman: tiap kata jadi frasa berawalan, semua harus cocok."""
    words = [w for w in text.split() if re.search(r'\w', w)][:10]
    return ' '.join('"{}"*'.format(w.replace('"', '""')) for w in words)


def _int(name, default=None):
    try:
        return int(request.args.get(name, ''))
    except ValueError:
        return default


def search(src=None, severity=None, q='', since=None, until=None, cursor=None, limit=100):
    """(baris terbaru dulu, cursor halaman berikutnya atau None, terpotong_karena_waktu)."""
    match = fts_query(q)
    if q.strip() and not match:
        return [], None, False
    day_of = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d')
    cur_day, cur_id = None, None
    if cursor and (m := re.fullmatch(r'(\d{4}-\d{2}-\d{2}):(\d{1,15})', cursor)):
        cur_day, cur_id = m.group(1), int(m.group(2))
    deadline = time.monotonic() + QUERY_SECONDS
    rows = []
    for day, path in _files():
        if (cur_day and day > cur_day) or (until and day > day_of(until)):
            continue
        if since and day < day_of(since):
            break
        where, args = [], []
        if match:
            sql = ('SELECT l.id,l.ts,l.src,l.host,l.severity,l.topics,l.msg FROM log_fts f '
                   'CROSS JOIN log l ON l.id=f.rowid')
            where.append('log_fts MATCH ?')
            args.append(match)
            order = 'f.rowid'
        else:
            sql = 'SELECT l.id,l.ts,l.src,l.host,l.severity,l.topics,l.msg FROM log l'
            order = 'l.id'
        for cond, val in (('l.src=?', src), ('l.severity<=?', severity), ('l.ts>=?', since), ('l.ts<=?', until),
                          ('l.id<?', cur_id if day == cur_day else None)):
            if val is not None and val != '':
                where.append(cond)
                args.append(val)
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += f' ORDER BY {order} DESC LIMIT ?'
        args.append(limit - len(rows))
        try:
            conn = _connect(path, deadline)
            try:
                for r in conn.execute(sql, args):
                    rows.append({'key': f'{day}:{r[0]}', 'ts': r[1], 'src': r[2], 'host': r[3], 'severity': r[4],
                                 'topics': r[5], 'msg': r[6]})
            finally:
                conn.close()
        except sqlite3.OperationalError as e:
            if 'interrupted' in str(e):
                return rows, rows[-1]['key'] if rows else None, True
            continue        # berkas baru dibuat / baru dihapus
        except sqlite3.DatabaseError:
            continue
        if len(rows) >= limit:
            return rows, rows[-1]['key'], False
    return rows, None, False


def sources():
    """Pengirim log yang tersimpan: jumlah baris dan kapan terakhir mengirim."""
    out = {}
    deadline = time.monotonic() + QUERY_SECONDS
    for _day, path in _files():
        try:
            conn = _connect(path, deadline)
            try:
                for src, host, n, last in conn.execute('SELECT src,host,n,last FROM src'):
                    s = out.setdefault(src, {'src': src, 'host': host, 'count': 0, 'last': last})
                    s['count'] += n
                    s['last'] = max(s['last'], last)
                    s['host'] = s['host'] or host
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            continue
    names = _names()
    for s in out.values():
        s['name'] = names.get(s['src']) or s['host'] or ''
    return sorted(out.values(), key=lambda s: -s['last'])


def clear(keep_days=0, now=None):
    """Hapus berkas log harian. `keep_days` = jumlah hari terakhir (UTC) yang disimpan; 0 = semua dihapus.

    WAL dihapus lebih dulu, berkas utama terakhir: logd membuat berkas baru begitu yang utama hilang,
    jadi WAL milik berkas baru tidak ikut terhapus. Return jumlah hari yang dihapus."""
    now = now or time.time()
    oldest = (datetime.fromtimestamp(now - (keep_days - 1) * 86400, timezone.utc).strftime('%Y-%m-%d')
              if keep_days else None)
    removed = 0
    for day, path in _files():
        if oldest and day >= oldest:
            continue
        for p in (path + '-wal', path + '-shm', path):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
        removed += 1
    return removed


def _server_ip():
    """IP server NMS yang dipakai untuk menjangkau router pertama (saran untuk perintah MikroTik)."""
    dev = MikrotikDevice.query.filter_by(enabled=True).first()
    if not dev or not dev.host:
        return ''
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((dev.host, 9))        # UDP connect tidak mengirim paket
            ip = s.getsockname()[0]
        return '' if ip.startswith('127.') else ip
    except OSError:
        return ''


@bp.route('/api/syslog/status', methods=['GET'])
@permission_required('settings_ip_olts')
def status():
    files = _files()
    return jsonify(success=True, settings=log_rust.get_settings(), engine=log_rust.MANAGER.status(),
                   days=len(files), bytes=sum(_size(p) for _, p in files), server_ip=_server_ip(),
                   sources=sources())


@bp.route('/api/syslog/settings', methods=['POST'])
@permission_required('settings_ip_olts')
def settings():
    try:
        changed = log_rust.save_settings(request.get_json(silent=True) or {})
    except ValueError as e:
        return jsonify(success=False, message=str(e)), 400
    log_action('syslog_settings', 'settings', target='log router', detail=', '.join(changed))
    return jsonify(success=True, settings=log_rust.get_settings())


@bp.route('/api/syslog/clear', methods=['POST'])
@permission_required('settings_ip_olts')
def clear_logs():
    keep = (request.get_json(silent=True) or {}).get('keep_days')
    # Wajib eksplisit: permintaan kosong tidak boleh berarti "hapus semua".
    if type(keep) is not int or not 0 <= keep <= 3650:
        return jsonify(success=False, message='keep_days harus angka 0 sampai 3650'), 400
    try:
        removed = clear(keep)
    except OSError as e:
        return jsonify(success=False, message=f'Gagal menghapus log: {e.strerror}'), 500
    log_action('syslog_clear', 'settings', target='log router',
               detail=f'{removed} hari dihapus, disimpan {keep} hari terakhir')
    return jsonify(success=True, removed=removed)


@bp.route('/api/syslog/search', methods=['GET'])
@permission_required('settings_ip_olts')
def search_logs():
    limit = max(1, min(MAX_LIMIT, _int('limit', 100)))
    severity = _int('severity')
    rows, cursor, partial = search(
        src=request.args.get('src') or None, severity=severity if severity in range(8) else None,
        q=request.args.get('q', '')[:200], since=_int('from'), until=_int('to'),
        cursor=request.args.get('cursor'), limit=limit)
    names = _names()
    for r in rows:
        r['name'] = names.get(r['src']) or r['host'] or ''
    return jsonify(success=True, rows=rows, cursor=cursor, partial=partial)
