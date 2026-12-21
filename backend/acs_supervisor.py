"""Menjalankan layanan Native ACS (`acs/`, Rust) sebagai proses anak NMS (Phase 15).

Kenapa proses anak, bukan unit systemd terpisah: Apply Update berjalan sebagai user aplikasi
tanpa root, jadi tidak bisa memasang unit/sudoers baru. Dengan supervisor:
- aktif/nonaktif & konfigurasi diatur dari UI (Native ACS → Pengaturan), tanpa langkah di VPS;
- ikut berhenti/hidup bersama layanan NMS (cgroup systemd yang sama, Docker, Windows);
- biner diambil otomatis: `ACS_BINARY` → biner bawaan paket (Docker/Windows) → hasil `cargo build`
  lokal → unduhan rilis GitHub `acs-<hash tree acs/>` (SHA-256 diverifikasi) → biner sebelumnya.

Mode eksternal: bila `ACS_INTERNAL_TOKEN` ada di environment NMS, ACS dianggap dikelola di luar
(systemd sendiri / kontainer terpisah) dan supervisor diam.

Rahasia (kata sandi CWMP/CR, token internal) disimpan terenkripsi di SystemConfig dan hanya
diteruskan lewat environment proses anak — tidak pernah ditulis ke log atau dikirim API.
"""
import hashlib
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from extensions import logger

BACKEND = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BACKEND)
EXE = 'salfanet-acs.exe' if os.name == 'nt' else 'salfanet-acs'
RELEASE_ASSET = 'salfanet-acs-linux-x86_64'
DEFAULT_REPO = 's4lfanet/nms-ztec320'
MAX_DOWNLOAD = 60 * 1024 * 1024
RETRY_DOWNLOAD_S = 600
KEEP_BINARIES = 2
TICK_S = 5
LOG_MAX = 5 * 1024 * 1024

# key: (bawaan, validator)
DEFAULTS = {
    'acs_enabled': '0',
    'acs_cwmp_bind_ip': '0.0.0.0',
    'acs_cwmp_port': '7547',
    'acs_internal_port': '7549',
    'acs_cwmp_username': '',
    'acs_enrolment': 'open',
    'acs_informs_per_min': '20',
    'acs_cr_username': '',
    'acs_cr_allow_cidrs': '',
}
SECRET_KEYS = ('acs_cwmp_password_enc', 'acs_cr_password_enc')
TOKEN_KEY = 'acs_internal_token_enc'
RESERVED_PORTS = {5000, 8765}
_USER_RE = re.compile(r'^[A-Za-z0-9._@-]{1,64}$')


# ------------------------------------------------------------------ konfigurasi

def external_mode():
    return bool(os.environ.get('ACS_INTERNAL_TOKEN', '').strip())


def _get(key):
    from models import SystemConfig
    row = SystemConfig.query.filter_by(key=key).first()
    return row.value if row and row.value is not None else None


def _set(key, value):
    from models import SystemConfig, db
    row = SystemConfig.query.filter_by(key=key).first()
    if row is None:
        db.session.add(SystemConfig(key=key, value=value))
    else:
        row.value = value


def settings(include_secrets=False):
    """Pengaturan efektif. Tanpa `include_secrets` kata sandi diganti `has_*`."""
    from models import decrypt_field
    out = {}
    for k, v in DEFAULTS.items():
        got = _get(k)
        out[k] = got if got is not None else v
    out['acs_enabled'] = out['acs_enabled'] == '1'
    for k in ('acs_cwmp_port', 'acs_internal_port', 'acs_informs_per_min'):
        out[k] = int(out[k])
    for k in SECRET_KEYS:
        raw = _get(k)
        name = k[:-4]  # tanpa _enc
        if include_secrets:
            out[name] = decrypt_field(raw) if raw else ''
        else:
            out['has_' + name.replace('acs_', '')] = bool(raw)
    return out


