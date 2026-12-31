"""OLT yang diam pada paket GETBULK besar: ukuran dikecilkan lalu diingat."""
import asyncio

import pytest

import snmp_core

OID = '1.3.6.1.4.1.3902.1012.3.50.12.1.1.10'


@pytest.fixture
def olt(monkeypatch):
    asked = []

    class Slim:
        def __init__(self, *args):
            pass

        async def bulk(self, community, ip, port, non_repeaters, repetitions, *args, **kwargs):
            asked.append(repetitions)
            if repetitions > 5:
                return 'No SNMP response received before timeout', 0, 0, []
            return None, 0, 0, [(f'{OID}.1', 7), ('1.3.9', 0)]

        def close(self):
            pass

    import pysnmp.hlapi.v1arch.asyncio as hlapi
    monkeypatch.setattr(hlapi, 'Slim', Slim)
    monkeypatch.setattr(hlapi, 'ObjectType', lambda x: x)
    monkeypatch.setattr(hlapi, 'ObjectIdentity', lambda x: x)
    snmp_core._REPETITION_LIMIT.clear()
    return asked


def test_shrinks_until_answered_then_remembers(olt):
    collector = snmp_core.SNMPCollector('192.0.2.1', 'uji', max_repetitions=50)
    rows = asyncio.run(collector._bulk_walk(OID))
    assert [r[0] for r in rows] == [f'{OID}.1']
    assert olt == [50, 16, 5]
    olt.clear()
    asyncio.run(collector._bulk_walk(OID))
    assert olt == [5]
