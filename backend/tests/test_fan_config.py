"""Kipas C300: parser `show fan` (output OLT nyata) + validasi aman."""
import fan_config as fc

SHOW_FAN = """
Shelf                        : 1
epm                          : env-uplink device
FanControlType               : temperature-control
TemperatureThreshold         : 25  33  39  45 (deg c)
FanSpeedLevelPercent         : 10%  20%  30%  40%
CriticalTemperatureThreshold : 160(deg c)
HighTemperatureThreshold     : 60(deg c)
LowTemperatureThreshold      : -20(deg c)
Environment Temperature      : 34(deg c)
Upper Fanboard Status        : online
Fan Temperature              : 37(deg c)
All fan units actual status:
----------------------------------------------
FanUnitId     SpeedLevel     ActualSpeed(RPM)
----------------------------------------------
1             3              2200
5             3              2260
----------------------------------------------
ZXAN#
"""


def test_parse_real_output():
    c = fc.parse_show_fan(SHOW_FAN)
    assert c['control_type'] == 'temperature-control'
    assert c['temps'] == [25, 33, 39, 45]          # bukan Critical/High/LowTemperatureThreshold
    assert c['percents'] == [10, 20, 30, 40]
    assert c['env_temp'] == 34 and c['fan_temp'] == 37 and c['board_status'] == 'online'
    assert c['units'] == [{'unit': 1, 'level': 3, 'rpm': 2200}, {'unit': 5, 'level': 3, 'rpm': 2260}]


def test_commands_match_running_config_syntax():
    assert fc.fan_commands([10, 20, 30, 40], [25, 33, 39, 45]) == [
        'fan speed-percent-set 10 20 30 40 rackno 1 shelfno 1',
        'fan control temp_level 25 33 39 45 rackno 1 shelfno 1']


def test_validate_accepts_current_and_rejects_unsafe():
    assert fc.validate_fan_payload([10, 20, 30, 40], [25, 33, 39, 45])[0]
    assert fc.validate_fan_payload([20, 30, 50, 80], ['25', '33', '39', '45'])[0]   # angka string ok
    for p, t in [([10, 20, 30, 20], [25, 33, 39, 45]),      # tidak naik
                 ([5, 10, 15, 20], [25, 33, 39, 45]),       # level tertinggi terlalu pelan
                 ([10, 20, 30, 40], [25, 33, 33, 45]),      # suhu tidak naik ketat
                 ([10, 20, 30, 40], [5, 33, 39, 45]),       # suhu di luar batas
                 ([10, 20, 30], [25, 33, 39, 45]),          # jumlah salah
                 ([10, 20, 30, 101], [25, 33, 39, 45]),
                 (['a', 20, 30, 40], [25, 33, 39, 45])]:
        assert not fc.validate_fan_payload(p, t)[0], (p, t)


SHOW_FAN_C320 = """
Shelf                        : 1
FanControlType               : temperature-control
TemperatureThreshold         : 36  42  50  58 (deg c)
FanSpeedLevelPercent         : 20%  30%  50%  70%
CriticalTemperatureThreshold : 160(deg c)
Environment Temperature      : 36(deg c)
Upper Fanboard Status        : online
Fan Temperature              : N/A.(deg c)
All fan units actual status:
----------------------------------------------
FanUnitId     SpeedLevel     ActualSpeed(RPM)
----------------------------------------------
1             2              1878
2             2              1860
----------------------------------------------
"""


def test_parse_real_c320_output():
    c = fc.parse_show_fan(SHOW_FAN_C320)
    assert c['temps'] == [36, 42, 50, 58] and c['percents'] == [20, 30, 50, 70]
    assert c['fan_temp'] is None and c['env_temp'] == 36
    assert [u['rpm'] for u in c['units']] == [1878, 1860]


def test_supports_c300_and_c320_only():
    assert fc.supports('zte', 'C300') and fc.supports('ZTE', 'C320') and fc.supports(None, 'zxa10 c320')
    assert not fc.supports('hioso', 'HA7304C') and not fc.supports('zte', 'C220')


def test_c320_per_level_ranges_from_olt_help():
    ok = lambda p, t: fc.validate_fan_payload(p, t, 'C320')[0]
    assert ok([10, 20, 30, 40], [25, 33, 39, 45])
    assert ok([20, 30, 50, 70], [36, 42, 50, 58])
    assert not ok([5, 20, 30, 40], [25, 33, 39, 45])        # level 1 min 10
    assert not ok([20, 20, 30, 40], [25, 33, 39, 45])       # persen harus naik tegas
    assert not ok([10, 20, 30, 40], [56, 57, 58, 59])       # suhu level 1 maks 55
    assert not ok([10, 20, 30, 40], [25, 33, 39, 24])       # level 4 min 25 (juga tidak naik)
    # C300 tetap memakai batas lama
    assert fc.validate_fan_payload([10, 20, 30, 40], [56, 57, 58, 59], 'C300')[0]