def validate(data, current):
    """Kembalikan (perubahan, error). Kata sandi kosong = tidak diubah; `clear_*` menghapus."""
    ch, err = {}, []
    if 'enabled' in data:
        ch['acs_enabled'] = '1' if data['enabled'] else '0'
    if 'cwmp_bind_ip' in data:
        try:
            ch['acs_cwmp_bind_ip'] = str(ipaddress.ip_address(str(data['cwmp_bind_ip']).strip()))
        except ValueError:
            err.append('alamat bind CWMP tidak valid')
    ports = {}
    for name, key in (('cwmp_port', 'acs_cwmp_port'), ('internal_port', 'acs_internal_port')):
        if name in data:
            try:
                p = int(data[name])
                if not 1 <= p <= 65535 or p in RESERVED_PORTS:
                    raise ValueError
                ports[key] = p
                ch[key] = str(p)
            except (TypeError, ValueError):
                err.append(f'port {name} tidak valid (1–65535, bukan 5000/8765)')
    cw = ports.get('acs_cwmp_port', current['acs_cwmp_port'])
    ip = ports.get('acs_internal_port', current['acs_internal_port'])
    if cw == ip:
        err.append('port CWMP dan port internal harus berbeda')
    if 'enrolment' in data:
        if data['enrolment'] not in ('open', 'known_only'):
            err.append('kebijakan pendaftaran harus open atau known_only')
        else:
            ch['acs_enrolment'] = data['enrolment']
    if 'informs_per_min' in data:
        try:
            n = int(data['informs_per_min'])
            if not 0 <= n <= 100000:
                raise ValueError
            ch['acs_informs_per_min'] = str(n)
        except (TypeError, ValueError):
            err.append('batas Inform per menit 0–100000')
    if 'cr_allow_cidrs' in data:
        parts = [p for p in re.split(r'[,\s]+', str(data['cr_allow_cidrs'] or '')) if p]
        try:
            ch['acs_cr_allow_cidrs'] = ','.join(str(ipaddress.ip_network(p, strict=False)) for p in parts)
        except ValueError:
            err.append('daftar CIDR Connection Request tidak valid')
    for pre in ('cwmp', 'cr'):
        ukey, pkey = f'acs_{pre}_username', f'acs_{pre}_password_enc'
        if f'{pre}_username' in data:
            user = str(data.get(f'{pre}_username') or '').strip()
            if user and not _USER_RE.match(user):
                err.append(f'username {pre.upper()} hanya huruf/angka . _ @ - (maks 64)')
                continue
            ch[ukey] = user
        pw = data.get(f'{pre}_password') or ''
        if data.get(f'clear_{pre}'):
            ch[ukey], ch[pkey] = '', ''
        elif pw:
            if not 8 <= len(pw) <= 128 or any(c in pw for c in '"\\') or any(ord(c) < 32 for c in pw):
                err.append(f'kata sandi {pre.upper()} 8–128 karakter, tanpa tanda kutip/backslash')
            else:
                ch[pkey] = pw
        final_user = ch.get(ukey, current.get(ukey) or '')
        final_pw = (ch[pkey] != '') if pkey in ch else bool(current.get(f'has_{pre}_password'))
        if final_user and not final_pw:
            err.append(f'username {pre.upper()} butuh kata sandi')
        elif final_pw and not final_user:
            err.append(f'kata sandi {pre.upper()} butuh username')
    return ch, err


def save(changes):
    from models import db, encrypt_field
    for k, v in changes.items():
        _set(k, encrypt_field(v) if k in SECRET_KEYS and v else v)
    db.session.commit()


def internal_token():
    from models import db, decrypt_field, encrypt_field
    raw = _get(TOKEN_KEY)
    tok = decrypt_field(raw) if raw else ''
    if len(tok or '') < 24:
        tok = secrets.token_hex(24)
        _set(TOKEN_KEY, encrypt_field(tok))
        db.session.commit()
    return tok


