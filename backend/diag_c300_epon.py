#!/usr/bin/env python3
"""Diagnostik BACA-SAJA: redaman (RX/TX) & detail ONU EPON pada kartu ETGO di OLT ZTE C300.

Hanya perintah `show ...`. Tidak ada configure/SET/reboot. Password diminta lewat prompt.

    cd /opt/salfanet-nms/backend
    /opt/salfanet-nms/.venv/bin/python3 diag_c300_epon.py IP TELNET_PORT [epon-olt_1/8/1] [ONU_ID]

Tanpa argumen port/ONU: memakai epon-olt_1/8/1 dan ONU Online pertama.
Kirim SELURUH output ke asisten (tanpa password).
"""
import getpass
import os
import re
import sys

from diag_c300_full import Tn, run_cmd


def main():
    if len(sys.argv) < 3:
        print(__doc__); sys.exit(1)
    ip, tport = sys.argv[1], int(sys.argv[2])
    olt = sys.argv[3] if len(sys.argv) > 3 else 'epon-olt_1/8/1'
    if not re.fullmatch(r'epon-olt_\d+/\d+/\d+', olt):
        print('Format port harus epon-olt_R/S/P, contoh epon-olt_1/8/1'); sys.exit(1)
    want = sys.argv[4] if len(sys.argv) > 4 else ''
    user = os.environ.get('TELNET_USER') or input('Username telnet: ')
    pw = os.environ.get('TELNET_PASS') or getpass.getpass('Password telnet: ')
    prompt_re = r'[\w\-\.\(\)/]+[#>]\s*$'
    try:
        tn = Tn(ip, tport)
    except Exception as e:
        print(f'Tidak bisa konek telnet {ip}:{tport}: {e}'); return
    tn.read_until([r'[Uu]sername\s*:?\s*$', r'[Ll]ogin\s*:?\s*$', prompt_re], 10)
    tn.send(user)
    tn.read_until([r'[Pp]assword\s*:?\s*$'], 10)
    tn.send(pw)
    after = tn.read_until([prompt_re, r'(?i)fail|incorrect|invalid'], 12)
    if not after.strip() or not re.search(prompt_re, after.strip().splitlines()[-1]):
        print('Login gagal / prompt tidak terdeteksi:', after.strip()[-200:]); return

    def run(c):
        print(f'\n$ {c}\n' + run_cmd(tn, c, prompt_re, 25), flush=True)

    # 1. cari ONU online pertama (atau yang diminta)
    st = run_cmd(tn, f'show epon onu state {olt}', prompt_re)
    print(f'\n$ show epon onu state {olt}\n' + '\n'.join(st.splitlines()[:12]) + '\n  ...')
    onu = None
    for ln in st.splitlines():
        m = re.match(r'(epon-onu_\d+/\d+/\d+:(\d+))\s+Online\b', ln.strip())
        if m and (not want or m.group(2) == want):
            onu = m.group(1); break
    if not onu:
        print('Tidak ada ONU Online yang cocok.'); return
    print(f'\n>>> ONU contoh: {onu}')

    # 2. kandidat perintah redaman / detail (semua `show`)
    for c in [
        f'show pon power attenuation {onu}',
        f'show pon power onu-rx {onu}',
        f'show onu detail-info {onu}',
        f'show epon onu detail-info {onu}',
        f'show onu mpcpinfo {onu}',
        f'show onu oam {onu}',
        f'show epon onu optical-info {onu}',
        f'show onu vport-info {onu}',
        f'show running-config interface {onu}',
        f'show running-config interface {olt}',
        'show pon ?', 'show pon power ?', 'show onu detail-info ?',
        'show epon onu ?', 'show interface ?',
    ]:
        run(c)
    print('\nSelesai. Kirim seluruh output (tanpa password) ke asisten.')


if __name__ == '__main__':
    main()
