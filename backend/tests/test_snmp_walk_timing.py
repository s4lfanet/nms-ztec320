"""Pencatat waktu walk SNMP ([timing] snmp_walks) — hanya pengukuran."""
import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from snmp_core import SNMPCollector


def _fake_slim(rows):
    """Slim palsu: get_bulk mengembalikan semua baris sekali, lalu habis."""
    calls = {'n': 0}

    class _Slim:
        def __init__(self, *_a, **_k): pass
        async def get_bulk(self, *_a, **_k):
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
