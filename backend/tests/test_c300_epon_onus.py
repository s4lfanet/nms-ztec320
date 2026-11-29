"""C300 ETGOB: 'show epon onu state' wajib pakai interface; 'Power Off' berisi spasi."""
import telnet_client

OUT = """
OnuIndex               OnlineStatus  OamStatus   RegMac
--------------------------------------------------------------------
epon-onu_1/8/1:1       Online       complete     64f8.8ab3.42b7
epon-onu_1/8/1:5       Power Off    idle         0000.0000.0000
epon-onu_1/8/1:32      Offline      idle         0000.0000.0000
ONU Number: 3/62
ZXAN#
"""


def _collector():
    c = telnet_client.TelnetCollector.__new__(telnet_client.TelnetCollector)
    calls = []

    def fake(tn, cmd, timeout=10):
        calls.append(cmd)
        if cmd == 'show epon onu state epon-olt_1/8/1':
            return OUT
        if cmd == 'show epon onu state':
            return '%Error 20203: Incomplete command.'
        return '%Code 70529: No related information to show.'
    c._send_command = fake
    return c, calls


def test_epon_per_port_and_power_off():
    c, calls = _collector()
    onus = c._collect_epon_onus(None, [{'frame': 1, 'slot': 8, 'ports': 2}])
    assert 'show epon onu state epon-olt_1/8/1' in calls
    assert 'show epon onu state' not in calls          # per-port berhasil, tak perlu global
    by = {o['onu_id']: o for o in onus}
    assert by[1]['status'] == 'online' and by[1]['serial_number'] == '64F88AB342B7'
    assert by[5]['status'] == 'offline' and by[5]['serial_number'] == ''   # bukan "OFF"/"IDLE"
    assert by[32]['status'] == 'offline'
    assert all(o['card_type'] == 'epon' for o in onus)


def test_epon_olt_rx_fallback_and_distance():
    c = telnet_client.TelnetCollector.__new__(telnet_client.TelnetCollector)

    def fake(tn, cmd, timeout=10):
        if cmd == 'show epon onu state epon-olt_1/8/1':
            return 'epon-onu_1/8/1:1       Online       complete     64f8.8ab3.42b7\\n'.replace('\\n', '\n')
        if cmd.startswith('show pon power attenuation'):
            return (' up      Rx :no signal         Tx:2.129(dbm)        N/A\n\n'
                    ' down    Tx :6.521(dbm)        Rx:-17.670(dbm)      24.191(dB)\nZXAN#')
        if cmd.startswith('show pon power olt-rx'):
            return 'Onu                 Rx power\n-----\nepon-onu_1/8/1:1    -20.315(dbm)\nZXAN#'
        if cmd.startswith('show onu mpcpinfo'):
            return 'RoundTripTime:           750 tq (1.226 km)\nZXAN#'
        return ''
    c._send_command = fake
    o = c._collect_epon_onus(None, [{'frame': 1, 'slot': 8, 'ports': 1}])[0]
    assert o['tx_power'] == 2.129 and o['onu_rx_power'] == -17.67
    assert o['rx_power'] == -20.315
    assert o['distance'] == 1226
