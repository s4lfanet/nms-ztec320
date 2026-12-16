"""Cek satuan nilai optik Native ACS terhadap hitungan operator (BACA-SAJA, lewat NBI).

Jalankan DI HOST GenieACS:  python3 acs_units.py   (hasil: /tmp/acs_units_out.json, tanpa data pelanggan)
Untuk tiap perangkat dan keluarga path optik, membandingkan nilai mentah yang dikonversi sebagai dBm dan sebagai
0,1 µW (UwX10) dengan `VirtualParameters.RXPower/TXPower` (dBm hasil provision operator), dan merangkum rentang
suhu mentah. Satuan yang benar = yang cocok (selisih <= 0,06 dB) di hampir semua perangkat satu model.
"""
import json, re, math, urllib.request, urllib.parse, collections
NBI = 'http://127.0.0.1:7557'
def get(p):
    with urllib.request.urlopen(NBI + p, timeout=120) as r: return json.loads(r.read().decode('utf-8', 'replace'))
def flatten(n, pre=''):
    if isinstance(n, dict):
        if '_value' in n: yield pre, n
        for k, v in n.items():
            if not k.startswith('_'): yield from flatten(v, pre + ('.' if pre else '') + k)
def fam(p):
    for k in ('X_GponInterafceConfig','X_FH_GponInterfaceConfig','X_FH_EponInterfaceConfig','X_ZTE-COM_WANPONInterfaceConfig.OpticalTransceiver','X_ZTE-COM_WANPONInterfaceConfig','X_CMCC_EponInterfaceConfig','X_CT-COM_EponInterfaceConfig','X_CU_WANEPONInterfaceConfig.OpticalTransceiver','DeviceInfo.XponInterface'):
        if k in p: return k
def num(v):
    m = re.match(r'^\s*(-?\d+(?:\.\d+)?)', str(v)); return float(m.group(1)) if m else None
devs = get('/devices?projection=_id,_deviceId&limit=5000')
agg = collections.defaultdict(lambda: collections.Counter())
temp = collections.defaultdict(list)
types = collections.defaultdict(collections.Counter)
for d0 in devs:
    try:
        d = get('/devices?query=' + urllib.parse.quote(json.dumps({'_id': d0['_id']})) + '&projection=InternetGatewayDevice.WANDevice,InternetGatewayDevice.DeviceInfo.XponInterface,VirtualParameters.RXPower,VirtualParameters.TXPower')[0]
    except Exception:
        continue
    di = d0['_deviceId']; model = di.get('_ProductClass')
    vp = {}; opt = {}
    for p, leaf in flatten(d):
        if p == 'VirtualParameters.RXPower': vp['rx'] = num(leaf['_value'])
        elif p == 'VirtualParameters.TXPower': vp['tx'] = num(leaf['_value'])
        else:
            m = re.search(r'\.(RXPower|TXPower|TransceiverTemperature|Temperature)$', p)
            if m and fam(p) and 'LANDevice' not in p: opt.setdefault(fam(p), {})[m.group(1)] = (leaf.get('_type'), leaf['_value'])
    for f, vals in opt.items():
        key = (model, f); c = agg[key]; c['n'] += 1
        for kind, name in (('rx', 'RXPower'), ('tx', 'TXPower')):
            if name in vals and vp.get(kind) is not None:
                raw = num(vals[name][1]); types[(key, name)][vals[name][0]] += 1
                if raw is None: continue
                as_dbm = raw
                as_uwx10 = 10 * math.log10(raw * 0.0001) if raw > 0 else None
                c[kind + '_cmp'] += 1
                if abs(as_dbm - vp[kind]) <= 0.06: c[kind + '_dbm_ok'] += 1
                if as_uwx10 is not None and abs(as_uwx10 - vp[kind]) <= 0.06: c[kind + '_uwx10_ok'] += 1
        tn = vals.get('TransceiverTemperature') or vals.get('Temperature')
        if tn and num(tn[1]) is not None: temp[key].append(num(tn[1])); types[(key, 'Temp')][tn[0]] += 1
out = []
for key, c in agg.items():
    t = temp.get(key, [])
    out.append({'model': key[0], 'family': key[1], 'n': c['n'], 'rx_cmp': c['rx_cmp'], 'rx_dbm_ok': c['rx_dbm_ok'], 'rx_uwx10_ok': c['rx_uwx10_ok'],
                'tx_cmp': c['tx_cmp'], 'tx_dbm_ok': c['tx_dbm_ok'], 'tx_uwx10_ok': c['tx_uwx10_ok'],
                'temp_n': len(t), 'temp_min': min(t) if t else None, 'temp_max': max(t) if t else None,
                'types': {n: dict(types[(key, n)]) for n in ('RXPower', 'TXPower', 'Temp')}})
json.dump(out, open('/tmp/acs_units_out.json', 'w')); print('selesai', len(devs), 'perangkat,', len(out), 'kelompok')
