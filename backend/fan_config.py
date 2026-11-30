"""Pengaturan kipas OLT ZTE C300 (CLI `fan ...`).

Format diverifikasi dari OLT C300 V2.1.0 dan C320 V2.1.0 nyata (C320: `fan ... ?` di OLT):
    show fan                    -> TemperatureThreshold / FanSpeedLevelPercent / FanControlType
    fan speed-percent-set 10 20 30 40 rackno 1 shelfno 1
    fan control temp_level 25 33 39 45 rackno 1 shelfno 1
"""
import re

MIN_PCT, MAX_PCT = 5, 100
MIN_TEMP, MAX_TEMP = 10, 70
MIN_TOP_PCT = 30          # level tertinggi tidak boleh terlalu pelan (pendinginan)

# C320 V2.1.0: batas per level dari bantuan CLI OLT (`fan speed-percent-set 20 ?` dst.) —
# nilai harus naik tegas, jadi level n minimal level n-1 + 1.
C320_PCT_RANGES = [(10, 97), (11, 98), (12, 99), (13, 100)]
C320_TEMP_RANGES = [(10, 55), (15, 60), (20, 65), (25, 70)]


def is_c320(model):
    return 'C320' in (model or '').upper()


def supports(vendor, model):
    m = (model or '').upper()
    return (vendor or 'zte').upper() == 'ZTE' and ('C300' in m or 'C320' in m)


def limits_for(model):
    if is_c320(model):
        return {'min_pct': 10, 'max_pct': 100, 'min_top_pct': MIN_TOP_PCT,
                'min_temp': 10, 'max_temp': 70,
                'pct_ranges': C320_PCT_RANGES, 'temp_ranges': C320_TEMP_RANGES}
    return {'min_pct': MIN_PCT, 'max_pct': MAX_PCT, 'min_top_pct': MIN_TOP_PCT,
            'min_temp': MIN_TEMP, 'max_temp': MAX_TEMP}


def parse_show_fan(text):
    """Return dict: control_type, temps[4], percents[4], env_temp, fan_temp, board_status, units[]."""
    out = {'control_type': '', 'temps': [], 'percents': [], 'env_temp': None,
           'fan_temp': None, 'board_status': '', 'units': []}
    m = re.search(r'^\s*FanControlType\s*:\s*(\S+)', text, re.M)
    if m:
        out['control_type'] = m.group(1)
    m = re.search(r'^\s*TemperatureThreshold\s*:\s*((?:\d+\s+){3}\d+)', text, re.M)
    if m:
        out['temps'] = [int(x) for x in m.group(1).split()]
    m = re.search(r'^\s*FanSpeedLevelPercent\s*:\s*((?:\d+%\s+){3}\d+%)', text, re.M)
    if m:
        out['percents'] = [int(x.rstrip('%')) for x in m.group(1).split()]
    m = re.search(r'^\s*Environment Temperature\s*:\s*(-?\d+)', text, re.M)
    if m:
        out['env_temp'] = int(m.group(1))
    m = re.search(r'^\s*Fan Temperature\s*:\s*(-?\d+)', text, re.M)
    if m:
        out['fan_temp'] = int(m.group(1))
    m = re.search(r'^\s*Upper Fanboard Status\s*:\s*(\S+)', text, re.M)
    if m:
        out['board_status'] = m.group(1)
    for m in re.finditer(r'^\s*(\d+)\s+(\d+)\s+(\d+)\s*$', text, re.M):
        out['units'].append({'unit': int(m.group(1)), 'level': int(m.group(2)), 'rpm': int(m.group(3))})
    return out


def validate_fan_payload(percents, temps, model=None):
    """Return (ok, message, percents, temps). Ketat: 4 nilai naik, batas aman."""
    try:
        p = [int(x) for x in percents]
        t = [int(x) for x in temps]
    except (TypeError, ValueError):
        return False, 'Nilai harus berupa angka', None, None
    if len(p) != 4 or len(t) != 4:
        return False, 'Harus ada 4 nilai persen dan 4 nilai suhu', None, None
    if any(not (MIN_PCT <= x <= MAX_PCT) for x in p):
        return False, f'Persen kipas harus {MIN_PCT}-{MAX_PCT}', None, None
    if any(p[i] > p[i + 1] for i in range(3)):
        return False, 'Persen kipas harus naik dari level 1 ke 4', None, None
    if p[3] < MIN_TOP_PCT:
        return False, f'Level tertinggi minimal {MIN_TOP_PCT}% demi pendinginan', None, None
    if any(not (MIN_TEMP <= x <= MAX_TEMP) for x in t):
        return False, f'Suhu ambang harus {MIN_TEMP}-{MAX_TEMP} °C', None, None
    if any(t[i] >= t[i + 1] for i in range(3)):
        return False, 'Suhu ambang harus naik (level 1 < 2 < 3 < 4)', None, None
    if is_c320(model):
        # C320 menolak persen yang tidak naik tegas dan suhu di luar rentang per level.
        if any(p[i] >= p[i + 1] for i in range(3)):
            return False, 'Persen kipas harus naik tegas dari level 1 ke 4 (C320)', None, None
        for i, (lo, hi) in enumerate(C320_PCT_RANGES):
            if not (lo <= p[i] <= hi):
                return False, f'Persen level {i + 1} harus {lo}-{hi} (C320)', None, None
        for i, (lo, hi) in enumerate(C320_TEMP_RANGES):
            if not (lo <= t[i] <= hi):
                return False, f'Suhu level {i + 1} harus {lo}-{hi} °C (C320)', None, None
    return True, '', p, t


def fan_commands(percents, temps, rack=1, shelf=1):
    return [
        'fan speed-percent-set ' + ' '.join(str(x) for x in percents) + f' rackno {rack} shelfno {shelf}',
        'fan control temp_level ' + ' '.join(str(x) for x in temps) + f' rackno {rack} shelfno {shelf}',
    ]