def client_config():
    """(url, token) untuk `acs_client` bila environment kosong; (None, None) bila ACS nonaktif."""
    try:
        if _get('acs_enabled') != '1':
            return None, None
        from models import decrypt_field
        raw = _get(TOKEN_KEY)
        tok = decrypt_field(raw) if raw else ''
        port = int(_get('acs_internal_port') or DEFAULTS['acs_internal_port'])
        return f'http://127.0.0.1:{port}', tok or None
    except Exception:  # noqa: BLE001 — di luar app context / DB belum siap
        return None, None


def database_url(uri):
    """URI SQLAlchemy → URL yang dipahami layanan ACS (path SQLite absolut)."""
    from sqlalchemy.engine import make_url
    u = make_url(uri)
    if u.drivername.startswith('sqlite'):
        path = os.path.abspath(u.database or '')
        return 'sqlite:///' + path.replace('\\', '/') if os.name == 'nt' else 'sqlite:///' + path
    if u.drivername.startswith('postgres'):
        return u.set(drivername='postgresql').render_as_string(hide_password=False)
    raise ValueError(f'database {u.drivername} tidak didukung Native ACS')


def build_env(cfg, db_url, token, base_env=None):
    """Environment proses ACS (murni, diuji)."""
    base = dict(base_env if base_env is not None else os.environ)
    env = {k: v for k, v in base.items() if k in ('PATH', 'SYSTEMROOT', 'TEMP', 'TMP', 'HOME', 'LANG', 'TZ')}
    key = base.get('CREDENTIAL_ENCRYPTION_KEY') or base.get('SECRET_KEY') or 'fallback-dev-key'
    # Kunci yang sama dengan encrypt_field NMS (models._get_fernet) → rahasia tugas bisa dibaca ACS.
    env['CREDENTIAL_ENCRYPTION_KEY'] = key
    env.update({
        'ACS_DATABASE_URL': db_url,
        'ACS_INTERNAL_TOKEN': token,
        'ACS_INTERNAL_BIND': f"127.0.0.1:{cfg['acs_internal_port']}",
        'ACS_CWMP_BIND': f"{_bind_host(cfg['acs_cwmp_bind_ip'])}:{cfg['acs_cwmp_port']}",
        'ACS_ENROLMENT': cfg['acs_enrolment'],
        'ACS_CWMP_INFORMS_PER_MIN': str(cfg['acs_informs_per_min']),
        'ACS_LOG': base.get('ACS_LOG', 'info'),
    })
    if cfg.get('acs_cwmp_username') and cfg.get('acs_cwmp_password'):
        env['ACS_CWMP_USERNAME'] = cfg['acs_cwmp_username']
        env['ACS_CWMP_PASSWORD'] = cfg['acs_cwmp_password']
    if cfg.get('acs_cr_username') and cfg.get('acs_cr_password'):
        env['ACS_CR_USERNAME'] = cfg['acs_cr_username']
        env['ACS_CR_PASSWORD'] = cfg['acs_cr_password']
    # Kredensial global opsional: bila kosong, ACS memakai kredensial Connection Request milik modem.
    if cfg.get('acs_cr_allow_cidrs'):
        env['ACS_CR_ALLOW_CIDRS'] = cfg['acs_cr_allow_cidrs']
    return env


def _bind_host(ip):
    return f'[{ip}]' if ':' in ip else ip


# ------------------------------------------------------------------ biner

# Unit systemd NMS memberi proses `PATH=<venv>/bin` SAJA, jadi `git` (di /usr/bin) tidak ketemu dan versi
# folder tidak terbaca → biner tidak pernah diunduh, tanpa error apa pun. Sama seperti routes_system._VPS_PATH.
_EXTRA_PATHS = ['/usr/local/bin', '/usr/bin', '/bin', '/snap/bin']


