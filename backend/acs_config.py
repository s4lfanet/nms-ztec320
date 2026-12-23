"""Konfigurasi perangkat Native ACS dari halaman perangkat (tanpa ONU tertaut).

Prinsip keamanan: hanya parameter yang DILAPORKAN modem (ada di `acs_parameters`) dan cocok dengan
daftar bagian di bawah yang boleh diubah — jadi tidak ada jalur sembarang (ManagementServer.URL,
kredensial Connection Request, dst. sengaja tidak ada di daftar). Nilai rahasia (password/PSK) tidak
pernah dikembalikan; hanya bisa ditulis.
"""
import re

from models import AcsParameter

# Tipe xsd yang diterima layanan ACS (huruf kecil -> kanonik).
_XSD = {'string': 'string', 'int': 'int', 'unsignedint': 'unsignedInt', 'long': 'long',
        'unsignedlong': 'unsignedLong', 'boolean': 'boolean'}
_SECRET_LEAF = ('password', 'passphrase', 'presharedkey', 'pwd', 'token', 'community')  # selaras dengan is_secret_path di repo native-acs-rust

_IGD = r'InternetGatewayDevice\.'
# (kunci bagian, regex basis instans, [(suffix, jenis, bisa-diubah)])
SECTIONS_TR098 = [
    ('wifi', _IGD + r'LANDevice\.\d+\.WLANConfiguration\.\d+\.', [
        ('Enable', 'bool', True), ('SSID', 'text', True),
        ('KeyPassphrase', 'text', True), ('PreSharedKey.1.KeyPassphrase', 'text', True),
        ('PreSharedKey.1.PreSharedKey', 'text', True),
        ('Channel', 'number', True), ('SSIDAdvertisementEnabled', 'bool', True),
        ('Standard', 'text', False), ('BeaconType', 'text', False), ('BSSID', 'text', False),
        ('TotalAssociations', 'number', False)]),
    ('wan', _IGD + r'WANDevice\.\d+\.WANConnectionDevice\.\d+\.WAN(?:PPP|IP)Connection\.\d+\.', [
        ('Enable', 'bool', True), ('Name', 'text', True), ('ConnectionType', 'text', False),
        ('Username', 'text', True), ('Password', 'text', True),
        ('VLANID', 'number', True), ('VLANEnable', 'bool', True),
        ('MaxMTUSize', 'number', True), ('DNSServers', 'text', True),
        ('ConnectionStatus', 'text', False), ('ExternalIPAddress', 'text', False),
        ('MACAddress', 'text', False)]),
    ('wanlink', _IGD + r'WANDevice\.\d+\.WANConnectionDevice\.\d+\.', [
        ('X_FH_WANGponLinkConfig.VLANID', 'number', True), ('X_FH_WANGponLinkConfig.VLANIDMark', 'number', True),
        ('X_FH_WANEponLinkConfig.VLANID', 'number', True), ('X_FH_WANEponLinkConfig.VLANIDMark', 'number', True)]),
    ('lan', _IGD + r'LANDevice\.\d+\.LANHostConfigManagement\.', [
        ('DHCPServerEnable', 'bool', True), ('MinAddress', 'text', True), ('MaxAddress', 'text', True),
        ('SubnetMask', 'text', True), ('DNSServers', 'text', True), ('DomainName', 'text', True),
        ('IPInterface.1.IPInterfaceIPAddress', 'text', True),
        ('IPInterface.1.IPInterfaceSubnetMask', 'text', True)]),
    ('mgmt', _IGD + r'ManagementServer\.', [
        ('PeriodicInformEnable', 'bool', True), ('PeriodicInformInterval', 'number', True)]),
]
SECTIONS_TR181 = [
    ('wifi', r'Device\.WiFi\.SSID\.\d+\.', [('Enable', 'bool', True), ('SSID', 'text', True)]),
    ('wifi', r'Device\.WiFi\.AccessPoint\.\d+\.', [
        ('SSIDAdvertisementEnabled', 'bool', True), ('Security.KeyPassphrase', 'text', True)]),
    ('wan', r'Device\.PPP\.Interface\.\d+\.', [
        ('Enable', 'bool', True), ('Username', 'text', True), ('Password', 'text', True)]),
    ('lan', r'Device\.DHCPv4\.Server\.Pool\.\d+\.', [
        ('Enable', 'bool', True), ('MinAddress', 'text', True), ('MaxAddress', 'text', True)]),
    ('mgmt', r'Device\.ManagementServer\.', [
        ('PeriodicInformEnable', 'bool', True), ('PeriodicInformInterval', 'number', True)]),
]
# Akun admin web modem: bagian ekstensi vendor (X_...) yang namanya memuat Web/Admin.
_ADMIN_BASE = re.compile(r'^(InternetGatewayDevice\.(?:DeviceInfo|UserInterface)\.(?:X_[^.]+\.)+'
                         r'[^.]*(?:Web|Admin)[^.]*\.)([^.]+)$', re.I)


