"""Deteksi anomali RX ONU — sinyal turun tajam dibanding KEBIASAAN ONU itu sendiri.

Beda dengan alert batas tetap (`rx_power_low`) dan selisih-dari-nilai-terakhir (`rx_power_drop`):
di sini tiap ONU dibandingkan dengan median 7 harinya sendiri, jadi ONU yang memang -27 dBm
sejak dipasang tidak dialert, sedangkan ONU -18 dBm yang tiba-tiba -23 dBm dialert.

Aturan:
  baseline  = median dari rata-rata per jam, 7 hari terakhir sampai 2 jam lalu (agar penurunan
              yang sedang terjadi tidak ikut menggeser baseline). Sumber: sampel mentah
              `onu_rx_samples` (48 jam terakhir, dikelompokkan per jam) + agregat `onu_rx_hourly`
              (lebih lama). Sampel mentah saja tidak cukup — retensinya hanya 48 jam.
  MAD       = median |rata-rata jam − median|
  anomali   = rata-rata 3 sampel terakhir (≤ 30 menit) turun > max(min_db, mad_mult × MAD)
              dari baseline, dan ONU berstatus online.
  valid     = ≥ 50 sampel dan ≥ 24 jam berbeda dalam baseline.
  pulih     = selisih ≤ ½ ambang (histeresis), atau ONU tidak lagi online (LOS/offline punya
              alert sendiri).

Metrik: RX ONU (`onu_rx_dbm`, sisi downstream yang dilihat pelanggan) bila datanya cukup, jika
tidak RX OLT (`rx_dbm`).

Dijalankan job terpisah tiap 15 menit (`run_cycle`, dipanggil dari link_state_poller) — TIDAK di
jalur sync. Alert lewat siklus alert yang sudah ada (`check_rx_anomalies`), cooldown per ONU.

SystemConfig: rx_anomaly_enabled (1), rx_anomaly_min_db (3), rx_anomaly_mad_mult (3),
rx_anomaly_cooldown_hours (6), rx_anomaly_baseline_days (7).
"""
import logging
import statistics
from datetime import datetime, timedelta, timezone

from sqlalchemy import func

from models import db, ONU, OLT, OnuAnomaly, OnuRxSample, OnuRxHourly, SystemConfig

logger = logging.getLogger(__name__)

MIN_SAMPLES = 50
MIN_BUCKETS = 24
RECENT_N = 3
RECENT_MAX_AGE = timedelta(minutes=30)
BASELINE_GAP = timedelta(hours=2)
HYSTERESIS = 0.5
KEEP_RESOLVED_DAYS = 90
METRICS = ('onu_rx', 'rx')


def _cfg(key, default):
    row = SystemConfig.query.filter_by(key=key).first()
    try:
        return float(row.value) if row and row.value not in (None, '') else default
    except (TypeError, ValueError):
        return default


def settings():
    return {
        'enabled': _cfg('rx_anomaly_enabled', 1) != 0,
        'min_db': max(0.5, _cfg('rx_anomaly_min_db', 3.0)),
        'mad_mult': max(1.0, _cfg('rx_anomaly_mad_mult', 3.0)),
        'cooldown_hours': max(0.0, _cfg('rx_anomaly_cooldown_hours', 6.0)),
        'baseline_days': int(min(30, max(3, _cfg('rx_anomaly_baseline_days', 7)))),
    }


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def evaluate(buckets, recent, min_db=3.0, mad_mult=3.0,
             min_samples=MIN_SAMPLES, min_buckets=MIN_BUCKETS):
    """Murni (tanpa DB). buckets = [(rata2_dbm, jumlah_sampel), ...] per jam;
    recent = nilai dBm terbaru → terlama. Return None bila data kurang, selain itu dict:
    baseline, mad, threshold, current, delta (positif = turun), anomaly."""
    vals = [(float(v), int(n or 1)) for v, n in buckets if v is not None]
    if len(vals) < min_buckets or sum(n for _v, n in vals) < min_samples:
        return None
    rec = [float(x) for x in recent if x is not None][:RECENT_N]
    if len(rec) < RECENT_N:
        return None
    series = [v for v, _n in vals]
    baseline = statistics.median(series)
    mad = statistics.median([abs(v - baseline) for v in series])
    threshold = max(min_db, mad_mult * mad)
    current = sum(rec) / len(rec)
    delta = baseline - current
    return {'baseline': round(baseline, 2), 'mad': round(mad, 2), 'threshold': round(threshold, 2),
            'current': round(current, 2), 'delta': round(delta, 2), 'anomaly': delta > threshold}


