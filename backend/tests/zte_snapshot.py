"""Foto perilaku data ZTE di snmp_core: semua konstanta OID/pengindeksan + keluaran fungsi decode.

`capture()` dipakai tes (`test_olt_profiles.py`) untuk membuktikan bahwa memindahkan OID/aturan
ke profil YAML tidak mengubah hasil. Berkas `snapshots/zte_snmp_core.json` dibuat SEKALI dari kode
SEBELUM refactor (`python tests/zte_snapshot.py --write`) dan tidak boleh diregenerasi untuk
"membuat tes lulus" — perubahan perilaku harus disengaja dan dijelaskan.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(HERE, 'snapshots', 'zte_snmp_core.json')
NAME_RE = re.compile(r'^(OID_|C300_OID_|BOARD\d_BASE$|PON_INCREMENT$)')


def capture():
    sys.path.insert(0, os.path.dirname(HERE))
    import snmp_core as sc
    out = {'consts': {n: getattr(sc, n) for n in sorted(dir(sc)) if NAME_RE.match(n)}}

    f = {}
    rng = list(range(-1, 12)) + [99, None]
    f['decode_c300_run_status'] = [[v, sc.decode_c300_run_status(v)] for v in rng]
    f['decode_oper_state'] = [[v, sc.decode_oper_state(v)] for v in rng]
    f['decode_dereg_reason'] = [[v, sc.decode_dereg_reason(v)] for v in list(range(-1, 17)) + [99]]
    raws = [None, 0, 1, 100, 15000, 32767, 32768, 40000, 65000, 65534, 65535, 70000]
    f['decode_c300_onu_rx_power'] = [[v, sc.decode_c300_onu_rx_power(v)] for v in raws]
    olt = [None, 0, 1, -1, -20000, -30123, 2147483647, 2147483648, 4294947296, 4294967295]
    f['decode_c300_olt_rx'] = [[v, sc.decode_c300_olt_rx(v)] for v in olt]
    idx = [0, 1, 255, 0x10000000, 0x11000000, 0x11020001, 0x11010201, 0x11010403, 0x11010801,
           0x11010001, 0x11010100, 0x11020100, 0x11120013, 0x1101FFFF, 0x12345678]
    f['parse_c300_ifindex'] = [[v, list(sc.parse_c300_ifindex(v))] for v in idx]
    f['parse_c300_ponindex'] = [[v, list(sc.parse_c300_ponindex(v))] for v in idx + [0x10020100, 0x10080100]]
    f['encode_pon_index'] = [[s, p, lay, sc.encode_pon_index(s, p, lay)]
                             for s in (1, 2, 3, 8) for p in (1, 2, 8, 16) for lay in ('legacy', 'slot_port')]
    f['c300_pon_candidates'] = [[a, b, c, [int(x) for x in sc.c300_pon_candidates(a, b, c)]]
                                for a, b, c in ((0x11010201, 2, 1), (0x11010801, 8, 1), (0x11020001, 2, 1))]
    cls = []
    for st in (1, 2, 3, 4, 5, 6, 7):
        for dr in (0, 2, 9, 12, 99):
            for olt_rx, onu_rx in ((None, None), (-20.0, None), (None, -19.0), (-21.5, -19.5)):
                cls.append([st, dr, olt_rx, onu_rx, str(sc.classify_onu_status(st, dr, olt_rx, onu_rx))])
    f['classify_onu_status'] = cls
    out['funcs'] = f
    return out


if __name__ == '__main__':
    if '--write' in sys.argv:
        os.makedirs(os.path.dirname(SNAP), exist_ok=True)
        with open(SNAP, 'w', encoding='utf-8', newline='\n') as fh:
            json.dump(capture(), fh, indent=1, sort_keys=True, ensure_ascii=False)
            fh.write('\n')
        print('written', SNAP)
    else:
        print(json.dumps(capture(), indent=1, sort_keys=True)[:600])