def natural(s):
    return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', s)]


def is_secret(path):
    leaf = path.rsplit('.', 1)[-1].lower()
    return any(k in leaf for k in _SECRET_LEAF) or leaf.startswith('wepkey') or leaf.endswith('secret')


def _kind(xsd, hint):
    x = _XSD.get((xsd or '').split(':')[-1].lower())
    if x == 'boolean':
        return 'bool'
    if x in ('int', 'unsignedInt', 'long', 'unsignedLong'):
        return 'number'
    return hint


def _field(path, p, hint, editable):
    secret = bool(p.secret) or is_secret(path)
    xsd = _XSD.get((p.xsd_type or '').split(':')[-1].lower(), 'string')
    return {'name': path, 'label': path.rsplit('.', 1)[-1], 'value': '' if secret else p.value,
            'kind': 'text' if secret else _kind(p.xsd_type, hint), 'secret': secret,
            'editable': bool(editable) and p.writable is not False, 'xsd': xsd}


def _admin_sections(ps):
    groups = {}
    for path, p in ps.items():
        m = _ADMIN_BASE.match(path)
        if m:
            groups.setdefault(m.group(1), []).append((m.group(2), path, p))
    out = []
    for base in sorted(groups, key=natural):
        fields = []
        for leaf, path, p in sorted(groups[base], key=lambda x: natural(x[0])):
            low = leaf.lower()
            if 'password' in low:
                hint, ed = 'text', True
            elif 'enable' in low:
                hint, ed = 'bool', True
            elif 'user' in low and 'name' in low or low in ('username', 'user'):
                hint, ed = 'text', True
            else:
                hint, ed = 'text', False
            fields.append(_field(path, p, hint, ed))
        out.append({'section': 'admin', 'base': base, 'fields': fields})
    return out


def _params(device_id):
    return {p.path: p for p in AcsParameter.query.filter_by(device_id=device_id)}


def _merge_wifi_password(base, fields):
    """Modem (mis. Huawei) melaporkan beberapa alias password WiFi. Tampilkan SATU kolom; saat disimpan,
    nilainya dikirim ke semua alias yang ada (`also`). Kunci mentah (PreSharedKey) disembunyikan bila ada passphrase."""
    names = {f['name']: f for f in fields}
    cands = [base + 'PreSharedKey.1.KeyPassphrase', base + 'KeyPassphrase']
    present = [n for n in cands if n in names]
    if not present:
        return fields
    main = names[present[0]]
    main['also'] = [n for n in present[1:] if names[n]['editable']]
    main['label'] = 'KeyPassphrase'
    hide = set(present[1:]) | {base + 'PreSharedKey.1.PreSharedKey'}
    return [f for f in fields if f['name'] not in hide]


def build(device_id, data_model, ps=None):
    """Bagian konfigurasi: [{section, base, fields:[{name,label,value,kind,secret,editable,xsd}]}]."""
    ps = _params(device_id) if ps is None else ps
    specs = SECTIONS_TR098 if data_model == 'tr098' else SECTIONS_TR181 if data_model == 'tr181' else []
    out = []
    for key, rx, leaves in specs:
        base_rx = re.compile('^(' + rx + ')')
        bases = {m.group(1) for m in (base_rx.match(p) for p in ps) if m}
        for base in sorted(bases, key=natural):
            fields = [_field(base + suf, ps[base + suf], kind, ed)
                      for suf, kind, ed in leaves if base + suf in ps]
            if key == 'wifi':
                fields = _merge_wifi_password(base, fields)
            if fields:
                out.append({'section': key, 'base': base, 'fields': fields})
    if data_model == 'tr098':
        out += _admin_sections(ps)
    return out


