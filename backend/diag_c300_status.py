#!/usr/bin/env python3
"""Audit BACA-SAJA status ONU C300: bandingkan angka status SNMP dengan status CLI per ONU.

Tujuan: memastikan pemetaan status SNMP -> online/los/dyinggasp/offline benar, karena
dashboard menunjukkan ONU online tetapi indikator merah. Hanya SNMP WALK + `show gpon onu state`.

    cd /opt/salfanet-nms/backend
    /opt/salfanet-nms/.venv/bin/python3 diag_c300_status.py IP TELNET_PORT SNMP_PORT COMMUNITY [slot/port,...]

Contoh: ... diag_c300_status.py 162.4.225.10 2535 2162 komunitas 4/1,2/2,2/3
Default port: 4/1,2/1,2/3. Username/password telnet lewat prompt. Community tidak dicetak.
"""
import getpass
import os
import re
import sys
from collections import Counter

from snmp_core import SNMPCollector, C300_OID_RUN_STATUS, C300_OID_ONU_SERIAL_FMT, decode_c300_run_status


def key2(oid, base):
    parts = oid[len(base):].lstrip('.').split('.')
    try:
        return int(parts[0]), int(parts[1])
    except Exception:
        return None


def main():
    if len(sys.argv) < 5:
        print(__doc__); sys.exit(1)
    ip, tport, sport, comm = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    ports = [p.strip() for p in (sys.argv[5] if len(sys.argv) > 5 else '4/1,2/1,2/3').split(',') if p.strip()]
    for p in ports:
        if not re.fullmatch(r'\d+/\d+', p):
            print('Format port: slot/port, contoh 4/1'); sys.exit(1)

    print('== SNMP: status & serial semua ONU ==', flush=True)
    col = SNMPCollector(ip, comm, sport)
    st, sn = {}, {}
    for oid, v, vs in col._run(col._bulk_walk(C300_OID_RUN_STATUS, max_rows=2000)):
        k = key2(oid, C300_OID_RUN_STATUS)
        if k:
            st[k] = v
    for oid, v, vs in col._run(col._bulk_walk(C300_OID_ONU_SERIAL_FMT, max_rows=2000)):
        k = key2(oid, C300_OID_ONU_SERIAL_FMT)
        if k:
            sn[k] = vs
    all_hist = Counter(st.values())
    print('  distribusi angka status SNMP (semua ONU):', dict(sorted(all_hist.items())))
    print('  pemetaan NMS sekarang:', {k: decode_c300_run_status(k) for k in sorted(all_hist)})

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

    pair = Counter()
    for sp in ports:
        slot, port = (int(x) for x in sp.split('/'))
        ifidx = 0x11010000 | (slot << 8) | port
        out = run_cmd(tn, f'show gpon onu state gpon-olt_1/{slot}/{port}', prompt_re, 40)
        print(f'\n== gpon-olt_1/{slot}/{port}  (ifIndex 0x{ifidx:08X}) ==')
        print(f'  {"ONU":>4} {"SNMP":>5} {"NMS-map":>10}  CLI(admin omcc phase)   serial')
        for ln in out.splitlines():
            m = re.match(r'\s*1/%d/%d:(\d+)\s+(\S+)\s+(\S+)\s+(\S+)' % (slot, port), ln)
            if not m:
                continue
            oid_, admin, omcc, phase = int(m.group(1)), m.group(2), m.group(3), m.group(4)
            raw = st.get((ifidx, oid_))
            mapped = decode_c300_run_status(raw) if raw is not None else '-'
            pair[(raw, phase)] += 1
            print(f'  {oid_:>4} {str(raw):>5} {mapped:>10}  {admin} {omcc} {phase:<10} {sn.get((ifidx, oid_), "")}')
    print('\n== Rekap (angka SNMP, fase CLI) -> jumlah ==')
    for (raw, phase), n in sorted(pair.items(), key=lambda x: (str(x[0][0]), x[0][1])):
        print(f'  SNMP={raw}  CLI={phase:<10} x{n}   NMS-map={decode_c300_run_status(raw) if raw is not None else "-"}')
    print('\nSelesai. Kirim seluruh output (tanpa password) ke asisten.')


if __name__ == '__main__':
    main()
