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
