"""Diagnosis OLT × Native ACS (Phase 12).

Menggabungkan dua sumber yang tetap TERPISAH (tidak saling menimpa): data OLT (status ONU,
RX ONU yang diukur lewat OMCI) dan data modem lewat Native ACS (`acs_device_state`, inform,
perubahan konfigurasi). Hasilnya temuan diagnosis per ONU dan alert layanan ACS.
Baca DB saja — tidak menghubungi OLT maupun modem.

SystemConfig: acs_rx_tolerance_db (3), acs_service_down_minutes (5).
"""
from datetime import datetime, timedelta, timezone

import acs_client
import acs_state
from models import AcsConfigChange, AcsDevice, AcsDeviceMap, Notification, SystemConfig, db

RECENT_INFORM_S = 600
CONFIG_WINDOW_H = 24


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _cfg(key, default):
    row = SystemConfig.query.filter_by(key=key).first()
    try:
        return float(row.value) if row and row.value not in (None, '') else default
    except (TypeError, ValueError):
        return default


def _fmt_age(sec):
    if sec < 3600:
        return f'{int(sec // 60)} menit'
    if sec < 86400:
        return f'{int(sec // 3600)} jam'
    return f'{int(sec // 86400)} hari'


def findings(onu, now=None):
    """Temuan diagnosis dari korelasi OLT × ACS untuk satu ONU: [{code, level, text}]."""
    now = now or _now()
    m = AcsDeviceMap.query.filter_by(onu_id=onu.id).first()
    if m is None:
        return []
    d = db.session.get(AcsDevice, m.device_id)
    if d is None:
        return []
    out = []
    status = (onu.status or '').lower()
    if m.stale:
        out.append({'code': 'acs_map_stale', 'level': 'info',
                    'text': 'Tautan ONU ↔ modem di Native ACS basi (serial/MAC tidak lagi cocok): data modem '
                            'di bawah mungkin milik perangkat lain — tinjau tautan.'})
        return out
    st = acs_state.device_state(d.id, now=now)
    items = {i['domain']: i for i in st['items']}
    age = (now - d.last_inform_at).total_seconds() if d.last_inform_at else None

    # 1) Modem diam ke ACS padahal ONU online di OLT.
    if status == 'online' and age is not None and age > st['stale_after_seconds']:
        out.append({'code': 'acs_native_stale', 'level': 'info',
                    'text': f'Modem tidak lapor ke Native ACS selama {_fmt_age(age)} (interval '
                            f'{st["inform_interval"] or "?"} dtk): perintah TR-069 tidak akan sampai — cek '
                            f'VLAN/IP manajemen dan URL ACS di modem.'})
    # 2) Modem baru saja Inform tetapi OLT mencatat offline → data OLT kemungkinan belum tersinkron.
    if status and status != 'online' and age is not None and age < RECENT_INFORM_S:
        out.append({'code': 'acs_alive_olt_offline', 'level': 'info',
                    'text': f'OLT mencatat ONU {status}, tetapi modem lapor ke Native ACS {_fmt_age(age)} lalu: '
                            f'kemungkinan data OLT belum tersinkron — jalankan sinkron OLT sebelum kirim teknisi.'})
    if status == 'online':
        # 3) RX menurut OLT vs RX menurut modem.
        rx = items.get('optical.rx_power')
        olt_rx = onu.onu_rx_power
        if rx and rx['valid'] and not rx['stale'] and rx['value'] not in (None, '') and olt_rx is not None:
            diff = abs(float(rx['value']) - float(olt_rx))
            tol = _cfg('acs_rx_tolerance_db', 3.0)
            if diff > tol:
                guess = bool(rx['note'])
                out.append({'code': 'acs_rx_mismatch', 'level': 'info' if guess else 'warning',
                            'text': f'RX menurut OLT {olt_rx} dBm, menurut modem {rx["value"]} dBm (selisih '
                                    f'{diff:.1f} dB > {tol:g} dB). '
                                    + ('Nilai modem berasal dari satuan yang ditebak/diragukan — kemungkinan '
                                       'profil vendor belum benar.' if guess else
                                       'Salah satu pengukuran tidak akurat atau ada masalah optik di sisi modem.')})
        # 4) WAN modem tidak tersambung.
        wan = items.get('wan.status')
        if wan and wan['valid'] and not wan['stale'] and wan['value'] and wan['value'].lower() not in ('connected', 'up'):
            out.append({'code': 'acs_wan_down', 'level': 'warning',
                        'text': f'Modem melaporkan WAN "{wan["value"]}" (bukan Connected): PPPoE/IP WAN di modem '
                                f'belum tersambung — cek kredensial PPPoE dan VLAN WAN.'})
    # 5) Perubahan konfigurasi via ACS yang bermasalah (24 jam).
    since = now - timedelta(hours=CONFIG_WINDOW_H)
    bad = (AcsConfigChange.query.filter(AcsConfigChange.onu_id == onu.id, AcsConfigChange.created_at >= since,
                                        AcsConfigChange.status.in_(('failed', 'mismatch', 'unknown')))
           .order_by(AcsConfigChange.id.desc()).first())
    if bad:
        out.append({'code': 'acs_config_problem', 'level': 'info',
                    'text': f'Perubahan {bad.domain} lewat ACS ({bad.created_by or "-"}) berstatus {bad.status}'
                            f'{": " + bad.detail if bad.detail else ""}.'})
    return out


