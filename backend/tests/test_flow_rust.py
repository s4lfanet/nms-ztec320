"""Mesin flowd (Rust): agregasi end-to-end vs Aggregator Python, dan perilaku supervisor (fallback)."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import types

import pytest

import flow_collector as fc
import flow_rust as fr
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_flowparse_parity import BIN, make_sequence

NETS = '10.0.0.0/8,172.16.0.0/12,192.168.0.0/16'


def resolve(ip):
    return 'Layanan8' if ip.startswith('8.') else ('Layanan1' if ip.startswith('1') else None)


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return max(p, 20000)


def _norm(agg):
    svc = {(k[1], k[2], k[3]): tuple(v) for k, v in agg.svc.items()}
    cli = {(k[1], k[2], k[3]): tuple(v) for k, v in agg.cli.items()}
    return svc, cli, dict(agg.pending)


def _merge_sum(items):
    out = {}
    for k, v in items:
        o = out.setdefault(k, [0, 0])
        o[0] += v[0]
        o[1] += v[1]
    return {k: tuple(v) for k, v in out.items()}


@pytest.mark.skipif(not os.path.exists(BIN.replace('salfanet-flowparse', 'salfanet-flowd')), reason='flowd belum dibangun')
@pytest.mark.parametrize('seed', [11, 12, 13])
def test_agregasi_flowd_sama_dengan_python(seed):
    exe = BIN.replace('salfanet-flowparse', 'salfanet-flowd')
    port = _free_port()
    env = dict(os.environ, FLOWD_PORT=str(port), FLOWD_NETS=NETS, FLOWD_FLUSH_SECS='1')
    p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert json.loads(p.stdout.readline())['type'] == 'hello'
        lines = []
        reader = threading.Thread(target=lambda: lines.extend(p.stdout), daemon=True)
        reader.start()
        seq = make_sequence(seed, n=300)
        ref = fc.Aggregator(nets=fc.parse_nets(NETS), resolve=resolve)
        tpl = {}
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for _, pkt in seq:
            ver, flows = fc.parse_packet(pkt, tpl, '127.0.0.1')
            if ver:
                ref.add('127.0.0.1', flows)
            s.sendto(pkt, ('127.0.0.1', port))
            time.sleep(0.0005)
        time.sleep(2.5)
        p.stdin.close()             # flowd mengirim batch terakhir lalu berhenti
        got = fc.Aggregator(nets=fc.parse_nets(NETS), resolve=resolve)
        p.wait(timeout=10)
        reader.join(5)
        for line in lines:
            m = json.loads(line)
            if m['type'] == 'batch':
                got.merge_batch(m)
    finally:
        p.kill()
        p.wait()
    rs, rc, rp = _norm(ref)
    gs, gc, gp = _norm(got)
    assert sum(sum(v) for v in rs.values()) > 0, 'uji tak berarti: tidak ada trafik teragregasi'
    assert _merge_sum(gs.items()) == _merge_sum(rs.items())
    assert _merge_sum(gc.items()) == _merge_sum(rc.items())
    assert gp == rp


def test_merge_batch_overflow_dan_pending():
    a = fc.Aggregator(nets=fc.parse_nets(NETS), resolve=resolve)
    a.merge_batch({'svc': [[1700000100, 'r', 3, '8.8.8.8', 10, 5], [1700000100, 'r', 3, '9.9.9.9', 7, 0], [1700000100, 'r', 3, '', 1, 1]],
                   'cli': [[1700000000, 'r', '10.0.0.1', '8.8.8.8', 10, 5]], 'exp': {'r': [9, 4, 3]}})
    names = {k[3]: v for k, v in a.svc.items()}
    assert names['Layanan8'] == [10, 5] and names[fc.OTHER] == [8, 1]
    assert a.pending == {'9.9.9.9': 7}
    assert a.stats['r']['flows'] == 3


# ---------------------------------------------------------------- supervisor

CFG = {'flow_enabled': 1, 'flow_rust_enabled': 1, 'flow_port': 20555, 'flow_local_nets': NETS}


class FakeProc:
    def __init__(self, lines=(), code=None):
        self.pid = 1234
        self.stdin = types.SimpleNamespace(close=lambda: None)
        self.stdout = iter(lines)
        self.returncode = code

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


def _mgr(tmp_path, proc_factory, tree='abcdef123456'):
    exe = tmp_path / f'{fr.FILE_PREFIX}{tree}'
    exe.write_text('#!/bin/sh\n')
    exe.chmod(0o755)
    m = fr.Manager(bin_dir=str(tmp_path), tree_fn=lambda: tree, popen=lambda *a, **k: proc_factory(),
                   downloader=lambda d, t: None)
    return m


def test_mati_bila_tak_diaktifkan(tmp_path):
    m = _mgr(tmp_path, FakeProc)
    assert m.should_run({**CFG, 'flow_rust_enabled': 0}) is False and m.state == 'off'
    assert m.should_run({**CFG, 'flow_enabled': 0}) is False


def test_tanpa_biner_memakai_python_dan_mengunduh(tmp_path, monkeypatch):
    monkeypatch.setattr(fr._acs, 'platform_supported', lambda: True)
    monkeypatch.setattr(fr._acs, 'REPO_ROOT', str(tmp_path / 'repo'))        # abaikan hasil build lokal di mesin ini
    monkeypatch.setattr(fr._acs, 'BACKEND', str(tmp_path / 'be'))
    calls = []
    m = fr.Manager(bin_dir=str(tmp_path), tree_fn=lambda: 'abcdef123456', downloader=lambda d, t: calls.append((d, t)))
    assert m.should_run(CFG) is False            # belum ada biner → Python tetap jalan
    m._dl_thread.join(2)
    assert calls == [(str(tmp_path), 'abcdef123456')]
    assert m.state in ('downloading', 'unavailable')


def test_gagal_berulang_kembali_ke_python(tmp_path, monkeypatch):
    monkeypatch.setattr(fr._acs, 'platform_supported', lambda: True)
    m = _mgr(tmp_path, lambda: FakeProc(lines=[json.dumps({'type': 'error', 'msg': 'bind gagal'}) + '\n'], code=3))
    agg = fc.Aggregator(resolve=resolve)
    t = 1000.0
    for i in range(fr.MAX_FAILS):
        assert m.should_run(CFG, now=t) is True
        m.poll(CFG, agg, lambda *a: None, now=t)            # memulai
        time.sleep(0.05)                                      # beri waktu thread pembaca
        m.poll(CFG, agg, lambda *a: None, now=t + 1)         # membaca error → gagal
        t += 2
    assert m.state == 'fallback'
    assert m.should_run(CFG, now=t) is False
    assert m.should_run(CFG, now=t + fr.COOLDOWN_S + 1) is True      # setelah jeda dicoba lagi


def test_batch_digabung_dan_detak_jantung(tmp_path, monkeypatch):
    monkeypatch.setattr(fr._acs, 'platform_supported', lambda: True)
    lines = [json.dumps({'type': 'hello'}) + '\n',
             json.dumps({'type': 'batch', 'svc': [[1700000100, 'r', 1, '8.8.8.8', 4, 2]], 'cli': [], 'exp': {'r': [5, 2, 1]}}) + '\n']
    m = _mgr(tmp_path, lambda: FakeProc(lines=lines))
    agg = fc.Aggregator(resolve=resolve)
    seen = []
    t = 5000.0
    m.should_run(CFG, now=t)
    m.poll(CFG, agg, lambda *a: seen.append(a), now=t)
    time.sleep(0.05)
    m.poll(CFG, agg, lambda *a: seen.append(a), now=t + 1)
    assert m.state == 'running' and seen == [('r', 5, 2, 1)]
    assert list(agg.svc.values()) == [[4, 2]]
    m.poll(CFG, agg, lambda *a: None, now=t + fr.HEARTBEAT_GRACE_S + 5)     # tak ada batch lagi → macet
    assert m.state == 'error' and 'detak' in m.message
