# PyInstaller spec — Salfanet NMS untuk Windows (mode onedir).
# Build (di Windows):  pyinstaller packaging/windows/salfanet_nms.spec --noconfirm
# Hasil: dist/SalfanetNMS/SalfanetNMS.exe
import glob
import os
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, '..', '..'))
BACKEND = os.path.join(ROOT, 'backend')

# Semua modul backend ikut (ada impor dinamis: __import__('flow_anomaly'), runpy untuk skrip cron, dll.)
hidden = [os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(BACKEND, '*.py'))
          if not os.path.basename(p).startswith(('test_', 'diag_', 'conftest'))]
hidden += collect_submodules('olt_adapters')
for pkg in ('uvicorn', 'pysnmp', 'pyasn1', 'pyasn1_modules', 'engineio', 'sqlalchemy.dialects.sqlite'):
    try:
        hidden += collect_submodules(pkg)
    except Exception:
        pass

datas, binaries = [], []
for pkg in ('pysnmp', 'tzdata', 'onnxruntime', 'certifi'):
    try:
        d, b, h = collect_all(pkg)
        datas += d; binaries += b; hidden += h
    except Exception:
        pass

datas += [
    (os.path.join(ROOT, 'frontend', 'dist'), os.path.join('frontend', 'dist')),
    (os.path.join(BACKEND, 'profiles'), 'profiles'),
]
for extra in ('migrations', 'static'):
    p = os.path.join(BACKEND, extra)
    if os.path.isdir(p):
        datas.append((p, extra))

# Native ACS (Rust) — dibangun lebih dulu (`cargo build --release` di acs/); supervisor NMS
# mencarinya di <_MEIPASS>/bin/salfanet-acs.exe.
_acs = os.path.join(ROOT, 'acs', 'target', 'release', 'salfanet-acs.exe')
if os.path.isfile(_acs):
    binaries.append((_acs, 'bin'))

a = Analysis(
    [os.path.join(BACKEND, 'windows_app.py')],
    pathex=[BACKEND],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hidden)),
    excludes=['tkinter', 'pytest'],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='SalfanetNMS', console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name='SalfanetNMS', upx=False)
