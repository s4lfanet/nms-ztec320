"""Penerima SNMP trap: dekode paket BER nyata (v1/v2c), sumber diizinkan, batas laju, debounce sinkron, API."""
import json
import socket
import threading
import time

import pytest
from pyasn1.codec.ber import encoder
from pysnmp.proto import api, rfc1902

import trap_receiver as tr
from app import app, db
from models import OLT, SnmpTrapLog, SystemConfig
from tests.test_link_state import ctx  # noqa: F401
from tests.test_viewer_permissions import _client, _user

H = {'X-Requested-With': 'XMLHttpRequest'}
LINK_DOWN = '1.3.6.1.6.3.1.1.5.3'
IF_INDEX = '1.3.6.1.2.1.2.2.1.1.285278721'


def v2c_trap(trap_oid=LINK_DOWN, community='public', extra=None):
    mod = api.v2c
    pdu = mod.SNMPv2TrapPDU()
    mod.apiPDU.set_defaults(pdu)
    vbs = [('1.3.6.1.2.1.1.3.0', rfc1902.TimeTicks(12345)),
           (tr.SNMP_TRAP_OID, rfc1902.ObjectIdentifier(trap_oid))]
    vbs += extra if extra is not None else [(IF_INDEX, rfc1902.Integer32(285278721))]
    mod.apiPDU.set_varbinds(pdu, vbs)
    msg = mod.Message()
    mod.apiMessage.set_defaults(msg)
    mod.apiMessage.set_community(msg, community)
    mod.apiMessage.set_pdu(msg, pdu)
    return encoder.encode(msg)


def v1_trap(generic=3, specific=0, enterprise='1.3.6.1.4.1.3902.1082', community='public'):
    mod = api.v1
    pdu = mod.TrapPDU()
    mod.apiTrapPDU.set_defaults(pdu)
    mod.apiTrapPDU.set_enterprise(pdu, enterprise)
    mod.apiTrapPDU.set_generic_trap(pdu, generic)
    mod.apiTrapPDU.set_specific_trap(pdu, specific)
    mod.apiTrapPDU.set_varbinds(pdu, [(IF_INDEX, rfc1902.Integer32(7))])
    msg = mod.Message()
    mod.apiMessage.set_defaults(msg)
    mod.apiMessage.set_community(msg, community)
    mod.apiMessage.set_pdu(msg, pdu)
    return encoder.encode(msg)


# ── dekode ──────────────────────────────────────────────────────────────────

def test_dekode_v2c_linkdown_dengan_varbind():
    t = tr.parse_trap(v2c_trap())
    assert t['version'] == 'v2c' and t['community'] == 'public' and t['trap_oid'] == LINK_DOWN
    assert t['varbinds'] == [('1.3.6.1.2.1.1.3.0', '12345'), (IF_INDEX, '285278721')] or \
        (IF_INDEX, '285278721') in t['varbinds']
    assert tr.classify(t['trap_oid'])[0] == 'link_down'


def test_dekode_v1_generik_dan_enterprise():
    assert tr.parse_trap(v1_trap(generic=3))['trap_oid'] == '1.3.6.1.6.3.1.1.5.4'          # linkUp
    t = tr.parse_trap(v1_trap(generic=6, specific=17))
    assert t['version'] == 'v1' and t['trap_oid'] == '1.3.6.1.4.1.3902.1082.0.17'
    assert tr.classify(t['trap_oid']) == ('unknown', '')


@pytest.mark.parametrize('data', [b'', b'\x00', b'hello world', b'\x30\x03\x02\x01\x00', b'A' * 9000,
                                  v2c_trap()[:-5]])
def test_paket_rusak_atau_bukan_trap_ditolak_tanpa_melempar(data):
    assert tr.parse_trap(data) is None


def test_paket_get_request_bukan_trap():
    mod = api.v2c
    pdu = mod.GetRequestPDU()
    mod.apiPDU.set_defaults(pdu)
    mod.apiPDU.set_varbinds(pdu, [('1.3.6.1.2.1.1.1.0', rfc1902.Null(''))])
    msg = mod.Message()
    mod.apiMessage.set_defaults(msg)
    mod.apiMessage.set_community(msg, 'public')
    mod.apiMessage.set_pdu(msg, pdu)
    assert tr.parse_trap(encoder.encode(msg)) is None