def git_tree(folder, root=REPO_ROOT):
    """Hash tree git `HEAD:<folder>` (12 karakter) — kunci rilis biner; None bila git/repo tidak tersedia.

    PATH diperluas dengan lokasi git umum (lihat `_EXTRA_PATHS`) agar tetap jalan di bawah systemd."""
    env = os.environ.copy()
    env['PATH'] = os.pathsep.join(p for p in [env.get('PATH', ''), *_EXTRA_PATHS] if p)
    # Resolusi eksplisit: Windows mencari executable lewat PATH proses induk, bukan `env`.
    git = shutil.which('git', path=env['PATH'])
    if not git:
        return None
    try:
        r = subprocess.run([git, 'rev-parse', f'HEAD:{folder}'], cwd=root, capture_output=True, text=True,
                           timeout=10, check=False, env=env)
        h = r.stdout.strip()
        return h[:12] if r.returncode == 0 and re.fullmatch(r'[0-9a-f]{40,64}', h) else None
    except (OSError, subprocess.SubprocessError):
        return None


def acs_tree(root=REPO_ROOT):
    """Hash tree git folder `acs/` (12 karakter) — kunci rilis biner; None tanpa git."""
    return git_tree('acs', root)


def _bundled_candidates():
    meipass = getattr(sys, '_MEIPASS', None)
    dirs = [os.path.join(meipass, 'bin')] if meipass else []
    dirs += [os.path.join(REPO_ROOT, 'bin'), os.path.join(BACKEND, 'bin')]
    return [os.path.join(d, EXE) for d in dirs]


def _executable(p):
    return bool(p) and os.path.isfile(p) and (os.name == 'nt' or os.access(p, os.X_OK))


def resolve_binary(bin_dir, tree):
    """(path, sumber) atau (None, alasan). Tidak mengunduh."""
    env_bin = os.environ.get('ACS_BINARY', '').strip()
    if env_bin:
        return (env_bin, 'env') if _executable(env_bin) else (None, f'ACS_BINARY tidak ditemukan: {env_bin}')
    for p in _bundled_candidates():
        if _executable(p):
            return p, 'bundled'
    dev = os.path.join(REPO_ROOT, 'acs', 'target', 'release', EXE)
    if _executable(dev):
        return dev, 'local-build'
    if tree:
        p = os.path.join(bin_dir, f'salfanet-acs-{tree}')
        if _executable(p):
            return p, 'release'
    prev = sorted((os.path.join(bin_dir, f) for f in _listdir(bin_dir) if f.startswith('salfanet-acs-')
                   and not f.endswith('.part')), key=os.path.getmtime, reverse=True)
    prev = [p for p in prev if _executable(p)]
    if prev:
        return prev[0], 'previous'
    return None, 'biner belum tersedia'


def _listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def platform_supported():
    return sys.platform.startswith('linux') and platform.machine().lower() in ('x86_64', 'amd64')