def _hour_key(dt):
    return dt.strftime('%Y-%m-%d %H')


def _load(now, baseline_days):
    """Data massal untuk semua ONU online: {onu_id: {'onu_rx': {jam: (avg, n)}, 'rx': {...}}}
    dan {onu_id: {'onu_rx': [...], 'rx': [...]}} (sampel terbaru, terbaru dulu)."""
    lo = now - timedelta(days=baseline_days)
    hi = now - BASELINE_GAP
    series = {}

    for r in (db.session.query(OnuRxHourly.onu_id, OnuRxHourly.hour, OnuRxHourly.onu_rx_avg,
                               OnuRxHourly.rx_avg, OnuRxHourly.samples)
              .filter(OnuRxHourly.hour >= lo, OnuRxHourly.hour < hi).all()):
        s = series.setdefault(r[0], {'onu_rx': {}, 'rx': {}})
        n = r[4] or 1
        k = _hour_key(r[1])
        if r[2] is not None:
            s['onu_rx'][k] = (r[2], n)
        if r[3] is not None:
            s['rx'][k] = (r[3], n)

    hour_expr = func.strftime('%Y-%m-%d %H', OnuRxSample.polled_at)
    for r in (db.session.query(OnuRxSample.onu_id, hour_expr,
                               func.avg(OnuRxSample.onu_rx_dbm), func.count(OnuRxSample.onu_rx_dbm),
                               func.avg(OnuRxSample.rx_dbm), func.count(OnuRxSample.rx_dbm))
              .filter(OnuRxSample.polled_at >= lo, OnuRxSample.polled_at < hi)
              .group_by(OnuRxSample.onu_id, hour_expr).all()):
        s = series.setdefault(r[0], {'onu_rx': {}, 'rx': {}})
        if r[2] is not None and r[3]:
            s['onu_rx'][r[1]] = (r[2], r[3])   # sampel mentah menimpa agregat di jam batas
        if r[4] is not None and r[5]:
            s['rx'][r[1]] = (r[4], r[5])

    recent = {}
    for r in (db.session.query(OnuRxSample.onu_id, OnuRxSample.onu_rx_dbm, OnuRxSample.rx_dbm)
              .filter(OnuRxSample.polled_at >= now - RECENT_MAX_AGE)
              .order_by(OnuRxSample.onu_id, OnuRxSample.polled_at.desc()).all()):
        d = recent.setdefault(r[0], {'onu_rx': [], 'rx': []})
        if r[1] is not None and len(d['onu_rx']) < RECENT_N:
            d['onu_rx'].append(r[1])
        if r[2] is not None and len(d['rx']) < RECENT_N:
            d['rx'].append(r[2])
    return series, recent


def detect_all(now=None):
    """Hitung ulang semua ONU online; buka/perbarui/tutup baris `onu_anomaly`. Commit sendiri."""
    cfg = settings()
    if not cfg['enabled']:
        return {'enabled': False}
    now = now or _now()
    online = {o.id: o.olt_id for o in ONU.query.with_entities(ONU.id, ONU.olt_id)
              .filter(ONU.status == 'online').all()}
    series, recent = _load(now, cfg['baseline_days'])
    open_rows = {a.onu_id: a for a in OnuAnomaly.query.filter(OnuAnomaly.resolved_at.is_(None)).all()}
    opened = updated = resolved = 0

    for onu_id, olt_id in online.items():
        rec = recent.get(onu_id)
        ser = series.get(onu_id)
        if not rec or not ser:
            continue
        res, metric = None, None
        for m in METRICS:
            res = evaluate(list(ser[m].values()), rec[m], cfg['min_db'], cfg['mad_mult'])
            if res:
                metric = m
                break
        if not res:
            continue
        row = open_rows.get(onu_id)
        if res['anomaly']:
            if row:
                row.metric, row.baseline, row.mad = metric, res['baseline'], res['mad']
                row.current, row.delta, row.updated_at = res['current'], res['delta'], now
                updated += 1
            else:
                db.session.add(OnuAnomaly(onu_id=onu_id, olt_id=olt_id, metric=metric,
                                          baseline=res['baseline'], mad=res['mad'],
                                          current=res['current'], delta=res['delta'],
                                          detected_at=now, updated_at=now))
                opened += 1
        elif row:
            if res['delta'] <= res['threshold'] * HYSTERESIS:
                row.resolved_at = now
                row.current, row.delta, row.updated_at = res['current'], res['delta'], now
                resolved += 1
            else:  # membaik tapi belum pulih penuh: tetap terbuka, perbarui angka
                row.current, row.delta, row.updated_at = res['current'], res['delta'], now
                updated += 1

    for onu_id, row in open_rows.items():   # ONU tak lagi online → alert LOS/offline yang berlaku
        if onu_id not in online and row.resolved_at is None:
            row.resolved_at = now
            resolved += 1

    OnuAnomaly.query.filter(OnuAnomaly.resolved_at.isnot(None),
                            OnuAnomaly.resolved_at < now - timedelta(days=KEEP_RESOLVED_DAYS)
                            ).delete(synchronize_session=False)
    db.session.commit()
    return {'enabled': True, 'checked': len(online), 'opened': opened, 'updated': updated,
            'resolved': resolved}


