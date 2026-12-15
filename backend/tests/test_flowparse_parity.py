"""Uji banding: pengurai Rust (`flowparse/`) harus identik dengan `flow_collector.parse_packet`
pada paket sah, paket terpotong, dan paket acak/rusak. Dilewati bila biner Rust belum dibangun
(`cd flowparse && cargo build --release`, atau set FLOWPARSE_BIN)."""
import json
import os
import random
import socket
import struct
import subprocess

import pytest

import flow_collector as fc

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN = os.environ.get('FLOWPARSE_BIN') or os.path.join(ROOT, 'flowparse', 'target', 'release', 'salfanet-flowparse')
pytestmark = pytest.mark.skipif(not os.path.exists(BIN), reason='biner flowparse belum dibangun')


def _ip4(r):
    if r.random() < .5:
        return socket.inet_aton(f'10.{r.randint(0, 255)}.{r.randint(0, 255)}.{r.randint(1, 254)}')
    return socket.inet_aton(f'{r.randint(1, 223)}.{r.randint(0, 255)}.{r.randint(0, 255)}.{r.randint(1, 254)}')


def v5(r, n=None, trunc=False):
    n = r.randint(0, 30) if n is None else n
    p = struct.pack('!HHIIIIBBH', 5, n, 1000, 1700000000, 0, 1, 0, 0, 0)
    for _ in range(n):
        p += struct.pack('!4s4s4sHHIIIIHHBBBBHHBBH', _ip4(r), _ip4(r), b'\0' * 4, r.randint(0, 65535), r.randint(0, 65535),
                         r.randint(0, 2**32 - 1), r.randint(0, 2**32 - 1), 0, 0, r.randint(0, 65535), r.randint(0, 65535),
                         0, 0, r.choice([1, 6, 17]), 0, 0, 0, 0, 0, 0)
    return p[:r.randint(0, len(p))] if trunc else p


FIELDS = [(1, 4), (1, 8), (2, 4), (2, 8), (4, 1), (8, 4), (12, 4), (10, 4), (10, 2), (14, 4), (14, 2), (7, 2), (27, 16), (28, 16),
          (8, 3), (61, 1), (152, 8)]


def _val(r, t, l):
    if t in (8, 12) and l == 4:
        return _ip4(r)
    if t in (27, 28) and l == 16:
        return bytes([0x20, 0x01, 0x0d, 0xb8]) + bytes(r.randint(0, 255) for _ in range(12))
    return bytes(r.randint(0, 255) for _ in range(min(l, 64)))


def templated(r, ipfix, tid, domain=7, enterprise=False, tmpl_only=False, data_only=False, fields=None, fixed=False):
    if fields is None:
        fields = [(8, 4), (12, 4)] + r.sample(FIELDS, r.randint(1, 6))
    tf = b''.join(struct.pack('!HH', t, l) for t, l in fields)
    if enterprise:
        tf += struct.pack('!HHI', 0x8000 | 10, 4, 99)
        fields = fields + [(-1, 4)]
    tmpl = struct.pack('!HH', tid, len(fields)) + tf
    tset = struct.pack('!HH', 2 if ipfix else 0, 4 + len(tmpl)) + tmpl
    recs = b''
    for _ in range(r.randint(1 if data_only or fixed else 0, 6)):
        for t, l in fields:
            recs += _val(r, t, l) if t >= 0 else bytes(min(l, 64))
    if r.random() < .2:
        recs += b'\0' * r.randint(1, 3)                     # sisa padding
    dset = struct.pack('!HH', tid, 4 + len(recs)) + recs
    body = (b'' if data_only else tset) + (b'' if tmpl_only else dset)
    if ipfix:
        return struct.pack('!HHIII', 10, 16 + len(body), 1700000000, 1, domain) + body
    return struct.pack('!HHIIII', 9, 3, 1000, 1700000000, 1, domain) + body


def mutate(r, p):
    b = bytearray(p)
    for _ in range(r.randint(1, 4)):
        if b:
            b[r.randrange(len(b))] = r.randint(0, 255)
    return bytes(b[:r.randint(0, len(b))] if r.random() < .3 else b)


def make_sequence(seed, n=400):
    r = random.Random(seed)
    seq = []
    for i in range(n):
        k = r.random()
        exp = r.choice(['10.0.0.1', '10.0.0.2'])
        if k < .2:
            p = v5(r, trunc=r.random() < .3)
        elif k < .5:
            p = templated(r, ipfix=False, tid=r.choice([256, 257, 300]), domain=r.choice([0, 7]))
        elif k < .75:
            p = templated(r, ipfix=True, tid=r.choice([256, 257, 300]), enterprise=r.random() < .4, data_only=r.random() < .2,
                          domain=r.choice([0, 7]))
        elif k < .85:
            p = mutate(r, r.choice([v5(r), templated(r, True, 256), templated(r, False, 256)]))
        elif k < .9:
            p = templated(r, r.random() < .5, 256, fields=[(8, 4), (12, 4), (1, 0xFFFF)])      # panjang variabel
        elif k < .93:
            p = templated(r, r.random() < .5, 100)                                                # id < 256: bukan templat
        else:
            p = bytes(r.randint(0, 255) for _ in range(r.randint(0, 120)))
        seq.append((exp, p))
    return seq


def run_python(seq):
    tpl, out = {}, []
    for exp, p in seq:
        ver, flows = fc.parse_packet(p, tpl, exp)
        # Beda yang disengaja & terdokumentasi: bidang angka > 16 byte → Rust menyimpan 128 bit terendah
        # (eksportir nyata mengirim 1-8 byte; Python tak membatasi ukuran bilangan).
        flows = [{k: (v % (1 << 128) if isinstance(v, int) else v) for k, v in f.items()} for f in flows]
        out.append({'ver': ver, 'flows': flows})
    return out


def run_rust(seq):
    inp = '\n'.join(json.dumps({'exp': e, 'hex': p.hex()}) for e, p in seq) + '\n'
    res = subprocess.run([BIN], input=inp, capture_output=True, text=True, timeout=60, check=True)
    return [json.loads(x) for x in res.stdout.splitlines()]


@pytest.mark.parametrize('seed', [1, 2, 3, 4, 5, 6, 7, 8])
def test_identik_dengan_python(seed):
    seq = make_sequence(seed)
    py, rs = run_python(seq), run_rust(seq)
    assert len(py) == len(rs) == len(seq)
    for i, (a, b) in enumerate(zip(py, rs)):
        assert a == b, f'paket #{i} (seed {seed}) berbeda:\nhex={seq[i][1].hex()}\npython={a}\nrust={b}'
    assert sum(len(x['flows']) for x in py) > 100          # pastikan benar-benar menguji flow, bukan semuanya kosong


def test_templat_terpisah_per_exporter_dan_domain():
    r = random.Random(9)
    t = templated(r, False, 256, tmpl_only=True, fields=[(8, 4), (12, 4)])
    d = templated(r, False, 256, data_only=True, fields=[(8, 4), (12, 4)], fixed=True)
    seq = [('a', t), ('a', d), ('b', d), ('a', templated(r, False, 256, domain=99, data_only=True, fields=[(8, 4), (12, 4)], fixed=True))]
    py, rs = run_python(seq), run_rust(seq)
    assert py == rs
    assert [len(x['flows']) > 0 for x in rs] == [False, True, False, False]
