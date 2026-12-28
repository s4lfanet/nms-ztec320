import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from telnet_client import _dedupe_vlan_rows


def test_duplicate_vlan_rows_are_dropped_keeping_first():
    rows = [{'vlan': '30', 'label': 'Internet'}, {'vlan': 1010, 'label': 'ACS'}, {'vlan': '30', 'label': 'Lagi'}]
    assert [r['label'] for r in _dedupe_vlan_rows(rows)] == ['Internet', 'ACS']


def test_plain_values_and_mixed_types():
    assert _dedupe_vlan_rows([30, '30', 151]) == [30, 151]