def test_varbind_dibatasi_jumlah_dan_panjang():
    many = [(f'1.3.6.1.4.1.9.{i}', rfc1902.OctetString('x' * 50)) for i in range(40)]
    assert len(tr.parse_trap(v2c_trap(extra=many))['varbinds']) == tr.MAX_VARBINDS          # jumlah dipotong
    long_ = [(f'1.3.6.1.4.1.9.{i}', rfc1902.OctetString('y' * 600)) for i in range(8)]
    t = tr.parse_trap(v2c_trap(extra=long_))
    assert all(len(v) <= tr.MAX_VALUE_LEN + 1 for _o, v in t['varbinds'])                  # nilai dipotong
    huge = [(f'1.3.6.1.4.1.9.{i}', rfc1902.OctetString('z' * 900)) for i in range(40)]
    assert tr.parse_trap(v2c_trap(extra=huge)) is None                                      # > 8 KB ditolak


# ── sumber & laju ───────────────────────────────────────────────────────────

def test_sumber_diizinkan():
    nets = tr.parse_sources('10.0.0.5, 192.168.1.0/24; bukan-ip, 2001:db8::/32')
    assert len(nets) == 3                      # entri salah dibuang
    assert tr.source_allowed('172.16.0.1', {'172.16.0.1': 1}, [])
    assert tr.source_allowed('192.168.1.77', {}, nets) and tr.source_allowed('10.0.0.5', {}, nets)
    assert not tr.source_allowed('10.0.0.6', {}, nets) and not tr.source_allowed('8.8.8.8', {}, [])
    assert not tr.source_allowed('bukan-ip', {}, nets)


def test_batas_laju_per_sumber():
    rl = tr.RateLimiter()
    assert [rl.allow('1.1.1.1', 3, now=100) for _ in range(5)] == [True, True, True, False, False]
    assert rl.allow('2.2.2.2', 3, now=100)               # sumber lain tidak terdampak
    assert rl.allow('1.1.1.1', 3, now=101)               # jendela baru


# ── pemrosesan paket + DB ──────────────────────────────────────────────────

@pytest.fixture
def rx(ctx, monkeypatch):
    olt = OLT(name='C300-T', ip_address='10.20.30.40')
    db.session.add(olt); db.session.commit()
    calls = []
    monkeypatch.setattr('services_sync.start_single_sync', lambda app_, oid, light=False: calls.append((oid, light)))
    tr._last_resync.clear()
    tr._seen_events.clear()
    tr._limiter = tr.RateLimiter()
    for k in ('received', 'stored', 'dropped_unknown', 'dropped_rate', 'dropped_community', 'dropped_invalid', 'resyncs'):
        tr._state[k] = 0
    cfg = dict(tr.get_settings())
    return olt, calls, cfg


def _handle(rx_, data, ip='10.20.30.40', now=1000.0, nets=()):
    olt, _calls, cfg = rx_
    return tr.handle_packet(app, data, ip, cfg, {olt.ip_address: olt.id}, list(nets), now=now)


def test_trap_dari_olt_tersimpan_dan_memicu_sinkron_ringan(rx):
    olt, calls, _ = rx
    assert _handle(rx, v2c_trap()) == 'stored'
    row = SnmpTrapLog.query.one()
    assert row.olt_id == olt.id and row.event == 'link_down' and row.resync is True and row.version == 'v2c'
    assert json.loads(row.varbinds) and calls == [(olt.id, True)]
    assert tr.status()['stored'] == 1 and tr.status()['resyncs'] == 1


def test_sinkron_di_debounce(rx):
    _olt, calls, _ = rx
    for i in range(5):
        _handle(rx, v2c_trap(), now=1000 + i * 5)        # 5 trap dalam 20 dtk
    assert len(calls) == 1 and SnmpTrapLog.query.count() == 5
    assert [r.resync for r in SnmpTrapLog.query.order_by(SnmpTrapLog.id)] == [True, False, False, False, False]
    _handle(rx, v2c_trap(), now=1000 + 70)               # lewat 60 dtk
    assert len(calls) == 2