def download(bin_dir, tree, repo=DEFAULT_REPO, opener=urllib.request.urlopen, *, asset=RELEASE_ASSET, tag='acs',
             file_prefix='salfanet-acs-'):
    """Unduh biner rilis `<tag>-<tree>` + verifikasi SHA-256. Return path; raise RuntimeError.

    Parameter `asset/tag/file_prefix` dipakai ulang oleh `flow_rust.py` (biner flowd); bawaannya = ACS."""
    if not platform_supported():
        raise RuntimeError(f'tidak ada biner rilis untuk {sys.platform}/{platform.machine()}; '
                           f'bangun dengan `cargo build --release` di folder acs/')
    if not re.fullmatch(r'[0-9a-f]{12}', tree or '') or not re.fullmatch(r'[\w.-]+/[\w.-]+', repo):
        raise RuntimeError('tag/repo tidak valid')
    base = f'https://github.com/{repo}/releases/download/{tag}-{tree}/{asset}'

    def fetch(url, limit):
        try:
            with opener(url, timeout=60) as r:
                data = r.read(limit + 1)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise RuntimeError(f'rilis {tag}-{tree} belum tersedia (CI mungkin masih membangun)') from e
            raise RuntimeError(f'unduhan gagal: HTTP {e.code}') from e
        except (OSError, urllib.error.URLError) as e:
            raise RuntimeError(f'unduhan gagal: {e.__class__.__name__}') from e
        if len(data) > limit:
            raise RuntimeError('berkas unduhan terlalu besar')
        return data

    want = fetch(base + '.sha256', 1024).decode('ascii', 'replace').split()[0].lower()
    if not re.fullmatch(r'[0-9a-f]{64}', want):
        raise RuntimeError('berkas .sha256 tidak valid')
    blob = fetch(base, MAX_DOWNLOAD)
    got = hashlib.sha256(blob).hexdigest()
    if got != want:
        raise RuntimeError('SHA-256 biner tidak cocok — unduhan dibuang')
    os.makedirs(bin_dir, exist_ok=True)
    dest = os.path.join(bin_dir, f'{file_prefix}{tree}')
    tmp = dest + '.part'
    with open(tmp, 'wb') as f:
        f.write(blob)
    os.chmod(tmp, 0o755)
    os.replace(tmp, dest)
    olds = sorted((os.path.join(bin_dir, f) for f in _listdir(bin_dir)
                   if f.startswith(file_prefix) and not f.endswith('.part')), key=os.path.getmtime, reverse=True)
    for p in olds[KEEP_BINARIES:]:
        try:
            os.unlink(p)
        except OSError:
            pass
    return dest


# ------------------------------------------------------------------ proses

