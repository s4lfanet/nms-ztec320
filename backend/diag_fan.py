#!/usr/bin/env python3
"""Diagnostik BACA-SAJA kipas OLT ZTE (C300/C320): apa yang bisa dibaca & diatur.

Hanya SNMP WALK dan perintah telnet `show ...`. TIDAK ada SET/configure.
Tujuannya: melihat mode kontrol kipas, level kecepatan, dan tabel kipas yang benar-benar
didukung OLT Anda, sebelum fitur pengaturan kecepatan kipas dibuat.

    cd /opt/salfanet-nms/backend
    /opt/salfanet-nms/.venv/bin/python3 diag_fan.py IP TELNET_PORT SNMP_PORT COMMUNITY_READ [telnet-only]

Username/password telnet lewat prompt (atau env TELNET_USER/TELNET_PASS). Community tidak dicetak.
"""
import getpass
import os
import re
import sys

OIDS = {
    'ZTE-AN-EQUIP-MIB: zxAnEnvFanSpeedCtrlMgmt (mode, persen level, tabel kipas)': '1.3.6.1.4.1.3902.1015.2.1.3.10.10',
    'ZTE-AN-EQUIP-MIB: zxAnFanEx (konfigurasi & status nampan kipas)': '1.3.6.1.4.1.3902.1015.2.1.7',
    'C300: kecepatan kipas (RPM)': '1.3.6.1.4.1.3902.1082.10.10.2.1.6',
}


def snmp_part(ip, port, comm):
    from snmp_core import SNMPCollector
    col = SNMPCollector(ip, comm, port)
    for title, oid in OIDS.items():
        print(f'\n== {title}\n   {oid}')
        try:
            rows = col._run(col._bulk_walk(oid, max_rows=300))
        except Exception as e:
            print(f'  !! gagal: {e}'); continue
        if not rows:
            print('  (kosong / tidak didukung)'); continue
        for o, val, vs in rows[:120]:
            print(f'  {o[len(oid):] or "."}  = {vs if vs != "" else val}')
        if len(rows) > 120:
            print(f'  ... {len(rows)} baris total')


def telnet_part(ip, tport):
    from diag_c300_full import Tn, run_cmd
    user = os.environ.get('TELNET_USER') or input('Username telnet: ')
    pw = os.environ.get('TELNET_PASS') or getpass.getpass('Password telnet: ')
    prompt_re = r'[\w\-\.\(\)/]+[#>]\s*$'
    tn = Tn(ip, tport)
    tn.read_until([r'[Uu]sername\s*:?\s*$', r'[Ll]ogin\s*:?\s*$', prompt_re], 10)
    tn.send(user)
    tn.read_until([r'[Pp]assword\s*:?\s*$'], 10)
    tn.send(pw)
    after = tn.read_until([prompt_re, r'(?i)fail|incorrect|invalid'], 12)
    if not after.strip() or not re.search(prompt_re, after.strip().splitlines()[-1]):
        print('Login gagal:', after.strip()[-200:]); return
    for c in ['show fan', 'show fan ?', 'show running-config | include fan',
              'show temperature', 'show system-group']:
        print(f'\n$ {c}\n' + run_cmd(tn, c, prompt_re, 25), flush=True)


def main():
    if len(sys.argv) < 5:
        print(__doc__); sys.exit(1)
    ip, tport, sport, comm = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    if not (len(sys.argv) > 5 and sys.argv[5] == 'telnet-only'):
        print('######## SNMP (baca saja) ########')
        snmp_part(ip, sport, comm)
    print('\n######## TELNET (show saja) ########')
    try:
        telnet_part(ip, tport)
    except Exception as e:
        print(f'Telnet gagal: {e}')
    print('\nSelesai. Kirim seluruh output (tanpa password) ke asisten.')


if __name__ == '__main__':
    main()
