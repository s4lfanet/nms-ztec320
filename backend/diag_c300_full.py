#!/usr/bin/env python3
"""Diagnostik BACA-SAJA OLT ZTE C300 (SNMP + Telnet) untuk masalah ONU di kartu GTGO/ETGO.

Hanya perintah `show ...` dari daftar tetap di bawah. Tidak ada configure/SET/reboot.
Username & password telnet diminta lewat prompt (tidak disimpan, tidak dicetak).

    cd /opt/salfanet-nms/backend
    /opt/salfanet-nms/.venv/bin/python3 diag_c300_full.py IP TELNET_PORT SNMP_PORT SNMP_READ_COMMUNITY
    Tambah argumen ke-5 `telnet-only` untuk melewati SNMP (lebih cepat).
    (opsional) env TELNET_USER / TELNET_PASS untuk tanpa prompt.
"""
import getpass
import os
import re
import socket
import subprocess
import sys
import time

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240


class Tn:
    def __init__(self, host, port, timeout=12):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.s.settimeout(timeout)
        self.buf = b''

    def _read_some(self):
        try:
            data = self.s.recv(4096)
        except socket.timeout:
            return b''
        out = bytearray(); i = 0
        while i < len(data):
            b = data[i]
            if b == IAC and i + 1 < len(data):
                cmd = data[i + 1]
                if cmd in (DO, DONT, WILL, WONT) and i + 2 < len(data):
                    opt = data[i + 2]
                    reply = WONT if cmd == DO else DONT if cmd == WILL else None
                    if reply:
                        self.s.sendall(bytes([IAC, reply, opt]))
                    i += 3; continue
                if cmd == SB:
                    j = data.find(bytes([IAC, SE]), i)
                    i = (j + 2) if j >= 0 else len(data); continue
                i += 2; continue
            out.append(b); i += 1
        return bytes(out)

    def read_until(self, pats, timeout=15):
        end = time.time() + timeout
        text = ''
        while time.time() < end:
            chunk = self._read_some()
            if chunk:
                text += chunk.decode('latin-1', 'replace')
                if '--More--' in text[-40:]:
                    self.s.sendall(b' ')
                    text = text.replace('--More--', '')
                if any(re.search(p, text[-200:]) for p in pats):
                    return text
            elif text and any(re.search(p, text[-200:]) for p in pats):
                return text
        return text

    def drain(self, quiet=0.6):
        """Baca semua yang masih datang sampai diam `quiet` detik."""
        text = ''
        end = time.time() + quiet
        while time.time() < end:
            chunk = self._read_some()
            if chunk:
                text += chunk.decode('latin-1', 'replace')
                if '--More--' in text[-40:]:
                    self.s.sendall(b' ')
                    text = text.replace('--More--', '')
                end = time.time() + quiet
        return text

    def send(self, line):
        self.s.sendall(line.encode() + b'\r\n')


SAFE = re.compile(r'^show\s')


def run_cmd(tn, cmd, prompt_re, timeout=25):
    assert SAFE.match(cmd), 'hanya perintah show yang diizinkan'
    tn.drain(0.6)                      # buang sisa output perintah sebelumnya
    tn.send(cmd)
    out = tn.read_until([prompt_re], timeout)
    # prompt di echo perintah bisa memicu berhenti terlalu cepat: tunggu sisa output
    out += tn.drain(1.2)
    return re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', out)


def main():
    if len(sys.argv) < 5:
        print(__doc__); sys.exit(1)
    ip, tport, sport, comm = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
    here = os.path.dirname(os.path.abspath(__file__))

    if len(sys.argv) > 5 and sys.argv[5] == 'telnet-only':
        print('(SNMP dilewati: mode telnet-only)')
    else:
        print('######## BAGIAN A: SNMP ########', flush=True)
        subprocess.run([sys.executable, os.path.join(here, 'diag_c300_cards.py'), ip, sport, comm])

    print('\n######## BAGIAN B: TELNET (show saja) ########')
    user = os.environ.get('TELNET_USER') or input('Username telnet: ')
    pw = os.environ.get('TELNET_PASS') or getpass.getpass('Password telnet: ')
    prompt_re = r'[\w\-\.\(\)/]+[#>]\s*$'
    try:
        tn = Tn(ip, tport)
    except Exception as e:
        print(f'  Tidak bisa konek telnet {ip}:{tport}: {e}'); return
    banner = tn.read_until([r'[Uu]sername\s*:?\s*$', r'[Ll]ogin\s*:?\s*$', prompt_re], 10)
    tn.send(user)
    tn.read_until([r'[Pp]assword\s*:?\s*$'], 10)
    tn.send(pw)
    after = tn.read_until([prompt_re, r'(?i)fail|incorrect|invalid'], 12)
    if not re.search(prompt_re, after.strip().splitlines()[-1] if after.strip() else ''):
        print('  Login gagal / prompt tidak terdeteksi. Cuplikan:', after.strip()[-200:]); return
    run_cmd(tn, 'show terminal', prompt_re, 5) if False else None
    card = run_cmd(tn, 'show card', prompt_re)
    print('\n$ show card\n' + card)
    slots = {'gpon': [], 'epon': []}
    for line in card.splitlines():
        p = line.split()
        if len(p) >= 6 and p[0].isdigit() and p[2].isdigit():
            t = p[3].upper()
            if t.startswith('GTG'): slots['gpon'].append((int(p[0]), int(p[2]), t))
            elif t.startswith('ETG'): slots['epon'].append((int(p[0]), int(p[2]), t))
    cmds = ['show running-config | include mib-compat', 'show version']
    for rack, slot, t in slots['gpon']:
        cmds += [f'show gpon onu state gpon-olt_{rack}/{slot}/1',
                 f'show gpon onu baseinfo gpon-olt_{rack}/{slot}/1']
    for rack, slot, t in slots['epon']:
        o = f'epon-olt_{rack}/{slot}/1'
        cmds += [f'show epon onu state {o}', f'show epon onu baseinfo {o}',
                 f'show onu state {o}', f'show onu-status {o}',
                 f'show onu all-status {o}', f'show mac epon-olt_{rack}/{slot}/1',
                 'show epon ?', 'show onu ?']
    for c in cmds:
        print(f'\n$ {c}\n' + run_cmd(tn, c, prompt_re))
    try:
        tn.send('exit')
    except Exception:
        pass
    print('\nSelesai. Kirim seluruh output (tanpa password) ke asisten.')


if __name__ == '__main__':
    main()