def summary(onu, now=None):
    """Ringkasan Native ACS untuk AI/diagnosis: tautan, inform, nilai normal (valid & segar)."""
    now = now or _now()
    m = AcsDeviceMap.query.filter_by(onu_id=onu.id).first()
    if m is None:
        return None
    d = db.session.get(AcsDevice, m.device_id)
    if d is None:
        return None
    st = acs_state.device_state(d.id, now=now)
    return {
        'perangkat': f'{d.manufacturer} {d.model_name or d.product_class}'.strip(),
        'serial': d.serial_number, 'firmware': d.software_version,
        'profil': f'{d.profile_key} ({d.profile_status})' if d.profile_key else None,
        'tautan': 'basi' if m.stale else m.confidence,
        'inform_terakhir_detik_lalu': int((now - d.last_inform_at).total_seconds()) if d.last_inform_at else None,
        'nilai': {i['domain']: (f'{i["value"]} {i["unit"]}'.strip() if i['valid'] else f'tidak valid ({i["note"]})')
                  + (' [basi]' if i['stale'] else '') + (f' [{i["note"]}]' if i['valid'] and i['note'] else '')
                  for i in st['items']},
    }


# ---------------------------------------------------------------- alert layanan

def _open(category):
    return Notification.query.filter_by(category=category, target_type='acs', target_id=1, resolved=False).first()


def check_acs_service(now, notifications_to_create, alerts_to_send):
    """Alert bila layanan Native ACS dikonfigurasi, punya perangkat, tetapi tak terjangkau
    ≥ `acs_service_down_minutes`. Status 'pertama kali gagal' disimpan di SystemConfig."""
    if not acs_client.configured() or db.session.query(AcsDevice.id).first() is None:
        return
    key = 'acs_service_fail_since'
    row = SystemConfig.query.filter_by(key=key).first()
    try:
        st = acs_client.status()
        ok = st.get('database') == 'ok' and st.get('schema') == 'ok'
        err = None if ok else f'database {st.get("database")}, skema {st.get("schema")}'
    except (acs_client.AcsUnavailable, acs_client.AcsRejected) as e:
        ok, err = False, str(e)
    notif = _open('acs_service')
    base = {'olt_id': None, 'olt_name': 'Native ACS', 'olt_ip': acs_client.base_url(), 'target_type': 'acs', 'target_id': 1}
    if ok:
        if row:
            db.session.delete(row)
        if notif:
            notif.resolved, notif.resolved_at, notif.is_read = True, now, True
            alerts_to_send.append(dict(base, type='acs_service_recovery', severity='info',
                                       title='✅ Native ACS pulih', message='✅ Layanan Native ACS kembali terjangkau.',
                                       is_recovery=True))
        return
    if row is None:
        db.session.add(SystemConfig(key=key, value=now.isoformat()))
        return
    try:
        since = datetime.fromisoformat(row.value)
    except ValueError:
        row.value = now.isoformat()
        return
    if notif or (now - since) < timedelta(minutes=_cfg('acs_service_down_minutes', 5)):
        return
    title = '🔴 Layanan Native ACS bermasalah'
    msg = (f'🔴 NATIVE ACS BERMASALAH\n\nSejak: {int((now - since).total_seconds() // 60)} menit lalu\n'
           f'Detail: {err}\n\n⚠️ Modem tidak bisa Inform dan perintah TR-069 (refresh/reboot/ubah WiFi) '
           f'tertunda. Cek `systemctl status native-acs` di server ACS.')
    notifications_to_create.append({'olt_id': None, 'onu_id': None, 'severity': 'critical', 'category': 'acs_service',
                                    'title': title, 'message': msg, 'target_roles': '', 'target_type': 'acs',
                                    'target_id': 1})
    alerts_to_send.append(dict(base, type='acs_service', severity='critical', title=title, message=msg,
                               is_recovery=False))

