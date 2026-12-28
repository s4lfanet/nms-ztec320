"""Persentase uptime ONU/OLT dari uptime_log."""
from datetime import datetime, timedelta, timezone

from app import app, db
from models import UptimeLog
from tests.test_link_state import ctx, _mk_olt_onu  # noqa: F401
from routes_notifications import _offline_seconds, get_onu_uptime


def _run(onu_id, events, days=1, down=('offline', 'los', 'dyinggasp'), still_down=True):
    now = datetime.now(timezone.utc)
    for hours_ago, state in events:
        db.session.add(UptimeLog(onu_id=onu_id, new_status=state,
                                 changed_at=(now - timedelta(hours=hours_ago)).replace(tzinfo=None)))
    db.session.commit()
    since = now - timedelta(days=days)
    scope = (UptimeLog.onu_id == onu_id,)
    logs = UptimeLog.query.filter(*scope, UptimeLog.changed_at >= since) \
        .order_by(UptimeLog.changed_at).all()
    return round(_offline_seconds(scope, logs, since, down, still_down) / 3600, 2)


def test_recovered_outage_is_counted_once(ctx):
    _, onu = _mk_olt_onu()
    # los lalu offline berturut-turut tetap satu gangguan sejak kejadian pertama
    assert _run(onu.id, [(5, 'los'), (4, 'offline'), (3, 'online')]) == 2


def test_ongoing_outage_counts_until_now(ctx):
    _, onu = _mk_olt_onu()
    assert _run(onu.id, [(6, 'offline')]) == 6


def test_outage_started_before_range(ctx):
    _, onu = _mk_olt_onu()
    assert _run(onu.id, [(30, 'offline'), (20, 'online')]) == 4


def test_no_events(ctx):
    _, onu = _mk_olt_onu()
    assert _run(onu.id, []) == 0


def test_missing_recovery_record_is_not_counted(ctx):
    _, onu = _mk_olt_onu()
    assert _run(onu.id, [(6, 'offline')], still_down=False) == 0


def test_endpoint_reports_real_downtime(ctx):
    _, onu = _mk_olt_onu()
    onu.status = 'los'
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.session.add(UptimeLog(onu_id=onu.id, new_status='los', changed_at=now - timedelta(hours=12)))
    db.session.commit()
    with app.test_request_context('/?range=1'):
        data = get_onu_uptime.__wrapped__(onu.id).get_json()
    assert data['uptime_pct'] == 50.0
