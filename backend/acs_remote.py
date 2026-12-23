"""Pengaturan ACS di server terpisah (mode remote): URL + token API internal, disimpan di SystemConfig.

Token dienkripsi (`encrypt_field`) dan tidak pernah dikembalikan oleh API/log. Prioritas koneksi di
`acs_client._conn`: environment → pengaturan ini.
"""
from urllib.parse import urlparse

URL_KEY = 'acs_remote_url'
TOKEN_KEY = 'acs_remote_token'


def normalize_url(raw):
    """Kembalikan URL http(s) tanpa path/akhiran '/', atau ValueError."""
    raw = (raw or '').strip().rstrip('/')
    p = urlparse(raw)
    if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ValueError('URL harus berbentuk http(s)://host[:port] tanpa kredensial')
    if p.path not in ('', '/'):
        raise ValueError('URL tidak boleh memakai path (isi hanya http(s)://host:port)')
    return f'{p.scheme}://{p.netloc}'


def _get(key):
    from models import SystemConfig
    row = SystemConfig.query.filter_by(key=key).first()
    return row.value if row and row.value else ''


def _put(key, value):
    from models import SystemConfig, db
    row = SystemConfig.query.filter_by(key=key).first()
    if row:
        row.value = value
    else:
        db.session.add(SystemConfig(key=key, value=value))


def load():
    """(url, token) tersimpan; ('', '') bila belum diatur atau di luar konteks aplikasi."""
    try:
        from models import decrypt_field
        url, tok = _get(URL_KEY), _get(TOKEN_KEY)
        return url, (decrypt_field(tok) if tok else '')
    except Exception:  # di luar app context / DB belum siap
        return '', ''


def save(url=None, token=None):
    """Simpan URL (dan token bila diisi). `url=''` + `token=''` = hapus pengaturan."""
    from models import db, encrypt_field
    if url is not None:
        new = normalize_url(url) if url else ''
        if new != _get(URL_KEY):
            import acs_sync
            acs_sync.reset_cursors()
        _put(URL_KEY, new)
    if token is not None:
        _put(TOKEN_KEY, encrypt_field(token.strip()) if token.strip() else '')
    db.session.commit()


def clear():
    save('', '')


def active():
    """Mode remote aktif: URL + token tersimpan, dan environment tidak menimpa."""
    import os
    if os.environ.get('ACS_INTERNAL_TOKEN', '').strip():
        return False
    url, tok = load()
    return bool(url and tok)