def test_auth_failure_tidak_memicu_sinkron(rx):
    _olt, calls, _ = rx
    assert _handle(rx, v2c_trap('1.3.6.1.6.3.1.1.5.5', extra=[])) == 'stored'
    assert not calls and SnmpTrapLog.query.one().event == 'auth_failure'


def test_sumber_tak_dikenal_dibuang_dan_tidak_disimpan(rx):
    _olt, calls, _ = rx
    assert _handle(rx, v2c_trap(), ip='203.0.113.9') == 'unknown_source'
    assert SnmpTrapLog.query.count() == 0 and not calls
    assert '203.0.113.9' in tr.status()['unknown_sources'] and tr.status()['dropped_unknown'] == 1
    # sumber tambahan lewat daftar yang diizinkan: tersimpan tapi tanpa OLT → tanpa sinkron
    assert _handle(rx, v2c_trap(), ip='203.0.113.9', nets=tr.parse_sources('203.0.113.0/24')) == 'stored'
    row = SnmpTrapLog.query.one()
    assert row.olt_id is None and row.resync is False and not calls


def test_paket_rusak_dan_batas_laju(rx):
    _olt, _c, cfg = rx
    assert _handle(rx, b'sampah') == 'invalid' and SnmpTrapLog.query.count() == 0
    cfg['trap_rate_limit'] = 2
    res = [_handle(rx, v2c_trap(), now=2000) for _ in range(4)]
    assert res == ['stored', 'stored', 'rate', 'rate'] and tr.status()['dropped_rate'] == 2


def test_community_opsional_diperiksa(rx):
    _olt, _c, cfg = rx
    cfg['trap_community'] = 'rahasia'
    assert _handle(rx, v2c_trap(community='public')) == 'community'
    assert _handle(rx, v2c_trap(community='rahasia'), now=3000) == 'stored'


# ── pengaturan & API ───────────────────────────────────────────────────────

def test_pengaturan_divalidasi_dan_community_terenkripsi(ctx):
    cfg = tr.get_settings()
    assert cfg['trap_enabled'] == 0 and cfg['trap_port'] == 1162 and cfg['trap_resync_seconds'] == 60
    ok, msg = tr.save_settings({'trap_enabled': 1, 'trap_port': 1163, 'trap_allowed_sources': '10.0.0.1, 10.1.0.0/24',
                                'trap_community': 'rahasia'})
    assert ok
    cfg = tr.get_settings()
    assert cfg['trap_enabled'] == 1 and cfg['trap_port'] == 1163 and cfg['trap_community'] == 'rahasia'
    raw = SystemConfig.query.filter_by(key='trap_community').one().value
    assert raw and 'rahasia' not in raw                  # tersimpan terenkripsi
    for bad in ({'trap_port': 0}, {'trap_port': 'abc'}, {'trap_rate_limit': 5000},
                {'trap_allowed_sources': '10.0.0.1, ngawur'}, {'trap_community': 'x' * 70}):
        assert tr.save_settings(bad)[0] is False
    assert tr.get_settings()['trap_port'] == 1163


def test_api_status_settings_dan_izin(ctx):
    db.session.add(SnmpTrapLog(source_ip='10.0.0.1', version='v2c', trap_oid=LINK_DOWN, event='link_down',
                               label='linkDown', varbinds='[["1.3.6","1"]]')); db.session.commit()
    c = _client(_user('all_olt', super_admin=True))
    d = c.get('/api/traps/status', headers=H).get_json()
    assert d['success'] and d['log'][0]['event'] == 'link_down' and d['log'][0]['varbinds'] == [['1.3.6', '1']]
    assert d['settings']['trap_enabled'] == 0 and 'trap_community' not in d['settings'] and d['settings']['has_community'] is False
    r = c.put('/api/traps/settings', json={'trap_enabled': 1, 'trap_community': 'abc'}, headers=H)
    assert r.status_code == 200
    d = c.get('/api/traps/status', headers=H).get_json()
    assert d['settings']['trap_enabled'] == 1 and d['settings']['has_community'] is True
    assert 'abc' not in json.dumps(d)                     # community tidak pernah dikirim balik
    assert c.put('/api/traps/settings', json={'trap_port': 99999}, headers=H).status_code == 400
    viewer = _client(_user('view_dashboard'))
    assert viewer.get('/api/traps/status', headers=H).status_code in (401, 403)
    assert viewer.put('/api/traps/settings', json={'trap_enabled': 0}, headers=H).status_code in (401, 403)


