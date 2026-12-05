"""Salfanet NMS — aplikasi Windows mandiri (dibungkus PyInstaller).

Klik dua kali `SalfanetNMS.exe` → server lokal jalan di http://127.0.0.1:5000 dan browser terbuka.
Data (database SQLite, .env, backup) disimpan di %LOCALAPPDATA%\\SalfanetNMS (ubah lewat env NMS_DATA_DIR).
Login awal: admin / admin123 (wajib ganti password saat masuk pertama).

Mode lain:
    SalfanetNMS.exe --run-script auto_sync     # dipakai penjadwal internal (pengganti cron)
    SalfanetNMS.exe --no-browser --port 5001   # tanpa buka browser / port lain
"""
import argparse
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

JOB_SCRIPTS = ('auto_sync', 'traffic_poller', 'auto_backup', 'db_backup')


def bundle_dir():
    """Folder berisi file program (di PyInstaller: sys._MEIPASS)."""
    return Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))


def default_data_dir():
    base = os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), '.local', 'share')
    return Path(base) / 'SalfanetNMS'


def ensure_env_file(data_dir):
    """Buat .env berisi kunci rahasia saat pertama jalan (dipakai ulang tiap start). Return path-nya."""
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / 'instance' / 'backups').mkdir(parents=True, exist_ok=True)
    env_path = data_dir / '.env'
    have = {}
    if env_path.exists():
        for line in env_path.read_text(encoding='utf-8').splitlines():
            k, eq, v = line.partition('=')
            if eq:
                have[k.strip()] = v.strip()
    add = [f'{k}={secrets.token_hex(32)}' for k in ('SECRET_KEY', 'INTERNAL_API_KEY') if not have.get(k)]
    if add:
        with open(env_path, 'a', encoding='utf-8') as f:
            f.write('\n' + '\n'.join(add) + '\n')
    return env_path


def configure_environment(data_dir):
    os.environ.setdefault('NMS_DATA_DIR', str(data_dir))
    os.environ.setdefault('NMS_FRONTEND_DIST', str(bundle_dir() / 'frontend' / 'dist'))
    os.environ.setdefault('SYNC_LOG_PATH', str(data_dir / 'sync.log'))
    os.environ.setdefault('SYNC_LOCK_DIR', str(data_dir))
    os.environ.setdefault('SESSION_COOKIE_SECURE', '0')          # HTTP lokal
    os.environ.setdefault('NMS_INTERNAL_SCHEDULER', '1')         # tak ada cron di Windows
    os.environ.setdefault('FLASK_ENV', 'development')


def port_free(port, host='127.0.0.1'):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) != 0


def open_browser_when_ready(url, timeout=120):
    def _wait():
        import urllib.request
        end = time.time() + timeout
        while time.time() < end:
            try:
                urllib.request.urlopen(url + '/api/public/branding', timeout=2)
                webbrowser.open(url)
                return
            except Exception:
                time.sleep(1)
    threading.Thread(target=_wait, daemon=True, name='open-browser').start()


def run_script(name):
    """Jalankan satu skrip cron (auto_sync dll.) di proses ini, lengkap dengan penyesuaian Windows."""
    if name not in JOB_SCRIPTS:
        print(f'Skrip tidak dikenal: {name}', file=sys.stderr)
        return 2
    import windows_compat
    windows_compat.install()
    import runpy
    runpy.run_module(name, run_name='__main__')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description='Salfanet NMS (Windows)')
    ap.add_argument('--run-script', choices=JOB_SCRIPTS)
    ap.add_argument('--port', type=int, default=5000)
    ap.add_argument('--ws-port', type=int, default=8765)
    ap.add_argument('--host', default='127.0.0.1', help='Bind (0.0.0.0 agar bisa diakses PC lain di LAN)')
    ap.add_argument('--no-browser', action='store_true')
    ap.add_argument('--data-dir')
    args = ap.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else Path(os.environ.get('NMS_DATA_DIR') or default_data_dir())
    ensure_env_file(data_dir)
    configure_environment(data_dir)

    if args.run_script:
        return run_script(args.run_script)

    import windows_compat
    windows_compat.install()
    for p in (args.port, args.ws_port):
        if not port_free(p):
            print(f'Port {p} sudah dipakai program lain (mungkin NMS yang sudah berjalan). '
                  f'Tutup dulu, atau pakai --port / --ws-port lain.')
            return 1
    url = f'http://127.0.0.1:{args.port}'
    print('Salfanet NMS berjalan di', url)
    print('Login awal: admin / admin123   |   Data:', data_dir)
    print('Tutup jendela ini untuk menghentikan NMS.')
    if not args.no_browser:
        open_browser_when_ready(url)

    import logging
    logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(name)s] %(message)s', datefmt='%H:%M:%S')
    import run_server
    run_server.start_servers(flask_port=args.port, ws_port=args.ws_port, host=args.host, ws_host=args.host)
    return 0


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
