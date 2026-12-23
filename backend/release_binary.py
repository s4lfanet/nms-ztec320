"""Unduh biner rilis GitHub untuk komponen Rust opsional (dipakai `flow_rust.py`)."""
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

BACKEND = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BACKEND)
DEFAULT_REPO = 's4lfanet/nms-ztec320'
MAX_DOWNLOAD = 60 * 1024 * 1024
KEEP_BINARIES = 2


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


def _executable(p):
    return bool(p) and os.path.isfile(p) and (os.name == 'nt' or os.access(p, os.X_OK))


def _listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def platform_supported():
    return sys.platform.startswith('linux') and platform.machine().lower() in ('x86_64', 'amd64')


def download(bin_dir, tree, repo=DEFAULT_REPO, opener=urllib.request.urlopen, *, asset, tag, file_prefix):
    """Unduh biner rilis `<tag>-<tree>` lalu verifikasi SHA-256. Return path; raise RuntimeError.

    Dipakai `flow_rust.py` (biner flowd)."""
    if not platform_supported():
        raise RuntimeError(f'tidak ada biner rilis untuk {sys.platform}/{platform.machine()}; '
                           f'bangun sendiri dengan `cargo build --release`')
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