def run_cycle(app):
    """Satu siklus job (dipanggil thread di link_state_poller): hitung + detak job."""
    try:
        with app.app_context():
            out = detect_all()
            import job_health
            job_health.beat('rx-anomaly')
            db.session.commit()
            if out.get('opened'):
                logger.info('rx anomaly: %s', out)
    except Exception as e:
        logger.warning('rx anomaly cycle failed: %s', e)
        try:
            db.session.rollback()
        except Exception:
            pass


def check_rx_anomalies(now, notifications_to_create, alerts_to_send):
    """Dipanggil siklus alert: kirim alert untuk anomali terbuka yang belum diberitahukan,
    dengan cooldown per ONU (default 6 jam). Hanya membaca DB."""
    cfg = settings()
    if not cfg['enabled']:
        return
    from alerts import _fmt_time
    cool = timedelta(hours=cfg['cooldown_hours'])
    rows = OnuAnomaly.query.filter(OnuAnomaly.resolved_at.is_(None),
                                   OnuAnomaly.notified_at.is_(None)).all()
    for a in rows:
        last = db.session.query(func.max(OnuAnomaly.notified_at)).filter(
            OnuAnomaly.onu_id == a.onu_id).scalar()
        if last and now - last < cool:
            continue
        onu = db.session.get(ONU, a.onu_id)
        olt = db.session.get(OLT, a.olt_id)
        if not onu or not olt or onu.status != 'online':
            continue
        who = onu.name or onu.serial_number or f'ONU {onu.id}'
        cust = onu.odp_port.customer_name if onu.odp_port and onu.odp_port.customer_name else ''
        label = 'RX ONU' if a.metric == 'onu_rx' else 'RX OLT'
        title = f'📉 Sinyal turun dari kebiasaan: {who}'
        msg = (f'📉 SINYAL TURUN DARI KEBIASAAN\n\n'
               f'ONU: {who}\n'
               + (f'Pelanggan: {cust}\n' if cust else '')
               + f'OLT: {olt.name} ({olt.ip_address})\n'
               f'Port: {onu.onu_id_str}\n'
               f'{label} sekarang: {a.current:.2f} dBm\n'
               f'{label} biasanya: {a.baseline:.2f} dBm (median 7 hari)\n'
               f'Turun: ⬇️ {a.delta:.2f} dB\n\n'
               f'⚠️ Kemungkinan konektor kotor/longgar, tikungan kabel, atau sambungan memburuk. '
               f'ONU masih online, tetapi sinyalnya jauh di bawah kebiasaannya.\n\n'
               f'🕒 {_fmt_time(now)}')
        a.notified_at = now
        notifications_to_create.append({
            'olt_id': olt.id, 'onu_id': onu.id, 'severity': 'warning', 'category': 'rx_anomaly',
            'title': title, 'message': msg, 'target_roles': '',
        })
        alerts_to_send.append({
            'type': 'rx_anomaly', 'severity': 'warning', 'title': title, 'message': msg,
            'onu_ids': [onu.id], 'olt_id': olt.id, 'olt_name': olt.name, 'olt_ip': olt.ip_address,
            'interface': onu.onu_id_str, 'is_recovery': False,
        })


def open_map(onu_ids=None):
    """{onu_id: {'baseline','current','delta','detected_at'}} untuk anomali terbuka."""
    q = OnuAnomaly.query.filter(OnuAnomaly.resolved_at.is_(None))
    if onu_ids is not None:
        q = q.filter(OnuAnomaly.onu_id.in_(list(onu_ids)))
    return {a.onu_id: {'baseline': a.baseline, 'current': a.current, 'delta': a.delta,
                       'metric': a.metric, 'detected_at': a.detected_at.isoformat() + 'Z'
                       if a.detected_at else None} for a in q.all()}
