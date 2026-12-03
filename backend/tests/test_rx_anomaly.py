"""Deteksi anomali RX ONU: sinyal turun tajam dibanding kebiasaan ONU itu sendiri."""
import random
from datetime import datetime, timedelta, timezone

import rx_anomaly as ra
from app import db
from models import OLT, ONU, OnuAnomaly, OnuRxHourly, OnuRxSample, SystemConfig
from tests.test_link_state import ctx  # noqa: F401


# ── evaluate(): murni ────────────────────────────────────────────────────────

def _buckets(center=-20.0, jitter=0.3, n=100, samples=12, seed=1):
    rnd = random.Random(seed)
    return [(center + rnd.uniform(-jitter, jitter), samples) for _ in range(n)]


def test_turun_tajam_terdeteksi():
    r = ra.evaluate(_buckets(), [-25.0, -25.2, -24.8])
    assert r and r['anomaly']
    assert 4.5 < r['delta'] < 5.5 and r['baseline'] == round(r['baseline'], 2)
    assert r['threshold'] == 3.0          # MAD kecil → lantai 3 dB


def test_naik_turun_normal_tidak_dianggap_anomali():
    # ONU berfluktuasi ±2 dB sepanjang minggu: ambang naik (3×MAD), jitter biasa tak memicu
    r = ra.evaluate(_buckets(jitter=2.0), [-21.5, -22.0, -21.0])
    assert r and not r['anomaly']
    # kenaikan sinyal (delta negatif) tidak pernah anomali
    assert not ra.evaluate(_buckets(), [-15.0, -15.0, -15.0])['anomaly']
    # turun 2 dB < lantai 3 dB
    assert not ra.evaluate(_buckets(), [-22.0, -22.0, -22.0])['anomaly']


def test_ambang_mengikuti_mad_untuk_onu_yang_labil():
    noisy = _buckets(jitter=4.0, seed=7)
    r = ra.evaluate(noisy, [-26.0, -26.0, -26.0])
    assert r['threshold'] > 3.0           # 3×MAD melampaui lantai
    assert r['threshold'] == round(3 * r['mad'], 2)


def test_data_kurang_tidak_dinilai():
    assert ra.evaluate(_buckets(n=10), [-30, -30, -30]) is None                  # < 24 jam
    assert ra.evaluate(_buckets(n=30, samples=1), [-30, -30, -30]) is None       # < 50 sampel
    assert ra.evaluate(_buckets(), [-30, -30]) is None                           # < 3 sampel terbaru
    assert ra.evaluate(_buckets(), [None, None, -30]) is None                    # nilai kosong dibuang


# ── detect_all(): DB ─────────────────────────────────────────────────────────

def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _seed(status='online', center=-20.0, recent=(-25.0, -25.1, -24.9), days=7, with_hist=True):
    olt = OLT(name='C300-T', ip_address='10.9.9.9')
    db.session.add(olt); db.session.flush()
    onu = ONU(olt_id=olt.id, onu_index='1/1/1:1', frame=1, slot=1, port=1, onu_id=1,
              serial_number='ZTEG00000001', name='Budi', status=status)
    db.session.add(onu); db.session.flush()
    now = _now().replace(minute=0, second=0, microsecond=0)
    if with_hist:
        rnd = random.Random(3)
        for h in range(3, days * 24):
            v = center + rnd.uniform(-0.3, 0.3)
            db.session.add(OnuRxHourly(onu_id=onu.id, olt_id=olt.id, hour=now - timedelta(hours=h),
                                       rx_avg=v - 2, onu_rx_avg=v, samples=12))
    t = _now()
    for i, v in enumerate(recent):
        db.session.add(OnuRxSample(onu_id=onu.id, olt_id=olt.id, onu_rx_dbm=v, rx_dbm=v - 2,
                                   polled_at=t - timedelta(minutes=5 * i)))
    db.session.commit()
    return olt, onu


def test_detect_membuka_anomali_untuk_onu_online(ctx):
    olt, onu = _seed()
    out = ra.detect_all()
    assert out['opened'] == 1
    a = OnuAnomaly.query.one()
    assert a.onu_id == onu.id and a.olt_id == olt.id and a.metric == 'onu_rx'
    assert 4.5 < a.delta < 5.5 and -20.5 < a.baseline < -19.5 and a.resolved_at is None
    # dijalankan lagi: tidak menggandakan baris
    ra.detect_all()
    assert OnuAnomaly.query.count() == 1
    assert set(ra.open_map([onu.id])) == {onu.id}


def test_onu_offline_atau_data_kurang_tidak_dinilai(ctx):
    _seed(status='los')
    assert ra.detect_all()['opened'] == 0 and OnuAnomaly.query.count() == 0


def test_sinyal_normal_tidak_membuka(ctx):
    _seed(recent=(-20.1, -19.9, -20.0))
    assert ra.detect_all()['opened'] == 0


def test_tanpa_riwayat_tidak_dinilai(ctx):
    _seed(with_hist=False)
    assert ra.detect_all()['opened'] == 0


