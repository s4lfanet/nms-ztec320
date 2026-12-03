"""Profil OLT per file (profiles/*.yaml): hasil HARUS identik dengan kode lama sebelum OID dipindah.

Bukti utama = tes snapshot terhadap `snapshots/zte_snmp_core.json`, yang dibuat dari snmp_core.py
SEBELUM refactor. Tambahan: kesetaraan dengan ekspresi lama (is_c300, klasifikasi kartu, regex ifName)
dan pemilihan profil memakai nilai sysDescr/sysObjectID dari OLT C320 & C300 nyata.
"""
import json
import os
import re

import pytest

import olt_profiles as op
import snmp_core as sc
from tests import zte_snapshot

with open(zte_snapshot.SNAP, encoding='utf-8') as _fh:
    SNAP = json.load(_fh)


# ── snapshot: data & fungsi identik ─────────────────────────────────────────

def test_semua_konstanta_oid_dan_pengindeksan_identik():
    cur = zte_snapshot.capture()['consts']
    assert set(cur) == set(SNAP['consts'])
    assert len(cur) == 60
    diff = {k: (SNAP['consts'][k], cur[k]) for k in cur if cur[k] != SNAP['consts'][k]}
    assert not diff, diff


@pytest.mark.parametrize('name', sorted(SNAP['funcs']))
def test_keluaran_fungsi_identik(name):
    cur = json.loads(json.dumps(zte_snapshot.capture()['funcs'][name]))
    assert cur == SNAP['funcs'][name]


# ── kesetaraan dengan ekspresi lama ─────────────────────────────────────────

MODELS = ['C300', 'c300', 'ZXA10 C300', 'C300 Mini', 'C320', 'ZXA10 C320', 'c320', 'C220', 'C600',
          'XYZ', '', None, 'C300/C320', 'C320 C300', 'HA7304C']


@pytest.mark.parametrize('model', MODELS)
def test_is_c300_sama_dengan_ekspresi_lama(model):
    legacy = 'C300' in (model or 'C320').upper()
    assert op.is_c300(model) is legacy


CARDS = ['GTGH', 'GTGHG', 'GTGHK', 'GTGO', 'GTGOG', 'GTC', 'GTCA', 'ETGO', 'ETGOB', 'ETGH', 'etgob', 'gtgh',
         'SMXA', 'SMXA-A', 'SCXN', 'HUVQ', 'PRWG', 'GICF', 'EMPTY', 'No Such Instance', '', None]


@pytest.mark.parametrize('ct', CARDS)
def test_klasifikasi_kartu_sama_dengan_ekspresi_lama(ct):
    up = (ct or '').upper()
    assert op.is_service_card(ct) == up.startswith(('GTG', 'GTC', 'ETG'))
    assert op.is_epon_card(ct) == up.startswith('ETG')
    assert op.card_kind(ct) == ('gpon' if up.startswith(('GTG', 'GTC')) else 'epon' if up.startswith('ETG') else None)


def test_regex_ifname_sama_dengan_yang_lama():
    legacy = re.compile(r'(?:gpon|epon)[_-](?:olt[_-])?(\d+)/(\d+)/(\d+)', re.I)
    assert sc._PON_IFNAME_RE.pattern == legacy.pattern
    for s in ('gpon_1/2/3', 'gpon-olt_1/4/16', 'epon_1/8/1', 'EPON-OLT-1/8/2', 'xgei_1/3/1', 'gei_1/3/2', 'vlan10', ''):
        a, b = sc._PON_IFNAME_RE.search(s), legacy.search(s)
        assert (a.groups() if a else None) == (b.groups() if b else None), s


# ── pemilihan profil ────────────────────────────────────────────────────────

# nilai dibaca dari OLT nyata (C320-PASKA & C300), 3 Des 2026
C320_OBJ, C300_OBJ = '1.3.6.1.4.1.3902.1082.1001.320.2.1', '1.3.6.1.4.1.3902.1082.1001.300.2.1'


def test_pilih_profil_dari_model():
    assert op.select_olt_profile('C300').id == 'zte_c300_gpon'
    assert op.select_olt_profile('zxa10 c320').id == 'zte_c320'
    assert op.select_olt_profile('C300/C320').id == 'zte_c300_gpon'     # C300 menang, seperti perilaku lama
    assert op.select_olt_profile('HA7304C') is None and op.select_olt_profile(None) is None


