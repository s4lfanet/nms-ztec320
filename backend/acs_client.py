"""Klien API internal layanan Native ACS (`acs/`, Rust).

Alamat & token dari environment (layanan ACS dikelola di luar NMS):
``ACS_INTERNAL_URL`` (bawaan ``http://127.0.0.1:7549``) dan ``ACS_INTERNAL_TOKEN``. Tanpa itu,
dari pengaturan supervisor (`acs_supervisor`, ACS dijalankan NMS sebagai proses anak).
Tanpa token, NMS tetap menampilkan data ACS dari DB, tetapi tidak dapat
mengirim perintah. Tidak ada retry otomatis: membuat tugas dua kali dicegah
oleh ``idempotency_key``, jadi pemanggil cukup mengulang permintaan bila perlu.
"""
import os

import httpx

DEFAULT_URL = 'http://127.0.0.1:7549'
TIMEOUT = 5.0
SYNC_TIMEOUT = 20.0


class AcsUnavailable(Exception):
    """Layanan ACS tidak dikonfigurasi / tidak dapat dihubungi."""


class AcsRejected(Exception):
    """Layanan ACS menolak permintaan (4xx). `status` = kode HTTP."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _conn():
    """(url, token) — environment, lalu pengaturan remote (acs_remote), lalu supervisor NMS."""
    tok = os.environ.get('ACS_INTERNAL_TOKEN', '').strip()
    if tok:
        return (os.environ.get('ACS_INTERNAL_URL') or DEFAULT_URL).rstrip('/'), tok
    import acs_remote
    r_url, r_tok = acs_remote.load()
    if r_url and r_tok:
        return r_url, r_tok
    import acs_supervisor
    url, tok = acs_supervisor.client_config()
    return (url or DEFAULT_URL), (tok or '')


def configured():
    return bool(_conn()[1])


def _base():
    return _conn()[0]


def _call(method, path, json_body=None, timeout=None):
    base, token = _conn()
    if not token:
        raise AcsUnavailable('layanan Native ACS belum diaktifkan (Native ACS → Pengaturan → Layanan)')
    try:
        r = httpx.request(method, base + path, json=json_body, timeout=timeout or (SYNC_TIMEOUT if path.startswith('/api/v1/sync/') else TIMEOUT),
                          headers={'Authorization': f'Bearer {token}'})
    except httpx.HTTPError as e:
        raise AcsUnavailable(f'layanan Native ACS tidak dapat dihubungi: {e.__class__.__name__}') from e
    try:
        data = r.json()
    except ValueError:
        data = {'error': r.text[:200]}
    if r.status_code >= 500 or r.status_code == 401:
        # 401 = token NMS dan layanan ACS berbeda: masalah konfigurasi, bukan input pengguna.
        raise AcsUnavailable(data.get('error') or f'layanan Native ACS galat (HTTP {r.status_code})')
    if r.status_code >= 400:
        raise AcsRejected(r.status_code, data.get('error') or f'ditolak (HTTP {r.status_code})')
    return data


def create_task(device_key, request, created_by=None, idempotency_key=None, priority=0):
    body = {'device_key': device_key, 'request': request, 'priority': priority}
    if created_by:
        body['created_by'] = created_by[:100]
    if idempotency_key:
        body['idempotency_key'] = idempotency_key[:100]
    return _call('POST', '/api/v1/tasks', body)


def cancel_task(task_id, by=None):
    return _call('POST', f'/api/v1/tasks/{int(task_id)}/cancel', {'by': by} if by else {})


def status():
    return _call('GET', '/api/v1/status')


def sync_get(table, since=None, after_id=0, limit=1000, offset=0):
    """Satu halaman ekspor sinkronisasi (`/api/v1/sync/{tabel}`) dari ACS terpisah."""
    from urllib.parse import urlencode
    q = {'limit': limit, 'offset': offset, 'after_id': after_id}
    if since:
        q['since'] = since
    return _call('GET', f'/api/v1/sync/{table}?{urlencode(q)}')


def sync_post(table, rows):
    """Impor idempoten ber-id ke ACS terpisah (`POST /api/v1/sync/{tabel}`), ≤500 baris."""
    return _call('POST', f'/api/v1/sync/{table}', {'rows': rows})


def overview():
    return _call('GET', '/api/v1/overview')


def probe(url, token):
    """Uji koneksi ke ACS tertentu (tanpa menyimpan). Mengembalikan {'status':…, 'version':…}."""
    try:
        r = httpx.get(url.rstrip('/') + '/api/v1/status', timeout=TIMEOUT, headers={'Authorization': f'Bearer {token}'})
    except httpx.HTTPError as e:
        raise AcsUnavailable(f'tidak dapat terhubung ke {url}: {e.__class__.__name__}') from e
    if r.status_code == 401:
        raise AcsRejected(401, 'token ditolak oleh ACS (periksa ACS_INTERNAL_TOKEN di server ACS)')
    if r.status_code >= 400:
        raise AcsUnavailable(f'ACS menjawab HTTP {r.status_code}')
    try:
        data = r.json()
    except ValueError as e:
        raise AcsUnavailable('jawaban bukan JSON; pastikan alamat mengarah ke port API internal ACS') from e
    return data


_KEY_OK = set('abcdefghijklmnopqrstuvwxyz0123456789-')


def base_url():
    return _base()


def profiles():
    return _call('GET', '/api/v1/profiles')


def profile(key):
    """Profil vendor (Phase 3) dari layanan ACS; None bila key tidak dikenal."""
    if not key or len(key) > 64 or not set(key) <= _KEY_OK:
        return None
    try:
        return _call('GET', f'/api/v1/profiles/{key}')
    except AcsRejected as e:
        if e.status == 404:
            return None
        raise


def connection_request(device_id, by=None, credentials=None):
    """Minta CPE segera membuka sesi. Hasil: {status, http_status, detail}; status `sent` bila diterima."""
    return _call('POST', f'/api/v1/devices/{int(device_id)}/connection-request',
                 dict(({'by': (by or '')[:100]} if by else {}),
                      **({'credentials': credentials} if credentials else {})))


def enrolment():
    return _call('GET', '/api/v1/enrolment')


def enrolment_approve(device_key=None, by=None, **ident):
    body = {k: v for k, v in ident.items() if v}
    if device_key:
        body['device_key'] = device_key
    if by:
        body['by'] = by[:100]
    return _call('POST', '/api/v1/enrolment/approve', body)


def enrolment_dismiss(device_key):
    return _call('POST', '/api/v1/enrolment/dismiss', {'device_key': device_key})

