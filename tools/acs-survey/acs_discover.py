"""Inventaris parameter TR-069 per model modem dari GenieACS (BACA-SAJA, lewat NBI).

Dipakai untuk menyusun/memeriksa profil Native ACS (acs/profiles/*.json). Jalankan DI HOST GenieACS
(NBI di 127.0.0.1:7557):  python3 acs_discover.py [ProductClass ...]
Per model: ambil satu perangkat terbaru, telusuri pohon parameter, dan cari path untuk domain Native ACS
(optik, suhu, WiFi, WAN, host LAN, uptime). Keamanan: field kata sandi/kunci TIDAK dibaca; nilai teks
(SSID, username PPPoE) dan alamat IP disamarkan jadi jenis + panjang. Hanya GET.
"""
import json, re, sys, urllib.request, urllib.parse, collections
NBI = 'http://127.0.0.1:7557'
IPRX = re.compile('^[0-9]+[.][0-9]+[.][0-9]+[.][0-9]+$')
SECRET = re.compile(r'(password|passphrase|presharedkey|keypassphrase|wepkey|secret|psk|token|community)', re.I)

def get(path):
    with urllib.request.urlopen(NBI + path, timeout=120) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))

def flatten(node, prefix=''):
    if isinstance(node, dict):
        if '_value' in node or ('_type' in node and not any(not k.startswith('_') for k in node)):
            yield prefix, node
        for k, v in node.items():
            if k.startswith('_'): continue
            yield from flatten(v, prefix + ('.' if prefix else '') + k)

RULES = [
 ('device.uptime',      r'(^|\.)DeviceInfo\.UpTime$'),
 ('optical.rx_power',   r'(rxpower|opticalsignallevel|receiveopticalpower|rxopticalpower|rxoptical|receivedopticalpower|opticalrxpower)$'),
 ('optical.tx_power',   r'(txpower|transmitopticallevel|transmitopticalpower|txopticalpower|opticaltxpower)$'),
 ('optical.temperature', r'(optical|pon|transceiver|gpon|epon|xpon|ani|wanpon|wanepon)[^ ]*\.(transceivertemperature|temperature|temp)$'),
 ('wifi.ssid',          r'(wlanconfiguration\.\d+\.ssid$|wifi\.ssid\.\d+\.ssid$)'),
 ('wifi.enabled',       r'(wlanconfiguration\.\d+\.enable$|wifi\.ssid\.\d+\.enable$|wifi\.radio\.\d+\.enable$)'),
 ('wifi.clients',       r'(wlanconfiguration\.\d+\.totalassociations$|accesspoint\.\d+\.associateddevicenumberofentries$)'),
 ('wifi.band',          r'(wlanconfiguration\.\d+\.(x_[a-z0-9_\-]*band|operatingfrequencyband|standard|channel)$|wifi\.radio\.\d+\.(operatingfrequencyband|channel)$)'),
 ('wan.pppoe_username', r'(wanpppconnection\.\d+\.username$|ppp\.interface\.\d+\.username$)'),
 ('wan.ip',             r'(wanpppconnection\.\d+\.externalipaddress$|wanipconnection\.\d+\.externalipaddress$|ip\.interface\.\d+\.ipv4address\.\d+\.ipaddress$)'),
 ('wan.status',         r'(wanpppconnection\.\d+\.connectionstatus$|wanipconnection\.\d+\.connectionstatus$|ppp\.interface\.\d+\.connectionstatus$)'),
 ('lan.hosts',          r'(hosts\.hostnumberofentries$)'),
]
RX = [(d, re.compile(p, re.I)) for d, p in RULES]

def show(domain, path, leaf):
    t = leaf.get('_type', '?'); v = leaf.get('_value')
    if SECRET.search(path): return f'{t} <rahasia, tidak dibaca>'
    if domain in ('wifi.ssid', 'wan.pppoe_username'): return f'{t} <teks, {len(str(v))} karakter>'
    if domain == 'wan.ip':
        sv = str(v)
        kind = 'IP' if IPRX.match(sv) else ('kosong' if not sv else 'lain')
        return t + ' <' + kind + '>'
    return f'{t} = {v!r}'

def inspect(dev_id, label):
    doc = get('/devices?query=' + urllib.parse.quote(json.dumps({'_id': dev_id})))[0]
    root = 'tr181' if 'Device' in doc and 'InternetGatewayDevice' not in doc else 'tr098'
    sw = ''
    hits = collections.OrderedDict()
    total = 0
    for path, leaf in flatten(doc):
        total += 1
        low = path.lower()
        if path.endswith('DeviceInfo.SoftwareVersion'): sw = str(leaf.get('_value'))
        for dom, rx in RX:
            if rx.search(low):
                if dom.startswith('optical') and ('wlan' in low or 'wifi' in low or 'lan' in low.split('.')[0:0]): continue
                hits.setdefault(dom, []).append((path, show(dom, path, leaf)))
    print(f'\n##### {label} | model data: {root} | firmware: {sw or "?"} | {total} parameter')
    for dom, items in hits.items():
        # ringkas instance: tampilkan semua untuk optical/uptime/lan.hosts, maks 8 untuk lainnya
        lim = 12 if dom.startswith(('optical', 'device', 'lan')) else 8
        print(f'  [{dom}] {len(items)} path')
        for p, v in items[:lim]: print(f'     {p}  ->  {v}')
        if len(items) > lim: print(f'     ... +{len(items) - lim} lagi')
    missing = [d for d, _ in RULES if d not in hits]
    if missing: print('  (tidak ditemukan:', ', '.join(missing) + ')')

if __name__ == '__main__':
    devs = get('/devices?projection=_id,_deviceId,_lastInform&limit=5000')
    groups = collections.OrderedDict()
    for d in sorted(devs, key=lambda x: x.get('_lastInform', ''), reverse=True):
        k = (d['_deviceId'].get('_Manufacturer'), d['_deviceId'].get('_ProductClass'))
        groups.setdefault(k, []).append(d)
    wanted = sys.argv[1:] or None
    for (m, p), lst in groups.items():
        if wanted and p not in wanted: continue
        inspect(lst[0]['_id'], f'{m} | {p} ({len(lst)} perangkat)')
