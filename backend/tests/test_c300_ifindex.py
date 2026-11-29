"""C300: layout ifIndex 0x1101{slot}{port} (GTGH/GTGO/EPON) dan join OLT-RX lewat ifName."""
import asyncio

import snmp_core
from snmp_core import (C300_OID_ONU_SERIAL_FMT, C300_OID_RUN_STATUS, C300_OID_OLT_RX,
                       c300_pon_candidates, decode_c300_olt_rx, parse_c300_ifindex)


def test_parse_ifindex_observed_layout():
    # nilai nyata dari OLT C300 (GTGHK slot 2, GTGOG slot 4, ETGOB slot 8)
    assert parse_c300_ifindex(0x11010201) == (2, 1)
    assert parse_c300_ifindex(0x11010210) == (2, 16)
    assert parse_c300_ifindex(0x11010403) == (4, 3)
    assert parse_c300_ifindex(0x11010801) == (8, 1)
    assert parse_c300_ifindex(0x11011108) == (17, 8)


def test_parse_ifindex_older_layout_unchanged():
    assert parse_c300_ifindex(0x11020001) == (2, 1)
    assert parse_c300_ifindex(0x11030100) == (3, 1)   # port dikemas {port}{00}
    assert parse_c300_ifindex(1234) == (0, 0)


def test_pon_candidates_include_ifindex_and_slot_port_forms():
    c = c300_pon_candidates(0x11010403, 4, 3)
    assert c[0] == 0x11010403
    assert 0x10040300 in c and 0x10010403 in c


def _run(monkeypatch, ifindex, onu, pon_index, slot_name):
    tables = {
        C300_OID_ONU_SERIAL_FMT: [(f'{C300_OID_ONU_SERIAL_FMT}.{ifindex}.{onu}', 0, '1,ZTEGC0000001')],
        C300_OID_RUN_STATUS: [(f'{C300_OID_RUN_STATUS}.{ifindex}.{onu}', 4, '4')],
        C300_OID_OLT_RX: [(f'{C300_OID_OLT_RX}.{pon_index}.{onu}', 20000, '20000')],
        '1.3.6.1.2.1.31.1.1.1.1': [(f'1.3.6.1.2.1.31.1.1.1.1.{ifindex}', 0, slot_name)],
    }

    async def fake_walk(self, oid, max_repetitions=None, max_rows=None):
        return tables.get(oid, [])

    monkeypatch.setattr(snmp_core.SNMPCollector, '_bulk_walk', fake_walk)
    col = snmp_core.SNMPCollector('127.0.0.1', 'x', 161)
    return asyncio.run(col._collect_onus_c300_async())['by_sn']


def test_olt_rx_joined_for_gtgo_slot_layout_a(monkeypatch):
    sig = _run(monkeypatch, 0x11010403, 7, 0x10040300, 'gpon_1/4/3')
    assert sig['ZTEGC0000001']['rx_power'] == decode_c300_olt_rx(20000)


def test_olt_rx_joined_for_gtgh_slot_layout_b(monkeypatch):
    sig = _run(monkeypatch, 0x11010201, 1, 0x10010201, 'gpon_1/2/1')
    assert sig['ZTEGC0000001']['rx_power'] == decode_c300_olt_rx(20000)


def test_olt_rx_joined_when_ponindex_equals_ifindex(monkeypatch):
    sig = _run(monkeypatch, 0x11010403, 7, 0x11010403, 'gpon_1/4/3')
    assert sig['ZTEGC0000001']['rx_power'] == decode_c300_olt_rx(20000)
