"""Pohon parameter TR-069 per model dari GenieACS (BACA-SAJA, hanya GET ke NBI).

Jalankan DI HOST GenieACS:  python3 acs_tree.py [ProductClass ...]
Per model, dari SEMUA perangkat yang ada: path "bertemplat" (indeks angka diganti `*`) beserta berapa
perangkat yang memilikinya — dasar untuk menyusun daftar `refresh` profil Native ACS. NILAI TIDAK DIBACA
(hanya nama path), jadi tidak ada kata sandi/SSID/username yang keluar. Hasil jangan di-commit mentah.
"""
import collections, json, re, sys, urllib.parse, urllib.request

NBI = 'http://127.0.0.1:7557'


def get(path):
    with urllib.request.urlopen(NBI + path, timeout=300) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def leaves(node, prefix=''):
    if isinstance(node, dict):
        if '_value' in node:
            yield prefix
        for k, v in node.items():
            if not k.startswith('_'):
                yield from leaves(v, prefix + ('.' if prefix else '') + k)


def template(path):
    return re.sub(r'\.\d+(?=\.|$)', '.*', path)


def main(only):
    q = urllib.parse.quote('{}')
    proj = urllib.parse.quote('InternetGatewayDevice,_deviceId')
    # satu permintaan per model agar tidak mengambil seluruh pohon semua modem sekaligus
    ids = get('/devices?query=%s&projection=%s' % (q, urllib.parse.quote('_deviceId')))
    models = collections.defaultdict(list)
    for d in ids:
        did = d['_deviceId']
        models[(did.get('_Manufacturer'), did.get('_ProductClass'))].append(d['_id'])
    for (man, pc), devs in sorted(models.items(), key=lambda x: -len(x[1])):
        if only and pc not in only:
            continue
        cnt = collections.Counter()
        sample = devs[:6]            # 6 perangkat per model cukup untuk melihat variasi indeks
        for did in sample:
            r = get('/devices?query=%s&projection=%s' % (urllib.parse.quote(json.dumps({'_id': did})), proj))
            if r:
                cnt.update({template(p) for p in leaves(r[0].get('InternetGatewayDevice', {}), 'InternetGatewayDevice')})
        print('== %s / %s: %d perangkat, %d disampel, %d path unik' % (man, pc, len(devs), len(sample), len(cnt)))
        top = collections.Counter()
        for p in cnt:
            top['.'.join(p.split('.')[:3])] += 1
        for k, n in top.most_common(25):
            print('   %5d  %s' % (n, k))


if __name__ == '__main__':
    main(set(sys.argv[1:]))
