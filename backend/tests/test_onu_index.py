"""Indeks ONU tidak boleh bentrok untuk onu_id >= 100 (port 128 ONU)."""
from onu_index import compute_onu_index


def test_legacy_value_kept_below_100():
    assert compute_onu_index(1, 2, 15, 99) == 100000 + 20000 + 1500 + 99
    assert compute_onu_index(1, 4, 1, 25) == 140125


def test_old_collision_pair_is_fixed():
    # lama: 1/2/15:112 dan 1/2/16:12 sama-sama 121612
    assert 100000 + 2 * 10000 + 15 * 100 + 112 == 100000 + 2 * 10000 + 16 * 100 + 12
    assert compute_onu_index(1, 2, 15, 112) != compute_onu_index(1, 2, 16, 12)


def test_all_positions_unique_and_int32():
    seen = {}
    for slot in (2, 4, 8):
        for port in range(1, 17):
            for onu in range(1, 129):
                v = compute_onu_index(1, slot, port, onu)
                assert v not in seen, (v, seen[v], (slot, port, onu))
                assert v < 2**31
                seen[v] = (slot, port, onu)