def test_pilih_profil_dari_sysobjectid_dan_sysdescr_nyata():
    assert op.select_olt_profile(None, None, C320_OBJ).id == 'zte_c320'
    assert op.select_olt_profile(None, None, C300_OBJ).id == 'zte_c300_gpon'
    assert op.select_olt_profile(None, None, '.' + C300_OBJ).id == 'zte_c300_gpon'        # titik di depan
    assert op.select_olt_profile(None, 'C320 Version V2.1.0 ZTE Corporation Compiled').id == 'zte_c320'
    assert op.select_olt_profile(None, 'C300 Version V2.1.0 ZTE Corporation Compiled').id == 'zte_c300_gpon'
    assert op.select_olt_profile('', None, '1.3.6.1.4.1.3902.1082.1001.999.1') is None   # ZTE lain: tak ditebak
    assert op.select_olt_profile('Linux 5.10', 'Linux host', '1.3.6.1.4.1.8072.3.2.10') is None


def test_urutan_model_lalu_sysobjectid_lalu_sysdescr():
    assert op.select_olt_profile('C320', 'C300 Version', C300_OBJ).id == 'zte_c320'      # model menang
    assert op.select_olt_profile(None, 'C320 Version', C300_OBJ).id == 'zte_c300_gpon'   # sysObjectID > sysDescr


def test_is_c300_memakai_sysobjectid_bila_model_tak_dikenali():
    # model kosong dianggap 'C320' (perilaku lama), jadi sysObjectID tidak dipakai
    assert op.is_c300(None) is False and op.is_c300('', None, C300_OBJ) is False
    assert op.is_c300('XYZ', None, C300_OBJ) is True      # model tak dikenali → sysObjectID menentukan


# ── berkas profil ───────────────────────────────────────────────────────────

def test_berkas_profil_lengkap_dan_valid():
    profs = op.load_all(force=True)
    assert {'common', 'zte_c320', 'zte_c300_gpon', 'zte_c300_epon'} <= set(profs)
    for fn in os.listdir(op.PROFILES_DIR):
        if fn.endswith('.yaml'):
            assert fn[:-5] == next(p.id for p in profs.values() if os.path.basename(p.path) == fn)
    assert len(profs['common'].oids) == 8 and len(profs['zte_c320'].oids) == 29
    assert len(profs['zte_c300_gpon'].oids) == 20
    assert profs['zte_c300_epon'].oids == {} and profs['zte_c300_epon'].kind == 'epon'
    for p in profs.values():
        for name, val in p.oids.items():
            assert re.match(r'^\d+(\.\d+)+$', val), (p.id, name)


def test_profil_rusak_ditolak_dengan_jelas(tmp_path, monkeypatch):
    good = ("id: x\noids:\n  OID_A: '1.3.6.1'\nmaps:\n  m:\n    values: {1: 'a'}\n")
    cases = {
        'oid_salah': good.replace("'1.3.6.1'", "'1.3.abc'"),
        'kunci_peta': good.replace('{1:', "{'satu':"),
        'tanpa_id': "oids: {}\n",
        'regex_salah': good + "match:\n  sys_descr: ['(']\n",
    }
    monkeypatch.setattr(op, 'PROFILES_DIR', str(tmp_path))
    try:
        for name, text in cases.items():
            (tmp_path / 'x.yaml').write_text(text, encoding='utf-8')
            with pytest.raises(op.ProfileError):
                op.load_all(force=True)
        (tmp_path / 'x.yaml').write_text(good, encoding='utf-8')
        (tmp_path / 'y.yaml').write_text(good, encoding='utf-8')          # id ganda
        with pytest.raises(op.ProfileError):
            op.load_all(force=True)
    finally:
        monkeypatch.undo()
        op.load_all(force=True)


def test_oid_dan_peta_yang_tidak_ada_gagal_keras():
    p = op.get_profile('zte_c320')
    with pytest.raises(op.ProfileError):
        p.oid('OID_TIDAK_ADA')
    with pytest.raises(op.ProfileError):
        p.lookup('peta_tidak_ada', 1)
    assert p.lookup('dereg_reason', 77) == 'Unknown(77)'
    assert p.lookup('oper_state', 99) == 'offline'
