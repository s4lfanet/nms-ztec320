"""
Alert monitoring module for FiberNMS.
Runs as a background thread to detect:
- ONU status changes (offline, dyinggasp, los)
- RX power degradation (per-PON batched)
- Recovery events (ONU back online after outage)
- Unconfigured ONUs

Sends notifications via:
- In-app bell notifications
- Telegram bot
- WhatsApp API (third-party or native gateway)

Alerts are batched by PON port — multiple affected ONUs on the same
PON interface are grouped into a single alert message with impact summary.
"""
import logging
import time
import threading
import asyncio
import urllib.request
import urllib.error
import json
from datetime import datetime, timezone, timedelta

logger = logging.getLogger(__name__)

# ─── Timezone helper ───

def _get_tz():
    """Get configured timezone, default Asia/Jakarta."""
    try:
        from models import SystemConfig
        cfg = SystemConfig.query.filter_by(key='timezone').first()
        if cfg and cfg.value:
            from zoneinfo import ZoneInfo
            return ZoneInfo(cfg.value)
    except Exception:
        pass
    from zoneinfo import ZoneInfo
    return ZoneInfo('Asia/Jakarta')


def _fmt_time(dt=None):
    """Format datetime in Indonesian locale using configured timezone."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    tz = _get_tz()
    local = dt.astimezone(tz)
    return local.strftime('%d/%m/%Y, %H.%M.%S')


def _get_check_interval():
    """Read alert check interval from SystemConfig, default 60 seconds."""
    try:
        from models import db, SystemConfig
        config = SystemConfig.query.filter_by(key='alert_check_interval').first()
        if config and config.value:
            interval = int(config.value)
            if interval >= 10:
                return interval
    except Exception:
        pass
    return 60


# ─── Vendor helpers ───

# Standalone-EPON vendors whose PON interfaces are always epon-olt_*
_EPON_VENDORS = {'hsgq', 'bdcom', 'cdata', 'vsol'}


def _is_epon_olt(olt, onu=None):
    """Detect EPON PON addressing for alert interface labels.

    onu.card is only populated for ZTE-collected ONUs — multi-vendor adapter
    rows leave it empty, so fall back to the OLT's vendor/model (HiOSO HA74xx
    models are GPON; HA73xx and all standalone-EPON vendors are EPON)."""
    if onu is not None and (onu.card or '').lower() == 'epon':
        return True
    vendor = (olt.vendor or 'zte').lower()
    model = (olt.model or '').upper()
    if vendor == 'hioso':
        return 'HA74' not in model and 'GPON' not in model
    return vendor in _EPON_VENDORS


# ─── OLT Health Check ───

def _check_olt_health(olt, rule, now, notifications_to_create, alerts_to_send):
    """Check OLT reachability and system health (CPU, memory, temperature) via SNMP.
    Uses vendor-specific OIDs. For ZTE C300/C320: standard enterprise OIDs.
    Returns True if OLT is reachable, False if offline."""
    from models import db, AlertHistory, Notification

    is_reachable = False
    cpu_load = None
    mem_usage = None
    temperature = None

    # ── Reachability + SNMP health check ──
    if not olt.snmp_enabled:
        # SNMP disabled (e.g. web/CLI-collected vendors like HiOSO) — an SNMP
        # ping would produce a false "OLT offline" alert. Use the last sync's
        # reachability flag instead (set by save_sync_result / sync error paths).
        is_reachable = bool(olt.is_online)
    else:
        try:
            async def _snmp_health():
                from pysnmp.hlapi.v1arch.asyncio import Slim, ObjectType, ObjectIdentity
                from snmp_core import OID_SYS_DESCR

                result = {'reachable': False, 'cpu': None, 'mem': None, 'temp': None}

                # Step 1: Ping OLT via sysDescr GET
                slim = Slim(1)
                try:
                    ei, es, eidx, vb = await slim.get(
                        olt.snmp_community or 'public', olt.ip_address, olt.snmp_port or 161,
                        ObjectType(ObjectIdentity(OID_SYS_DESCR)), timeout=5, retries=2)
                    if not ei and not es:
                        result['reachable'] = True
                        result['description'] = str(vb[0][1]).strip()
                except Exception:
                    pass
                finally:
                    slim.close()

                if not result['reachable']:
                    return result

                # Step 2: Check CPU, Memory, Temperature (ZTE C300/C320 OIDs).
                # These OIDs are from the .3902.1082 tree (C300 enterprise MIB)
                # and return nothing on non-ZTE vendors — the DB fallback below
                # covers those (adapter syncs populate olt.temperature and
                # olt_cards.cpu_usage/memory_usage via web/CLI/vendor MIBs).
                health_oids = {
                    'cpu':  '1.3.6.1.4.1.3902.1082.10.1.2.4.1.9.1.1',   # CPU Load %
                    'mem':  '1.3.6.1.4.1.3902.1082.10.1.2.4.1.11.1.1',  # Memory Usage %
                    'temp': '1.3.6.1.4.1.3902.1082.10.10.2.1.6.1.2.1.1', # Temperature °C
                }

                for key, oid in health_oids.items():
                    slim2 = Slim(1)
                    try:
                        ei2, es2, eidx2, vb2 = await slim2.get(
                            olt.snmp_community or 'public', olt.ip_address, olt.snmp_port or 161,
                            ObjectType(ObjectIdentity(oid)), timeout=3, retries=1)
                        if not ei2 and not es2:
                            val = int(vb2[0][1])
                            result[key] = val
                    except Exception:
                        pass  # OID not supported on this vendor/firmware — skip
                    finally:
                        slim2.close()

                return result

            loop = asyncio.new_event_loop()
            try:
                snmp_result = loop.run_until_complete(_snmp_health())
            finally:
                loop.close()

            is_reachable = snmp_result.get('reachable', False)
            cpu_load = snmp_result.get('cpu')
            mem_usage = snmp_result.get('mem')
            temperature = snmp_result.get('temp')

        except Exception as e:
            logger.error(f"[ALERT] OLT health SNMP check failed for {olt.name}: {e}")
            is_reachable = False

    # ── Health metrics fallback (all vendors, incl. ZTE C320 whose .3902 OIDs
    # are unsupported): use values the vendor adapter stored during the last
    # full sync — olt.temperature and per-card cpu_usage/memory_usage. ──
    if is_reachable and (cpu_load is None or mem_usage is None or temperature is None):
        try:
            from models import OLTCard
            if temperature is None and olt.temperature is not None:
                temperature = int(round(olt.temperature))
            cards = OLTCard.query.filter_by(olt_id=olt.id).all()
            if cpu_load is None:
                cpu_vals = [c.cpu_usage for c in cards if c.cpu_usage]
                if cpu_vals:
                    cpu_load = max(cpu_vals)
            if mem_usage is None:
                mem_vals = [c.memory_usage for c in cards if c.memory_usage]
                if mem_vals:
                    mem_usage = max(mem_vals)
        except Exception as e:
            logger.debug(f"[ALERT] DB health fallback failed for {olt.name}: {e}")

    # ── OLT Offline Alert ──
    if not is_reachable:
        if not rule.check_olt_offline:
            return False

        recent = AlertHistory.query.filter_by(
            olt_id=olt.id, alert_type='olt_offline'
        ).filter(
            AlertHistory.last_alert_at > now - timedelta(hours=2)
        ).first()

        if not recent:
            title = f"🔴 OLT OFFLINE: {olt.name}"
            unreachable_hint = (
                'Tidak dapat dijangkau via SNMP'
                if olt.snmp_enabled else
                'Sinkronisasi terakhir gagal (SNMP dinonaktifkan)'
            )
            message = (
                f"🔴 OLT OFFLINE 🔴\n\n"
                f"OLT: {olt.name} ({olt.ip_address})\n"
                f"Vendor: {olt.vendor or 'Unknown'}\n"
                f"Status: {unreachable_hint}\n\n"
                f"⚠️ Indikasi: OLT mati, jaringan terputus, atau perangkat tidak merespons.\n"
                f"⚠️ Semua monitoring ONU untuk OLT ini di-sampai OLT kembali online.\n\n"
                f"🕒 Waktu: {_fmt_time(now)}"
            )

            existing = Notification.query.filter_by(
                olt_id=olt.id, category='olt_offline', is_read=False
            ).first()

            if existing:
                existing.created_at = now
                existing.message = message
            else:
                notifications_to_create.append({
                    'olt_id': olt.id,
                    'onu_id': None,
                    'severity': 'critical',
                    'category': 'olt_offline',
                    'title': title,
                    'message': message,
                    'target_roles': '',
                    'target_type': 'olt',
                    'target_id': olt.id,
                })

            if not existing:
                alerts_to_send.append({
                    'type': 'olt_offline',
                    'severity': 'critical',
                    'title': title,
                    'message': message,
                    'olt_name': olt.name,
                    'olt_ip': olt.ip_address, 'olt_id': olt.id,
                    'is_recovery': False,
                    'target_type': 'olt',
                    'target_id': olt.id,
                })

            # Update history
            hist = AlertHistory.query.filter_by(olt_id=olt.id, alert_type='olt_offline').first()
            if hist:
                hist.last_alert_at = now
                hist.last_value = 'offline'
            else:
                db.session.add(AlertHistory(olt_id=olt.id, alert_type='olt_offline', last_value='offline', last_alert_at=now))

        # Mark OLT offline in DB
        if olt.is_online:
            olt.is_online = False
            db.session.commit()
            logger.warning(f"[ALERT] OLT {olt.name} marked offline")

        return False

    # ── OLT is reachable ──
    # Clear offline alert if OLT was previously offline
    was_offline = AlertHistory.query.filter_by(olt_id=olt.id, alert_type='olt_offline').first()
    if was_offline and was_offline.last_value == 'offline':
        was_offline.last_value = 'online'
        was_offline.last_alert_at = now

        # Auto-resolve old OLT offline notification
        old_offline_notif = Notification.query.filter_by(
            olt_id=olt.id, category='olt_offline', resolved=False
        ).first()
        if old_offline_notif:
            old_offline_notif.resolved = True
            old_offline_notif.resolved_at = now
            old_offline_notif.is_read = True

        # Dedup: check existing unread OLT recovery notification
        existing_recovery = Notification.query.filter_by(
            olt_id=olt.id, category='olt_recovery', is_read=False, resolved=False
        ).first()
        if not existing_recovery:
            notifications_to_create.append({
                'olt_id': olt.id,
                'onu_id': None,
                'severity': 'info',
                'category': 'olt_recovery',
                'title': f"✅ OLT ONLINE: {olt.name}",
                'message': (
                    f"✅ OLT KEMBALI ONLINE ✅\n\n"
                    f"OLT: {olt.name} ({olt.ip_address})\n"
                    f"Status: Sudah kembali dapat dijangkau\n\n"
                    f"🕒 Waktu: {_fmt_time(now)}"
                ),
                'target_roles': '',
            })

    if not olt.is_online:
        olt.is_online = True

    # ── CPU Alert ──
    if cpu_load is not None and rule.check_olt_cpu and cpu_load >= rule.olt_cpu_threshold:
        recent_cpu = AlertHistory.query.filter_by(
            olt_id=olt.id, alert_type='olt_cpu_high'
        ).filter(
            AlertHistory.last_alert_at > now - timedelta(hours=1)
        ).first()

        if not recent_cpu:
            title = f"⚠️ CPU Tinggi: {olt.name} ({cpu_load}%)"
            message = (
                f"OLT: {olt.name} ({olt.ip_address})\n"
                f"CPU Load: {cpu_load}% (threshold: {rule.olt_cpu_threshold}%)\n\n"
                f"🕒 Waktu: {_fmt_time(now)}"
            )

            existing = Notification.query.filter_by(
                olt_id=olt.id, category='olt_cpu_high', is_read=False
            ).first()

            if not existing:
                notifications_to_create.append({
                    'olt_id': olt.id, 'onu_id': None,
                    'severity': 'warning', 'category': 'olt_cpu_high',
                    'title': title, 'message': message, 'target_roles': '',
                })
                alerts_to_send.append({
                    'type': 'olt_cpu_high', 'severity': 'warning',
                    'title': title, 'message': message,
                    'olt_name': olt.name, 'olt_ip': olt.ip_address, 'olt_id': olt.id, 'is_recovery': False,
                })

            hist = AlertHistory.query.filter_by(olt_id=olt.id, alert_type='olt_cpu_high').first()
            if hist:
                hist.last_alert_at = now; hist.last_value = str(cpu_load)
            else:
                db.session.add(AlertHistory(olt_id=olt.id, alert_type='olt_cpu_high', last_value=str(cpu_load), last_alert_at=now))

    # ── Memory Alert ──
    if mem_usage is not None and rule.check_olt_memory and mem_usage >= rule.olt_memory_threshold:
        recent_mem = AlertHistory.query.filter_by(
            olt_id=olt.id, alert_type='olt_mem_high'
        ).filter(
            AlertHistory.last_alert_at > now - timedelta(hours=1)
        ).first()

        if not recent_mem:
            title = f"⚠️ Memory Tinggi: {olt.name} ({mem_usage}%)"
            message = (
                f"OLT: {olt.name} ({olt.ip_address})\n"
                f"Memory Usage: {mem_usage}% (threshold: {rule.olt_memory_threshold}%)\n\n"
                f"🕒 Waktu: {_fmt_time(now)}"
            )

            existing = Notification.query.filter_by(
                olt_id=olt.id, category='olt_mem_high', is_read=False
            ).first()

            if not existing:
                notifications_to_create.append({
                    'olt_id': olt.id, 'onu_id': None,
                    'severity': 'warning', 'category': 'olt_mem_high',
                    'title': title, 'message': message, 'target_roles': '',
                })
                alerts_to_send.append({
                    'type': 'olt_mem_high', 'severity': 'warning',
                    'title': title, 'message': message,
                    'olt_name': olt.name, 'olt_ip': olt.ip_address, 'olt_id': olt.id, 'is_recovery': False,
                })

            hist = AlertHistory.query.filter_by(olt_id=olt.id, alert_type='olt_mem_high').first()
            if hist:
                hist.last_alert_at = now; hist.last_value = str(mem_usage)
            else:
                db.session.add(AlertHistory(olt_id=olt.id, alert_type='olt_mem_high', last_value=str(mem_usage), last_alert_at=now))

    # ── Temperature Alert ──
    if temperature is not None and rule.check_olt_temperature and temperature >= rule.olt_temp_threshold:
        recent_temp = AlertHistory.query.filter_by(
            olt_id=olt.id, alert_type='olt_temp_high'
        ).filter(
            AlertHistory.last_alert_at > now - timedelta(hours=1)
        ).first()

        if not recent_temp:
            title = f"🌡️ Suhu Tinggi: {olt.name} ({temperature}°C)"
            message = (
                f"OLT: {olt.name} ({olt.ip_address})\n"
                f"Temperature: {temperature}°C (threshold: {rule.olt_temp_threshold}°C)\n\n"
                f"⚠️ Indikasi: Suhu OLT melebihi batas aman. Periksa ventilasi dan pendingin.\n\n"
                f"🕒 Waktu: {_fmt_time(now)}"
            )

            existing = Notification.query.filter_by(
                olt_id=olt.id, category='olt_temp_high', is_read=False
            ).first()

            if not existing:
                notifications_to_create.append({
                    'olt_id': olt.id, 'onu_id': None,
                    'severity': 'critical', 'category': 'olt_temp_high',
                    'title': title, 'message': message, 'target_roles': '',
                })
                alerts_to_send.append({
                    'type': 'olt_temp_high', 'severity': 'critical',
                    'title': title, 'message': message,
                    'olt_name': olt.name, 'olt_ip': olt.ip_address, 'olt_id': olt.id, 'is_recovery': False,
                })

            hist = AlertHistory.query.filter_by(olt_id=olt.id, alert_type='olt_temp_high').first()
            if hist:
                hist.last_alert_at = now; hist.last_value = str(temperature)
            else:
                db.session.add(AlertHistory(olt_id=olt.id, alert_type='olt_temp_high', last_value=str(temperature), last_alert_at=now))

    # ── Auto-resolve OLT health alerts when condition clears ──
    health_checks = [
        ('olt_cpu_high', 'olt_cpu_high', cpu_load, rule.olt_cpu_threshold if rule.check_olt_cpu else 999),
        ('olt_mem_high', 'olt_mem_high', mem_usage, rule.olt_memory_threshold if rule.check_olt_memory else 999),
        ('olt_temp_high', 'olt_temp_high', temperature, rule.olt_temp_threshold if rule.check_olt_temperature else 999),
    ]
    for atype, cat, current_val, threshold in health_checks:
        active_notif = Notification.query.filter_by(
            olt_id=olt.id, category=cat, resolved=False
        ).first()
        if active_notif and current_val is not None and current_val < threshold:
            hist = AlertHistory.query.filter_by(olt_id=olt.id, alert_type=atype).first()
            if hist:
                hist.last_alert_at = now - timedelta(hours=24)
            active_notif.resolved = True
            active_notif.resolved_at = now
            active_notif.is_read = True

    return True


# How long a monitored OLT can go without a completed auto-sync attempt
# (success or error — see auto_sync.py's `_sync_one_olt`) before we treat it
# as "sync stuck", not just "unlucky enough to have hit the rare single-skip
# case" (measured on this codebase's production log: 7 skips in ~12.6k runs
# over 45 days, all isolated single misses well under this threshold). This
# only fires while the OLT itself answers SNMP right now — if the OLT is
# offline, `_check_olt_health` already alerts on that and stale sync data is
# just a symptom, not a separate problem.
SYNC_STALE_THRESHOLD = timedelta(minutes=20)


def _check_sync_staleness(olt, now, notifications_to_create, alerts_to_send):
    """Detect an OLT whose auto_sync.py cron job has stopped completing runs —
    catches the cron daemon dying, the script crashing, or a stuck per-OLT
    lock that never releases (none of which auto_sync.py can detect about
    itself, since a dead cron job can't report its own absence)."""
    from models import db, AlertHistory, Notification, OLTSyncStatus

    if not olt.snmp_enabled:
        return  # auto_sync.py never syncs these — staleness here would be a false positive

    sync = OLTSyncStatus.query.filter_by(olt_id=olt.id).first()
    if not sync or not sync.completed_at:
        return  # never synced yet (new OLT) — not stale, just hasn't had its first run

    completed_at = sync.completed_at
    if completed_at.tzinfo is not None:
        completed_at = completed_at.replace(tzinfo=None)
    age = now - completed_at

    active_notif = Notification.query.filter_by(
        olt_id=olt.id, category='sync_stale', resolved=False
    ).first()

    if age <= SYNC_STALE_THRESHOLD:
        # Healthy (or recovered) — auto-resolve any open alert for this OLT.
        if active_notif:
            active_notif.resolved = True
            active_notif.resolved_at = now
            active_notif.is_read = True
        return

    age_minutes = int(age.total_seconds() // 60)
    recent = AlertHistory.query.filter_by(
        olt_id=olt.id, alert_type='sync_stale'
    ).filter(AlertHistory.last_alert_at > now - timedelta(hours=2)).first()

    if not recent:
        title = f"⚠️ Auto-Sync Tertunda: {olt.name}"
        message = (
            f"⚠️ AUTO-SYNC TERTUNDA ⚠️\n\n"
            f"OLT: {olt.name} ({olt.ip_address})\n"
            f"Sync terakhir selesai: {_fmt_time(completed_at)} ({age_minutes} menit lalu)\n"
            f"Status terakhir: {sync.status}\n\n"
            f"⚠️ Indikasi: cron auto_sync mungkin berhenti jalan, macet, atau terus gagal — "
            f"OLT ini merespons SNMP dengan normal, jadi kemungkinan besar bukan OLT-nya.\n"
            f"⚠️ Cek: crontab -l, systemctl status cron, dan /var/log/salfanet-sync.log\n\n"
            f"🕒 Waktu: {_fmt_time(now)}"
        )
        if not active_notif:
            notifications_to_create.append({
                'olt_id': olt.id, 'onu_id': None,
                'severity': 'warning', 'category': 'sync_stale',
                'title': title, 'message': message, 'target_roles': '',
            })
            alerts_to_send.append({
                'type': 'sync_stale', 'severity': 'warning',
                'title': title, 'message': message,
                'olt_name': olt.name, 'olt_ip': olt.ip_address, 'olt_id': olt.id, 'is_recovery': False,
            })

    hist = AlertHistory.query.filter_by(olt_id=olt.id, alert_type='sync_stale').first()
    if hist:
        hist.last_alert_at = now
        hist.last_value = str(age_minutes)
    else:
        db.session.add(AlertHistory(olt_id=olt.id, alert_type='sync_stale', last_value=str(age_minutes), last_alert_at=now))


def run_alert_monitor(app):
    """Background thread that monitors ONU status changes and sends alerts."""
    logger.info("[ALERT] Alert monitor started")

    try:
        time.sleep(5)
        with app.app_context():
            _check_onus()
    except Exception as e:
        logger.error(f"[ALERT] Initial check error: {e}")

    while True:
        try:
            with app.app_context():
                interval = _get_check_interval()
            time.sleep(interval)
            with app.app_context():
                _check_onus()
                import job_health
                job_health.beat('alert-monitor')
                job_health.check(skip=('alert-monitor',))
        except Exception as e:
            logger.error(f"[ALERT] Monitor error: {e}")
            time.sleep(30)


# ─── Main check function ───

def _check_onus(force_send=False):
    """Check all ONUs for alert conditions. Batch by PON port.

    Args:
        force_send: If True, always send external alerts even if notification
                    already exists (used by manual recheck)."""
    _check_onus_for_tenant(force_send=force_send)


def _check_onus_for_tenant(force_send=False):
    """Check ONUs for alert conditions."""
    from models import db, OLT, ONU, Notification, AlertRule, AlertHistory, BotConfig

    rule = AlertRule.query.first()

    if not rule:
        existing_count = AlertRule.query.count()
        if existing_count == 0:
            rule = AlertRule(name='Default Alert Rule')
            db.session.add(rule)
            db.session.commit()
            logger.info("[ALERT] Auto-created default alert rule")
        else:
            logger.warning(f"[ALERT] Found {existing_count} existing rules but none matched — skipping")
            return

    if not rule.enabled:
        return

    olts = OLT.query.filter_by(monitoring_enabled=True).all()
    if not olts:
        return

    # Naive UTC — DB DateTime columns (SQLite) store/return naive datetimes,
    # so `now` must be naive too to avoid "can't compare offset-naive and
    # offset-aware datetimes" when comparing against AlertHistory/Notification/
    # MaintenanceWindow timestamps below.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    notifications_to_create = []
    alerts_to_send = []
    recovery_to_send = []

    # Collect events grouped by (olt_id, slot, port)
    pon_groups = {}
    recovery_groups = {}
    maint_onus, _maint_nodes = _node_maintenance_scope(now)

    for olt in olts:
        # ─── Maintenance Window Check ───
        from models import MaintenanceWindow
        in_maintenance = MaintenanceWindow.query.filter(
            MaintenanceWindow.start_time <= now,
            MaintenanceWindow.end_time >= now,
        ).filter(
            (MaintenanceWindow.node_type.is_(None)) | (MaintenanceWindow.node_type == '')
        ).filter(
            (MaintenanceWindow.olt_id == olt.id) | (MaintenanceWindow.olt_id.is_(None))
        ).first()
        if in_maintenance:
            logger.info(f"[ALERT] OLT {olt.name} is in maintenance window — skipping alerts")
            continue

        # ─── OLT Health Check (Fase 2A) ───
        olt_reachable = _check_olt_health(olt, rule, now, notifications_to_create, alerts_to_send)
        if not olt_reachable:
            logger.info(f"[ALERT] OLT {olt.name} is offline — skipping ONU checks")
            continue  # Skip ONU checks for unreachable OLT (avoid false positives)

        # ─── Auto-sync staleness check — OLT is reachable but its cron sync
        # job hasn't completed a run in a while (see SYNC_STALE_THRESHOLD) ───
        _check_sync_staleness(olt, now, notifications_to_create, alerts_to_send)

        onus = ONU.query.filter_by(olt_id=olt.id).all()

        for onu in onus:
            if onu.id in maint_onus:
                continue  # Fase 4: ONU di bawah ODP/ODC/JC/OTB yang sedang maintenance
            pon_key = (olt.id, onu.frame, onu.slot, onu.port)

            if pon_key not in pon_groups:
                is_epon = _is_epon_olt(olt, onu)
                olt_pfx = 'epon-olt' if is_epon else 'gpon-olt'
                pon_groups[pon_key] = {
                    'olt': olt, 'frame': onu.frame, 'slot': onu.slot, 'port': onu.port,
                    'is_epon': is_epon,
                    'interface': f"{olt_pfx}_{onu.frame}/{onu.slot}/{onu.port}",
                    'total': 0, 'offline': [], 'signal_drop': [], 'recovery': [],
                }
            pon_groups[pon_key]['total'] += 1

            # ─── Check offline/dyinggasp/los (with 2-sample debounce) ───
            if onu.status in ('offline', 'dyinggasp', 'los') and rule.check_offline:
                hist = AlertHistory.query.filter_by(
                    onu_id=onu.id, alert_type=onu.status
                ).first()

                already_alerted_recently = (
                    hist and hist.last_alert_at
                    and hist.last_alert_at > now - timedelta(hours=2)
                )

                if not already_alerted_recently:
                    if hist and hist.first_seen_at:
                        # Second+ detection — check if debounce period passed
                        debounce_seconds = 120  # 2 minutes
                        elapsed = (now - hist.first_seen_at).total_seconds()
                        # The fault must ALSO be confirmed by a NEWER data
                        # sample: onu.last_seen is stamped by every sync that
                        # saw this ONU. A single bad sync reading (transient
                        # dying-gasp, stale SNMP status) otherwise fires an
                        # alert purely from wall-clock time while the ONU was
                        # only "down" in one sample — and the next sync would
                        # immediately produce a bogus recovery alert too.
                        confirmed = bool(
                            onu.last_seen and onu.last_seen > hist.first_seen_at
                        )
                        if elapsed >= debounce_seconds and confirmed:
                            # Debounce passed — fire alert
                            pon_groups[pon_key]['offline'].append(onu)
                            hist.last_value = onu.status
                            hist.last_alert_at = now

                            from models import UptimeLog
                            db.session.add(UptimeLog(
                                onu_id=onu.id, olt_id=olt.id,
                                old_status='online', new_status=onu.status,
                                changed_at=now
                            ))
                        # else: within debounce window or awaiting a confirming
                        # sync sample — wait for next check
                    else:
                        # First detection — record but don't fire yet.
                        # last_alert_at sentinel marks "never fired" so the
                        # recovery path can tell a real fired alert apart
                        # from a debounce-only record (default=now() would
                        # make recovery fire without a fault alert).
                        if hist:
                            hist.first_seen_at = now
                            hist.last_value = onu.status
                        else:
                            db.session.add(AlertHistory(
                                onu_id=onu.id, alert_type=onu.status,
                                last_value=onu.status, first_seen_at=now,
                                last_alert_at=datetime(2000, 1, 1),
                            ))

            # ─── Check recovery (was offline, now online) ───
            elif onu.status == 'online':
                recent_offline = AlertHistory.query.filter_by(
                    onu_id=onu.id
                ).filter(
                    AlertHistory.alert_type.in_(['offline', 'dyinggasp', 'los'])
                ).filter(
                    AlertHistory.last_alert_at > now - timedelta(hours=6)
                ).first()

                # Only treat as a recovery when the fault alert actually
                # fired (last_alert_at stamped AFTER first_seen_at with a
                # real timestamp — the never-fired sentinel is year 2000).
                fired_alert = recent_offline and (
                    recent_offline.first_seen_at is None
                    or (
                        recent_offline.last_alert_at
                        - recent_offline.first_seen_at
                    ).total_seconds() > 5
                )

                if fired_alert:
                    pon_groups[pon_key]['recovery'].append(onu)
                    recent_offline.last_alert_at = now - timedelta(hours=24)
                    recent_offline.first_seen_at = None  # reset for next cycle

                    from models import UptimeLog
                    db.session.add(UptimeLog(
                        onu_id=onu.id, olt_id=olt.id,
                        old_status='offline', new_status='online',
                        changed_at=now
                    ))

                    # Auto-resolve old offline notifications for this ONU
                    old_notifs = Notification.query.filter_by(
                        onu_id=onu.id, resolved=False
                    ).filter(
                        Notification.category.in_(['offline', 'dyinggasp', 'los', 'offline_batch', 'dyinggasp_batch', 'los_batch'])
                    ).all()
                    for n in old_notifs:
                        n.resolved = True
                        n.resolved_at = now
                        n.is_read = True

                else:
                    # ONU online, no recent offline — clean up any stale AlertHistory
                    stale = AlertHistory.query.filter_by(
                        onu_id=onu.id
                    ).filter(
                        AlertHistory.alert_type.in_(['offline', 'dyinggasp', 'los'])
                    ).filter(
                        AlertHistory.first_seen_at.isnot(None)
                    ).filter(
                        AlertHistory.last_alert_at <= now - timedelta(hours=2)
                    ).all()
                    for s in stale:
                        s.first_seen_at = None  # reset debounce (ONU recovered before alert fired)

            # ─── Check RX power degradation (use ONU RX, not OLT RX) ───
            if onu.onu_rx_power is not None and rule.check_rx_power and onu.status == 'online':
                _check_rx_power_batched(onu, olt, rule, now, pon_key, pon_groups)

            # ─── Check unconfigured ───
            if not onu.name or onu.name in ('Unnamed', ''):
                _handle_unconfigured_alert(onu, olt, rule, now, notifications_to_create, alerts_to_send)
            else:
                # ONU has a name — auto-resolve any existing unconfigured notification
                old_unconfig = Notification.query.filter_by(
                    onu_id=onu.id, category='unconfigured', resolved=False
                ).all()
                for n in old_unconfig:
                    n.resolved = True
                    n.resolved_at = now
                    n.is_read = True

    # ─── Build batched alerts from PON groups ───
    for pon_key, group in pon_groups.items():
        olt = group['olt']
        interface = group.get('interface', f"gpon-olt_1/{group['slot']}/{group['port']}")
        total = group['total']

        offline_onus = group['offline']
        if offline_onus:
            _build_offline_batch(olt, interface, offline_onus, total, now,
                                 notifications_to_create, alerts_to_send, force_send)

        drop_onus = group['signal_drop']
        if drop_onus:
            _build_signal_drop_batch(olt, interface, drop_onus, total, now,
                                     notifications_to_create, alerts_to_send, force_send)

        recovery_onus = group['recovery']
        if recovery_onus:
            _build_recovery_batch(olt, interface, recovery_onus, total, now,
                                  notifications_to_create, recovery_to_send)

    # ─── ODP outage correlation (Fase 2) ───
    # If ≥N ONUs in the same ODP are down simultaneously, emit ONE "kemungkinan
    # gangguan di ODP X" alert instead of individual ONU alerts. N is configurable
    # via SystemConfig `odp_outage_threshold` (default 3).
    _check_odp_outages(olts, now, notifications_to_create, alerts_to_send, force_send)

    # ─── Integrasi: kesehatan router MikroTik (data dari link poller) ───
    try:
        from integration_health import check_mikrotik_health
        check_mikrotik_health(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] mikrotik health check failed: {e}")
    try:
        from integration_health import check_snmp_devices
        check_snmp_devices(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] snmp device check failed: {e}")
    try:
        from snmp_alerts import check_snmp_thresholds
        check_snmp_thresholds(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] snmp threshold check failed: {e}")
    try:
        from flow_anomaly import check_flow_anomalies
        check_flow_anomalies(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] flow anomaly check failed: {e}")
    try:
        from mikrotik_security import check_security
        check_security(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] mikrotik security check failed: {e}")
    try:
        from rx_anomaly import check_rx_anomalies
        check_rx_anomalies(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] rx anomaly check failed: {e}")
    try:
        from server_health import check_server_health
        check_server_health(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] server health check failed: {e}")
    try:
        from acs_correlate import check_acs_service
        check_acs_service(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] native ACS check failed: {e}")
    try:
        from downdetector import check_down_detector
        check_down_detector(now, notifications_to_create, alerts_to_send)
    except Exception as e:
        logger.warning(f"[ALERT] down detector check failed: {e}")

    # ─── Check unregistered ONUs via Telnet (show pon onu uncfg — ZTE CLI only) ───
    for olt in olts:
        if not olt.cli_enabled:
            continue
        if (olt.vendor or 'zte').lower() != 'zte':
            # collect_unregistered_onus() sends ZTE-specific CLI commands —
            # non-ZTE adapters have no unregistered-ONU scan yet.
            continue
        try:
            from snmp_collector import create_cli_collector
            tc = create_cli_collector(olt)
            unregistered = tc.collect_unregistered_onus()
            if unregistered:
                _build_unregistered_alert(olt, unregistered, now,
                                          notifications_to_create, alerts_to_send, force_send)
            else:
                # No unregistered ONUs — auto-resolve existing unconfig notifications
                stale = Notification.query.filter_by(
                    olt_id=olt.id, category='unconfig', resolved=False
                ).all()
                for n in stale:
                    n.resolved = True
                    n.resolved_at = now
                    n.is_read = True
        except Exception as e:
            logger.error(f"[ALERT] Unregistered check failed for {olt.name}: {e}")

    # ─── Create notifications (respect notify_bell flag) ───
    if notifications_to_create:
        if rule.notify_bell:
            for notif_data in notifications_to_create:
                notif = Notification(**notif_data)
                db.session.add(notif)
            logger.info(f"[ALERT] Created {len(notifications_to_create)} notifications")
        else:
            logger.info(f"[ALERT] Bell notifications skipped (disabled in rule): {len(notifications_to_create)} suppressed")

    # ─── Auto-cleanup: delete old read/resolved notifications (>7 days) ───
    try:
        cutoff = now - timedelta(days=7)
        old_notifs = Notification.query.filter(
            Notification.is_read == True
        ).filter(
            Notification.created_at < cutoff
        ).all()
        for n in old_notifs:
            db.session.delete(n)
        if old_notifs:
            logger.info(f"[ALERT] Auto-cleanup: removed {len(old_notifs)} old notifications (>7d)")
    except Exception as e:
        logger.debug(f"[ALERT] Auto-cleanup error: {e}")

    # Always commit — AlertHistory updates need to persist even if no new notifications
    db.session.commit()

    # ─── Push real-time alert to WebSocket clients ───
    if notifications_to_create or recovery_to_send:
        try:
            from ws_bridge import ws_broadcast_dashboard
            for notif_data in notifications_to_create:
                ws_broadcast_dashboard('alert', {
                    'type': 'new_alert',
                    'severity': notif_data.get('severity', 'info'),
                    'category': notif_data.get('category', 'status'),
                    'title': notif_data.get('title', ''),
                    'olt_id': notif_data.get('olt_id'),
                    'onu_id': notif_data.get('onu_id'),
                })
            for rec in recovery_to_send:
                ws_broadcast_dashboard('alert', {
                    'type': 'recovery',
                    'severity': rec.get('severity', 'info'),
                    'category': rec.get('type', 'recovery'),
                    'title': rec.get('title', ''),
                    'olt_name': rec.get('olt_name'),
                    'is_recovery': True,
                })
        except Exception as e:
            logger.debug(f"[ALERT] WS broadcast failed (server may be down): {e}")

    # ─── Send external alerts ───
    if alerts_to_send:
        _send_external_alerts(alerts_to_send, rule)

    if recovery_to_send:
        _send_external_alerts(recovery_to_send, rule)

    # ─── Fase 4: eskalasi insiden yang belum diterima + pengingat TTR ───
    try:
        from escalation import check_escalations
        check_escalations({o.id for o in olts}, now)
    except Exception as e:
        logger.warning(f"[ALERT] escalation check failed: {e}")


# ─── Batch builders ───

def _build_offline_batch(olt, interface, offline_onus, total_onus, now,
                         notifications, alerts, force_send=False):
    """Build a batched offline alert for a PON port."""
    from models import Notification

    affected = len(offline_onus)
    statuses = {}
    for onu in offline_onus:
        s = onu.status
        if s not in statuses:
            statuses[s] = []
        statuses[s].append(onu)

    if 'dyinggasp' in statuses:
        primary = 'dyinggasp'
    elif 'los' in statuses:
        primary = 'los'
    else:
        primary = 'offline'

    onu_lines = []
    for onu in offline_onus:
        rx = f"{onu.onu_rx_power:.2f} dBm" if onu.onu_rx_power is not None else 'N/A'
        onu_lines.append(f"  • {onu.name or onu.serial_number or onu.onu_id_str} — {onu.status.upper()} (RX: {rx})")

    if affected == 1:
        onu = offline_onus[0]
        customer = ''
        if onu.odp_port and onu.odp_port.customer_name:
            customer = onu.odp_port.customer_name
        elif onu.odp_port and onu.odp_port.odp:
            customer = onu.odp_port.odp.name
        title = f"ONU {onu.status.upper()}: {onu.name or onu.serial_number}"
        message = (
            f"{'🔴' if onu.status == 'los' else '⚡' if onu.status == 'dyinggasp' else '⚫'} ONU {onu.status.upper()}\n\n"
            f"ONU: {onu.onu_id_str}\n"
            f"Name: {onu.name or 'N/A'}\n"
            f"Serial: {onu.serial_number or 'N/A'}\n"
        )
        if customer:
            message += f"Pelanggan: {customer}\n"
        message += (
            f"Status: {_friendly_down_reason(onu.status)}\n"
            f"RX ONU: {f'{onu.onu_rx_power:.2f} dBm' if onu.onu_rx_power is not None else 'N/A'}\n"
            f"Distance: {f'{onu.distance} m' if onu.distance else 'N/A'}\n"
            f"OLT: {olt.name} ({olt.ip_address})\n"
            f"Interface: {interface}\n\n"
            f"🕒 {_fmt_time(now)}"
        )
        category = onu.status
    else:
        title = f"⚠️ {affected} ONU OFFLINE — {olt.name}"
        message = (
            f"⚠️ {affected} ONU OFFLINE ⚠️\n\n"
            f"OLT: {olt.name} ({olt.ip_address})\n"
            f"Interface: {interface}\n"
            f"Impact: {affected} dari {total_onus} Pelanggan\n\n"
            f"ONU Terdampak:\n" + "\n".join(onu_lines[:15])
        )
        if affected > 15:
            message += f"\n  ... dan {affected - 15} lainnya"
        message += f"\n\n🕒 Waktu: {_fmt_time(now)}"
        category = f'{primary}_batch'

    existing = Notification.query.filter_by(
        olt_id=olt.id, category=category, is_read=False
    ).first()

    if existing:
        existing.created_at = now
        existing.message = message
    else:
        notifications.append({
            'olt_id': olt.id,
            'onu_id': offline_onus[0].id if affected == 1 else None,
            'severity': 'critical' if primary == 'dyinggasp' else 'warning',
            'category': category,
            'title': title,
            'message': message,
            'target_roles': '',
            'target_type': 'onu' if affected == 1 else 'pon',
            'target_id': offline_onus[0].id if affected == 1 else None,
        })

    if not existing or force_send:
        alerts.append({
            'type': 'offline_batch' if affected > 1 else primary,
            'severity': 'critical' if primary == 'dyinggasp' else 'warning',
            'title': title,
            'message': message,
            'olt_name': olt.name,
            'olt_ip': olt.ip_address, 'olt_id': olt.id,
            'onu_ids': [o.id for o in offline_onus],
            'interface': interface,
            'affected': affected,
            'total': total_onus,
            'is_recovery': False,
        })


def _build_signal_drop_batch(olt, interface, drop_onus, total_onus, now,
                              notifications, alerts, force_send=False):
    """Build a batched signal drop alert for a PON port."""
    from models import Notification

    affected = len(drop_onus)
    avg_drop = sum(d['drop'] for d in drop_onus) / affected if affected else 0

    odp_name = ''
    for d in drop_onus:
        if d['onu'].odp_port and d['onu'].odp_port.odp:
            odp_name = d['onu'].odp_port.odp.name
            break

    if affected == 1:
        d = drop_onus[0]
        onu = d['onu']
        customer = ''
        if onu.odp_port and onu.odp_port.customer_name:
            customer = onu.odp_port.customer_name
        title = f"📉 Signal Drop: {onu.name or onu.serial_number}"
        message = (
            f"📉 PENURUNAN SINYAL\n\n"
            f"ONU: {onu.onu_id_str}\n"
            f"Name: {onu.name or 'N/A'}\n"
            f"Serial: {onu.serial_number or 'N/A'}\n"
        )
        if customer:
            message += f"Pelanggan: {customer}\n"
        message += (
            f"RX ONU: {d['current']:.2f} dBm (sebelumnya {d['previous']:.2f} dBm)\n"
            f"Drop: ⬇️ {d['drop']:.2f} dB\n"
            f"Distance: {f'{onu.distance} m' if onu.distance else 'N/A'}\n"
            f"OLT: {olt.name} ({olt.ip_address})\n"
            f"Interface: {interface}\n\n"
            f"🕒 {_fmt_time(now)}"
        )
        category = 'rx_power'
    else:
        title = f"⚠️ MAJOR SIGNAL DROP — {olt.name}"
        odp_line = f"ODP: {odp_name}\n" if odp_name else ''
        message = (
            f"⚠️ MAJOR SIGNAL DROP ⚠️\n\n"
            f"OLT: {olt.name} ({olt.ip_address})\n"
            f"Interface: {interface}\n"
            f"{odp_line}"
            f"Impact: {affected} dari {total_onus} Pelanggan\n"
            f"Tingkat Drop: ⬇️ {avg_drop:.2f} dB\n\n"
            f"⚠️ Indikasi: Terjadi peluruhan sinyal massal. Segera periksa jalur distribusi!\n\n"
            f"🕒 Waktu: {_fmt_time(now)}"
        )
        category = 'signal_drop_batch'

    existing = Notification.query.filter_by(
        olt_id=olt.id, category=category, is_read=False
    ).first()

    if existing:
        existing.created_at = now
        existing.message = message
    else:
        notifications.append({
            'olt_id': olt.id,
            'onu_id': drop_onus[0]['onu'].id if affected == 1 else None,
            'severity': 'warning',
            'category': category,
            'title': title,
            'message': message,
            'target_roles': '',
        })

    if not existing or force_send:
        alerts.append({
            'type': 'signal_drop_batch' if affected > 1 else 'rx_power',
            'severity': 'warning',
            'title': title,
            'message': message,
            'onu_ids': [d['onu'].id for d in drop_onus],
            'olt_name': olt.name,
            'olt_ip': olt.ip_address, 'olt_id': olt.id,
            'interface': interface,
            'odp_name': odp_name,
            'affected': affected,
            'total': total_onus,
            'avg_drop': avg_drop,
            'is_recovery': False,
        })


def _build_recovery_batch(olt, interface, recovery_onus, total_onus, now,
                          notifications, recovery_alerts):
    """Build a batched recovery alert for a PON port."""
    from models import Notification

    recovered = len(recovery_onus)

    odp_name = ''
    for onu in recovery_onus:
        if onu.odp_port and onu.odp_port.odp:
            odp_name = onu.odp_port.odp.name
            break

    if recovered == 1:
        onu = recovery_onus[0]
        customer = ''
        if onu.odp_port and onu.odp_port.customer_name:
            customer = onu.odp_port.customer_name
        title = f"✅ Recovery: {onu.name or onu.serial_number}"
        message = (
            f"✅ ONU KEMBALI ONLINE\n\n"
            f"ONU: {onu.onu_id_str}\n"
            f"Name: {onu.name or 'N/A'}\n"
            f"Serial: {onu.serial_number or 'N/A'}\n"
        )
        if customer:
            message += f"Pelanggan: {customer}\n"
        message += (
            f"Status: ONLINE\n"
            f"RX ONU: {f'{onu.onu_rx_power:.2f} dBm' if onu.onu_rx_power is not None else 'N/A'}\n"
            f"Distance: {f'{onu.distance} m' if onu.distance else 'N/A'}\n"
            f"OLT: {olt.name} ({olt.ip_address})\n"
            f"Interface: {interface}\n\n"
            f"🕒 {_fmt_time(now)}"
        )
        category = 'recovery'
    else:
        odp_line = f"Kawasan/ODP: {odp_name}\n" if odp_name else ''
        title = f"✅ Recovery: {recovered} ONU back online — {olt.name}"
        message = (
            f"✅ RECOVERY: GANGGUAN MASSAL SELESAI ✅\n\n"
            f"OLT: {olt.name} ({olt.ip_address})\n"
            f"{odp_line}"
            f"Interface: {interface}\n"
            f"Status: Sudah kembali online ({recovered} dari {total_onus} Pelanggan Aktif).\n\n"
            f"🕒 Waktu: {_fmt_time(now)}"
        )
        category = 'recovery_batch'

    # Dedup: check existing unread recovery notification for this OLT
    existing = Notification.query.filter_by(
        olt_id=olt.id, category=category, is_read=False, resolved=False
    ).first()

    if existing:
        existing.created_at = now
        existing.message = message
        existing.title = title
    else:
        notifications.append({
            'olt_id': olt.id,
            'onu_id': recovery_onus[0].id if recovered == 1 else None,
            'severity': 'info',
            'category': category,
            'title': title,
            'message': message,
            'target_roles': '',
        })

    recovery_alerts.append({
        'type': 'recovery_batch' if recovered > 1 else 'recovery',
        'onu_ids': [o.id for o in recovery_onus],
        'severity': 'info',
        'title': title,
        'message': message,
        'olt_name': olt.name,
        'olt_ip': olt.ip_address, 'olt_id': olt.id,
        'interface': interface,
        'odp_name': odp_name,
        'affected': recovered,
        'total': total_onus,
        'is_recovery': True,
    })


# ─── RX power check (batched) ───

def _check_rx_power_batched(onu, olt, rule, now, pon_key, pon_groups):
    """Check RX power degradation and add to PON group if affected.
    Uses ONU RX Power (onu_rx_power, OID .10) — what ONU receives from OLT."""
    from models import db, AlertHistory

    rx = onu.onu_rx_power
    if rx is None:
        return

    # Check absolute threshold
    if rx < rule.rx_threshold:
        recent = AlertHistory.query.filter_by(
            onu_id=onu.id, alert_type='rx_power_low'
        ).filter(
            AlertHistory.last_alert_at > now - timedelta(hours=2)
        ).first()

        if not recent:
            pon_groups[pon_key]['signal_drop'].append({
                'onu': onu,
                'current': rx,
                'previous': rule.rx_threshold,
                'drop': rule.rx_threshold - rx,
            })
            hist = AlertHistory.query.filter_by(onu_id=onu.id, alert_type='rx_power_low').first()
            if hist:
                hist.last_value = str(rx)
                hist.last_alert_at = now
            else:
                db.session.add(AlertHistory(onu_id=onu.id, alert_type='rx_power_low', last_value=str(rx)))

    # Check change threshold (compare with last recorded value)
    last = AlertHistory.query.filter_by(onu_id=onu.id, alert_type='rx_power_change').first()
    if last and last.last_value:
        try:
            prev_rx = float(last.last_value)
            change = prev_rx - rx  # positive = signal dropped
            if change >= rule.rx_change_threshold:
                recent = AlertHistory.query.filter_by(
                    onu_id=onu.id, alert_type='rx_power_drop'
                ).filter(
                    AlertHistory.last_alert_at > now - timedelta(hours=2)
                ).first()

                if not recent:
                    pon_groups[pon_key]['signal_drop'].append({
                        'onu': onu,
                        'current': rx,
                        'previous': prev_rx,
                        'drop': change,
                    })
                    hist = AlertHistory.query.filter_by(onu_id=onu.id, alert_type='rx_power_drop').first()
                    if hist:
                        hist.last_value = str(rx)
                        hist.last_alert_at = now
                    else:
                        db.session.add(AlertHistory(onu_id=onu.id, alert_type='rx_power_drop', last_value=str(rx)))
        except (ValueError, TypeError):
            pass

    # Always update last recorded RX value
    rx_history = AlertHistory.query.filter_by(onu_id=onu.id, alert_type='rx_power_change').first()
    if rx_history:
        rx_history.last_value = str(rx)
        rx_history.last_alert_at = now
    else:
        db.session.add(AlertHistory(onu_id=onu.id, alert_type='rx_power_change', last_value=str(rx)))


# ─── Unconfigured alert (kept individual) ───

def _handle_unconfigured_alert(onu, olt, rule, now, notifications, alerts):
    """Handle unconfigured ONU alerts."""
    from models import db, AlertHistory, Notification

    if onu.status not in ('online',):
        return

    recent = AlertHistory.query.filter_by(
        onu_id=onu.id, alert_type='unconfigured'
    ).filter(
        AlertHistory.last_alert_at > now - timedelta(hours=6)
    ).first()
    if recent:
        return

    title = f"Unconfigured ONU: {onu.serial_number or onu.onu_id_str}"
    message = (
        f"OLT: {olt.name} ({olt.ip_address})\n"
        f"ONU: {onu.onu_id_str}\n"
        f"Serial: {onu.serial_number or 'N/A'}\n"
        f"Status: {onu.status.upper()}\n"
        f"Note: ONU is online but has no name/description configured"
    )

    existing = Notification.query.filter_by(
        onu_id=onu.id, category='unconfigured', is_read=False
    ).first()

    if existing:
        existing.created_at = now
        existing.message = message
    else:
        notifications.append({
            'olt_id': olt.id,
            'onu_id': onu.id,
            'severity': 'warning',
            'category': 'unconfigured',
            'title': title,
            'message': message,
            'target_roles': '',
        })

    history = AlertHistory.query.filter_by(onu_id=onu.id, alert_type='unconfigured').first()
    if history:
        history.last_alert_at = now
    else:
        db.session.add(AlertHistory(onu_id=onu.id, alert_type='unconfigured', last_value=''))

    if not existing:
        alerts.append({
            'type': 'unconfigured',
            'severity': 'warning',
            'title': title,
            'message': message,
            'olt_name': olt.name, 'olt_id': olt.id, 'onu_ids': [onu.id],
            'is_recovery': False,
        })


# ─── ODP outage correlation (Fase 2) ───

def _friendly_down_reason(status):
    """Friendly label for ONU down reason (id)."""
    return {
        'los': 'LOS — hilang sinyal optik',
        'dyinggasp': 'Dying Gasp — listrik mati',
        'offline': 'Offline — tidak merespons',
    }.get(status, status or 'Unknown')


def _deep_link_url(target_type, target_id):
    """Build a clickable deep-link URL to the target page in the NMS frontend."""
    if not target_type or not target_id:
        return ''
    from models import SystemConfig
    cfg = {c.key: c.value for c in SystemConfig.query.all()}
    base = (cfg.get('base_url') or 'https://salfanet.id').rstrip('/')
    # Real SPA routes (BrowserRouter under /dashboard) — the old '#/onu/..'
    # links landed on the login redirect instead of the target page.
    routes = {
        'olt': f'/dashboard/settings/olts/{target_id}/config',
        'onu': f'/dashboard/onus/{target_id}',
        'odp': f'/dashboard/ftth?tab=odp&odp={target_id}',
        'odc': f'/dashboard/ftth?tab=odc&odc={target_id}',
        'jc': f'/dashboard/ftth?tab=jc&jc={target_id}',
        'otb': f'/dashboard/ftth?tab=otb&otb={target_id}',
        'pon': f'/dashboard/onus?pon={target_id}',
        'incident': f'/dashboard/incidents/{target_id}',
        'mikrotik': '/dashboard/settings/mikrotik',
        'mt_sec': '/dashboard/devices?tab=security',
    }
    path = routes.get(target_type)
    return f'{base}{path}' if path else ''


def _inject_deep_link(alerts):
    """Append a 'Lihat detail: <url>' line to each alert message that has a target."""
    for a in alerts:
        url = _deep_link_url(a.get('target_type'), a.get('target_id'))
        if url and url not in (a.get('message') or ''):
            a['message'] = (a.get('message') or '') + f"\n🔗 Lihat detail: {url}"
        inc_url = _deep_link_url('incident', a.get('incident_id'))
        if inc_url and inc_url not in (a.get('message') or ''):
            a['message'] = (a.get('message') or '') + f"\n🛠️ Terima & update insiden: {inc_url}"


_OUTAGE_LABEL = {'odp': 'ODP', 'odc': 'ODC', 'jc': 'JC', 'otb': 'OTB/ODF'}
_DOWN_STATUSES = ('offline', 'dyinggasp', 'los')


def _outage_settings():
    """(threshold, correlation_enabled, ratio_pct) from SystemConfig."""
    from models import SystemConfig
    keys = ['odp_outage_threshold', 'outage_correlation_enabled', 'outage_ratio_threshold']
    cfg = {c.key: c.value for c in SystemConfig.query.filter(SystemConfig.key.in_(keys)).all()}
    try:
        threshold = int(cfg.get('odp_outage_threshold') or 3)
    except (ValueError, TypeError):
        threshold = 3
    threshold = max(2, min(20, threshold))
    enabled = str(cfg.get('outage_correlation_enabled', '1')).strip().lower() not in ('0', 'false', 'off', 'no')
    try:
        ratio = int(cfg.get('outage_ratio_threshold') or 80)
    except (ValueError, TypeError):
        ratio = 80
    ratio = max(50, min(100, ratio))
    return threshold, enabled, ratio


def _classify_outage(onus):
    """Guess the cause from the down reasons: mostly DyingGasp = power cut,
    mostly LOS = fibre cut. Returns (key, line for the message)."""
    n = len(onus) or 1
    dg = sum(1 for o in onus if o.status == 'dyinggasp')
    los = sum(1 for o in onus if o.status == 'los')
    if dg * 100 >= 60 * n:
        return 'power', f"⚡ Dugaan: listrik padam ({dg}/{n} Dying Gasp) — cek PLN/adaptor dulu sebelum berangkat."
    if los * 100 >= 60 * n:
        return 'fiber', f"✂️ Dugaan: kabel putus/tertekuk ({los}/{n} LOS) — perlu dicek ke lapangan."
    return 'mixed', f"❓ Penyebab campuran (LOS {los}, Dying Gasp {dg}, offline {n - los - dg})."


def _maps_link(node):
    lat = getattr(node, 'latitude', None)
    lng = getattr(node, 'longitude', None)
    if lat is None or lng is None:
        return ''
    return f"https://maps.google.com/?q={lat},{lng}"


def _node_maintenance_scope(now=None):
    """(onu_ids, nodes) under an active node-level maintenance window
    (OTB/JC/ODC/ODP). OLT-wide windows are handled in the main loop."""
    from models import MaintenanceWindow
    from ftth_topology import collect_downstream_onus, NODE_MODELS
    if now is None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
    onu_ids, nodes = set(), set()
    try:
        rows = MaintenanceWindow.query.filter(
            MaintenanceWindow.start_time <= now, MaintenanceWindow.end_time >= now,
            MaintenanceWindow.node_type.in_(list(NODE_MODELS.keys())),
        ).all()
    except Exception as e:
        logger.debug(f"[ALERT] node maintenance lookup failed: {e}")
        return onu_ids, nodes
    for w in rows:
        if not w.node_id:
            continue
        nodes.add((w.node_type, w.node_id))
        onu_ids |= {u.id for u in collect_downstream_onus(w.node_type, w.node_id)}
    return onu_ids, nodes


def _check_odp_outages(olts, now, notifications_to_create, alerts_to_send, force_send=False):
    """Root-cause correlation for mass outages.

    ODP level (original behaviour): ≥N ONUs down on the same ODP → one ODP alert.
    With `outage_correlation_enabled` (default on) the check also climbs the
    FTTH topology (ODP → parent ODP → ODC/JC → OTB) and, when most ONUs under a
    higher node are down, sends ONE alert for that node instead of one per ODP.
    Individual ONU AlertHistory rows are marked suppressed_by='<type>_outage'.
    Open outage notifications whose node has recovered are resolved and a
    "pulih" alert is sent. Read-only on the FTTH tables — no OLT commands."""
    from collections import Counter
    from models import db, ONU, AlertHistory, Notification
    from ftth_topology import onu_leaf_nodes, ancestors, collect_downstream_onus, get_node

    threshold, enabled, ratio = _outage_settings()
    olt_by_id = {o.id: o for o in olts}
    if not olt_by_id:
        return

    down_onus = ONU.query.filter(
        ONU.olt_id.in_(list(olt_by_id.keys())),
        ONU.status.in_(_DOWN_STATUSES)
    ).all()
    maint_onus, maint_nodes = _node_maintenance_scope(now if now.tzinfo is None else now.replace(tzinfo=None))
    if maint_onus:
        down_onus = [o for o in down_onus if o.id not in maint_onus]

    anc_cache = {}
    direct_odp = {}   # odp_id -> [onu]  (ONUs on the ODP's own ports)
    covered = {}      # (type, id) -> {onu_id: onu}  (every down ONU below the node)
    for onu in down_onus:
        port = getattr(onu, 'odp_port', None)
        if port and port.odp_id:
            direct_odp.setdefault(port.odp_id, []).append(onu)
        if enabled:
            for leaf in onu_leaf_nodes(onu):
                for node in {leaf} | ancestors(leaf[0], leaf[1], anc_cache):
                    covered.setdefault(node, {})[onu.id] = onu

    qualifying = {}   # (type, id) -> {'down': [onu], 'total': int|None}
    for odp_id, onus in direct_odp.items():
        if len(onus) >= threshold:
            qualifying[('odp', odp_id)] = {'down': onus, 'total': None}
    if enabled:
        for node, by_id in covered.items():
            if len(by_id) < threshold:
                continue
            total = len({u.id for u in collect_downstream_onus(node[0], node[1])})
            if total and len(by_id) * 100 >= ratio * total:
                prev = qualifying.get(node)
                if not prev or len(by_id) >= len(prev['down']):
                    qualifying[node] = {'down': list(by_id.values()), 'total': total}

    if enabled:
        qkeys = set(qualifying)
        roots = [n for n in qualifying if not (ancestors(n[0], n[1], anc_cache) & qkeys)]
    else:
        roots = list(qualifying)
    root_set = set(roots)

    # ── Emit one alert per root node ──
    for node_type, node_id in roots:
        node = get_node(node_type, node_id)
        if node is None:
            continue
        info = qualifying[(node_type, node_id)]
        down = info['down']
        olt = Counter(o.olt_id for o in down).most_common(1)[0][0]
        olt_obj = olt_by_id.get(olt)
        tag = f"{node_type}_outage"

        for onu in down:
            for atype in _DOWN_STATUSES:
                hist = AlertHistory.query.filter_by(onu_id=onu.id, alert_type=atype).first()
                if hist and not hist.suppressed_by:
                    hist.suppressed_by = tag

        _cause, cause_line = _classify_outage(down)
        maps = _maps_link(node)
        maps_line = f"📍 Lokasi: {maps}\n" if maps else ''
        onu_list = "\n".join(
            f"  • {o.name or o.serial_number or o.onu_id_str} — {_friendly_down_reason(o.status)}"
            for o in down[:10]
        )
        if len(down) > 10:
            onu_list += f"\n  ... dan {len(down) - 10} lainnya"

        if node_type == 'odp':
            category = 'odp_outage'
            title = f"🔧 Gangguan ODP: {node.name} ({len(down)} ONU down)"
            message = (
                f"🔧 KEMUNGKINAN GANGGUAN DI ODP\n\n"
                f"ODP: {node.name}\n"
                f"OLT: {olt_obj.name if olt_obj else '?'}\n"
                f"ONU Down: {len(down)} dari total port ODP\n\n"
                f"ONU Terdampak:\n{onu_list}\n\n"
                f"⚠️ Kemungkinan gangguan pada ODP/splitter/drop cable.\n"
                f"{cause_line}\n"
                f"{maps_line}"
                f"🕒 {_fmt_time(now)}"
            )
        else:
            category = 'outage'
            label = _OUTAGE_LABEL.get(node_type, node_type.upper())
            total = info['total'] or len(down)
            pct = round(len(down) * 100 / total) if total else 100
            olt_names = sorted({olt_by_id[o.olt_id].name for o in down if o.olt_id in olt_by_id})
            odp_names = sorted({o.odp_port.odp.name for o in down
                                if getattr(o, 'odp_port', None) and o.odp_port.odp})
            odp_text = ", ".join(odp_names[:8]) + (f" (+{len(odp_names) - 8})" if len(odp_names) > 8 else '')
            title = f"🚨 Gangguan {label}: {node.name} ({len(down)} ONU down)"
            message = (
                f"🚨 KEMUNGKINAN GANGGUAN DI {label.upper()}\n\n"
                f"{label}: {node.name}\n"
                f"OLT: {', '.join(olt_names) or '?'}\n"
                f"ONU Down: {len(down)} dari {total} ONU di bawahnya ({pct}%)\n"
                f"ODP terdampak: {odp_text or '-'}\n\n"
                f"{cause_line}\n"
                f"{maps_line}\n"
                f"ONU Terdampak:\n{onu_list}\n\n"
                f"🕒 {_fmt_time(now)}"
            )

        incident_id = None
        try:
            from incidents import upsert_incident
            inc, _created = upsert_incident(node_type, node_id, node.name, category, _cause,
                                            title, olt, down, now)
            incident_id = inc.id
        except Exception as e:
            logger.warning(f"[ALERT] incident upsert failed: {e}")

        existing = Notification.query.filter_by(
            category=category, target_type=node_type, target_id=node_id, resolved=False
        ).first()
        if existing:
            existing.created_at = now
            existing.title = title
            existing.message = message
        else:
            notifications_to_create.append({
                'olt_id': olt,
                'onu_id': None,
                'severity': 'critical',
                'category': category,
                'title': title,
                'message': message,
                'target_roles': '',
                'target_type': node_type,
                'target_id': node_id,
            })

        if not existing or force_send:
            alerts_to_send.append({
                'type': category,
                'severity': 'critical',
                'title': title,
                'message': message,
                'olt_name': olt_obj.name if olt_obj else '',
                'olt_ip': olt_obj.ip_address if olt_obj else '',
                'olt_id': olt,
                'onu_ids': [o.id for o in down],
                'is_recovery': False,
                'target_type': node_type,
                'target_id': node_id,
                'cause': _cause,
                'incident_id': incident_id,
            })

        hist = AlertHistory.query.filter_by(olt_id=olt, alert_type=category).first()
        if hist:
            hist.last_alert_at = now
            hist.last_value = str(len(down))
        else:
            db.session.add(AlertHistory(
                olt_id=olt, alert_type=category,
                last_value=str(len(down)), last_alert_at=now
            ))

    # ── Resolve outage notifications whose node is no longer the root ──
    open_notifs = Notification.query.filter(
        Notification.category.in_(['odp_outage', 'outage']),
        Notification.resolved == False,  # noqa: E712
        Notification.olt_id.in_(list(olt_by_id.keys())),
    ).all()
    for n in open_notifs:
        key = (n.target_type or '', n.target_id)
        if key in root_set:
            continue
        if maint_nodes and (key in maint_nodes or ancestors(key[0], key[1], anc_cache) & maint_nodes):
            continue  # under maintenance: keep as is, no "pulih" message
        n.resolved = True
        n.resolved_at = now
        still_down = len(covered.get(key, {})) or (len(direct_odp.get(key[1], [])) if key[0] == 'odp' else 0)
        if still_down >= threshold:
            continue  # superseded by an alert on a node above it — not a recovery
        node = get_node(key[0], key[1])
        label = _OUTAGE_LABEL.get(key[0], key[0].upper())
        name = getattr(node, 'name', None) or f"#{key[1]}"
        olt = olt_by_id.get(n.olt_id)
        alerts_to_send.append({
            'type': f"{n.category}_recovery",
            'severity': 'info',
            'title': f"✅ Pulih: {label} {name}",
            'message': (
                f"✅ GANGGUAN {label.upper()} PULIH\n\n"
                f"{label}: {name}\n"
                f"OLT: {olt.name if olt else '?'}\n"
                f"ONU yang tadinya down sudah kembali online.\n"
                f"🕒 {_fmt_time(now)}"
            ),
            'olt_name': olt.name if olt else '',
            'olt_ip': olt.ip_address if olt else '',
            'olt_id': n.olt_id,
            'is_recovery': True,
            'target_type': key[0],
            'target_id': key[1],
        })

    # ── Incidents (Fase 3): merge into the node above / mark recovered ──
    def _still_down(key):
        return len(covered.get(key, {})) or (len(direct_odp.get(key[1], [])) if key[0] == 'odp' else 0)

    def _parent_root(key):
        anc = ancestors(key[0], key[1], anc_cache)
        return next((r for r in roots if r in anc), None)

    try:
        from incidents import close_stale_incidents
        def _maintained(key):
            return bool(maint_nodes) and (key in maint_nodes or bool(ancestors(key[0], key[1], anc_cache) & maint_nodes))
        close_stale_incidents(set(olt_by_id), root_set, _still_down, threshold, _parent_root, now,
                              skip=_maintained)
    except Exception as e:
        logger.warning(f"[ALERT] incident update failed: {e}")



# ─── Unregistered ONU alert (from Telnet show pon onu uncfg) ───

def _build_unregistered_alert(olt, unregistered, now, notifications, alerts, force_send=False):
    """Build alert for unregistered ONUs detected via Telnet."""
    from models import db, Notification, AlertHistory

    count = len(unregistered)

    # Dedup via AlertHistory: only send external alert once per 6 hours per OLT
    recent_alert = AlertHistory.query.filter_by(
        olt_id=olt.id, alert_type='unregistered'
    ).filter(
        AlertHistory.last_alert_at > now - timedelta(hours=6)
    ).first()

    # Build ONU list
    onu_lines = []
    for u in unregistered[:10]:
        sn = u.get('sn', '') or u.get('serial_number', '') or 'N/A'
        model = u.get('model', '') or u.get('type', '')
        iface = u.get('pon_port', '') or u.get('interface', '')
        if iface:
            olt_pfx = 'epon-olt' if u.get('is_epon') else 'gpon-olt'
            iface = f'{olt_pfx}_{iface}'
        line = f"  • {iface} — SN: {sn}"
        if model:
            line += f" ({model})"
        onu_lines.append(line)

    title = f"⚠️ {count} ONU Belum Terdaftar — {olt.name}"
    message = (
        f"⚠️ ONU BELUM TERDAFTAR ⚠️\n\n"
        f"OLT: {olt.name} ({olt.ip_address})\n"
        f"Jumlah: {count} ONU menunggu registrasi\n\n"
        f"ONU Terdeteksi:\n" + "\n".join(onu_lines)
    )
    if count > 10:
        message += f"\n  ... dan {count - 10} lainnya"
    message += f"\n\n⚠️ Indikasi: Ada ONU yang terhubung ke PON tetapi belum diregistrasi di OLT.\n"
    message += f"🕒 Waktu: {_fmt_time(now)}"

    # Dedup: check existing unread notification with same title
    existing = Notification.query.filter_by(
        olt_id=olt.id, category='unconfig', is_read=False
    ).first()

    if existing:
        existing.created_at = now
        existing.message = message
        existing.title = title
    else:
        notifications.append({
            'olt_id': olt.id,
            'onu_id': None,
            'severity': 'warning',
            'category': 'unconfig',
            'title': title,
            'message': message,
            'target_roles': '',
        })

    # Only send external alert if:
    # - force_send (manual recheck) OR
    # - no recent AlertHistory entry (not sent in last 6 hours)
    should_send = force_send or not recent_alert
    if should_send:
        alerts.append({
            'type': 'unconfig',
            'severity': 'warning',
            'title': title,
            'message': message,
            'olt_name': olt.name,
            'olt_ip': olt.ip_address, 'olt_id': olt.id,
            'affected': count,
            'is_recovery': False,
        })

        # Only update AlertHistory when alert is actually sent — prevents 6h timer reset
        hist = AlertHistory.query.filter_by(olt_id=olt.id, alert_type='unregistered').first()
        if hist:
            hist.last_alert_at = now
            hist.last_value = str(count)
        else:
            db.session.add(AlertHistory(olt_id=olt.id, alert_type='unregistered', last_value=str(count), last_alert_at=now))


# ─── External alert senders ───

def _send_external_alerts(alerts, rule=None):
    """Send batched alerts to Telegram, WhatsApp (third-party), and WhatsApp Native.
    Respects rule.notify_telegram, rule.notify_whatsapp, rule.notify_whatsapp_native flags."""
    from models import BotConfig

    # Inject deep-link URLs before sending (Fase 2)
    _inject_deep_link(alerts)

    def find_config(bot_type):
        c = BotConfig.query.filter_by(bot_type=bot_type, enabled=True).first()
        if not c:
            logger.warning(f"[ALERT] No {bot_type} config found — skipping")
        return c

    logger.info(f"[ALERT] Sending external alerts: count={len(alerts)}")

    if rule and not rule.notify_telegram:
        logger.info("[ALERT] Telegram: skipped (disabled in rule)")
    else:
        telegram_config = find_config('telegram')
        if telegram_config and telegram_config.bot_token and telegram_config.chat_id:
            logger.info(f"[ALERT] Telegram: chat_id={telegram_config.chat_id}")
            _send_telegram(telegram_config, alerts)
        else:
            logger.info("[ALERT] Telegram: skipped (no valid config)")

    if rule and not rule.notify_whatsapp:
        logger.info("[ALERT] WhatsApp: skipped (disabled in rule)")
    else:
        whatsapp_config = find_config('whatsapp')
        if whatsapp_config and whatsapp_config.api_url:
            logger.info(f"[ALERT] WhatsApp: target={whatsapp_config.phone_number}, url={whatsapp_config.api_url}")
            _send_whatsapp(whatsapp_config, alerts)
        else:
            logger.info("[ALERT] WhatsApp: skipped (no valid config)")

    if rule and not rule.notify_whatsapp_native:
        logger.info("[ALERT] WA Native: skipped (disabled in rule)")
    else:
        native_config = find_config('whatsapp_native')
        if native_config and native_config.api_url:
            logger.info(f"[ALERT] WA Native: target={native_config.phone_number}, url={native_config.api_url}")
            _send_whatsapp_native(native_config, alerts)
        else:
            logger.info("[ALERT] WA Native: skipped (no valid config)")

    if rule and not rule.notify_push:
        logger.info("[ALERT] WebPush: skipped (disabled in rule)")
    else:
        try:
            from push_service import send_push_alerts
            r = send_push_alerts(alerts)
            logger.info(f"[ALERT] WebPush: sent={r['sent']} failed={r['failed']} removed={r['removed']}")
        except Exception as e:
            logger.warning(f"[ALERT] WebPush failed: {e}")

    # Send to technicians with receive_alerts permission and phone number
    _send_technician_alerts(alerts)


def _technician_recipients(alerts):
    """{user: [alert, ...]} for WA to technicians (Fase 2 routing).

    Teknisi dengan wilayah (TechnicianArea) hanya menerima alert wilayahnya
    (atau ONU yang ditugaskan ke mereka). Teknisi tanpa wilayah (admin/NOC)
    menerima semua alert seperti sebelumnya. Alert yang tidak punya lokasi di topologi FTTH
    (SNMP, MikroTik, keamanan: bersifat info) dikirim ke SEMUA teknisi terdaftar. Bila sebuah alert tidak cocok
    dengan wilayah mana pun dan tidak ada teknisi tanpa wilayah, alert dikirim
    ke semua teknisi supaya tidak hilang. Hasil routing dicatat di
    alert['assigned_user_ids']."""
    from models import User
    from alert_routing import load_areas, route_alert, alert_levels
    users = User.query.filter(User.phone != None, User.phone != '', User.is_super_admin == False).all()  # noqa: E711,E712
    technicians = [u for u in users if u.role and u.role.has_permission('receive_alerts')]
    if not technicians:
        return {}
    eligible = {u.id: u for u in technicians}
    try:
        idx = load_areas()
    except Exception as e:  # table missing / DB issue → old behaviour
        logger.warning(f"[ALERT] technician areas unavailable: {e}")
        idx = {}
    from alert_routing import alert_scope
    scope_all = alert_scope() == 'all'
    with_area = {a.user_id for rows in idx.values() for a in rows}
    noc = [u for u in technicians if u.id not in with_area]
    out = {}
    for alert in alerts:
        try:
            located = bool(alert_levels(alert))
        except Exception:
            located = True
        if scope_all:
            # Mode "semua teknisi" (default): semua alert ke semua teknisi terdaftar. Hasil routing
            # wilayah tetap dicatat di assigned_user_ids (dipakai insiden sebagai penanggung jawab).
            try:
                alert['assigned_user_ids'] = [u.id for u in route_alert(alert, idx, eligible)] if located else []
            except Exception:
                alert['assigned_user_ids'] = []
            for u in technicians:
                out.setdefault(u, []).append(alert)
            continue
        if not located:
            # Alert info yang tidak terkait wilayah FTTH (perangkat SNMP/MikroTik, keamanan, dsb.)
            # → semua teknisi terdaftar, bukan hanya yang tanpa wilayah.
            alert['assigned_user_ids'] = []
            for u in technicians:
                out.setdefault(u, []).append(alert)
            continue
        routed = route_alert(alert, idx, eligible)
        alert['assigned_user_ids'] = [u.id for u in routed]
        targets = list(routed)
        for u in noc:
            if u not in targets:
                targets.append(u)
        if not targets:
            targets = list(technicians)
        for u in targets:
            out.setdefault(u, []).append(alert)
    _record_incident_assignees(alerts)
    return out


def _record_incident_assignees(alerts):
    """Store who an incident was routed to (Fase 3)."""
    try:
        from models import db, Incident
        changed = False
        for a in alerts:
            if a.get('incident_id') and a.get('assigned_user_ids'):
                inc = db.session.get(Incident, a['incident_id'])
                if inc and not inc.assigned_user_ids:
                    inc.assigned_user_ids = ','.join(str(i) for i in a['assigned_user_ids'])
                    changed = True
        if changed:
            db.session.commit()
    except Exception as e:
        logger.warning(f"[ALERT] incident assignee update failed: {e}")


def _wa_send(phone, text, label='', wa_gw=None, gateway_url=None):
    """Kirim satu pesan WA ke satu nomor: WA Gateway (pihak ketiga) dulu,
    lalu WA Native. Return True bila terkirim."""
    from models import BotConfig
    from services_wa import send_whatsapp_gateway
    if wa_gw is None:
        wa_gw = BotConfig.query.filter_by(bot_type='whatsapp', enabled=True).first()
    if gateway_url is None:
        wa_native = BotConfig.query.filter_by(bot_type='whatsapp_native', enabled=True).first()
        gateway_url = (wa_native.api_url if wa_native and wa_native.api_url else 'http://localhost:3000').rstrip('/')
    phone = (phone or '').strip()
    if not phone:
        return False
    try:
        if wa_gw and wa_gw.api_url:
            ok, detail = send_whatsapp_gateway(wa_gw, text, phone_override=phone)
            if ok:
                logger.info(f"[ALERT] Technician WA (gateway) sent: {label} -> {phone} ({detail})")
                return True
            logger.warning(f"[ALERT] Technician WA (gateway) failed: {label} -> {phone}: {detail}")
        payload = json.dumps({'phone': phone, 'message': text}).encode('utf-8')
        req = urllib.request.Request(f'{gateway_url}/send', data=payload,
                                     headers={'Content-Type': 'application/json'})
        resp = urllib.request.urlopen(req, timeout=15)
        if resp.status in (200, 201):
            logger.info(f"[ALERT] Technician WA sent: {label} -> {phone}, status={resp.status}")
            return True
        logger.error(f"[ALERT] Technician WA error: {label} -> {phone}, status={resp.status}")
    except Exception as e:
        logger.error(f"[ALERT] Technician WA failed: {label} -> {phone}, error={e}")
    return False


def _send_technician_alerts(alerts):
    """Send alert notifications to technician users (role has 'receive_alerts' perm) with phone numbers."""
    try:
        by_user = _technician_recipients(alerts)
        if not by_user:
            logger.info("[ALERT] No technicians with phone found")
            return

        logger.info(f"[ALERT] Sending to {len(by_user)} technician(s)")

        from models import BotConfig, User
        wa_gw = BotConfig.query.filter_by(bot_type='whatsapp', enabled=True).first()
        wa_native = BotConfig.query.filter_by(bot_type='whatsapp_native', enabled=True).first()
        gateway_url = (wa_native.api_url if wa_native and wa_native.api_url else 'http://localhost:3000').rstrip('/')

        names = {}

        def _assignee_line(a):
            ids = a.get('assigned_user_ids') or []
            if not ids:
                return ''
            for uid in ids:
                if uid not in names:
                    u = db_get_user(uid)
                    names[uid] = (u.full_name or u.username) if u else f'#{uid}'
            return "\n👷 Penanggung jawab: " + ", ".join(names[i] for i in ids)

        def db_get_user(uid):
            from models import db
            return db.session.get(User, uid)

        for tech, tech_alerts in by_user.items():
            phone = (tech.phone or '').strip()
            if not phone:
                continue
            text = "\n\n━━━━━━━━━━━\n\n".join(a['message'] + _assignee_line(a) for a in tech_alerts)
            _wa_send(phone, text, label=tech.username, wa_gw=wa_gw, gateway_url=gateway_url)
    except Exception as e:
        logger.error(f"[ALERT] _send_technician_alerts failed: {e}")


def _send_telegram(config, alerts):
    """Send alerts to Telegram bot."""
    try:
        messages = [a['message'] for a in alerts]
        text = "\n\n━━━━━━━━━━━\n\n".join(messages)
        if len(text) > 4000:
            for i in range(0, len(text), 4000):
                _send_telegram_single(config, text[i:i+4000])
        else:
            _send_telegram_single(config, text)
        logger.info(f"[ALERT] Telegram: sent {len(alerts)} alerts")
    except Exception as e:
        logger.error(f"[ALERT] Telegram send failed: {e}")


def _send_telegram_single(config, text):
    """Send a single message to Telegram."""
    url = f"https://api.telegram.org/bot{config.bot_token}/sendMessage"
    payload = json.dumps({
        'chat_id': config.chat_id,
        'text': text,
        'parse_mode': 'Markdown',
    }).encode('utf-8')
    req = urllib.request.Request(url, data=payload, headers={'Content-Type': 'application/json'})
    resp = urllib.request.urlopen(req, timeout=10)
    return resp.status == 200


def _send_whatsapp(config, alerts):
    """Send alerts to WhatsApp third-party gateway API (Fonnte, Wablas, MPWA, Starsender, etc.)."""
    try:
        from services_wa import send_whatsapp_gateway
        text = "\n\n━━━━━━━━━━━\n\n".join(a['message'] for a in alerts)
        logger.info(f"[ALERT] WA send: target={config.phone_number}, url={config.api_url}, msg_len={len(text)}")
        ok, detail = send_whatsapp_gateway(config, text)
        if ok:
            logger.info(f"[ALERT] WhatsApp: sent {len(alerts)} alerts, target={config.phone_number} ({detail})")
        else:
            logger.error(f"[ALERT] WhatsApp error: target={config.phone_number} — {detail}")
    except Exception as e:
        logger.error(f"[ALERT] WhatsApp send failed: {e}, target={getattr(config, 'phone_number', '')}")


def _send_whatsapp_native(config, alerts):
    """Send alerts to native WhatsApp gateway (Baileys)."""
    try:
        text = "\n\n━━━━━━━━━━━\n\n".join(a['message'] for a in alerts)
        gateway_url = 'http://localhost:3000'
        phone = config.phone_number

        logger.info(f"[ALERT] WA Native send: target={phone}, url={gateway_url}, msg_len={len(text)}")

        payload = json.dumps({'phone': phone, 'message': text}).encode('utf-8')
        headers = {'Content-Type': 'application/json'}

        req = urllib.request.Request(
            f'{gateway_url}/send',
            data=payload,
            headers=headers,
        )
        resp = urllib.request.urlopen(req, timeout=15)
        if resp.status in (200, 201):
            logger.info(f"[ALERT] WhatsApp Native: sent {len(alerts)} alerts, target={phone}, status={resp.status}")
        else:
            logger.error(f"[ALERT] WhatsApp Native error: status={resp.status}, target={phone}")
    except Exception as e:
        logger.error(f"[ALERT] WhatsApp Native send failed: {e}")