def test_pulih_dengan_histeresis(ctx):
    _olt, onu = _seed()
    ra.detect_all()
    # membaik jadi turun 2 dB (> ½ ambang 1,5): tetap terbuka
    OnuRxSample.query.delete()
    for i, v in enumerate((-22.0, -22.0, -22.0)):
        db.session.add(OnuRxSample(onu_id=onu.id, olt_id=onu.olt_id, onu_rx_dbm=v, rx_dbm=v - 2,
                                   polled_at=_now() - timedelta(minutes=5 * i)))
    db.session.commit()
    ra.detect_all()
    a = OnuAnomaly.query.one()
    assert a.resolved_at is None and 1.5 < a.delta < 2.5
    # pulih penuh: ditutup
    OnuRxSample.query.delete()
    for i, v in enumerate((-20.0, -20.1, -19.9)):
        db.session.add(OnuRxSample(onu_id=onu.id, olt_id=onu.olt_id, onu_rx_dbm=v, rx_dbm=v - 2,
                                   polled_at=_now() - timedelta(minutes=5 * i)))
    db.session.commit()
    assert ra.detect_all()['resolved'] == 1
    assert OnuAnomaly.query.one().resolved_at is not None and not ra.open_map()


def test_onu_yang_jadi_offline_menutup_anomali(ctx):
    _olt, onu = _seed()
    ra.detect_all()
    onu.status = 'los'; db.session.commit()
    ra.detect_all()
    assert OnuAnomaly.query.one().resolved_at is not None


def test_dimatikan_lewat_pengaturan(ctx):
    _seed()
    db.session.add(SystemConfig(key='rx_anomaly_enabled', value='0')); db.session.commit()
    assert ra.detect_all() == {'enabled': False} and OnuAnomaly.query.count() == 0


def test_baseline_menggabungkan_sampel_mentah_dan_agregat(ctx):
    """Retensi sampel mentah hanya 48 jam: 5 hari lama dari onu_rx_hourly, 2 hari dari mentah."""
    olt, onu = _seed(with_hist=False, recent=(-25.0, -25.0, -25.0))
    now = _now()
    rnd = random.Random(5)
    for h in range(60, 7 * 24):      # lama → hanya agregat
        db.session.add(OnuRxHourly(onu_id=onu.id, olt_id=olt.id,
                                   hour=(now - timedelta(hours=h)).replace(minute=0, second=0, microsecond=0),
                                   onu_rx_avg=-20 + rnd.uniform(-.2, .2), rx_avg=-22, samples=12))
    for h in range(3, 47):           # baru → hanya sampel mentah
        for m in (5, 25, 45):
            db.session.add(OnuRxSample(onu_id=onu.id, olt_id=olt.id, onu_rx_dbm=-20 + rnd.uniform(-.2, .2),
                                       rx_dbm=-22, polled_at=now - timedelta(hours=h, minutes=m)))
    db.session.commit()
    assert ra.detect_all()['opened'] == 1
    assert -20.3 < OnuAnomaly.query.one().baseline < -19.7


# ── alert + cooldown ────────────────────────────────────────────────────────

def test_alert_sekali_lalu_cooldown_enam_jam(ctx):
    _olt, onu = _seed()
    ra.detect_all()
    now = _now()
    notifs, alerts = [], []
    ra.check_rx_anomalies(now, notifs, alerts)
    assert len(notifs) == 1 and len(alerts) == 1
    a = alerts[0]
    assert a['type'] == 'rx_anomaly' and a['onu_ids'] == [onu.id] and a['olt_id'] == onu.olt_id
    assert 'Budi' in a['message'] and 'C300-T' in a['message']
    import re
    assert re.search(r'biasanya: -(19|20).', a['message']) and 'Turun' in a['message']
    db.session.commit()
    # sudah diberitahukan → tidak ada alert lagi
    n2, a2 = [], []
    ra.check_rx_anomalies(now + timedelta(minutes=15), n2, a2)
    assert not n2 and not a2
    # pulih lalu turun lagi dalam 6 jam: baris baru ditahan cooldown
    row = OnuAnomaly.query.one(); row.resolved_at = now; db.session.commit()
    db.session.add(OnuAnomaly(onu_id=onu.id, olt_id=onu.olt_id, baseline=-20, current=-25, delta=5,
                              detected_at=now + timedelta(hours=1)))
    db.session.commit()
    n3, a3 = [], []
    ra.check_rx_anomalies(now + timedelta(hours=2), n3, a3)
    assert not a3
    ra.check_rx_anomalies(now + timedelta(hours=6, minutes=1), n3, a3)
    assert len(a3) == 1


def test_filter_semua_onu_turun_sinyal(ctx):
    from routes_dashboard import _apply_signal_filter
    _olt, onu = _seed()
    other = ONU(olt_id=onu.olt_id, onu_index='1/1/1:2', frame=1, slot=1, port=1, onu_id=2,
                serial_number='ZTEG00000002', status='online')
    db.session.add(other); db.session.commit()
    ra.detect_all()
    ids = [o.id for o in _apply_signal_filter(ONU.query, 'anomaly').all()]
    assert ids == [onu.id]