def test_loop_menerima_udp_sungguhan(ctx, monkeypatch):
    """Jalankan thread penerima di port acak, kirim trap lewat UDP loopback, pastikan tersimpan."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]; s.close()
    monkeypatch.setattr('services_sync.start_single_sync', lambda *a, **k: None)
    assert tr.save_settings({'trap_enabled': 1, 'trap_port': port, 'trap_allowed_sources': '127.0.0.0/8'})[0]
    tr._stop.clear()
    th = threading.Thread(target=tr.run_trap_receiver, args=(app,), daemon=True)
    th.start()
    try:
        for _ in range(50):                               # tunggu socket terbuka
            if tr.status()['bound'] == port:
                break
            time.sleep(0.1)
        assert tr.status()['bound'] == port
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        out.sendto(v2c_trap(), ('127.0.0.1', port)); out.close()
        for _ in range(50):
            if SnmpTrapLog.query.count():
                break
            time.sleep(0.1)
            db.session.expire_all()
        row = SnmpTrapLog.query.one()
        assert row.source_ip == '127.0.0.1' and row.event == 'link_down'
    finally:
        tr._stop.set()
        th.join(timeout=5)
        tr._stop.clear()


# ── trap nyata C320 (3 Des 2026): metadata alarm ZTE ditempel di community ─────

ZTE_COMM_META = '@eventId=737060@eventLevel=minor@confirm@20261203123148'
ZTE_TRAP_OID = '1.3.6.1.4.1.3902.1082.500.20.3.1.99'      # sengaja OID yang BELUM dinamai (tes metadata & duplikat)
ZTE_VARBIND = '1.3.6.1.4.1.3902.1082.500.20.2.3.2.1.1.285278465.16.1'


def zte_trap(base='nmsabc'):
    return v2c_trap(ZTE_TRAP_OID, community=base + ZTE_COMM_META,
                    extra=[(ZTE_VARBIND, rfc1902.Integer32(1))])


def test_split_community_zte_dan_biasa():
    assert tr.split_community('public') == ('public', [])
    base, meta = tr.split_community('nmsabc' + ZTE_COMM_META)
    assert base == 'nmsabc'
    assert meta == [('@eventId', '737060'), ('@eventLevel', 'minor'), ('@confirm', '1')]
    assert tr.split_community('') == ('', []) and tr.split_community(None) == ('', [])


def test_dekode_trap_zte_memisahkan_community_dan_metadata():
    t = tr.parse_trap(zte_trap())
    assert t['community'] == 'nmsabc' and t['trap_oid'] == ZTE_TRAP_OID
    assert ('@eventId', '737060') in t['varbinds'] and ('@eventLevel', 'minor') in t['varbinds']
    assert (ZTE_VARBIND, '1') in t['varbinds']
    assert tr.classify(t['trap_oid']) == ('unknown', '')          # semantik belum terverifikasi: tidak ditebak


def test_community_zte_diperiksa_pada_bagian_aslinya(rx):
    _olt, calls, cfg = rx
    cfg['trap_community'] = 'nmsabc'
    assert _handle(rx, zte_trap('nmsabc')) == 'stored'            # dulu ditolak: string utuh != 'nmsabc'
    row = SnmpTrapLog.query.one()
    assert row.event == 'unknown' and row.trap_oid == ZTE_TRAP_OID and row.resync is True
    vb = dict(json.loads(row.varbinds))
    assert vb['@eventLevel'] == 'minor' and vb['@eventId'] == '737060' and 'nmsabc' not in json.dumps(vb)
    assert _handle(rx, zte_trap('salah'), now=2000.0) == 'community'


def test_pengulangan_alarm_zte_yang_sama_tidak_dicatat_ulang(rx):
    """OLT mengulang alarm yang belum dikonfirmasi tiap ±20 dtk dengan eventId sama (terlihat di trap nyata)."""
    _olt, calls, _ = rx
    res = [_handle(rx, zte_trap(), now=1000.0 + i * 20) for i in range(5)]      # 5 pengulangan dalam 80 dtk
    assert res == ['stored', 'duplicate', 'duplicate', 'duplicate', 'duplicate']
    assert SnmpTrapLog.query.count() == 1 and len(calls) == 1 and tr.status()['duplicates'] == 4
    assert _handle(rx, zte_trap(), now=1000.0 + 700) == 'stored'                 # lewat 10 menit: dicatat lagi
    assert SnmpTrapLog.query.count() == 2
    # eventId berbeda = alarm berbeda: dicatat
    other = v2c_trap(ZTE_TRAP_OID, community='nmsabc@eventId=999999@eventLevel=major@confirm@1',
                     extra=[(ZTE_VARBIND, rfc1902.Integer32(1))])
    assert _handle(rx, other, now=1000.0 + 710) == 'stored'


def test_trap_tanpa_eventid_tidak_pernah_duplikat(rx):
    for i in range(3):
        assert _handle(rx, v2c_trap(), now=5000.0 + i) == 'stored'


def test_trap_enterprise_zte_terverifikasi_diberi_nama():
    assert tr.classify('1.3.6.1.4.1.3902.1082.500.10.3.1.23')[0] == 'onu_alarm'
    assert tr.classify('.1.3.6.1.4.1.3902.1082.500.10.3.1.24')[0] == 'onu_alarm_clear'
    assert tr.classify('1.3.6.1.4.1.3902.1082.500.20.3.1.1')[0] == 'onu_lan_los'     # alarm 36610 "Onu Uni lan los" (dari OLT)
    assert tr.classify('1.3.6.1.4.1.3902.1082.500.10.3.1.99') == ('unknown', '')


def test_alarm_onu_zte_dicatat_dengan_nama_peristiwa(rx):
    _olt, calls, _ = rx
    raise_ = v2c_trap('1.3.6.1.4.1.3902.1082.500.10.3.1.23', community='nmsabc@eventId=737079@eventLevel=major@confirm@1',
                      extra=[('1.3.6.1.4.1.3902.1082.500.10.2.3.3.1.3.285278467.25', rfc1902.OctetString('ONU-3:25')),
                             ('1.3.6.1.4.1.3902.1082.500.10.2.3.3.1.18.285278467.25', rfc1902.OctetString('1,ZTEGD9D10717'))])
    assert _handle(rx, raise_) == 'stored'
    row = SnmpTrapLog.query.one()
    assert row.event == 'onu_alarm' and row.resync is True and 'ONU mati' in row.label
    vb = dict(json.loads(row.varbinds))
    assert vb['@eventLevel'] == 'major' and vb['1.3.6.1.4.1.3902.1082.500.10.2.3.3.1.3.285278467.25'] == 'ONU-3:25'


def test_alarm_lan_los_dicatat_tanpa_memicu_sinkron(rx):
    """Trap nyata 737100: port LAN ONU 1/1/2:46 putus; ONU tetap online → sinkron tidak berguna."""
    _olt, calls, _ = rx
    t = v2c_trap('1.3.6.1.4.1.3902.1082.500.20.3.1.1', community='nmsabc@eventId=737100@eventLevel=minor@confirm@1',
                 extra=[('1.3.6.1.4.1.3902.1082.500.20.2.3.2.1.1.285278466.46.1', rfc1902.Integer32(1))])
    assert _handle(rx, t) == 'stored'
    row = SnmpTrapLog.query.one()
    assert row.event == 'onu_lan_los' and row.resync is False and not calls and 'LAN' in row.label


def test_dedupe_membedakan_muncul_dan_pulih_eventid_sama():
    """Alarm 'muncul' (.23) & 'pulih' (.24) berbagi eventId: pulih tidak boleh dianggap duplikat."""
    import trap_receiver as tr
    tr._seen_events.clear()
    mk = lambda oid: {'varbinds': [('@eventId', '737060')], 'trap_oid': oid}
    muncul = mk('1.3.6.1.4.1.3902.1082.500.10.3.1.23')
    pulih = mk('1.3.6.1.4.1.3902.1082.500.10.3.1.24')
    assert tr._is_duplicate_event('10.0.0.1', muncul, 1000) is False
    assert tr._is_duplicate_event('10.0.0.1', pulih, 1030) is False
    assert tr._is_duplicate_event('10.0.0.1', muncul, 1040) is True
    assert tr._is_duplicate_event('10.0.0.1', pulih, 1050) is True
