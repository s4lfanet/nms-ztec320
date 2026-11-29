#!/usr/bin/env python3
"""Diagnostik BACA-SAJA untuk OLT ZTE C300: kenapa ONU di kartu ETGO/GTGO tidak muncul.

Hanya SNMP GET/WALK (tidak ada SET, tidak ada perintah telnet, tidak mengubah apa pun).
Jalankan dari VPS NMS:
    cd /opt/salfanet-nms/backend
    /opt/salfanet-nms/.venv/bin/python3 diag_c300_cards.py IP PORT_SNMP COMMUNITY_READ
Contoh: diag_c300_cards.py 203.0.113.10 2162 komunitas_read
Hasilnya aman dikirim: community TIDAK dicetak.
"""
import sys
from collections import Counter, defaultdict

from snmp_core import (SNMPCollector, C300_OID_ONU_SERIAL_FMT, C300_OID_RUN_STATUS,
                       C300_OID_OLT_RX, C300_OID_ONU_RX_POWER, C300_OID_PON_PORT_NAME,
                       C300_OID_CARD_TYPE, parse_c300_ifindex, parse_c300_ponindex)

OID_IFNAME = '1.3.6.1.2.1.31.1.1.1.1'


def walk(col, oid, cap=1500):
    import time
    t0 = time.time()
    try:
        rows = col._run(col._bulk_walk(oid, max_rows=cap))
        print(f'  .. {oid.split(".3902.")[-1] if ".3902." in oid else oid}: {len(rows)} baris, {time.time()-t0:.0f}s', flush=True)
        return rows
    except Exception as e:
        print(f'  !! walk {oid} gagal: {e}', flush=True)
        return []


def key2(oid, base):
    parts = oid[len(base):].lstrip('.').split('.')
    try:
        return int(parts[0]), int(parts[1])
    except Exception:
        return None


def main():
    if len(sys.argv) < 4:
        print(__doc__); sys.exit(1)
    ip, port, comm = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    col = SNMPCollector(ip, comm, port)

    print('== 1. Kartu (C300 card type OID) ==')
    for oid, val, vs in walk(col, C300_OID_CARD_TYPE, 100):
        print('  slot', oid.rsplit('.', 1)[-1], '->', vs)

    print('\n== 2. ifName yang berisi pon/olt (ifIndex hex -> nama) ==')
    names = {}
    for oid, val, vs in walk(col, OID_IFNAME):
        low = vs.lower()
        if 'olt' in low or 'pon' in low:
            idx = int(oid.rsplit('.', 1)[-1]); names[idx] = vs
    for idx in sorted(names):
        print(f'  {idx:>11} 0x{idx:08X}  {names[idx]}')
    print('  total port PON:', len(names))

    print('\n== 3. ONU per ifIndex (serial/status/olt_rx) dan hasil parse bawaan NMS ==')
    sn = {}
    for oid, v, vs in walk(col, C300_OID_ONU_SERIAL_FMT):
        k = key2(oid, C300_OID_ONU_SERIAL_FMT)
        if k: sn[k] = vs
    st = {}
    for oid, v, vs in walk(col, C300_OID_RUN_STATUS):
        k = key2(oid, C300_OID_RUN_STATUS)
        if k: st[k] = v
    rx = {}
    for oid, v, vs in walk(col, C300_OID_OLT_RX):
        k = key2(oid, C300_OID_OLT_RX)
        if k: rx[k] = v
    onurx = {}
    for oid, v, vs in walk(col, C300_OID_ONU_RX_POWER):
        parts = oid[len(C300_OID_ONU_RX_POWER):].lstrip('.').split('.')
        try: onurx[(int(parts[0]), int(parts[1]))] = v
        except Exception: pass
    print(f'  serial={len(sn)} status={len(st)} olt_rx={len(rx)} onu_rx={len(onurx)}')
    per_if = defaultdict(lambda: Counter())
    for (ifx, onu) in sn:
        per_if[ifx]['serial'] += 1
        if (ifx, onu) in st: per_if[ifx]['status'] += 1
        if (ifx, onu) in rx: per_if[ifx]['olt_rx'] += 1
        if (ifx, onu) in onurx: per_if[ifx]['onu_rx'] += 1
    print(f'  {"ifIndex":>11} {"hex":>10} {"nama":<16} {"ONU":>4} {"stat":>4} {"oltRx":>5} {"onuRx":>5}  parse(slot,port)  pon_parse')
    for ifx in sorted(per_if):
        c = per_if[ifx]
        print(f'  {ifx:>11} 0x{ifx:08X} {names.get(ifx, "?"):<16} {c["serial"]:>4} {c["status"]:>4} {c["olt_rx"]:>5} {c["onu_rx"]:>5}  '
              f'{parse_c300_ifindex(ifx)}  {parse_c300_ponindex(ifx)}')

    print('\n== 4. Kunci OLT-RX (ponIndex.onuId) yang TIDAK cocok dengan ifIndex ONU ==')
    sn_ifs = {k[0] for k in sn}
    rx_ifs = {k[0] for k in rx}
    print('  ifIndex di tabel serial tapi tanpa olt_rx:', sorted(f'0x{i:08X}' for i in sn_ifs - rx_ifs)[:20])
    print('  ponIndex di olt_rx tapi tidak ada di serial :', sorted(f'0x{i:08X}' for i in rx_ifs - sn_ifs)[:20])
    print('\nSelesai. Kirim seluruh output di atas, plus hasil `show card` dari telnet.')


if __name__ == '__main__':
    main()