class Supervisor:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.sig = None
        self.started_at = None
        self.restarts = 0
        self.backoff = 0
        self.next_start = 0.0
        self.last_exit = None
        self.state = 'idle'
        self.message = ''
        self.binary = None
        self.source = None
        self.tree = None
        self.dl_error = None
        self.dl_next = 0.0
        self.log_path = None
        self._force_restart = False

    # -- dipanggil dari thread supervisor (dalam app context)
    def tick(self, app):
        with self.lock:
            try:
                self._tick(app)
            except Exception as e:  # noqa: BLE001
                self.state, self.message = 'error', f'{e.__class__.__name__}: {e}'
                logger.warning(f'[acs] supervisor: {e}')

    def _tick(self, app):
        from models import db
        if external_mode():
            self._stop('mode eksternal')
            self.state, self.message = 'external', 'ACS dikelola di luar NMS (ACS_INTERNAL_TOKEN diset)'
            return
        import acs_remote
        if acs_remote.active():
            db.session.remove()
            self._stop('mode ACS terpisah')
            self.state, self.message = 'remote', 'ACS dijalankan di server terpisah (Native ACS → Pengaturan)'
            return
        cfg = settings(include_secrets=True)
        db.session.remove()
        if not cfg['acs_enabled']:
            self._stop('dinonaktifkan')
            self.state, self.message = 'disabled', ''
            return
        bin_dir = os.path.join(app.instance_path, 'acs-bin')
        self.tree = acs_tree()
        path, src = resolve_binary(bin_dir, self.tree)
        if src in ('previous', 'biner belum tersedia') and self.tree and time.time() >= self.dl_next:
            self.state, self.message = 'downloading', f'mengunduh biner acs-{self.tree}'
            try:
                download(bin_dir, self.tree, os.environ.get('ACS_RELEASE_REPO', DEFAULT_REPO))
                self.dl_error = None
                path, src = resolve_binary(bin_dir, self.tree)
            except RuntimeError as e:
                self.dl_error = str(e)
                self.dl_next = time.time() + RETRY_DOWNLOAD_S
                logger.warning(f'[acs] {e}')
        if not path:
            self._stop('biner tidak ada')
            if not self.tree and not self.dl_error:
                # Tanpa tree tidak ada tag rilis yang bisa diunduh — jangan menyamar sebagai "biner belum tersedia".
                src = ('versi folder acs/ tidak terbaca (git tidak ditemukan atau folder bukan repo git), '
                       'jadi biner rilis tidak bisa dipilih — set ACS_BINARY atau pasang git')
            self.state, self.message = 'no_binary', self.dl_error or src
            return
        self.binary, self.source = path, src
        token = internal_token()
        env = build_env(cfg, database_url(app.config['SQLALCHEMY_DATABASE_URI']), token)
        sig = hashlib.sha256((path + json.dumps(env, sort_keys=True)).encode()).hexdigest()
        alive = self.proc is not None and self.proc.poll() is None
        if alive and (sig != self.sig or self._force_restart):
            self._stop('konfigurasi berubah' if sig != self.sig else 'dimulai ulang admin')
            alive = False
            self.backoff, self.next_start = 0, 0.0
        self._force_restart = False
        if alive:
            if self.state != 'running' and _ready(cfg['acs_internal_port']):
                self.state, self.message = 'running', ''
            return
        if self.proc is not None:
            self.last_exit = self.proc.returncode
            self.proc = None
            self.restarts += 1
            self.backoff = min(60, max(5, self.backoff * 2))
            self.next_start = time.time() + self.backoff
            self.state, self.message = 'crashed', f'proses ACS berhenti (kode {self.last_exit}); mulai ulang dalam {self.backoff} dtk'
            logger.warning(f'[acs] {self.message}')
            return
        if time.time() < self.next_start:
            return
        self._start(app, path, env, sig)

    def _start(self, app, path, env, sig):
        logs = os.path.join(app.instance_path, 'logs')
        os.makedirs(logs, exist_ok=True)
        self.log_path = os.path.join(logs, 'acs.log')
        if os.path.exists(self.log_path) and os.path.getsize(self.log_path) > LOG_MAX:
            os.replace(self.log_path, self.log_path + '.1')
        kw = {}
        if os.name == 'nt':
            kw['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        with open(self.log_path, 'ab') as log:
            self.proc = subprocess.Popen([path], env=env, stdout=log, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, cwd=app.instance_path, **kw)
        self.sig, self.started_at = sig, time.time()
        self.state, self.message = 'starting', ''
        logger.info(f'[acs] layanan Native ACS dijalankan (pid {self.proc.pid}, sumber {self.source})')

    def _stop(self, why):
        if self.proc is None:
            return
        if self.proc.poll() is None:
            logger.info(f'[acs] menghentikan layanan Native ACS: {why}')
            self.proc.terminate()
            try:
                self.proc.wait(25)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        self.proc, self.sig, self.started_at = None, None, None

    def restart(self):
        with self.lock:
            self._force_restart = True
            self.backoff, self.next_start = 0, 0.0

    def shutdown(self):
        with self.lock:
            self._stop('NMS berhenti')

    def status(self):
        with self.lock:
            alive = self.proc is not None and self.proc.poll() is None
            return {
                'state': self.state, 'message': self.message,
                'pid': self.proc.pid if alive else None,
                'uptime_seconds': int(time.time() - self.started_at) if alive and self.started_at else None,
                'binary': {'source': self.source, 'tree': self.tree,
                           'file': os.path.basename(self.binary) if self.binary else None},
                'restarts': self.restarts, 'last_exit': self.last_exit,
                'download_error': self.dl_error,
                'log_tail': _tail(self.log_path, 40),
                'platform_release': platform_supported(),
            }


def _ready(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/readyz', timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _tail(path, n):
    if not path or not os.path.exists(path):
        return []
    with open(path, 'rb') as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 16384))
        lines = f.read().decode('utf-8', 'replace').splitlines()
    return lines[-n:]


SUPERVISOR = Supervisor()


def run_acs_supervisor(app):
    import atexit
    atexit.register(SUPERVISOR.shutdown)
    time.sleep(3)
    while True:
        with app.app_context():
            SUPERVISOR.tick(app)
        time.sleep(TICK_S)