def hosts(device_id, data_model, ps=None):
    """Daftar host LAN (baca saja) dari tabel Hosts.Host."""
    ps = _params(device_id) if ps is None else ps
    rx = re.compile(r'^((?:InternetGatewayDevice\.LANDevice\.\d+\.Hosts|Device\.Hosts)\.Host\.\d+)\.(.+)$')
    rows = {}
    for path, p in ps.items():
        m = rx.match(path)
        if m:
            rows.setdefault(m.group(1), {})[m.group(2)] = p.value
    out = []
    for base in sorted(rows, key=natural):
        r = rows[base]
        out.append({'id': base, 'name': r.get('HostName') or r.get('X_HostName') or '',
                    'ip': r.get('IPAddress') or '', 'mac': r.get('MACAddress') or r.get('PhysAddress') or '',
                    'iface': r.get('InterfaceType') or r.get('Layer1Interface') or '',
                    'source': r.get('AddressSource') or '',
                    'active': (r.get('Active') or '').lower() in ('1', 'true')})
    return out


def editable_map(sections):
    return {f['name']: f for s in sections for f in s['fields'] if f['editable']}


_LEAF_RULES = {  # leaf -> (min, max) panjang teks, atau ('range', lo, hi) untuk angka
    'ssid': ('len', 1, 32), 'keypassphrase': ('len', 8, 64), 'presharedkey': ('len', 8, 64),
    'vlanid': ('range', 0, 4094), 'vlanidmark': ('range', 0, 4094), 'channel': ('range', 0, 196),
}


def validate_value(field, raw):
    """(nilai_string, None) atau (None, pesan). Tipe mengikuti parameter yang dilaporkan modem."""
    leaf = field['name'].rsplit('.', 1)[-1].lower()
    if field['kind'] == 'bool':
        s = str(raw).strip().lower()
        if s in ('true', '1', 'on', 'yes'):
            return 'true', None
        if s in ('false', '0', 'off', 'no'):
            return 'false', None
        return None, f'{field["label"]}: harus true/false'
    if field['kind'] == 'number':
        s = str(raw).strip()
        if not re.fullmatch(r'-?\d{1,10}', s):
            return None, f'{field["label"]}: harus angka'
        n = int(s)
        rule = _LEAF_RULES.get(leaf)
        if rule and rule[0] == 'range' and not rule[1] <= n <= rule[2]:
            return None, f'{field["label"]}: di luar rentang {rule[1]}–{rule[2]}'
        if leaf == 'periodicinforminterval' and not 30 <= n <= 604800:
            return None, f'{field["label"]}: 30–604800 detik'
        if field['xsd'] in ('unsignedInt', 'unsignedLong') and n < 0:
            return None, f'{field["label"]}: tidak boleh negatif'
        return str(n), None
    s = str(raw)
    if not isinstance(raw, str) or any(ord(c) < 32 or ord(c) == 127 for c in s):
        return None, f'{field["label"]}: teks tidak valid'
    if not s or len(s) > 128:
        return None, f'{field["label"]}: 1–128 karakter'
    rule = _LEAF_RULES.get(leaf)
    if rule and rule[0] == 'len' and not rule[1] <= len(s.encode()) <= rule[2]:
        return None, f'{field["label"]}: {rule[1]}–{rule[2]} karakter'
    return s, None


_TABLES = [  # objek yang boleh ditambah (daftar instans yang sudah ada di modem)
    re.compile(r'^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+\.WAN(?:PPP|IP)Connection\.$'),
    re.compile(r'^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.$'),
    re.compile(r'^Device\.PPP\.Interface\.$'),
]
_INSTANCE = [  # instans yang boleh dihapus
    re.compile(r'^InternetGatewayDevice\.WANDevice\.\d+\.WANConnectionDevice\.\d+\.WAN(?:PPP|IP)Connection\.\d+\.$'),
    re.compile(r'^Device\.PPP\.Interface\.\d+\.$'),
]


def addable(obj):
    return any(r.match(obj) for r in _TABLES)


def deletable(obj, ps):
    return any(r.match(obj) for r in _INSTANCE) and any(k.startswith(obj) for k in ps)
