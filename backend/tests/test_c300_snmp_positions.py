"""C300: ONU dari SNMP wajib membawa posisi nyata (bukan semua slot1/port1/id0)."""
from snmp_collector import c300_onus_from_signal


def test_onus_from_signal_have_real_positions():
    sig = {'by_sn': {
        'HWTC070EB21F': {'slot': 4, 'port': 1, 'onu_id': 2, 'oper_state': 4, 'rx_power': -20.1},
        'ZTEGCE726122': {'frame': 1, 'slot': 2, 'port': 1, 'onu_id': 2, 'oper_state': 5},
        'NOPOS': {'oper_state': 4},
    }}
    onus = {o['serial_number']: o for o in c300_onus_from_signal(sig)}
    assert set(onus) == {'HWTC070EB21F', 'ZTEGCE726122'}          # tanpa posisi -> dilewati
    assert onus['HWTC070EB21F']['onu_index'] == 1 * 100000 + 4 * 10000 + 1 * 100 + 2
    assert onus['HWTC070EB21F']['status'] == 'online'
    assert onus['ZTEGCE726122']['status'] == 'dyinggasp'
    assert onus['HWTC070EB21F']['onu_index'] != onus['ZTEGCE726122']['onu_index']
