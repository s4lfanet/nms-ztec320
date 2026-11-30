"""Pencatat waktu walk SNMP ([timing] snmp_walks) — hanya pengukuran."""
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from snmp_core import SNMPCollector


def _fake_slim(rows):
    """Slim palsu: bulk mengembalikan semua baris sekali, lalu habis."""
    calls = {'n': 0}

    class _Slim:
        def __init__(self, *_a, **_k): pass
        async def bulk(self, *_a, **_k):
            calls['n'] += 1
            if calls['n'] > 1:
                return None, 0, 0, []
            return None, 0, 0, rows
        def close(self): pass
    return _Slim


def test_summary_logs_slowest_and_clears(caplog):
    c = SNMPCollector('10.0.0.1', 'x')
    c._walk_log = [
        ('1.3.6.1.4.1.3902.1082.500.10.2.3.1', 600, 12, 31.2),
        ('1.3.6.1.4.1.3902.1082.500.10.2.3.2', 600, 12, 2.5),
    ]
    with caplog.at_level(logging.INFO, logger='snmp_core'):
        c._log_walk_summary('c300')
    msgs = [r.getMessage() for r in caplog.records if '[timing] snmp_walks' in r.getMessage()]
    assert len(msgs) == 1
    assert 'c300' in msgs[0] and 'ip=10.0.0.1' in msgs[0] and 'walks=2' in msgs[0] and '31.2s' in msgs[0]
    assert msgs[0].index('31.2s') < msgs[0].index('2.5s')   # terlambat dulu
    assert c._walk_log == []


def test_summary_silent_when_empty(caplog):
    c = SNMPCollector('10.0.0.1', 'x')
    with caplog.at_level(logging.INFO, logger='snmp_core'):
        c._log_walk_summary('light')
    assert not [r for r in caplog.records if '[timing]' in r.getMessage()]


def test_bulk_walk_records_entry(monkeypatch):
    import pysnmp.hlapi.v1arch.asyncio as mod
    base = '1.3.6.1.4.1.3902.1082'

    class _OID(str): pass
    vb = [(_OID(base + '.1.1'), 'a'), (_OID(base + '.1.2'), 'b')]
    monkeypatch.setattr(mod, 'Slim', _fake_slim(vb))
    c = SNMPCollector('10.0.0.1', 'x')
    out = asyncio.run(c._bulk_walk(base))
    assert len(out) == 2
    assert len(c._walk_log) == 1
    oid, nrows, pkts, secs = c._walk_log[0]
    assert oid == base and nrows == 2 and pkts >= 1 and secs >= 0


def test_bulk_walk_uses_real_slim_bulk_signature():
    """Slim asli pysnmp harus punya .bulk (bukan get_bulk) agar GETBULK benar-benar jalan."""
    from pysnmp.hlapi.v1arch.asyncio import Slim
    assert hasattr(Slim, 'bulk') and not hasattr(Slim, 'get_bulk')


def test_bulk_failure_logs_warning_and_falls_back(monkeypatch, caplog):
    import pysnmp.hlapi.v1arch.asyncio as mod
    base = '1.3.6.1.4.1.3902.1082'

    class _OID(str): pass
    calls = {'next': 0}

    class _Slim:
        def __init__(self, *_a, **_k): pass
        async def bulk(self, *_a, **_k): raise RuntimeError('boom')
        async def next(self, *_a, **_k):
            calls['next'] += 1
            if calls['next'] == 1:
                return None, 0, 0, [(_OID(base + '.1.1'), 'a')]
            return None, 0, 0, []
        def close(self): pass
    monkeypatch.setattr(mod, 'Slim', _Slim)
    c = SNMPCollector('10.0.0.1', 'x')
    with caplog.at_level(logging.WARNING, logger='snmp_core'):
        out = asyncio.run(c._bulk_walk(base))
    assert len(out) == 1
    assert any('GETBULK gagal' in r.getMessage() for r in caplog.records)


def test_bulk_walk_uses_v2c_and_drops_end_of_mib_repeats(monkeypatch):
    import pysnmp.hlapi.v1arch.asyncio as mod
    base = '1.3.6.1.4.1.3902.1082'

    class _OID(str): pass
    versions = []
    rows = [(_OID(base + '.1.1'), 'a'), (_OID(base + '.1.2'), 'b'),
            (_OID(base + '.1.2'), 'b'), (_OID(base + '.1.2'), 'b')]  # agen mengulang baris terakhir

    class _Slim:
        def __init__(self, version=2): versions.append(version)
        async def bulk(self, *_a, **_k): return None, 0, 0, rows
        def close(self): pass
    monkeypatch.setattr(mod, 'Slim', _Slim)
    c = SNMPCollector('10.0.0.1', 'x')
    out = asyncio.run(c._bulk_walk(base))
    assert versions == [2]                # GETBULK butuh SNMPv2c (Slim(1) = v1)
    assert [r[0] for r in out] == [base + '.1.1', base + '.1.2']


def test_light_concurrency_env(monkeypatch):
    from snmp_core import _light_concurrency
    monkeypatch.delenv('SNMP_LIGHT_CONCURRENCY', raising=False)
    assert _light_concurrency() == 4
    monkeypatch.setenv('SNMP_LIGHT_CONCURRENCY', '8')
    assert _light_concurrency() == 8
    monkeypatch.setenv('SNMP_LIGHT_CONCURRENCY', '99')
    assert _light_concurrency() == 8
    monkeypatch.setenv('SNMP_LIGHT_CONCURRENCY', '0')
    assert _light_concurrency() == 1
    monkeypatch.setenv('SNMP_LIGHT_CONCURRENCY', 'x')
    assert _light_concurrency() == 4

def test_max_repetitions_env(monkeypatch):
    monkeypatch.delenv('SNMP_MAX_REPETITIONS', raising=False)
    assert SNMPCollector('10.0.0.1', 'x').max_repetitions == 50
    monkeypatch.setenv('SNMP_MAX_REPETITIONS', '100')
    assert SNMPCollector('10.0.0.1', 'x').max_repetitions == 100
    monkeypatch.setenv('SNMP_MAX_REPETITIONS', '9999')
    assert SNMPCollector('10.0.0.1', 'x').max_repetitions == 200
    monkeypatch.setenv('SNMP_MAX_REPETITIONS', 'abc')
    assert SNMPCollector('10.0.0.1', 'x').max_repetitions == 50
    assert SNMPCollector('10.0.0.1', 'x', max_repetitions=25).max_repetitions == 25
